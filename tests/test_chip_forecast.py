"""Chip book and the 10-day distribution drawn on the analyze Chan chart."""

from __future__ import annotations

import unittest
from datetime import date, timedelta

from app.charts.chan_board import build_chan_figure, render_chan_board_html
from app.charts.chip_forecast import forecast_chips
from scripts.chan_fractal_probe import prepare_chan_window


def _bar(offset: int, **fields) -> dict:
    base = {
        "trade_date": date(2026, 1, 5) + timedelta(days=offset),
        "open": 10.2,
        "high": 12.0,
        "low": 10.0,
        "close": 11.0,
        "volume": 0.0,
        "turn": 0.0,
        "pct_chg": 1.0 if offset % 2 == 0 else -1.0,
    }
    base.update(fields)
    return base


def _chan_rows(n: int = 40) -> list[dict]:
    rows = []
    for offset in range(n):
        close = 20 + offset * 0.1
        rows.append(
            {
                "trade_date": date(2026, 1, 5) + timedelta(days=offset),
                "open": close - 0.2,
                "high": close + 0.4,
                "low": close - 0.4,
                "close": close,
                "volume": 1000.0,
            }
        )
    return rows


class ChipForecastTests(unittest.TestCase):
    def test_turnover_keeps_the_surviving_share_of_each_bin(self) -> None:
        forecast = forecast_chips(
            [
                _bar(0, volume=100.0, turn=0.0),
                _bar(1, volume=0.0, turn=10.0),
            ]
        )
        self.assertIsNotNone(forecast)
        assert forecast is not None
        self.assertAlmostEqual(sum(forecast.chip_shares), 90.0)
        self.assertEqual(len(forecast.chip_shares), 2)
        self.assertAlmostEqual(forecast.chip_shares[0], 45.0)
        self.assertAlmostEqual(forecast.chip_shares[1], 45.0)
        self.assertAlmostEqual(sum(forecast.probability), 1.0)
        self.assertLess(forecast.q05, forecast.q95)

    def test_flat_returns_have_no_kernel(self) -> None:
        self.assertIsNone(
            forecast_chips(
                [
                    _bar(0, volume=100.0, pct_chg=0.0),
                    _bar(1, volume=50.0, turn=5.0, pct_chg=0.0),
                ]
            )
        )

    def test_analyze_chart_overlays_the_forecast_on_the_volume_profile(self) -> None:
        forecast = forecast_chips(
            [_bar(offset, volume=80.0, turn=2.0) for offset in range(30)]
        )
        self.assertIsNotNone(forecast)
        figure, _plan = build_chan_figure(
            prepare_chan_window(_chan_rows(), n=40),
            title="测试",
            chip_forecast=forecast,
        )
        names = [trace.name for trace in figure.data]
        self.assertIn("筹码", names)
        self.assertIn("f10", names)
        chip = next(trace for trace in figure.data if trace.name == "筹码")
        line = next(trace for trace in figure.data if trace.name == "f10")
        profile = next(trace for trace in figure.data if trace.name == "成交量档")
        self.assertEqual(chip.marker.color, "rgba(224, 122, 47, 0.5)")
        self.assertEqual(line.line.color, "rgba(29, 78, 216, 0.5)")
        self.assertEqual(chip.xaxis, "x5")
        self.assertNotEqual(chip.xaxis, profile.xaxis)
        self.assertEqual(chip.yaxis, profile.yaxis)
        labels = [ann.text for ann in figure.layout.annotations]
        self.assertIn("峰", labels)
        self.assertIn("5%", labels)
        self.assertIn("95%", labels)

    def test_other_chan_charts_omit_the_forecast(self) -> None:
        html, _start, _end, _count, _plan = render_chan_board_html(
            _chan_rows(), title="板块", n=40, include_plotlyjs=False
        )
        self.assertNotIn("筹码", html)
        self.assertNotIn("f10", html)
