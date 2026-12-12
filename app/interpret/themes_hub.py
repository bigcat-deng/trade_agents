"""Compact reading for the concept-themes hub page."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date

from jinja2 import StrictUndefined, Template

from app.db import fetch_concept_heat_window, fetch_heat_dates_ending, fetch_rotation_dates
from app.prompts.template import PromptTemplate, load_prompt
from app.themes.service import build_theme_view, list_themes

TEMPLATE_NAME = "themes-hub-reading"

_TOGETHER = frozenset({"同热", "同冷"})
_SPLIT = frozenset({"A热B冷", "A冷B热", "分叉"})
_WATCH = frozenset({"看群内能否收拢", "看群间能否同向", "看缺口是否收敛"})
_SECTIONS = (
    ("together", "同向", _TOGETHER, 6),
    ("split", "分叉", _SPLIT, 6),
    ("watch", "值得再看", _WATCH, 6),
)


@dataclass(frozen=True)
class ThemeSnap:
    theme_id: str
    title: str
    href: str
    badge_a_label: str
    badge_ab_label: str
    badge_ab_sublabel: str
    badge_ab_detail: str
    delta_a: float | None
    delta_b: float | None
    satellites_burst: tuple[str, ...]


def build_themes_hub_prompt(
    as_of: date | None = None,
) -> tuple[PromptTemplate, str, date, dict[str, ThemeSnap]]:
    template = load_prompt(TEMPLATE_NAME)
    themes = list_themes()
    slider_dates = fetch_rotation_dates("concept", 10)
    selected = as_of or (slider_dates[-1] if slider_dates else None)
    if selected is None:
        raise RuntimeError("no concept heat rows to interpret")
    if as_of is not None and as_of not in slider_dates:
        raise RuntimeError("date is outside the last 11 trading days")

    window_days = max((theme.window_trading_days for theme in themes), default=20)
    window_dates = fetch_heat_dates_ending("concept", selected, window_days)
    if not window_dates:
        raise RuntimeError("no concept heat window to interpret")
    heat_rows = fetch_concept_heat_window(window_dates[0], window_dates[-1])

    snaps: dict[str, ThemeSnap] = {}
    for theme in themes:
        theme_window = window_dates[-theme.window_trading_days :]
        view = build_theme_view(
            theme,
            as_of=selected,
            window_dates=theme_window,
            heat_rows=heat_rows,
            slider_dates=slider_dates,
        )
        if view.get("empty_message"):
            continue
        snap = _snap(theme.theme_id, view)
        snaps[snap.title] = snap

    if not snaps:
        raise RuntimeError("no theme badges to interpret")

    body = Template(template.body, undefined=StrictUndefined).render(
        as_of=selected.isoformat(),
        window_start=window_dates[0].isoformat(),
        data_block=_data_block(snaps),
    )
    return template, body, selected, snaps


def normalize_themes_hub_reading(
    content: str,
    snaps: dict[str, ThemeSnap],
) -> dict | None:
    payload = _extract_json(content)
    if payload is None:
        return None
    conclusion = _text(payload.get("conclusion")) or _text(payload.get("结论"))
    if not conclusion:
        return None
    raw_sections = payload.get("sections")
    sections = []
    for section_id, title, judgments, limit in _SECTIONS:
        rows = _section_rows(payload, raw_sections, section_id, title)
        kept = []
        seen: set[str] = set()
        for row in rows:
            if len(kept) >= limit:
                break
            if not isinstance(row, dict):
                continue
            theme = _text(row.get("theme")) or _text(row.get("主题"))
            judgment = _text(row.get("judgment")) or _text(row.get("判断"))
            snap = snaps.get(theme)
            if snap is None or judgment not in judgments or theme in seen:
                continue
            if not _consistent(section_id, judgment, snap):
                continue
            seen.add(theme)
            kept.append(_row(snap, judgment))
        sections.append({"id": section_id, "title": title, "rows": kept})
    return {"conclusion": conclusion, "sections": sections}


def _snap(theme_id: str, view: dict) -> ThemeSnap:
    badge_a = view.get("badge_a") or {}
    badge_ab = view.get("badge_ab") or {}
    bursts = tuple(
        sat["board_name"]
        for sat in (view.get("satellites") or [])
        if sat.get("label") == "爆发中" and sat.get("board_name")
    )
    return ThemeSnap(
        theme_id=theme_id,
        title=str(view.get("title") or theme_id),
        href=f"/boards/concept/themes/{theme_id}",
        badge_a_label=str(badge_a.get("label") or ""),
        badge_ab_label=str(badge_ab.get("label") or ""),
        badge_ab_sublabel=str(badge_ab.get("sublabel") or ""),
        badge_ab_detail=str(badge_ab.get("detail") or ""),
        delta_a=_as_float(badge_ab.get("delta_a")),
        delta_b=_as_float(badge_ab.get("delta_b")),
        satellites_burst=bursts,
    )


def _data_block(snaps: dict[str, ThemeSnap]) -> str:
    header = "主题\t群A徽章\tA↔B\t副标签\tA↔B说明\tΔA\tΔB\t卫星爆发"
    lines = [header]
    for snap in snaps.values():
        lines.append(
            "\t".join(
                [
                    snap.title,
                    snap.badge_a_label,
                    snap.badge_ab_label,
                    snap.badge_ab_sublabel,
                    snap.badge_ab_detail,
                    _cell(snap.delta_a),
                    _cell(snap.delta_b),
                    "、".join(snap.satellites_burst),
                ]
            )
        )
    return "\n".join(lines)


def _consistent(section_id: str, judgment: str, snap: ThemeSnap) -> bool:
    if section_id == "together":
        return snap.badge_ab_label == "同向" and snap.badge_ab_detail == judgment
    if section_id == "split":
        return snap.badge_ab_label == judgment
    if judgment == "看群内能否收拢":
        return snap.badge_a_label in {"拆开", "仅龙头热"}
    if judgment == "看群间能否同向":
        return snap.badge_ab_label == "弱联动"
    if judgment == "看缺口是否收敛":
        return snap.badge_ab_sublabel == "缺口扩大"
    return False


def _row(snap: ThemeSnap, judgment: str) -> dict:
    ab = snap.badge_ab_label
    if snap.badge_ab_sublabel:
        ab = f"{ab}·{snap.badge_ab_sublabel}"
    return {
        "theme": snap.title,
        "theme_id": snap.theme_id,
        "href": snap.href,
        "badge_a": snap.badge_a_label,
        "badge_ab": ab,
        "delta_a": snap.delta_a,
        "delta_b": snap.delta_b,
        "judgment": judgment,
    }


def _section_rows(payload: dict, raw_sections: object, section_id: str, title: str) -> list:
    direct = payload.get(section_id)
    if isinstance(direct, list):
        return direct
    if not isinstance(raw_sections, list):
        return []
    for section in raw_sections:
        if not isinstance(section, dict):
            continue
        if section.get("id") == section_id or section.get("title") == title:
            rows = section.get("rows")
            return rows if isinstance(rows, list) else []
    return []


def _as_float(value: object) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _cell(value: float | None) -> str:
    if value is None:
        return ""
    return f"{value:.1f}"


def _extract_json(content: str) -> dict | None:
    raw = content.strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[-1]
        fence = raw.rfind("```")
        if fence >= 0:
            raw = raw[:fence]
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(value, dict):
        return None
    return value


def _text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def reading_json(content: str) -> str:
    """Keep a JSON string for the cache, even if the model wrapped it."""
    payload = _extract_json(content)
    if payload is None:
        return content
    return json.dumps(payload, ensure_ascii=False)
