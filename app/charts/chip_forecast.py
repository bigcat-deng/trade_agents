"""Remaining-chip density and the 10-day price distribution.

Chips start on the day an unknown prior book would have decayed to about 1%.
Each session's volume is spread evenly from low to high, then older chips are
multiplied by ``1 - turn``. ``turn`` and ``pct_chg`` are percents, as stored
on ``stock_daily_bar``. The 10-day distribution multiplies those chips by a
normal kernel centered on the last close, with width ``close * σ * sqrt(10)``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Mapping, Sequence

HORIZON = 10
SIGMA_DAYS = 60
PRIOR_LEFT = 0.01


@dataclass(frozen=True)
class ChipForecast:
    as_of: date
    close: float
    lows: tuple[float, ...]
    chip_shares: tuple[float, ...]
    probability: tuple[float, ...]
    peak: float
    q05: float
    q95: float

    @property
    def share_scale(self) -> tuple[float, ...]:
        """10-day probability restated in shares, so it can sit beside the chips."""
        total = sum(self.chip_shares)
        return tuple(p * total for p in self.probability)


def forecast_chips(rows: Sequence[Mapping[str, object]]) -> ChipForecast | None:
    """Forecast from the last row. ``rows`` are oldest first."""
    bars = [_bar(row) for row in rows]
    bars = [bar for bar in bars if bar is not None]
    if len(bars) < 2:
        return None
    start = _washout_start(bars)
    window = bars[start:]
    sigma = _sigma([bar["ret"] for bar in bars[-SIGMA_DAYS:] if bar["ret"] is not None])
    if sigma is None:
        return None
    close = window[-1]["close"]
    sd = close * sigma * math.sqrt(HORIZON)
    if sd <= 0 or close <= 0:
        return None
    lo = math.floor(min(bar["low"] for bar in window))
    hi = math.ceil(max(bar["high"] for bar in window))
    if hi <= lo:
        hi = lo + 1
    chips = _chips(window, lo, hi)
    total = sum(chips)
    if total <= 0:
        return None
    weights = [
        chips[i] * (_cdf(lo + i + 1, close, sd) - _cdf(lo + i, close, sd))
        for i in range(hi - lo)
    ]
    mass = sum(weights)
    if mass <= 0:
        return None
    probability = [w / mass for w in weights]
    peak_at = max(range(len(probability)), key=lambda i: probability[i])
    q05, _ = _quantile(lo, probability, 0.05)
    q95, _ = _quantile(lo, probability, 0.95)
    return ChipForecast(
        as_of=window[-1]["date"],
        close=close,
        lows=tuple(float(lo + i) for i in range(hi - lo)),
        chip_shares=tuple(chips),
        probability=tuple(probability),
        peak=float(lo + peak_at + 0.5),
        q05=q05,
        q95=q95,
    )


def _bar(row: Mapping[str, object]) -> dict | None:
    try:
        high = float(row["high"])
        low = float(row["low"])
        close = float(row["close"])
        volume = float(row["volume"])
        turn = float(row["turn"]) / 100.0
    except (KeyError, TypeError, ValueError):
        return None
    if high < low or volume < 0 or not math.isfinite(close):
        return None
    raw_ret = row.get("pct_chg")
    ret = None
    if raw_ret is not None:
        try:
            ret = float(raw_ret) / 100.0
        except (TypeError, ValueError):
            ret = None
    traded = row.get("trade_date")
    if not isinstance(traded, date):
        return None
    return {
        "date": traded,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
        "turn": min(1.0, max(0.0, turn)),
        "ret": ret,
    }


def _washout_start(bars: list[dict]) -> int:
    product = 1.0
    start = len(bars) - 1
    for index in range(len(bars) - 1, -1, -1):
        product *= 1.0 - bars[index]["turn"]
        start = index
        if product <= PRIOR_LEFT:
            break
    return start


def _sigma(returns: list[float]) -> float | None:
    if len(returns) < 2:
        return None
    mean = sum(returns) / len(returns)
    var = sum((value - mean) ** 2 for value in returns) / (len(returns) - 1)
    return math.sqrt(var)


def _chips(window: list[dict], lo: int, hi: int) -> list[float]:
    count = hi - lo
    chips = [0.0] * count
    for bar in window:
        keep = 1.0 - bar["turn"]
        for index in range(count):
            chips[index] *= keep
        span = bar["high"] - bar["low"]
        volume = bar["volume"]
        if span <= 0:
            slot = min(count - 1, max(0, int(math.floor(bar["low"])) - lo))
            chips[slot] += volume
            continue
        for index in range(count):
            left = max(bar["low"], lo + index)
            right = min(bar["high"], lo + index + 1)
            if right > left:
                chips[index] += volume * (right - left) / span
    return chips


def _cdf(price: float, center: float, sd: float) -> float:
    z = (price - center) / (sd * math.sqrt(2.0))
    return 0.5 * (1.0 + math.erf(z))


def _quantile(lo: int, masses: list[float], level: float) -> tuple[float, int]:
    cum = 0.0
    for index, mass in enumerate(masses):
        if mass <= 0:
            continue
        nxt = cum + mass
        if nxt >= level - 1e-15:
            frac = min(1.0, max(0.0, (level - cum) / mass))
            return lo + index + frac, lo + index
        cum = nxt
    for index in range(len(masses) - 1, -1, -1):
        if masses[index] > 0:
            return float(lo + index + 1), lo + index
    return float(lo), lo
