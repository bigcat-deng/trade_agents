"""Normalize the themes-hub reading against badge facts."""

from __future__ import annotations

import json
import unittest

from app.interpret.themes_hub import ThemeSnap, normalize_themes_hub_reading


def _snap(**overrides) -> ThemeSnap:
    fields = dict(
        theme_id="medicine",
        title="医药主题域",
        href="/boards/concept/themes/medicine",
        badge_a_label="同热",
        badge_ab_label="同向",
        badge_ab_sublabel="",
        badge_ab_detail="同热",
        delta_a=8.0,
        delta_b=6.0,
        satellites_burst=(),
    )
    fields.update(overrides)
    return ThemeSnap(**fields)


class ThemesHubReadingTests(unittest.TestCase):
    def test_keeps_consistent_rows_and_drops_mismatches(self) -> None:
        snaps = {
            "医药主题域": _snap(),
            "有色金属主题域": _snap(
                theme_id="metals",
                title="有色金属主题域",
                href="/boards/concept/themes/metals",
                badge_a_label="同热",
                badge_ab_label="A热B冷",
                badge_ab_detail="工业有色变热，镍/小金属变冷",
            ),
            "人工智能主题域": _snap(
                theme_id="ai",
                title="人工智能主题域",
                href="/boards/concept/themes/ai",
                badge_a_label="拆开",
                badge_ab_label="弱联动",
                badge_ab_detail="至少一侧平坦",
            ),
        }
        payload = {
            "conclusion": "医药同向，有色分叉。",
            "together": [
                {"theme": "医药主题域", "judgment": "同热"},
                {"theme": "有色金属主题域", "judgment": "同热"},
            ],
            "split": [
                {"theme": "有色金属主题域", "judgment": "A热B冷"},
                {"theme": "医药主题域", "judgment": "分叉"},
            ],
            "watch": [
                {"theme": "人工智能主题域", "judgment": "看群内能否收拢"},
                {"theme": "医药主题域", "judgment": "看群内能否收拢"},
            ],
        }
        reading = normalize_themes_hub_reading(json.dumps(payload), snaps)
        self.assertIsNotNone(reading)
        assert reading is not None
        self.assertEqual(reading["conclusion"], "医药同向，有色分叉。")
        sections = {section["id"]: section["rows"] for section in reading["sections"]}
        self.assertEqual([row["theme"] for row in sections["together"]], ["医药主题域"])
        self.assertEqual(sections["together"][0]["delta_a"], 8.0)
        self.assertEqual([row["judgment"] for row in sections["split"]], ["A热B冷"])
        self.assertEqual(
            [row["judgment"] for row in sections["watch"]],
            ["看群内能否收拢"],
        )


if __name__ == "__main__":
    unittest.main()
