"""RSI on the analyze-page candlestick chart."""

from __future__ import annotations

import unittest
from datetime import date, timedelta

import numpy as np
import pandas as pd

from app.charts.kline import RSI_PERIOD, _rsi, build_kline_figure, render_kline


def _bars(closes: list[float], *, volume: float | None = 1000.0) -> list[dict]:
    start = date(2024, 1, 2)
    rows = []
    for index, close in enumerate(closes):
        row = {
            "trade_date": start + timedelta(days=index),
            "open": close - 0.2,
            "high": close + 0.4,
            "low": close - 0.4,
            "close": close,
        }
        if volume is not None:
            row["volume"] = volume
        rows.append(row)
    return rows


class RsiTests(unittest.TestCase):
    def test_wilder_rsi_seeds_with_the_first_period_average(self) -> None:
        closes = pd.Series(
            [10, 11, 12, 11, 13, 14, 13, 15, 16, 15, 17, 18, 17, 19, 20, 19],
            dtype=float,
        )
        rsi = _rsi(closes, period=14)
        self.assertTrue(rsi.iloc[:14].isna().all())
        self.assertAlmostEqual(float(rsi.iloc[14]), 100.0 - 100.0 / 4.5, places=6)
        self.assertAlmostEqual(float(rsi.iloc[15]), 100.0 - 3300.0 / 124.0, places=6)

    def test_flat_market_after_warmup_is_fifty(self) -> None:
        rsi = _rsi(pd.Series([10.0] * (RSI_PERIOD + 3)), period=RSI_PERIOD)
        self.assertAlmostEqual(float(rsi.iloc[RSI_PERIOD]), 50.0)

    def test_analyze_layout_adds_rsi_under_macd(self) -> None:
        closes = [10.0 + (index % 5) * 0.3 for index in range(40)]
        figure = build_kline_figure(_bars(closes), title="测试", rsi=True)
        names = [trace.name for trace in figure.data]
        self.assertIn("RSI", names)
        self.assertEqual(figure.layout.meta["select_xrefs"], ["x2", "x3", "x4", "x5"])
        self.assertEqual(list(figure.layout.yaxis5.range), [0, 100])
        self.assertEqual(figure.layout.yaxis5.title.text, "RSI(14)")
        self.assertEqual(figure.layout.height, 780)
        rsi_trace = next(trace for trace in figure.data if trace.name == "RSI")
        self.assertIn("%{x|%Y-%m-%d}", rsi_trace.hovertemplate)
        self.assertIn("RSI %{y:.1f}", rsi_trace.hovertemplate)
        low = next(trace for trace in figure.data if trace.name == "RSI 10%")
        high = next(trace for trace in figure.data if trace.name == "RSI 90%")
        finite = [
            float(value)
            for value in rsi_trace.y
            if value is not None and np.isfinite(value)
        ]
        self.assertAlmostEqual(float(low.y[0]), float(np.quantile(finite, 0.1)))
        self.assertAlmostEqual(float(high.y[0]), float(np.quantile(finite, 0.9)))
        labels = [
            item
            for item in figure.layout.annotations
            if str(item.text).startswith(("10% ", "90% "))
        ]
        self.assertEqual(len(labels), 2)
        first_day = _bars(closes)[0]["trade_date"]
        for item in labels:
            self.assertEqual(item.xanchor, "left")
            self.assertEqual(pd.Timestamp(item.x).date(), first_day)

    def test_other_charts_omit_rsi(self) -> None:
        closes = [10.0 + (index % 5) * 0.3 for index in range(40)]
        figure = build_kline_figure(_bars(closes), title="测试")
        names = [trace.name for trace in figure.data]
        self.assertNotIn("RSI", names)
        self.assertEqual(figure.layout.meta["select_xrefs"], ["x2", "x3", "x4"])
        self.assertEqual(figure.layout.height, 640)
