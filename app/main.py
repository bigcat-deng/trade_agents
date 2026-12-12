import asyncio
from datetime import date, datetime, timedelta
from pathlib import Path

import baostock as bs
import psycopg
from fastapi import FastAPI, HTTPException, Path as PathParam, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app.charts.board_rotation import render_board_rotation
from app.charts.chan_board import WINDOW as CHAN_BARS, chan_fetch_start, render_chan_board_html
from app.charts.chip_forecast import forecast_chips
from app.market_data.codes import to_baostock
from app.market_data.providers.ths_line import (
    INDEX_NAMES,
    fetch_ths_daily_bars,
    normalize_ths_code,
)
from scripts.chan_fractal_probe import WARMUP
from app.charts.index_ladder import render_a_share_breadth, render_index_size_ladder
from app.charts.kline import render_kline
from app.charts.mini_kline import render_mini_kline
from app.charts.stock_heat import render_stock_heat_html
from app.charts.theme_wave import (
    render_theme_wave_contour,
)
from app.charts.concept_wavelet import (
    render_wavelet_energy,
    render_wavelet_multiscale,
)
from app.charts.theme_heat import render_theme_charts, render_theme_group_chart
from app.db import (
    fetch_a_share_breadth_counts,
    fetch_board_bar_dates_ending,
    fetch_board_close_heat,
    fetch_board_daily_bars_from_db,
    fetch_board_daily_bars_many,
    fetch_board_heat_series,
    fetch_board_name,
    fetch_stock_comment_ranks,
    fetch_stock_heat_series,
    fetch_board_rotation,
    fetch_concept_heat_named_window,
    fetch_concept_heat_window,
    fetch_daily_bars_from_db,
    fetch_heat_dates_ending,
    fetch_industry_heat_window,
    fetch_rotation_dates,
    fetch_latest_etf_universe,
    fetch_stock_chip_rows,
    fetch_stock_code_names,
    fetch_trading_dates_ending,
    fetch_latest_trading_stocks,
)
from app.env import load_env
from app.interpret.service import (
    InterpretConfigError,
    InterpretFormatError,
    Interpretation,
    UnknownTemplate,
    interpret,
)
from app.levels.board_members import rank_board_members, ratio_highlight_codes
from app.levels.industry_rank import rank_industry_plans, short_heat_bands, state_label
from app.market_data.related_etfs import build_related_etf_rows, related_etf_view
from app.themes.member_wave import build_member_short_heat_payload
from app.market_data.board_heat import top_short_heat_keys
from app.market_data.index_ladder import (
    BENCHMARK_INDICES,
    INDICES,
    STAR_COMPOSITE,
    US_CHAN_INDICES,
    align_breadth,
    fetch_index_ohlcv,
    fetch_star_composite_ohlcv,
    fetch_us_index_ohlcv,
    load_size_ladder,
)
from app.market_data.csi500 import (
    csi500_maps_ending,
    fetch_csi500_closes,
)
from app.market_data.providers import baostock_kline
from app.news_board import fetch_news_board
from app.stock_news import safe_stock_news
from app.stock_identity import safe_stock_identity
from app.sync_runner import JOB_IDS, get_runner_state, start_job
from app.sync_status import fetch_sync_dashboard_status
from app.themes import build_theme_view, get_theme, list_themes
from app.themes.concept_wave import (
    CONCEPT_ROSTER_WINDOW_DAYS,
    build_concept_scrub_frames,
    build_concept_top_heat_payload,
)
from app.themes.concept_wavelet import FEATURE_TOP_N, build_concept_wavelet_payload
from app.themes.heat_wavelet2d import DEFAULT_WINDOW_DAYS as WAVELET_WINDOW_DAYS
from app.themes.industry_wavelet import build_industry_wavelet_payload
from app.themes.config import ThemeConfig, theme_board_codes
from app.themes.board_cross_marks import CROSS_HISTORY_DAYS
from app.themes.industry_return_flags import (
    RETURN_VOL_LOOKBACK,
)
from app.themes.industry_wave import (
    build_industry_board_heat_payload,
    build_industry_scrub_frames,
)
from app.themes.llm_heat_forecast import (
    FORECAST_CHART_PANELS,
    build_concept_forecast_chart_payload,
    build_concept_forecast_shell_payload,
    build_industry_forecast_chart_payload,
    build_industry_forecast_shell_payload,
    build_stock_basket_forecast_chart_payload,
    build_stock_basket_forecast_shell_payload,
)
from app.themes.heat_rim_regime import (
    REGIME_DISPLAY_DAYS,
    REGIME_PLANE_WINDOW,
    REGIME_WARMUP_DAYS,
    build_regime_panel_payload,
)
from app.themes.heat_seriation import as_float
from app.themes.board_smooth_range import (
    SMOOTH_RANGE_METRICS,
    build_concept_smooth_range_panel_payload,
    build_industry_smooth_range_panel_payload,
    kalman_typical_overlay,
)
from app.themes.fund_wave import (
    FUND_WAVE_PANELS,
    FUND_WAVE_WINDOW_DAYS,
    build_fund_wave_page_payload,
    build_fund_wave_panel_payload,
)
from app.themes.stock_basket_wave import build_stock_basket_page_payload
from app.themes.all_stock_wave import (
    ALL_STOCK_HOVERTEMPLATE,
    ALL_STOCK_WINDOW_DAYS,
    ZOOM_NAME_THRESHOLD,
    build_all_stock_heat_payload,
    build_all_stock_hover_customdata,
    resolve_stock_heat_as_of,
)
from app.themes.wave_surface import (
    build_map_scrub_frames,
    build_map_slider_dates,
    build_theme_wave_payload,
)

MINI_KLINE_TRADING_DAYS = 60
BOARD_PICK_KLINE_DAYS = 100


def _board_pick_kline_window(
    board_type: str, tip: date | None
) -> tuple[str | None, str | None]:
    """Inclusive start/end ISO dates for board-pick K-line embeds."""
    if tip is None:
        return None, None
    dates = fetch_heat_dates_ending(board_type, tip, BOARD_PICK_KLINE_DAYS)
    if not dates:
        return None, None
    return dates[0].isoformat(), dates[-1].isoformat()

load_env()

_ROTATION_PAGES = {
    "industry": {
        "title": "板块热度轮转",
        "kind_label": "行业板块",
        "rotation_path": "/boards/rotation",
        "rotation_api": "/api/boards/rotation",
        "interpret_template": "industry-heat-rotation",
        "kline_prefix": "/boards/industry",
        "show_all_labels": True,
        "empty_message": "还没有行业板块热度。先同步板块日 K，再运行行业热度计算。",
        "missing_message": "没有这个板块",
        "missing_board": "没有这个行业板块",
    },
    "concept": {
        "title": "概念热度轮转",
        "kind_label": "概念",
        "rotation_path": "/boards/concept/rotation",
        "rotation_api": "/api/boards/concept/rotation",
        "interpret_template": "concept-heat-rotation",
        "kline_prefix": "/boards/concept",
        "show_all_labels": False,
        "empty_message": "还没有概念热度。先同步概念日 K，再运行概念热度计算。",
        "missing_message": "没有这个概念",
        "missing_board": "没有这个概念",
    },
}

app = FastAPI()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


class SyncRunRequest(BaseModel):
    trading_days: int | None = Field(default=200, ge=1)
    resume: bool = True
    day: str | None = None


class InterpretRequest(BaseModel):
    as_of: str | None = None
    force: bool = False
    window_trading_days: int | None = Field(default=None, ge=20, le=180)
    roster_trading_days: int | None = Field(default=None, ge=20, le=180)


@app.post("/api/interpret/{template_name}")
def interpret_api(template_name: str, body: InterpretRequest | None = None) -> dict:
    try:
        requested = _parse_optional_day(body.as_of if body else None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        result = interpret(
            template_name,
            requested,
            force=bool(body.force) if body else False,
            window_trading_days=(
                body.window_trading_days if body else None
            ),
            roster_trading_days=(
                body.roster_trading_days if body else None
            ),
        )
    except UnknownTemplate as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InterpretConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except InterpretFormatError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _interpretation_payload(result)


def _interpretation_payload(result: Interpretation) -> dict:
    return {
        "template": result.template,
        "as_of": result.as_of.isoformat(),
        "model": result.model,
        "cached": result.cached,
        "content": result.content,
        "reading": result.reading,
    }


def _parse_optional_day(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"invalid day {value!r}; expected YYYY-MM-DD") from exc


def _parse_day(value: str | None, default: date) -> date:
    if not value:
        return default
    return datetime.strptime(value, "%Y-%m-%d").date()


def _bars_to_records(bars) -> list[dict]:
    return [
        {
            "trade_date": bar.trade_date,
            "open": bar.open,
            "high": bar.high,
            "low": bar.low,
            "close": bar.close,
            "volume": bar.volume,
        }
        for bar in bars
    ]


def _load_online_index(start: date, end: date) -> list[dict]:
    login = bs.login()
    if login.error_code != "0":
        raise RuntimeError(f"baostock login failed: {login.error_msg}")
    try:
        bars = baostock_kline.fetch_daily_bars("sh.000001", start, end)
        return _bars_to_records(bars)
    finally:
        bs.logout()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
def index_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "index.html", {})


@app.get("/index-all", response_class=HTMLResponse)
def index_all_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "index_all.html", {})


@app.get("/indices/size-ladder", response_class=HTMLResponse)
def index_size_ladder_page(
    request: Request,
    n: int = Query(100, ge=5, le=250),
    as_of: str | None = Query(None),
) -> HTMLResponse:
    """上证50 → 国证2000 cumulative return, spread, and range position."""
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    end = requested or date.today()
    context: dict = {
        "title": "市值阶梯",
        "n": n,
        "as_of": end.isoformat(),
        "error": None,
        "chart_html": "",
        "snapshot": [],
        "start": None,
        "end": None,
        "n_window": n,
        "range_pp": None,
        "spread_pp": None,
        "breadth_html": "",
        "breadth_error": None,
        "breadth_note": None,
        "chan_charts": [],
        "chan_error": None,
        "us_chan_error": None,
    }
    try:
        payload = load_size_ladder(n, end)
    except (RuntimeError, ValueError) as exc:
        context["error"] = str(exc)
        return templates.TemplateResponse(request, "index_size_ladder.html", context)
    context.update(
        {
            "as_of": payload["end"],
            "start": payload["start"],
            "end": payload["end"],
            "n_window": payload["n"],
            "range_pp": f"{payload['range_pp'][-1]:.1f}",
            "spread_pp": f"{payload['spread_50_2000_pp'][-1]:+.1f}",
            "chart_html": render_index_size_ladder(payload, include_plotlyjs=False),
            "snapshot": [
                {"name": name, **payload["snapshot"][name]}
                for name, _code, _color in INDICES
            ],
        }
    )
    context.update(_breadth_context(payload["dates"]))
    context.update(_index_chan_context(date.fromisoformat(payload["end"])))
    return templates.TemplateResponse(request, "index_size_ladder.html", context)


def _chan_chart_entry(name: str, code: str, rows: list[dict]) -> dict:
    html, start, visible_end, count, _plan = render_chan_board_html(
        rows,
        title=f"{name} {code}",
        include_plotlyjs=False,
    )
    return {
        "name": name,
        "code": code,
        "summary": f"缠论 · {count} 根K线 · {start} ~ {visible_end}",
        "html": html,
    }


def _index_chan_context(end: date) -> dict:
    """Chan charts for the ladder indices, ending on the page end date.

    Dow and Nasdaq composite are appended after 国证2000. A Sina failure
    leaves the A-share charts in place.
    """
    try:
        series = fetch_index_ohlcv(chan_fetch_start(end), end)
    except (RuntimeError, ValueError) as exc:
        return {"chan_charts": [], "chan_error": str(exc), "us_chan_error": None}
    charts = [
        _chan_chart_entry(name, code, series[name])
        for name, code in BENCHMARK_INDICES
    ]
    star_name, star_code = STAR_COMPOSITE
    try:
        star_rows = fetch_star_composite_ohlcv(chan_fetch_start(end), end)
    except Exception as exc:
        charts.append(
            {"name": star_name, "code": star_code, "summary": "", "html": "", "error": str(exc)}
        )
    else:
        charts.append(_chan_chart_entry(star_name, star_code, star_rows))
    charts.extend(
        _chan_chart_entry(name, code, series[name])
        for name, code, _color in INDICES
    )
    us_chan_error = None
    try:
        us_series = fetch_us_index_ohlcv(end)
    except Exception as exc:
        us_chan_error = str(exc)
    else:
        charts.extend(
            _chan_chart_entry(name, symbol, us_series[name])
            for name, symbol in US_CHAN_INDICES
        )
    return {
        "chan_charts": charts,
        "chan_error": None,
        "us_chan_error": us_chan_error,
    }


def _breadth_context(date_strings: list[str]) -> dict:
    dates = [date.fromisoformat(value) for value in date_strings]
    try:
        counts = fetch_a_share_breadth_counts(dates)
        breadth = align_breadth(dates, counts)
    except psycopg.Error as exc:
        return {
            "breadth_html": "",
            "breadth_error": str(exc),
            "breadth_note": None,
        }
    last = breadth["last_complete"]
    if last is None:
        note = "这个窗口里没有完整的 A 股成交家数。"
    else:
        ratio = "—" if last["ratio"] is None else f"{last['ratio']:.1f}%"
        note = (
            f"最近完整交易日 {last['date']}：上涨 {last['up']}，"
            f"下跌 {last['down']}，平盘 {last['flat']}，上涨占比 {ratio}。"
        )
    return {
        "breadth_html": render_a_share_breadth(breadth, include_plotlyjs=False),
        "breadth_error": None,
        "breadth_note": note,
    }


@app.get("/sync", response_class=HTMLResponse)
def sync_dashboard_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "sync_dashboard.html", {})


@app.get("/news", response_class=HTMLResponse)
def news_board_page(
    request: Request,
    day: str | None = Query(default=None),
) -> HTMLResponse:
    try:
        selected = _parse_optional_day(day)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return templates.TemplateResponse(
        request,
        "news_board.html",
        {"board": fetch_news_board(selected)},
    )


@app.get("/api/sync/status")
def sync_status_api() -> dict:
    return {
        "runner": get_runner_state(),
        "items": fetch_sync_dashboard_status(),
    }


@app.post("/api/sync/run/{job_id}")
def sync_run_api(job_id: str, body: SyncRunRequest | None = None) -> dict:
    if job_id not in JOB_IDS:
        raise HTTPException(status_code=404, detail=f"unknown job_id: {job_id}")
    payload = body or SyncRunRequest()
    try:
        state = start_job(
            job_id,
            trading_days=payload.trading_days,
            resume=payload.resume,
            day=_parse_optional_day(payload.day),
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "runner": state}


@app.get("/stocks", response_class=HTMLResponse)
def stocks_page(request: Request) -> HTMLResponse:
    sync_date, stocks = fetch_latest_trading_stocks(limit=30)
    return templates.TemplateResponse(
        request,
        "stocks.html",
        {
            "sync_date": sync_date,
            "stocks": stocks,
        },
    )


@app.get("/api/stocks/latest")
def stocks_latest_api() -> dict:
    sync_date, stocks = fetch_latest_trading_stocks(limit=30)
    return {
        "sync_date": sync_date.isoformat() if sync_date else None,
        "count": len(stocks),
        "stocks": [
            {
                "trade_date": item.trade_date.isoformat(),
                "code": item.code,
                "code_name": item.code_name,
            }
            for item in stocks
        ],
    }


_ROTATION_SLIDER_DAYS = 11


def _rotation_page_fields(board_type: str) -> dict:
    page = _ROTATION_PAGES[board_type]
    return {
        "title": page["title"],
        "kind_label": page["kind_label"],
        "rotation_path": page["rotation_path"],
        "rotation_api": page["rotation_api"],
        "interpret_template": page["interpret_template"],
        "kline_prefix": page["kline_prefix"],
        "show_all_labels": page["show_all_labels"],
        "empty_message": page["empty_message"],
        "missing_message": page["missing_message"],
    }


def _rotation_payload(
    board_type: str,
    as_of: date | None,
    *,
    include_plotlyjs: bool,
    highlight: str | None = None,
    labels: list[str] | None = None,
    requested_as_of: date | None = None,
) -> dict:
    """Build rotation page/API payload.

    `requested_as_of` is the calendar cutoff (23:59). Slider dates are the last
    `_ROTATION_SLIDER_DAYS` heat days ending on that resolved heat day.
    `as_of` selects which day in/near that window to chart; None → window end.
    """
    requested = requested_as_of or date.today()
    window_end = _resolve_heat_as_of(board_type, requested)
    dates = (
        fetch_heat_dates_ending(board_type, window_end, _ROTATION_SLIDER_DAYS)
        if window_end is not None
        else []
    )
    if as_of is not None:
        if as_of not in dates:
            # API may ask for a day inside a historically loaded window; allow any
            # heat day by rebuilding the trailing window ending on that day.
            dates = fetch_heat_dates_ending(
                board_type, as_of, _ROTATION_SLIDER_DAYS
            )
            if as_of not in dates:
                raise HTTPException(
                    status_code=400, detail="date has no heat data"
                )
        selected = as_of
    else:
        selected = window_end
    got_as_of, prev_date, rows = fetch_board_rotation(board_type, selected)
    if board_type == "concept":
        kept = top_short_heat_keys(
            [(row.board_code, row.heat_short) for row in rows]
        )
        rows = [row for row in rows if row.board_code in kept]
    name = highlight.strip() if highlight else ""
    matched = bool(name) and any(row.board_name == name for row in rows)
    page = _ROTATION_PAGES[board_type]
    label_names = None
    if not page["show_all_labels"]:
        label_names = {item.strip() for item in (labels or []) if item and item.strip()}
    chart_html = None
    short_count = 0
    long_count = 0
    if got_as_of is not None and prev_date is not None:
        chart_html, short_count, long_count = render_board_rotation(
            rows,
            as_of=got_as_of.isoformat(),
            prev_date=prev_date.isoformat(),
            include_plotlyjs=include_plotlyjs,
            highlight=name if matched else None,
            label_names=label_names,
        )
    return {
        "dates": [day.isoformat() for day in dates],
        "as_of": got_as_of.isoformat() if got_as_of else None,
        "prev_date": prev_date.isoformat() if prev_date else None,
        "chart_html": chart_html,
        "short_count": short_count,
        "long_count": long_count,
        "highlight_matched": matched if name else None,
        "requested_as_of": requested.isoformat(),
        **_rotation_page_fields(board_type),
    }


def _rotation_page(
    request: Request,
    board_type: str,
    as_of: str | None,
) -> HTMLResponse:
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    payload = _rotation_payload(
        board_type,
        None,
        include_plotlyjs=True,
        requested_as_of=requested or date.today(),
    )
    return templates.TemplateResponse(request, "board_rotation.html", payload)


def _rotation_api(
    board_type: str,
    as_of: str,
    highlight: str | None,
    label: list[str] | None,
) -> dict:
    try:
        day = datetime.strptime(as_of, "%Y-%m-%d").date()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    payload = _rotation_payload(
        board_type,
        day,
        include_plotlyjs=False,
        highlight=highlight,
        labels=label,
        requested_as_of=day,
    )
    if payload["chart_html"] is None:
        raise HTTPException(status_code=404, detail=f"no {board_type} heat for that date")
    return payload


@app.get("/boards/rotation", response_class=HTMLResponse)
def board_rotation_page(
    request: Request,
    as_of: str | None = Query(None),
) -> HTMLResponse:
    return _rotation_page(request, "industry", as_of)


@app.get("/boards/concept/rotation", response_class=HTMLResponse)
def concept_rotation_page(
    request: Request,
    as_of: str | None = Query(None),
) -> HTMLResponse:
    return _rotation_page(request, "concept", as_of)


@app.get("/boards/concept/themes", response_class=HTMLResponse)
def concept_themes_hub_page(request: Request) -> HTMLResponse:
    payload = _themes_hub_page_payload(None, include_plotlyjs=False)
    return templates.TemplateResponse(request, "concept_themes_hub.html", payload)


@app.get("/boards/concept/themes/wave", response_class=HTMLResponse)
def concept_themes_wave_page(
    request: Request,
    days: int = Query(40, ge=20, le=180),
    as_of: str | None = Query(None),
) -> HTMLResponse:
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    payload = _themes_wave_page_payload(
        days=days,
        as_of=requested,
        include_plotlyjs=False,
    )
    return templates.TemplateResponse(request, "theme_wave.html", payload)


@app.get("/boards/concept/themes/wave/concept-short", response_class=HTMLResponse)
def concept_short_wave_page(
    request: Request,
    days: int = Query(40, ge=20, le=180),
    as_of: str | None = Query(None),
) -> HTMLResponse:
    """Concept Top∪theme short-heat page (same as_of as theme-wave)."""
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    payload = _concept_short_wave_page_payload(
        days=days,
        as_of=requested,
        include_plotlyjs=False,
    )
    return templates.TemplateResponse(request, "concept_short_wave.html", payload)


@app.get("/boards/concept/themes/wave/all-stock-heat", response_class=HTMLResponse)
def all_stock_heat_page(
    request: Request,
    days: int = Query(ALL_STOCK_WINDOW_DAYS, ge=10, le=60),
    as_of: str | None = Query(None),
) -> HTMLResponse:
    """Full-market stock short-heat water wave (trajectory seriation)."""
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    payload = _all_stock_heat_page_payload(days=days, as_of=requested)
    return templates.TemplateResponse(request, "all_stock_heat.html", payload)


@app.get("/boards/fund/wave", response_class=HTMLResponse)
def fund_wave_page(
    request: Request,
    days: int = Query(FUND_WAVE_WINDOW_DAYS, ge=20, le=180),
    as_of: str | None = Query(None),
) -> HTMLResponse:
    """Industry + concept amount self-anomaly wave (standalone page)."""
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    payload = build_fund_wave_page_payload(
        as_of=requested,
        days=days,
        include_plotlyjs=False,
    )
    return templates.TemplateResponse(request, "fund_wave.html", payload)


class FundWaveOrderBody(BaseModel):
    """Optional heat-leaf order so fund embeds align with theme-wave charts."""

    codes: list[str] = Field(default_factory=list)
    names: list[str] = Field(default_factory=list)


@app.api_route(
    "/boards/fund/wave/api/{panel}",
    methods=["GET", "POST"],
)
async def fund_wave_panel_api(
    request: Request,
    panel: str = PathParam(..., pattern="^(industry|concept)$"),
    days: int = Query(FUND_WAVE_WINDOW_DAYS, ge=20, le=180),
    as_of: str | None = Query(None),
) -> JSONResponse:
    """Lazy-load panel HTML; POST body ``{codes:[...]}`` freezes X to heat order."""
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    if panel not in FUND_WAVE_PANELS:
        raise HTTPException(status_code=404, detail="unknown panel")
    ordered: list[str] | None = None
    if request.method == "POST":
        try:
            body = FundWaveOrderBody.model_validate(await request.json())
            ordered = [str(c).strip() for c in body.codes if str(c).strip()]
        except Exception as exc:
            raise HTTPException(
                status_code=400, detail="body must be JSON {codes:[...]}"
            ) from exc
        if not ordered:
            ordered = None
    payload = await asyncio.to_thread(
        build_fund_wave_panel_payload,
        panel=panel,
        as_of=requested,
        days=days,
        ordered_codes=ordered,
        include_plotlyjs=False,
        height=520,
    )
    return JSONResponse(payload)


async def _smooth_range_api(
    *,
    request: Request,
    board_type: str,
    days: int,
    as_of: str | None,
    metric: str,
) -> JSONResponse:
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    metric_key = str(metric or "level").strip().lower()
    if metric_key not in SMOOTH_RANGE_METRICS:
        raise HTTPException(status_code=400, detail="metric must be level or return")
    ordered: list[str] | None = None
    names: list[str] | None = None
    if request.method == "POST":
        try:
            body = FundWaveOrderBody.model_validate(await request.json())
            ordered = [str(c).strip() for c in body.codes if str(c).strip()]
            names = [str(n) for n in body.names]
        except Exception as exc:
            raise HTTPException(
                status_code=400, detail="body must be JSON {codes:[...], names?:[...]}"
            ) from exc
        if not ordered:
            ordered = None
    builder = (
        build_concept_smooth_range_panel_payload
        if board_type == "concept"
        else build_industry_smooth_range_panel_payload
    )
    payload = await asyncio.to_thread(
        builder,
        as_of=requested,
        days=days,
        ordered_codes=ordered,
        names=names,
        metric=metric_key,
        include_plotlyjs=False,
        height=520,
    )
    return JSONResponse(payload)


@app.api_route(
    "/boards/concept/themes/wave/industry-smooth-range/api",
    methods=["GET", "POST"],
)
async def industry_smooth_range_api(
    request: Request,
    days: int = Query(40, ge=20, le=180),
    as_of: str | None = Query(None),
    metric: str = Query("level", pattern="^(level|return)$"),
) -> JSONResponse:
    """Lazy-load industry Kalman level/return 100d-range plane; POST codes align X."""
    return await _smooth_range_api(
        request=request,
        board_type="industry",
        days=days,
        as_of=as_of,
        metric=metric,
    )


@app.api_route(
    "/boards/concept/themes/wave/concept-smooth-range/api",
    methods=["GET", "POST"],
)
async def concept_smooth_range_api(
    request: Request,
    days: int = Query(40, ge=20, le=180),
    as_of: str | None = Query(None),
    metric: str = Query("level", pattern="^(level|return)$"),
) -> JSONResponse:
    """Lazy-load concept Kalman level/return 100d-range plane; POST codes align X."""
    return await _smooth_range_api(
        request=request,
        board_type="concept",
        days=days,
        as_of=as_of,
        metric=metric,
    )


@app.get("/boards/stocks/heat", response_class=HTMLResponse)
def stock_basket_heat_page(
    request: Request,
    names: str = "",
    days: int = Query(40, ge=20, le=180),
    as_of: str | None = Query(None),
) -> HTMLResponse:
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    payload = build_stock_basket_page_payload(
        names_text=names,
        as_of=requested,
        days=days,
        include_plotlyjs=False,
    )
    return templates.TemplateResponse(request, "stock_basket_heat.html", payload)


@app.get("/boards/stocks/heat/forecast", response_class=HTMLResponse)
async def stock_basket_heat_forecast_page(
    request: Request,
    names: str = "",
    as_of: str | None = Query(None),
) -> HTMLResponse:
    """Constituent-stock basket 5-day heat forecast shell (charts lazy-loaded)."""
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    payload = await asyncio.to_thread(
        build_stock_basket_forecast_shell_payload,
        names_text=names,
        as_of=requested,
    )
    return templates.TemplateResponse(
        request, "industry_heat_forecast.html", payload
    )


@app.get("/boards/stocks/heat/forecast/api/{panel}")
async def stock_basket_heat_forecast_chart_api(
    panel: str = PathParam(..., pattern="^(slope|cwt)$"),
    names: str = "",
    as_of: str | None = Query(None),
) -> JSONResponse:
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    if panel not in FORECAST_CHART_PANELS:
        raise HTTPException(status_code=404, detail="unknown panel")
    payload = await asyncio.to_thread(
        build_stock_basket_forecast_chart_payload,
        names_text=names,
        as_of=requested,
        panel=panel,
    )
    return JSONResponse(payload)


@app.get("/boards/concept/themes/wave/reading", response_class=HTMLResponse)
def concept_themes_wave_reading_page(
    request: Request,
    days: int = Query(40, ge=20, le=180),
    as_of: str | None = Query(None),
) -> HTMLResponse:
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    payload = _themes_wave_reading_page_payload(days=days, as_of=requested)
    return templates.TemplateResponse(request, "theme_wave_reading.html", payload)


@app.get("/boards/concept/themes/wave/industry-forecast", response_class=HTMLResponse)
async def industry_heat_forecast_page(
    request: Request,
    as_of: str | None = Query(None),
) -> HTMLResponse:
    """Industry 5-day heat forecast shell (charts lazy-loaded)."""
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    payload = await asyncio.to_thread(
        build_industry_forecast_shell_payload, as_of=requested
    )
    return templates.TemplateResponse(
        request, "industry_heat_forecast.html", payload
    )


@app.get("/boards/concept/themes/wave/industry-forecast/api/{panel}")
async def industry_heat_forecast_chart_api(
    panel: str = PathParam(..., pattern="^(slope|cwt)$"),
    as_of: str | None = Query(None),
) -> JSONResponse:
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    if panel not in FORECAST_CHART_PANELS:
        raise HTTPException(status_code=404, detail="unknown panel")
    payload = await asyncio.to_thread(
        build_industry_forecast_chart_payload, as_of=requested, panel=panel
    )
    return JSONResponse(payload)


@app.get("/boards/concept/themes/wave/concept-forecast", response_class=HTMLResponse)
async def concept_heat_forecast_page(
    request: Request,
    as_of: str | None = Query(None),
) -> HTMLResponse:
    """Concept Top∪theme 5-day heat forecast shell (charts lazy-loaded)."""
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    payload = await asyncio.to_thread(
        build_concept_forecast_shell_payload, as_of=requested
    )
    return templates.TemplateResponse(
        request, "industry_heat_forecast.html", payload
    )


@app.get("/boards/concept/themes/wave/concept-forecast/api/{panel}")
async def concept_heat_forecast_chart_api(
    panel: str = PathParam(..., pattern="^(slope|cwt)$"),
    as_of: str | None = Query(None),
) -> JSONResponse:
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    if panel not in FORECAST_CHART_PANELS:
        raise HTTPException(status_code=404, detail="unknown panel")
    payload = await asyncio.to_thread(
        build_concept_forecast_chart_payload, as_of=requested, panel=panel
    )
    return JSONResponse(payload)


@app.get("/boards/concept/themes/wave/wavelet", response_class=HTMLResponse)
def concept_themes_wave_wavelet_page(
    request: Request,
    days: int = Query(WAVELET_WINDOW_DAYS, ge=20, le=180),
    roster_days: int = Query(CONCEPT_ROSTER_WINDOW_DAYS, ge=20, le=180),
    as_of: str | None = Query(None),
) -> HTMLResponse:
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    payload = _themes_wave_wavelet_page_payload(
        scope="concept",
        days=days,
        as_of=requested,
        roster_days=roster_days,
    )
    return templates.TemplateResponse(request, "theme_wave_wavelet.html", payload)


@app.get("/boards/concept/themes/wave/industry-wavelet", response_class=HTMLResponse)
def concept_themes_wave_industry_wavelet_page(
    request: Request,
    days: int = Query(WAVELET_WINDOW_DAYS, ge=20, le=180),
    as_of: str | None = Query(None),
) -> HTMLResponse:
    try:
        requested = _parse_optional_day(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    payload = _themes_wave_wavelet_page_payload(
        scope="industry", days=days, as_of=requested
    )
    return templates.TemplateResponse(request, "theme_wave_wavelet.html", payload)


@app.get("/api/boards/concept/themes")
def concept_themes_hub_api(as_of: str = Query(...)) -> dict:
    try:
        day = datetime.strptime(as_of, "%Y-%m-%d").date()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    return _themes_hub_payload(day, include_plotlyjs=False)


@app.get("/boards/concept/themes/{theme_id}", response_class=HTMLResponse)
def concept_theme_page(request: Request, theme_id: str) -> HTMLResponse:
    payload = _theme_page_payload(theme_id, None, include_plotlyjs=False)
    return templates.TemplateResponse(request, "concept_theme.html", payload)


@app.get("/api/boards/concept/themes/{theme_id}")
def concept_theme_api(theme_id: str, as_of: str = Query(...)) -> dict:
    try:
        day = datetime.strptime(as_of, "%Y-%m-%d").date()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD") from exc
    return _theme_api_payload(theme_id, day, include_plotlyjs=False)


def _themes_hub_page_payload(
    as_of: date | None,
    *,
    include_plotlyjs: bool,
) -> dict:
    data = _themes_hub_payload(as_of, include_plotlyjs=include_plotlyjs)
    return {
        "title": "主题域",
        "as_of": data["as_of"],
        "dates": data["dates"],
        "hub_api": "/api/boards/concept/themes",
        "back_href": "/",
        "back_label": "索引",
        "interpret_template": "themes-hub-reading",
        "initial": data,
    }


def _resolve_heat_as_of(board_type: str, requested: date | None) -> date | None:
    """Last heat trading day on or before requested (default: today).

    Calendar cutoff is end-of-day 23:59 on the requested date; with daily heat
    bars that means trade_date ≤ requested.
    """
    target = requested or date.today()
    days = fetch_heat_dates_ending(board_type, target, 1)
    return days[-1] if days else None


def _themes_wave_empty(
    *,
    empty_message: str,
    axis_note: str = "",
    rank_axis_note: str = "",
    days: int = 40,
    requested_as_of: date | None = None,
) -> dict:
    requested = requested_as_of or date.today()
    return {
        "title": "主题热度水面",
        "axis_note": axis_note,
        "rank_axis_note": rank_axis_note,
        "industry_axis_note": "",
        "concept_axis_note": "",
        "dates": [],
        "as_of": None,
        "rank_as_of": None,
        "days": days,
        "requested_as_of": requested.isoformat(),
        "industry_board_count": 0,
        "concept_board_count": 0,
        "concept_select_from": None,
        "concept_select_to": None,
        "concept_theme_options": [],
        "spectrum_chart_html": "",
        "spectrum_map_html": "",
        "ranked_chart_html": "",
        "ranked_map_html": "",
        "industry_short_html": "",
        "concept_short_html": "",
        "reading_href": (
            f"/boards/concept/themes/wave/reading?days={days}"
            f"&as_of={requested.isoformat()}"
        ),
        "wavelet_href": (
            f"/boards/concept/themes/wave/wavelet?days={WAVELET_WINDOW_DAYS}"
            f"&roster_days={days}"
            f"&as_of={requested.isoformat()}"
        ),
        "industry_wavelet_href": (
            f"/boards/concept/themes/wave/industry-wavelet?days={WAVELET_WINDOW_DAYS}"
            f"&as_of={requested.isoformat()}"
        ),
        "industry_forecast_href": "",
        "concept_forecast_href": "",
        "concept_short_href": (
            f"/boards/concept/themes/wave/concept-short?days={days}"
            f"&as_of={requested.isoformat()}"
        ),
        "all_stock_heat_href": (
            f"/boards/concept/themes/wave/all-stock-heat"
            f"?days={ALL_STOCK_WINDOW_DAYS}&as_of={requested.isoformat()}"
        ),
        "fund_wave_href": (
            f"/boards/fund/wave?days={days}&as_of={requested.isoformat()}"
        ),
        "industry_fund_chart_url": "",
        "industry_smooth_range_chart_url": "",
        "industry_smooth_return_chart_url": "",
        "concept_fund_chart_url": "",
        "spectrum_links": [],
        "ranked_links": [],
        "scenarios": [],
        "scenario_note": "",
        "map_slider_dates": [],
        "map_slider_index": 0,
        "map_scrub_frames": [],
        "industry_slider_dates": [],
        "industry_slider_index": 0,
        "industry_scrub_frames": [],
        "concept_slider_dates": [],
        "concept_slider_index": 0,
        "concept_scrub_frames": [],
        "empty_message": empty_message,
        "window_start": None,
        "window_end": None,
        "kline_window_start": None,
        "kline_window_end": None,
        "industry_board_names": [],
        "industry_board_codes": [],
        "industry_date_count": 0,
        "concept_board_names": [],
        "concept_board_codes": [],
        "concept_date_count": 0,
        "concept_rim": {"rows": [], "note": ""},
    }


def _concept_theme_highlight_options(board_codes: list[str]) -> list[dict]:
    """Themes → column indices that appear in the concept Top-N chart."""
    if not board_codes:
        return []
    index_by_code = {code: i for i, code in enumerate(board_codes)}
    options: list[dict] = []
    for theme in list_themes():
        member_codes = theme_board_codes(theme)
        indices = sorted(
            {
                index_by_code[code]
                for code in member_codes
                if code in index_by_code
            }
        )
        label = theme.title.replace("主题域", "").strip() or theme.theme_id
        options.append(
            {
                "id": theme.theme_id,
                "label": label,
                "indices": indices,
                "hit_count": len(indices),
                "member_count": len(member_codes),
            }
        )
    return options


def _themes_wave_reading_page_payload(
    *,
    days: int,
    as_of: date | None,
) -> dict:
    requested = as_of or date.today()
    selected = _resolve_heat_as_of("concept", requested)
    wave_back = (
        f"/boards/concept/themes/wave?days={days}&as_of={requested.isoformat()}"
    )
    if selected is None:
        return {
            "title": "轮转解读",
            "days": days,
            "as_of": None,
            "requested_as_of": requested.isoformat(),
            "interpret_template": "theme-wave-reading",
            "wave_back_href": wave_back,
            "empty_message": "还没有概念热度。",
        }
    return {
        "title": "轮转解读",
        "days": days,
        "as_of": selected.isoformat(),
        "requested_as_of": requested.isoformat(),
        "interpret_template": "theme-wave-reading",
        "wave_back_href": wave_back,
        "empty_message": None,
    }


def _themes_wave_page_payload(
    *,
    days: int,
    as_of: date | None,
    include_plotlyjs: bool,
) -> dict:
    requested = as_of or date.today()
    selected = _resolve_heat_as_of("concept", requested)
    if selected is None:
        return _themes_wave_empty(
            empty_message="还没有概念热度。",
            days=days,
            requested_as_of=requested,
        )
    window_dates = fetch_heat_dates_ending("concept", selected, days)
    if not window_dates:
        return _themes_wave_empty(
            empty_message="窗口内没有热度日期",
            days=days,
            requested_as_of=requested,
        )
    heat_rows = fetch_concept_heat_window(window_dates[0], window_dates[-1])
    payload = build_theme_wave_payload(
        window_dates=window_dates,
        heat_rows=heat_rows,
        densify=4,
    )
    if payload.get("empty_message") or not payload.get("spectrum") or not payload.get(
        "ranked"
    ):
        return _themes_wave_empty(
            empty_message=payload.get("empty_message") or "没有可绘制的曲面",
            axis_note=payload.get("axis_note") or "",
            rank_axis_note=payload.get("rank_axis_note") or "",
            days=days,
            requested_as_of=requested,
        )
    spectrum = payload["spectrum"]
    ranked = payload["ranked"]
    rank_as_of = payload.get("rank_as_of") or payload["as_of"]
    spectrum_map_html = render_theme_wave_contour(
        dates=spectrum["dates"],
        x=spectrum["x"],
        z=spectrum["z"],
        x_tickvals=spectrum["x_tickvals"],
        x_ticktext=spectrum["x_ticktext"],
        include_plotlyjs=include_plotlyjs,
        title="光谱等位图",
        xaxis_title="主题光谱（防守 → 科技）",
        tickangle=-45,
        show_colorbar=False,
    )
    ranked_map_html = render_theme_wave_contour(
        dates=ranked["dates"],
        x=ranked["x"],
        z=ranked["z"],
        x_tickvals=ranked["x_tickvals"],
        x_ticktext=ranked["x_ticktext"],
        include_plotlyjs=False,
        title=f"近热排序等位图 · 中间日 {rank_as_of}",
        xaxis_title="近热排序（高 → 低）",
        tickangle=-45,
        show_colorbar=False,
    )

    slider_dates, slider_index = build_map_slider_dates("concept", selected)
    scrub_lookback = days + len(slider_dates) + 5
    scrub_hist = fetch_heat_dates_ending(
        "concept", slider_dates[-1], scrub_lookback
    )
    scrub_heat_rows = (
        fetch_concept_heat_window(scrub_hist[0], slider_dates[-1])
        if scrub_hist
        else []
    )
    scrub_heat_by_day: dict[date, dict[str, float]] = {}
    for trade_date, board_code, heat_short in scrub_heat_rows:
        if heat_short is None:
            continue
        try:
            scrub_heat_by_day.setdefault(trade_date, {})[board_code] = float(
                heat_short
            )
        except (TypeError, ValueError):
            continue
    map_scrub_frames = build_map_scrub_frames(
        slider_dates=slider_dates,
        window_days=days,
        densify=int(payload.get("densify") or 4),
        spectrum_theme_ids=list(spectrum.get("theme_ids") or []),
        ranked_theme_ids=list(ranked.get("theme_ids") or []),
        heat_by_day=scrub_heat_by_day,
        all_heat_dates=scrub_hist,
    )

    industry_short_html = ""
    industry_axis_note = ""
    industry_board_count = 0
    industry_board_names: list[str] = []
    industry_board_codes: list[str] = []
    industry_date_count = 0
    industry_rim: dict = {"rows": [], "note": ""}
    industry_forecast_href = ""
    industry_slider_dates, industry_slider_index = build_map_slider_dates(
        "industry", selected
    )
    industry_scrub_frames: list[dict] = []
    csi_end = selected
    if industry_slider_dates:
        csi_end = max(csi_end, industry_slider_dates[-1])
    csi_closes, csi_volumes = csi500_maps_ending(csi_end)
    industry_dates = fetch_heat_dates_ending("industry", selected, days)
    if industry_dates:
        industry_rows = fetch_industry_heat_window(
            industry_dates[0], industry_dates[-1]
        )
        industry = build_industry_board_heat_payload(
            window_dates=industry_dates,
            heat_rows=industry_rows,
            csi500_closes=csi_closes,
            csi500_volumes=csi_volumes,
        )
        if not industry.get("empty_message"):
            industry_axis_note = industry["axis_note"]
            industry_board_count = industry["board_count"]
            industry_board_names = list(industry.get("board_names") or [])
            industry_board_codes = list(industry.get("board_codes") or [])
            industry_date_count = len(industry.get("dates") or [])
            regime_need = (
                REGIME_DISPLAY_DAYS + REGIME_WARMUP_DAYS + REGIME_PLANE_WINDOW
            )
            regime_calendar = fetch_trading_dates_ending(
                "industry", industry_dates[-1], regime_need
            )
            if regime_calendar:
                tip = industry_dates[-1]
                regime_rows = fetch_industry_heat_window(
                    regime_calendar[0], tip
                )
                regime_heat: dict[date, dict[str, float]] = {}
                regime_names: dict[str, str] = {}
                for trade_date, board_code, board_name, heat_short, _long in regime_rows:
                    code = str(board_code)
                    if board_name:
                        regime_names[code] = str(board_name)
                    val = as_float(heat_short)
                    if val is None:
                        continue
                    regime_heat.setdefault(trade_date, {})[code] = val
                bar_cal = fetch_trading_dates_ending(
                    "industry",
                    tip,
                    regime_need + RETURN_VOL_LOOKBACK + 5,
                )
                regime_bars = (
                    fetch_board_daily_bars_many(
                        "industry",
                        list(regime_names.keys()),
                        bar_cal[0],
                        tip,
                    )
                    if bar_cal and regime_names
                    else {}
                )
                industry_rim = build_regime_panel_payload(
                    as_of=tip,
                    calendar=regime_calendar,
                    heat_by_day=regime_heat,
                    names=regime_names,
                    bars_by_code=regime_bars,
                    vol_calendar=bar_cal or regime_calendar,
                )
            industry_forecast_href = (
                "/boards/concept/themes/wave/industry-forecast"
                f"?as_of={industry_dates[-1].isoformat()}"
            )
            industry_short_html = render_theme_wave_contour(
                dates=industry["dates"],
                x=industry["x"],
                z=industry["z_short"],
                x_tickvals=industry["x_tickvals"],
                x_ticktext=industry["x_ticktext"],
                include_plotlyjs=False,
                height=620,
                title="行业短热 · 轨迹聚类叶序",
                xaxis_title="行业板块（共动近 → 相邻）",
                entity_label="行业",
                tickangle=-55,
                return_exceedance=industry.get("return_exceedance"),
                cross_marks=industry.get("cross_marks"),
                fractal_marks=industry.get("fractal_marks"),
                marker_halo=True,
                csi500_returns=industry.get("csi500_returns"),
                csi500_volumes=industry.get("csi500_volumes"),
                csi500_volumes_scaled=industry.get("csi500_volumes_scaled"),
                show_colorbar=False,
            )
            if not industry_slider_dates:
                industry_slider_dates = [selected]
                industry_slider_index = 0
            ind_lookback = (
                days
                + len(industry_slider_dates)
                + max(RETURN_VOL_LOOKBACK, CROSS_HISTORY_DAYS)
                + 5
            )
            ind_hist = fetch_heat_dates_ending(
                "industry", industry_slider_dates[-1], ind_lookback
            )
            # Cover 100 returns before the earliest slider day through the latest.
            ind_vol_dates = fetch_heat_dates_ending(
                "industry", industry_slider_dates[-1], ind_lookback
            )
            ind_rows = (
                fetch_industry_heat_window(ind_hist[0], industry_slider_dates[-1])
                if ind_hist
                else []
            )
            ind_heat_by_day: dict[date, dict[str, float]] = {}
            for trade_date, board_code, _name, heat_short, _long in ind_rows:
                if heat_short is None:
                    continue
                try:
                    ind_heat_by_day.setdefault(trade_date, {})[str(board_code)] = float(
                        heat_short
                    )
                except (TypeError, ValueError):
                    continue
            ind_bar_start = (
                ind_vol_dates[0]
                if ind_vol_dates
                else (ind_hist[0] if ind_hist else selected)
            )
            chan_hist = fetch_heat_dates_ending(
                "industry", industry_slider_dates[0], CHAN_BARS + WARMUP
            )
            if chan_hist:
                ind_bar_start = min(ind_bar_start, chan_hist[0])
            ind_bars = fetch_board_daily_bars_many(
                "industry",
                industry_board_codes,
                ind_bar_start,
                industry_slider_dates[-1],
            )
            ind_cross_start = ind_hist[0] if ind_hist else selected
            ind_close_heat = fetch_board_close_heat(
                "industry",
                industry_board_codes,
                ind_cross_start,
                industry_slider_dates[-1],
            )
            industry_scrub_frames = build_industry_scrub_frames(
                slider_dates=industry_slider_dates,
                window_days=days,
                ordered_codes=industry_board_codes,
                heat_by_day=ind_heat_by_day,
                all_heat_dates=ind_hist,
                densify=int(industry.get("densify") or 4),
                bars_by_code=ind_bars,
                vol_all_dates=ind_vol_dates or ind_hist,
                names=dict(zip(industry_board_codes, industry_board_names)),
                csi500_closes=csi_closes,
                csi500_volumes=csi_volumes,
                close_heat_by_code=ind_close_heat,
            )

    as_of_key = payload.get("as_of") or requested.isoformat()
    kline_start, kline_end = _board_pick_kline_window(
        "industry", window_dates[-1]
    )
    return {
        "title": "主题热度水面",
        "axis_note": payload["axis_note"],
        "rank_axis_note": payload["rank_axis_note"],
        "industry_axis_note": industry_axis_note,
        "concept_axis_note": "",
        "dates": payload["dates"],
        "as_of": payload["as_of"],
        "rank_as_of": rank_as_of,
        "days": days,
        "requested_as_of": requested.isoformat(),
        "window_start": window_dates[0].isoformat(),
        "window_end": window_dates[-1].isoformat(),
        "kline_window_start": kline_start,
        "kline_window_end": kline_end,
        "industry_board_count": industry_board_count,
        "concept_board_count": 0,
        "concept_select_from": None,
        "concept_select_to": None,
        "concept_theme_options": [],
        "industry_board_names": industry_board_names,
        "industry_board_codes": industry_board_codes,
        "industry_date_count": industry_date_count,
        "industry_rim": industry_rim,
        "industry_forecast_href": industry_forecast_href,
        "concept_forecast_href": "",
        "concept_short_href": (
            f"/boards/concept/themes/wave/concept-short?days={days}"
            f"&as_of={requested.isoformat()}"
        ),
        "all_stock_heat_href": (
            f"/boards/concept/themes/wave/all-stock-heat"
            f"?days={ALL_STOCK_WINDOW_DAYS}&as_of={as_of_key}"
        ),
        "fund_wave_href": f"/boards/fund/wave?days={days}&as_of={as_of_key}",
        "industry_fund_chart_url": (
            f"/boards/fund/wave/api/industry?days={days}&as_of={as_of_key}"
        ),
        "industry_smooth_range_chart_url": (
            f"/boards/concept/themes/wave/industry-smooth-range/api"
            f"?days={days}&as_of={as_of_key}&metric=level"
        ),
        "industry_smooth_return_chart_url": (
            f"/boards/concept/themes/wave/industry-smooth-range/api"
            f"?days={days}&as_of={as_of_key}&metric=return"
        ),
        "concept_fund_chart_url": "",
        "concept_board_names": [],
        "concept_board_codes": [],
        "concept_date_count": 0,
        "concept_rim": {"rows": [], "note": ""},
        "spectrum_chart_html": "",
        "spectrum_map_html": spectrum_map_html,
        "ranked_chart_html": "",
        "ranked_map_html": ranked_map_html,
        "industry_short_html": industry_short_html,
        "concept_short_html": "",
        "reading_href": (
            f"/boards/concept/themes/wave/reading?days={days}"
            f"&as_of={requested.isoformat()}"
        ),
        "wavelet_href": "",
        "industry_wavelet_href": (
            f"/boards/concept/themes/wave/industry-wavelet?days={WAVELET_WINDOW_DAYS}"
            f"&as_of={requested.isoformat()}"
        ),
        "spectrum_links": list(zip(spectrum["theme_labels"], spectrum["theme_hrefs"])),
        "ranked_links": list(zip(ranked["theme_labels"], ranked["theme_hrefs"])),
        "scenarios": payload.get("scenarios") or [],
        "scenario_note": payload.get("scenario_note") or "",
        "map_slider_dates": [day.isoformat() for day in slider_dates],
        "map_slider_index": slider_index,
        "map_scrub_frames": map_scrub_frames,
        "industry_slider_dates": [
            day.isoformat() for day in industry_slider_dates
        ],
        "industry_slider_index": industry_slider_index,
        "industry_scrub_frames": industry_scrub_frames,
        "concept_slider_dates": [],
        "concept_slider_index": 0,
        "concept_scrub_frames": [],
        "empty_message": None,
    }


def _all_stock_heat_page_payload(*, days: int, as_of: date | None) -> dict:
    """Full-market stock short-heat water wave page."""
    requested = as_of or date.today()
    wave_back = (
        f"/boards/concept/themes/wave?days=40&as_of={requested.isoformat()}"
    )
    selected = resolve_stock_heat_as_of(requested)
    if selected is None:
        return {
            "title": "全股热度",
            "wave_back_href": wave_back,
            "window_start": None,
            "window_end": None,
            "date_count": 0,
            "board_count": 0,
            "zoom_name_threshold": ZOOM_NAME_THRESHOLD,
            "axis_note": "",
            "chart_html": "",
            "empty_message": "还没有个股短热。",
        }
    plane = build_all_stock_heat_payload(as_of=selected, window_days=days)
    if plane.get("empty_message") or not plane.get("dates"):
        return {
            "title": "全股热度",
            "wave_back_href": wave_back,
            "window_start": None,
            "window_end": None,
            "date_count": 0,
            "board_count": 0,
            "zoom_name_threshold": ZOOM_NAME_THRESHOLD,
            "axis_note": plane.get("axis_note") or "",
            "chart_html": "",
            "empty_message": plane.get("empty_message")
            or "窗口内没有可绘制的全股热度",
        }
    hover_customdata = build_all_stock_hover_customdata(
        dates=plane["dates"],
        x=plane["x"],
        z=plane["z_short"],
        stock_x=list(plane["stock_x"]),
        display_codes=list(plane["stock_display_codes"]),
        names=list(plane["stock_names"]),
        industries=list(plane["stock_industries"]),
    )
    chart_html = render_theme_wave_contour(
        dates=plane["dates"],
        x=plane["x"],
        z=plane["z_short"],
        x_tickvals=plane["x_tickvals"],
        x_ticktext=plane["x_ticktext"],
        include_plotlyjs=False,
        height=720,
        title="全股短热水面",
        xaxis_title="个股（轨迹叶序）",
        entity_label="个股",
        tickangle=0,
        show_colorbar=True,
        zoom_label_stock_x=list(plane["stock_x"]),
        zoom_label_stock_names=list(plane["stock_names"]),
        zoom_label_threshold=int(plane["zoom_name_threshold"]),
        hover_customdata=hover_customdata,
        hovertemplate=ALL_STOCK_HOVERTEMPLATE,
    )
    return {
        "title": "全股热度",
        "wave_back_href": wave_back,
        "window_start": plane["dates"][0],
        "window_end": plane["dates"][-1],
        "date_count": len(plane["dates"]),
        "board_count": plane["board_count"],
        "zoom_name_threshold": plane["zoom_name_threshold"],
        "axis_note": plane["axis_note"],
        "chart_html": chart_html,
        "empty_message": None,
    }


def _concept_short_wave_page_payload(
    *,
    days: int,
    as_of: date | None,
    include_plotlyjs: bool,
) -> dict:
    """Standalone concept Top∪theme short-heat page (aligned as_of with theme-wave)."""
    requested = as_of or date.today()
    wave_back = (
        f"/boards/concept/themes/wave?days={days}&as_of={requested.isoformat()}"
    )
    selected = _resolve_heat_as_of("concept", requested)
    if selected is None:
        return {
            "title": "概念短热",
            "days": days,
            "as_of": None,
            "requested_as_of": requested.isoformat(),
            "window_start": None,
            "window_end": None,
            "kline_window_start": None,
            "kline_window_end": None,
            "wave_back_href": wave_back,
            "concept_axis_note": "",
            "concept_board_count": 0,
            "concept_select_from": None,
            "concept_select_to": None,
            "concept_theme_options": [],
            "concept_board_names": [],
            "concept_board_codes": [],
            "concept_date_count": 0,
            "concept_short_html": "",
            "concept_forecast_href": "",
            "concept_fund_chart_url": "",
            "concept_smooth_range_chart_url": "",
            "concept_smooth_return_chart_url": "",
            "fund_wave_href": (
                f"/boards/fund/wave?days={days}&as_of={requested.isoformat()}"
            ),
            "concept_rim": {"rows": [], "note": ""},
            "concept_slider_dates": [],
            "concept_slider_index": 0,
            "concept_scrub_frames": [],
            "wavelet_href": (
                f"/boards/concept/themes/wave/wavelet?days={WAVELET_WINDOW_DAYS}"
                f"&roster_days={days}"
                f"&as_of={requested.isoformat()}"
            ),
            "industry_board_names": [],
            "industry_board_codes": [],
            "industry_date_count": 0,
            "industry_slider_dates": [],
            "industry_slider_index": 0,
            "industry_scrub_frames": [],
            "map_slider_dates": [],
            "map_slider_index": 0,
            "map_scrub_frames": [],
            "empty_message": "还没有概念热度。",
        }
    window_dates = fetch_heat_dates_ending("concept", selected, days)
    if not window_dates:
        return {
            "title": "概念短热",
            "days": days,
            "as_of": selected.isoformat(),
            "requested_as_of": requested.isoformat(),
            "window_start": None,
            "window_end": None,
            "kline_window_start": None,
            "kline_window_end": None,
            "wave_back_href": wave_back,
            "concept_axis_note": "",
            "concept_board_count": 0,
            "concept_select_from": None,
            "concept_select_to": None,
            "concept_theme_options": [],
            "concept_board_names": [],
            "concept_board_codes": [],
            "concept_date_count": 0,
            "concept_short_html": "",
            "concept_forecast_href": "",
            "concept_fund_chart_url": "",
            "concept_smooth_range_chart_url": "",
            "concept_smooth_return_chart_url": "",
            "fund_wave_href": (
                f"/boards/fund/wave?days={days}&as_of={selected.isoformat()}"
            ),
            "concept_rim": {"rows": [], "note": ""},
            "concept_slider_dates": [],
            "concept_slider_index": 0,
            "concept_scrub_frames": [],
            "wavelet_href": (
                f"/boards/concept/themes/wave/wavelet?days={WAVELET_WINDOW_DAYS}"
                f"&roster_days={days}"
                f"&as_of={requested.isoformat()}"
            ),
            "industry_board_names": [],
            "industry_board_codes": [],
            "industry_date_count": 0,
            "industry_slider_dates": [],
            "industry_slider_index": 0,
            "industry_scrub_frames": [],
            "map_slider_dates": [],
            "map_slider_index": 0,
            "map_scrub_frames": [],
            "empty_message": "窗口内没有热度日期",
        }

    concept_slider_dates, concept_slider_index = build_map_slider_dates(
        "concept", selected
    )
    csi_end = selected
    if concept_slider_dates:
        csi_end = max(csi_end, concept_slider_dates[-1])
    csi_closes, csi_volumes = csi500_maps_ending(csi_end)

    concept_short_html = ""
    concept_axis_note = ""
    concept_board_count = 0
    concept_select_from = None
    concept_select_to = None
    concept_theme_options: list[dict] = []
    concept_board_names: list[str] = []
    concept_board_codes: list[str] = []
    concept_date_count = 0
    concept_scrub_frames: list[dict] = []
    concept_rim: dict = {"rows": [], "note": ""}
    concept_forecast_href = ""
    concept_named_rows = fetch_concept_heat_named_window(
        window_dates[0], window_dates[-1]
    )
    concept_top = build_concept_top_heat_payload(
        window_dates=window_dates,
        heat_rows=concept_named_rows,
        csi500_closes=csi_closes,
        csi500_volumes=csi_volumes,
    )
    if not concept_top.get("empty_message"):
        concept_axis_note = concept_top["axis_note"]
        concept_board_count = concept_top["board_count"]
        concept_select_from = concept_top["select_from"]
        concept_select_to = concept_top["select_to"]
        concept_board_names = list(concept_top.get("board_names") or [])
        concept_board_codes = list(concept_top.get("board_codes") or [])
        concept_date_count = len(concept_top.get("dates") or [])
        concept_theme_options = _concept_theme_highlight_options(
            concept_top["board_codes"]
        )
        concept_window = [
            date.fromisoformat(day) if isinstance(day, str) else day
            for day in (concept_top.get("dates") or [])
        ]
        concept_tip = concept_window[-1] if concept_window else selected
        concept_forecast_href = (
            "/boards/concept/themes/wave/concept-forecast"
            f"?as_of={concept_tip.isoformat()}"
        )
        regime_need = (
            REGIME_DISPLAY_DAYS + REGIME_WARMUP_DAYS + REGIME_PLANE_WINDOW
        )
        concept_regime_calendar = fetch_trading_dates_ending(
            "concept", concept_tip, regime_need
        )
        if concept_regime_calendar:
            concept_regime_rows = fetch_concept_heat_named_window(
                concept_regime_calendar[0], concept_tip
            )
            concept_regime_heat: dict[date, dict[str, float]] = {}
            concept_regime_names: dict[str, str] = {}
            for (
                trade_date,
                board_code,
                board_name,
                heat_short,
                _long,
            ) in concept_regime_rows:
                code = str(board_code)
                if board_name:
                    concept_regime_names[code] = str(board_name)
                val = as_float(heat_short)
                if val is None:
                    continue
                concept_regime_heat.setdefault(trade_date, {})[code] = val
            concept_bar_cal = fetch_trading_dates_ending(
                "concept",
                concept_tip,
                regime_need + RETURN_VOL_LOOKBACK + 5,
            )
            concept_regime_bars = (
                fetch_board_daily_bars_many(
                    "concept",
                    list(concept_regime_names.keys()),
                    concept_bar_cal[0],
                    concept_tip,
                )
                if concept_bar_cal and concept_regime_names
                else {}
            )
            concept_rim = build_regime_panel_payload(
                as_of=concept_tip,
                calendar=concept_regime_calendar,
                heat_by_day=concept_regime_heat,
                names=concept_regime_names,
                bars_by_code=concept_regime_bars,
                vol_calendar=concept_bar_cal or concept_regime_calendar,
            )
        concept_short_html = render_theme_wave_contour(
            dates=concept_top["dates"],
            x=concept_top["x"],
            z=concept_top["z_short"],
            x_tickvals=concept_top["x_tickvals"],
            x_ticktext=concept_top["x_ticktext"],
            include_plotlyjs=include_plotlyjs,
            height=620,
            title=(
                f"概念短热 Top{concept_top['top_n']}∪主题"
                f"（{concept_top['board_count']}）· 轨迹+结构融合叶序"
            ),
            xaxis_title="概念（共动/结构近 → 相邻）",
            entity_label="概念",
            tickangle=-55,
            return_exceedance=concept_top.get("return_exceedance"),
            cross_marks=concept_top.get("cross_marks"),
            csi500_returns=concept_top.get("csi500_returns"),
            csi500_volumes=concept_top.get("csi500_volumes"),
            csi500_volumes_scaled=concept_top.get("csi500_volumes_scaled"),
            show_colorbar=False,
        )
        if not concept_slider_dates:
            concept_slider_dates = [selected]
            concept_slider_index = 0
        con_lookback = (
            days
            + len(concept_slider_dates)
            + max(RETURN_VOL_LOOKBACK, CROSS_HISTORY_DAYS)
            + 5
        )
        con_hist = fetch_heat_dates_ending(
            "concept", concept_slider_dates[-1], con_lookback
        )
        con_vol_dates = fetch_heat_dates_ending(
            "concept", concept_slider_dates[-1], con_lookback
        )
        con_rows = (
            fetch_concept_heat_named_window(con_hist[0], concept_slider_dates[-1])
            if con_hist
            else []
        )
        con_heat_by_day: dict[date, dict[str, float]] = {}
        for trade_date, board_code, _name, heat_short, _long in con_rows:
            if heat_short is None:
                continue
            try:
                con_heat_by_day.setdefault(trade_date, {})[str(board_code)] = float(
                    heat_short
                )
            except (TypeError, ValueError):
                continue
        con_bar_start = (
            con_vol_dates[0]
            if con_vol_dates
            else (con_hist[0] if con_hist else selected)
        )
        con_bars = fetch_board_daily_bars_many(
            "concept",
            concept_board_codes,
            con_bar_start,
            concept_slider_dates[-1],
        )
        con_cross_start = con_hist[0] if con_hist else selected
        con_close_heat = fetch_board_close_heat(
            "concept",
            concept_board_codes,
            con_cross_start,
            concept_slider_dates[-1],
        )
        concept_scrub_frames = build_concept_scrub_frames(
            slider_dates=concept_slider_dates,
            window_days=days,
            ordered_codes=concept_board_codes,
            heat_by_day=con_heat_by_day,
            all_heat_dates=con_hist,
            densify=int(concept_top.get("densify") or 4),
            bars_by_code=con_bars,
            vol_all_dates=con_vol_dates or con_hist,
            names=dict(zip(concept_board_codes, concept_board_names)),
            csi500_closes=csi_closes,
            csi500_volumes=csi_volumes,
            close_heat_by_code=con_close_heat,
        )

    as_of_key = selected.isoformat()
    kline_start, kline_end = _board_pick_kline_window("concept", selected)
    return {
        "title": "概念短热",
        "days": days,
        "as_of": as_of_key,
        "requested_as_of": requested.isoformat(),
        "window_start": window_dates[0].isoformat(),
        "window_end": window_dates[-1].isoformat(),
        "kline_window_start": kline_start,
        "kline_window_end": kline_end,
        "wave_back_href": wave_back,
        "concept_axis_note": concept_axis_note,
        "concept_board_count": concept_board_count,
        "concept_select_from": concept_select_from,
        "concept_select_to": concept_select_to,
        "concept_theme_options": concept_theme_options,
        "concept_board_names": concept_board_names,
        "concept_board_codes": concept_board_codes,
        "concept_date_count": concept_date_count,
        "concept_short_html": concept_short_html,
        "concept_forecast_href": concept_forecast_href,
        "concept_fund_chart_url": (
            f"/boards/fund/wave/api/concept?days={days}&as_of={as_of_key}"
            if concept_board_codes
            else ""
        ),
        "concept_smooth_range_chart_url": (
            f"/boards/concept/themes/wave/concept-smooth-range/api"
            f"?days={days}&as_of={as_of_key}&metric=level"
            if concept_board_codes
            else ""
        ),
        "concept_smooth_return_chart_url": (
            f"/boards/concept/themes/wave/concept-smooth-range/api"
            f"?days={days}&as_of={as_of_key}&metric=return"
            if concept_board_codes
            else ""
        ),
        "fund_wave_href": f"/boards/fund/wave?days={days}&as_of={as_of_key}",
        "concept_rim": concept_rim,
        "concept_slider_dates": [
            day.isoformat() for day in concept_slider_dates
        ],
        "concept_slider_index": concept_slider_index,
        "concept_scrub_frames": concept_scrub_frames,
        "wavelet_href": (
            f"/boards/concept/themes/wave/wavelet?days={WAVELET_WINDOW_DAYS}"
            f"&roster_days={days}"
            f"&as_of={requested.isoformat()}"
        ),
        "industry_board_names": [],
        "industry_board_codes": [],
        "industry_date_count": 0,
        "industry_slider_dates": [],
        "industry_slider_index": 0,
        "industry_scrub_frames": [],
        "map_slider_dates": [],
        "map_slider_index": 0,
        "map_scrub_frames": [],
        "empty_message": None
        if concept_short_html
        else "还没有概念短热 Top 可画。",
    }


def _wavelet_page_empty(
    *,
    title: str,
    empty_message: str,
    interpret_template: str,
    entity_label: str,
    reading_heading: str,
    map_heading: str,
    map_section_title: str,
    roster_note: str,
    board_type: str = "concept",
    days: int = 60,
    roster_days: int = CONCEPT_ROSTER_WINDOW_DAYS,
    requested_as_of: date | None = None,
) -> dict:
    requested = requested_as_of or date.today()
    return {
        "title": title,
        "empty_message": empty_message,
        "as_of": None,
        "dates": [],
        "board_names": [],
        "board_codes": [],
        "date_count": 0,
        "window_start": None,
        "window_end": None,
        "board_type": board_type,
        "window_days": 0,
        "days": days,
        "roster_days": roster_days,
        "requested_as_of": requested.isoformat(),
        "wave_back_href": (
            f"/boards/concept/themes/wave?days={roster_days}"
            f"&as_of={requested.isoformat()}"
        ),
        "top_n": 0,
        "late_days": 0,
        "extremum_days": 0,
        "select_from": None,
        "select_to": None,
        "axis_note": "",
        "multiscale_html": "",
        "energy_html": "",
        "energy": [],
        "directions": [],
        "band_extrema": [],
        "feature_blocks": [],
        "feature_top_n": FEATURE_TOP_N,
        "interpret_template": interpret_template,
        "entity_label": entity_label,
        "reading_heading": reading_heading,
        "map_heading": map_heading,
        "map_section_title": map_section_title,
        "roster_note": roster_note,
    }


def _themes_wave_wavelet_page_payload(
    *,
    scope: str,
    days: int,
    as_of: date | None,
    roster_days: int = CONCEPT_ROSTER_WINDOW_DAYS,
) -> dict:
    if scope == "industry":
        board_type = "industry"
        title = "行业板块短热 · 二维小波"
        interpret_template = "industry-wavelet-reading"
        entity_label = "行业"
        reading_heading = "行业映射解读"
        map_heading = "行业映射表"
        map_section_title = "行业映射"
        roster_note = (
            f"与上方全部行业叶序一致；每类按特征分排序取前 {FEATURE_TOP_N}。"
            "解读与本表同一窗口，只串读点名、不再制表。"
        )
        empty_no_data = "还没有行业热度。"
    else:
        board_type = "concept"
        title = "概念短热 · 二维小波"
        interpret_template = "concept-wavelet-reading"
        entity_label = "概念"
        reading_heading = "概念映射解读"
        map_heading = "概念映射表"
        map_section_title = "概念映射"
        roster_note = (
            f"与上方概念叶序一致（入选对齐水面近 {roster_days} 日窗的 Top∪主题）；"
            f"每类按特征分排序取前 {FEATURE_TOP_N}。"
            "解读与本表同一窗口，只串读点名、不再制表。"
        )
        empty_no_data = "还没有概念热度。"

    requested = as_of or date.today()
    selected = _resolve_heat_as_of(board_type, requested)
    empty_kwargs = dict(
        title=title,
        interpret_template=interpret_template,
        entity_label=entity_label,
        reading_heading=reading_heading,
        map_heading=map_heading,
        map_section_title=map_section_title,
        roster_note=roster_note,
        board_type=board_type,
        days=days,
        roster_days=roster_days,
        requested_as_of=requested,
    )
    if selected is None:
        return _wavelet_page_empty(empty_message=empty_no_data, **empty_kwargs)
    window_dates = fetch_heat_dates_ending(board_type, selected, days)
    if not window_dates:
        return _wavelet_page_empty(
            empty_message="窗口内没有热度日期", **empty_kwargs
        )

    if scope == "industry":
        payload = build_industry_wavelet_payload(
            window_dates=window_dates,
            heat_rows=fetch_industry_heat_window(
                window_dates[0], window_dates[-1]
            ),
        )
    else:
        roster_window = fetch_heat_dates_ending(
            "concept", selected, roster_days
        )
        payload = build_concept_wavelet_payload(
            window_dates=window_dates,
            heat_rows=fetch_concept_heat_named_window(
                window_dates[0], window_dates[-1]
            ),
            roster_window_dates=roster_window or None,
        )
    if payload.get("empty_message"):
        return _wavelet_page_empty(
            empty_message=payload["empty_message"], **empty_kwargs
        )

    bands = payload["bands"]
    multiscale_html = render_wavelet_multiscale(
        dates=payload["dates"],
        names=payload["board_names"],
        z_short=payload["z_short"],
        approx=bands["approx"],
        d3=bands["d3"],
        d1=bands["d1"],
        as_of=payload["as_of"],
        include_plotlyjs=True,
        entity_label=entity_label,
    )
    energy_html = render_wavelet_energy(
        energy=payload["energy"],
        directions=payload["directions"],
        as_of=payload["as_of"],
        top_n=payload["top_n"] or payload["board_count"],
        include_plotlyjs=False,
    )
    feature_blocks = [
        {
            "title": "主线占位",
            "note": "A3 高且近端仍热",
            "rows": payload["features"]["occupancy"],
        },
        {
            "title": "占位回落",
            "note": "窗内曾热、近端回落",
            "rows": payload["features"]["fade"],
        },
        {
            "title": "二波回补",
            "note": "D3 中段偏冷、近段偏热",
            "rows": payload["features"]["rewarm"],
        },
        {
            "title": "中粗活跃",
            "note": "D3 能量高（起伏大）",
            "rows": payload["features"]["mid_active"],
        },
        {
            "title": "细脉冲",
            "note": "D1 相对粗结构偏高",
            "rows": payload["features"]["pulse"],
        },
    ]
    if scope == "industry":
        roster_note = (
            f"与上方全部 {payload['board_count']} 个行业叶序一致；"
            f"每类按特征分排序取前 {FEATURE_TOP_N}。"
            "解读与本表同一窗口，只串读点名、不再制表。"
        )
    else:
        roster_note = (
            f"与上方概念叶序一致（入选对齐水面近 {roster_days} 日窗；"
            f"Top∪主题共 {payload['board_count']} 列）；"
            f"每类按特征分排序取前 {FEATURE_TOP_N}。"
            "解读与本表同一窗口，只串读点名、不再制表。"
        )
    return {
        "title": title,
        "empty_message": None,
        "as_of": payload["as_of"],
        "dates": payload["dates"],
        "board_names": list(payload.get("board_names") or []),
        "board_codes": list(payload.get("board_codes") or []),
        "date_count": len(payload.get("dates") or []),
        "window_start": (payload.get("dates") or [None])[0],
        "window_end": (payload.get("dates") or [None])[-1],
        "board_type": board_type,
        "window_days": payload["window_days"],
        "days": days,
        "roster_days": roster_days,
        "requested_as_of": requested.isoformat(),
        "wave_back_href": (
            f"/boards/concept/themes/wave?days={roster_days}"
            f"&as_of={requested.isoformat()}"
        ),
        "top_n": payload["top_n"],
        "late_days": payload["late_days"],
        "extremum_days": payload.get("extremum_days") or 0,
        "select_from": payload.get("select_from"),
        "select_to": payload.get("select_to"),
        "axis_note": payload["axis_note"],
        "multiscale_html": multiscale_html,
        "energy_html": energy_html,
        "energy": payload["energy"],
        "directions": payload["directions"],
        "band_extrema": payload.get("band_extrema") or [],
        "feature_blocks": feature_blocks,
        "feature_top_n": FEATURE_TOP_N,
        "interpret_template": interpret_template,
        "entity_label": entity_label,
        "reading_heading": reading_heading,
        "map_heading": map_heading,
        "map_section_title": map_section_title,
        "roster_note": roster_note,
    }


def _themes_hub_payload(
    as_of: date | None,
    *,
    include_plotlyjs: bool,
) -> dict:
    themes = list_themes()
    slider_dates = fetch_rotation_dates("concept", 10)
    if as_of is not None and as_of not in slider_dates:
        raise HTTPException(
            status_code=400,
            detail="date is outside the last 11 trading days",
        )
    selected = as_of or (slider_dates[-1] if slider_dates else None)
    if selected is None:
        return {
            "as_of": None,
            "dates": [],
            "meta_line": "还没有概念热度。先同步概念日 K，再运行概念热度计算。",
            "themes": [],
            "empty_message": "还没有概念热度。",
        }

    window_days = max((t.window_trading_days for t in themes), default=20)
    window_dates = fetch_heat_dates_ending("concept", selected, window_days)
    heat_rows: list[tuple[date, str, object | None]] = []
    if window_dates:
        heat_rows = fetch_concept_heat_window(window_dates[0], window_dates[-1])

    cards = []
    plotly_once = include_plotlyjs
    for theme in themes:
        theme_window = window_dates[-theme.window_trading_days :] if window_dates else []
        view = build_theme_view(
            theme,
            as_of=selected,
            window_dates=theme_window,
            heat_rows=heat_rows,
            slider_dates=slider_dates,
        )
        chart_html = ""
        if not view.get("empty_message"):
            chart_html = _theme_group_chart_only(
                view, include_plotlyjs=plotly_once, height=260
            )
            if chart_html and plotly_once:
                plotly_once = False
        cards.append(
            {
                "theme_id": theme.theme_id,
                "title": theme.title,
                "href": f"/boards/concept/themes/{theme.theme_id}",
                "group_a_label": theme.group_a_label,
                "group_b_label": theme.group_b_label,
                "badge_a": view.get("badge_a"),
                "badge_ab": view.get("badge_ab"),
                "group_chart_html": chart_html,
                "empty_message": view.get("empty_message"),
                "window_start": view.get("window_start"),
                "window_days": view.get("window_days"),
            }
        )

    start = window_dates[0].isoformat() if window_dates else None
    return {
        "as_of": selected.isoformat(),
        "dates": [day.isoformat() for day in slider_dates],
        "meta_line": (
            f"主题域总览 · 截止 {selected.isoformat()}"
            + (f" · 窗口约至 {start}" if start else "")
            + " · 分位 0=最热 · 每图为该主题群A↔群B中位"
        ),
        "themes": cards,
        "empty_message": None,
    }


def _theme_group_chart_only(
    view: dict, *, include_plotlyjs: bool, height: int = 280
) -> str:
    series_a = view.get("series_group_a") or []
    series_b = view.get("series_group_b") or []
    if not series_a:
        return ""
    grouping = view.get("grouping") or {}
    label_a = (grouping.get("group_a") or {}).get("label") or "群A"
    label_b = (grouping.get("group_b") or {}).get("label") or "群B"
    return render_theme_group_chart(
        dates=[point["trade_date"] for point in series_a],
        series_a=[point["value"] for point in series_a],
        series_b=[point["value"] for point in series_b],
        label_a=label_a,
        label_b=label_b,
        include_plotlyjs=include_plotlyjs,
        height=height,
    )


def _theme_page_payload(
    theme_id: str,
    as_of: date | None,
    *,
    include_plotlyjs: bool,
) -> dict:
    data = _theme_payload(theme_id, as_of, include_plotlyjs=include_plotlyjs)
    theme = get_theme(theme_id)
    interpret_template = (
        (theme.interpret_template if theme is not None else "")
        or f"{theme_id}-theme-reading"
    )
    return {
        "title": data["title"],
        "as_of": data["as_of"],
        "dates": data["dates"],
        "theme_api": f"/api/boards/concept/themes/{theme_id}",
        "kline_prefix": "/boards/concept",
        "back_href": "/boards/concept/themes",
        "back_label": "主题域",
        "interpret_template": interpret_template,
        "initial": data,
    }


def _theme_api_payload(
    theme_id: str,
    as_of: date,
    *,
    include_plotlyjs: bool,
) -> dict:
    return _theme_payload(theme_id, as_of, include_plotlyjs=include_plotlyjs)


def _theme_payload(
    theme_id: str,
    as_of: date | None,
    *,
    include_plotlyjs: bool,
) -> dict:
    theme = get_theme(theme_id)
    if theme is None:
        raise HTTPException(status_code=404, detail=f"unknown theme: {theme_id}")

    slider_dates = fetch_rotation_dates(theme.board_type, 10)
    if as_of is not None and as_of not in slider_dates:
        raise HTTPException(
            status_code=400,
            detail="date is outside the last 11 trading days",
        )
    selected = as_of or (slider_dates[-1] if slider_dates else None)
    if selected is None:
        view = build_theme_view(
            theme,
            as_of=date.today(),
            window_dates=[],
            heat_rows=[],
            slider_dates=[],
        )
        view["meta_line"] = "还没有概念热度。先同步概念日 K，再运行概念热度计算。"
        view["group_chart_html"] = ""
        view["member_chart_html"] = ""
        view["mini_kline_html"] = ""
        return view

    window_dates = fetch_heat_dates_ending(
        theme.board_type,
        selected,
        theme.window_trading_days,
    )
    heat_rows: list[tuple[date, str, object | None]] = []
    if window_dates:
        heat_rows = fetch_concept_heat_window(window_dates[0], window_dates[-1])

    view = build_theme_view(
        theme,
        as_of=selected,
        window_dates=window_dates,
        heat_rows=heat_rows,
        slider_dates=slider_dates,
    )
    view["meta_line"] = _theme_meta_line(view)
    view["group_chart_html"], view["member_chart_html"] = _theme_charts(
        view, include_plotlyjs=include_plotlyjs
    )
    view["mini_kline_html"] = _theme_mini_klines(theme, selected)
    return view


def _theme_meta_line(view: dict) -> str:
    if view.get("empty_message"):
        return view["empty_message"]
    start = view.get("window_start")
    as_of = view.get("as_of")
    days = view.get("window_days") or 0
    return (
        f"概念主题域 · 窗口 {start} → {as_of}（{days} 日）"
        " · 分位 0=当日全市场概念中最热 · 热度越小越热"
    )


def _theme_mini_klines(theme: ThemeConfig, as_of: date) -> str:
    kline_dates = fetch_heat_dates_ending(
        theme.board_type, as_of, MINI_KLINE_TRADING_DAYS
    )
    if not kline_dates:
        return ""
    start, end = kline_dates[0], kline_dates[-1]
    codes = theme_board_codes(theme)
    bars_by_code = fetch_board_daily_bars_many(theme.board_type, codes, start, end)
    benchmark = dict(fetch_csi500_closes(start, end))
    sections = [
        (theme.group_a_label, theme.group_a),
        (theme.group_b_label, theme.group_b),
        (theme.satellite_label, theme.satellites),
    ]
    bench_note = (
        " · 灰底为中证500同期走势（已按本图高低对齐）"
        if benchmark
        else " · 中证500背景暂缺"
    )
    parts = [
        '<section class="mini-klines">',
        "<h2>近 60 日 K 线</h2>",
        (
            f'<p class="meta">{start.isoformat()} → {end.isoformat()}'
            f" · 仅蜡烛 · 日期轴按月{bench_note}</p>"
        ),
    ]
    for title, boards in sections:
        parts.append('<div class="mini-row">')
        parts.append(f"<h3>{title}</h3>")
        parts.append('<div class="mini-grid">')
        for board in boards:
            href = f"/boards/{theme.board_type}/{board.board_code}/kline"
            chart = render_mini_kline(
                bars_by_code.get(board.board_code) or [],
                title=board.board_name,
                include_plotlyjs=False,
                benchmark_closes=benchmark or None,
            )
            parts.append(
                '<div class="mini-cell">'
                f'<a class="mini-link" href="{href}">{board.board_name} →</a>'
                f'<div class="mini-chart">{chart}</div>'
                "</div>"
            )
        # Keep a 3-column grid even when a row has fewer than 3 boards.
        for _ in range(3 - len(boards)):
            parts.append('<div class="mini-cell mini-spacer" aria-hidden="true"></div>')
        parts.append("</div></div>")
    parts.append("</section>")
    return "".join(parts)


def _theme_charts(view: dict, *, include_plotlyjs: bool) -> tuple[str, str]:
    series_a = view.get("series_group_a") or []
    series_b = view.get("series_group_b") or []
    if not series_a:
        return "", ""
    dates = [point["trade_date"] for point in series_a]
    values_a = [point["value"] for point in series_a]
    values_b = [point["value"] for point in series_b]
    member_series = view.get("member_series") or {}

    def _member_lines(members: list[dict]) -> list[dict]:
        lines = []
        for member in members:
            series = member_series.get(member["board_code"], {})
            points = series.get("points") or []
            lines.append(
                {
                    "name": member["board_name"],
                    "values": [point.get("percentile") for point in points],
                }
            )
        return lines

    sat_lines = []
    for sat in view.get("satellites") or []:
        series = member_series.get(sat["board_code"], {})
        points = series.get("points") or []
        sat_lines.append(
            {
                "name": sat["board_name"],
                "values": [point.get("percentile") for point in points],
            }
        )

    grouping = view.get("grouping") or {}
    label_a = (grouping.get("group_a") or {}).get("label") or "群A"
    label_b = (grouping.get("group_b") or {}).get("label") or "群B"

    return render_theme_charts(
        dates=dates,
        series_a=values_a,
        series_b=values_b,
        members_a=_member_lines(view.get("members_a") or []),
        members_b=_member_lines(view.get("members_b") or []),
        satellites=sat_lines,
        label_a=label_a,
        label_b=label_b,
        include_plotlyjs=include_plotlyjs,
    )


@app.get("/api/boards/rotation")
def board_rotation_api(
    as_of: str,
    highlight: str | None = None,
    label: list[str] = Query(default_factory=list),
) -> dict:
    return _rotation_api("industry", as_of, highlight, label)


@app.get("/api/boards/concept/rotation")
def concept_rotation_api(
    as_of: str,
    highlight: str | None = None,
    label: list[str] = Query(default_factory=list),
) -> dict:
    return _rotation_api("concept", as_of, highlight, label)


def _board_kline_page(
    request: Request,
    board_type: str,
    board_code: str,
    start_date: str | None,
    end_date: str | None,
) -> HTMLResponse:
    page = _ROTATION_PAGES[board_type]
    board_name = fetch_board_name(board_type, board_code)
    if board_name is None:
        raise HTTPException(status_code=404, detail=page["missing_board"])

    today = date.today()
    start = today
    end = today
    error = None
    try:
        if start_date is None and end_date is None:
            days = fetch_trading_dates_ending(board_type, today, 100)
            if days:
                start = days[0]
        else:
            start = _parse_day(start_date, today)
            end = _parse_day(end_date, today)
            if start > end:
                raise RuntimeError("开始日期不能晚于结束日期")
    except ValueError:
        error = "日期格式应为 YYYY-MM-DD"
    except RuntimeError as exc:
        error = str(exc)

    chart_html = None
    chan_html = None
    summary = None
    chan_summary = None
    chan_plan = None
    title = f"{board_name} {board_code}"
    if error is None:
        records = fetch_board_daily_bars_from_db(
            board_type,
            board_code,
            min(start, chan_fetch_start(end)),
            end,
        )
        kline_records = [row for row in records if row["trade_date"] >= start]
        if kline_records:
            heats = fetch_board_heat_series(board_type, board_code, start, end)
            chart_html = render_kline(
                kline_records,
                title=title,
                code=board_code,
                heats=heats,
            )
            summary = f"{title} · {len(kline_records)} 根K线 · {start} ~ {end}"
        else:
            summary = f"{title} · 所选区间无数据"
        if records:
            chan_html, chan_start, chan_end, chan_count, chan_plan = render_chan_board_html(
                records,
                title=title,
                include_plotlyjs=False if chart_html else "cdn",
                plan_lines=True,
            )
            chan_summary = (
                f"缠论 · {chan_count} 根K线 · {chan_start} ~ {chan_end}"
                " · 结束日向前最多 200 个交易日"
            )

    # Match bare /analyze?code=… (latest tip), not the board chart window.
    related_etfs = [
        related_etf_view(row, _analyze_href(row.ths_code))
        for row in build_related_etf_rows(
            board_name,
            fetch_latest_etf_universe(),
            as_of=date.today(),
            limit=12,
        )
    ]

    return templates.TemplateResponse(
        request,
        "board_kline.html",
        {
            "board_code": board_code,
            "board_name": board_name,
            "kind_label": page["kind_label"],
            "back_href": page["rotation_path"],
            "form_action": f"{page['kline_prefix']}/{board_code}/kline",
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "chart_html": chart_html,
            "summary": summary,
            "chan_html": chan_html,
            "chan_summary": chan_summary,
            "chan_plan": chan_plan,
            "error": error,
            "wide_chart": True,
            "members_href": (
                f"{page['kline_prefix']}/{board_code}/members"
                f"?end_date={end.isoformat()}"
            ),
            "related_etfs": related_etfs,
        },
    )


@app.get("/api/boards/{board_type}/{board_code}/kline-embed")
def board_kline_embed_api(
    board_type: str,
    board_code: str,
    start_date: str = Query(...),
    end_date: str = Query(...),
) -> dict:
    if board_type not in _ROTATION_PAGES:
        raise HTTPException(status_code=404, detail="unknown board type")
    page = _ROTATION_PAGES[board_type]
    board_name = fetch_board_name(board_type, board_code)
    if board_name is None:
        raise HTTPException(status_code=404, detail=page["missing_board"])
    try:
        start = _parse_day(start_date, date.today())
        end = _parse_day(end_date, date.today())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD") from exc
    if start > end:
        raise HTTPException(status_code=400, detail="开始日期不能晚于结束日期")

    title = f"{board_name} {board_code}"
    # Extra history so Kalman has warm-up before the visible window.
    hist_dates = fetch_board_bar_dates_ending(board_type, end, 160)
    hist_start = hist_dates[0] if hist_dates else start
    if hist_start > start:
        hist_start = start
    hist_records = fetch_board_daily_bars_from_db(
        board_type, board_code, hist_start, end
    )
    records = [
        row
        for row in hist_records
        if start <= row["trade_date"] <= end  # type: ignore[operator]
    ]
    if not records:
        return {
            "board_code": board_code,
            "board_name": board_name,
            "kind_label": page["kind_label"],
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "kline_href": f"{page['kline_prefix']}/{board_code}/kline"
            f"?start_date={start.isoformat()}&end_date={end.isoformat()}",
            "summary": f"{title} · 所选区间无数据",
            "chart_html": None,
            "error": None,
        }

    heats = fetch_board_heat_series(board_type, board_code, start, end)
    overlays = []
    kalman = kalman_typical_overlay(
        hist_records,
        display_start=start,
        display_end=end,
    )
    if kalman is not None:
        overlays.append(kalman)
    chart_html = render_kline(
        records,
        title=title,
        code=board_code,
        heats=heats,
        price_overlays=overlays or None,
        include_plotlyjs=False,
    )
    return {
        "board_code": board_code,
        "board_name": board_name,
        "kind_label": page["kind_label"],
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "kline_href": f"{page['kline_prefix']}/{board_code}/kline"
        f"?start_date={start.isoformat()}&end_date={end.isoformat()}",
        "summary": (
            f"{title} · {len(records)} 根K线 · {start} ~ {end}"
            + (" · 含卡尔曼典型价" if overlays else "")
        ),
        "chart_html": chart_html,
        "error": None,
    }


@app.get("/boards/industry/target-stop", response_class=HTMLResponse)
def industry_target_stop_page(request: Request) -> HTMLResponse:
    """Industry boards ranked by reward:risk of the latest bar."""
    as_of = date.today()
    ranked = rank_industry_plans(as_of)
    bands = _industry_short_heat_bands(as_of)
    return templates.TemplateResponse(
        request,
        "industry_target_stop.html",
        {
            "as_of": as_of.isoformat(),
            "rows": [_plan_row_view(row, bands.get(row.code, "")) for row in ranked],
        },
    )


def _industry_short_heat_bands(as_of: date) -> dict[str, str]:
    """Short-heat thirds on the latest industry heat day on or before ``as_of``."""
    days = fetch_heat_dates_ending("industry", as_of, 1)
    if not days:
        return {}
    _heat_day, _prev, rows = fetch_board_rotation("industry", days[-1])
    return short_heat_bands([(row.board_code, row.heat_short) for row in rows])


def _plan_row_view(row, heat_band: str = "") -> dict:
    return {
        "code": row.code,
        "name": row.name,
        "trade_date": None if row.trade_date is None else row.trade_date.isoformat(),
        "close_text": _plan_price(row.close),
        "target_text": _plan_price(row.target),
        "buy_text": _plan_price(row.buy),
        "stop_text": _plan_price(row.stop),
        "value": row.value,
        "ratio_text": row.note if row.ratio is None else f"{row.ratio:.2f} : 1",
        "heat_band": heat_band,
        "state": state_label(row.state, row.step),
        "position": row.position or "—",
    }


def _chip_forecast_for(code: str, end: date):
    """Chips and f10 for a six-digit stock. Indexes and missing books draw nothing."""
    if not code.isdigit():
        return None
    try:
        rows = fetch_stock_chip_rows(to_baostock(code), end)
    except (psycopg.Error, ValueError):
        return None
    return forecast_chips(rows)


def _plan_price(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f}"


@app.get("/analyze", response_class=HTMLResponse)
def analyze_page(
    request: Request,
    code: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> HTMLResponse:
    """Tonghuashun daily K and Chan chart for one stock, ETF, or index code."""
    raw = (code or "").strip()
    payload = {
        "code": raw,
        "title": "标的分析",
        "start_date": start_date or "",
        "end_date": end_date or "",
        "show_dates": False,
        "chart_html": None,
        "chan_html": None,
        "heat_html": None,
        "summary": None,
        "chan_summary": None,
        "heat_summary": None,
        "chan_plan": None,
        "error": None,
        "stock_news": None,
        "identity": None,
    }
    if not raw:
        return templates.TemplateResponse(request, "analyze.html", payload)
    try:
        normalized = normalize_ths_code(raw)
    except ValueError as exc:
        payload["error"] = str(exc)
        return templates.TemplateResponse(request, "analyze.html", payload)

    payload["code"] = normalized
    payload["identity"] = safe_stock_identity(normalized)
    payload["title"] = payload["identity"]["title"]
    payload["stock_news"] = safe_stock_news(normalized)
    today = date.today()
    explicit_window = start_date is not None or end_date is not None
    try:
        end = _parse_day(end_date, today)
        start = _parse_day(start_date, end) if explicit_window else None
        if start is not None and start > end:
            raise RuntimeError("开始日期不能晚于结束日期")
        fetch_start = chan_fetch_start(end)
        if start is not None:
            fetch_start = min(fetch_start, start)
        records = fetch_ths_daily_bars(normalized, fetch_start, end)
        visible = (
            [row for row in records if row["trade_date"] >= start]
            if start is not None
            else records[-100:]
        )
        if not visible:
            raise RuntimeError("所选区间无数据")
        window_start = visible[0]["trade_date"]
        window_end = visible[-1]["trade_date"]
        title = payload["title"]
        chart_html = render_kline(
            visible, title=title, code=normalized, rsi=True
        )
        chan_rows = [row for row in records if row["trade_date"] <= window_end]
        chip_forecast = _chip_forecast_for(normalized, window_end)
        chan_html, chan_start, chan_end, chan_count, chan_plan = render_chan_board_html(
            chan_rows,
            title=title,
            include_plotlyjs=False,
            plan_lines=True,
            chip_forecast=chip_forecast,
        )
        heat_html = None
        heat_summary = None
        try:
            bs_code = to_baostock(normalized)
            heats = fetch_stock_heat_series(bs_code, chan_start, chan_end)
            comments = fetch_stock_comment_ranks(bs_code, chan_start, chan_end)
            heat_html = render_stock_heat_html(
                heats,
                title=title,
                start=chan_start,
                end=chan_end,
                n=chan_count,
                include_plotlyjs=False,
                comments=comments,
            )
            if heat_html is not None:
                heat_summary = (
                    f"个股短热 · {chan_start} ~ {chan_end}"
                    " · 与缠论横轴对齐 · 数值越小越热"
                )
                if comments:
                    heat_summary += " · 线为千股千评排名"
        except ValueError:
            # Non-stock codes (some indices) have no baostock heat key.
            pass
    except ValueError:
        payload["error"] = "日期格式应为 YYYY-MM-DD"
        payload["show_dates"] = True
        return templates.TemplateResponse(request, "analyze.html", payload)
    except RuntimeError as exc:
        payload["error"] = str(exc)
        payload["show_dates"] = True
        if explicit_window:
            payload["start_date"] = start_date or ""
            payload["end_date"] = end_date or ""
        return templates.TemplateResponse(request, "analyze.html", payload)

    payload.update(
        {
            "title": title,
            "start_date": window_start.isoformat(),
            "end_date": window_end.isoformat(),
            "show_dates": True,
            "chart_html": chart_html,
            "summary": f"{title} · {len(visible)} 根K线 · {window_start} ~ {window_end}",
            "chan_html": chan_html,
            "chan_plan": chan_plan,
            "chan_summary": (
                f"缠论 · {chan_count} 根K线 · {chan_start} ~ {chan_end}"
                " · 结束日向前最多 200 个交易日"
                + (
                    " · 右侧半透明层为筹码与 10 日分布，悬停看股数和概率"
                    if chip_forecast is not None
                    else ""
                )
            ),
            "heat_html": heat_html,
            "heat_summary": heat_summary,
        }
    )
    return templates.TemplateResponse(request, "analyze.html", payload)


@app.get("/boards/industry/{board_code}/members", response_class=HTMLResponse)
def industry_members_page(
    request: Request,
    board_code: str,
    end_date: str | None = None,
) -> HTMLResponse:
    return _board_members_page(request, "industry", board_code, end_date)


@app.get("/boards/concept/{board_code}/members", response_class=HTMLResponse)
def concept_members_page(
    request: Request,
    board_code: str,
    end_date: str | None = None,
) -> HTMLResponse:
    return _board_members_page(request, "concept", board_code, end_date)


def _board_members_page(
    request: Request,
    board_type: str,
    board_code: str,
    end_date: str | None,
) -> HTMLResponse:
    page = _ROTATION_PAGES[board_type]
    board_name = fetch_board_name(board_type, board_code)
    if board_name is None:
        raise HTTPException(status_code=404, detail=page["missing_board"])
    today = date.today()
    try:
        as_of = _parse_day(end_date, today) if end_date else today
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="日期格式应为 YYYY-MM-DD") from exc
    ranked = rank_board_members(board_type, board_code, as_of)
    heat = build_member_short_heat_payload(
        board_type=board_type,
        board_code=board_code,
        as_of=as_of,
    )
    heat_html = ""
    heat_empty = heat.get("empty_message") or ""
    heat_axis_note = heat.get("axis_note") or ""
    heat_board_count = heat.get("board_count") or 0
    if not heat_empty:
        heat_html = render_theme_wave_contour(
            dates=heat["dates"],
            x=heat["x"],
            z=heat["z_short"],
            x_tickvals=heat["x_tickvals"],
            x_ticktext=heat["x_ticktext"],
            include_plotlyjs="cdn",
            height=620,
            title=f"{board_name} · 成分股短热 · 轨迹聚类叶序",
            xaxis_title="成分股（共动近 → 相邻）",
            entity_label="个股",
            tickangle=-55,
            return_exceedance=heat.get("return_exceedance"),
            cross_marks=heat.get("cross_marks"),
            fractal_marks=heat.get("fractal_marks"),
            marker_halo=True,
            csi500_returns=heat.get("csi500_returns"),
            csi500_volumes=heat.get("csi500_volumes"),
            csi500_volumes_scaled=heat.get("csi500_volumes_scaled"),
            show_colorbar=False,
        )
        heat_empty = ""
    return templates.TemplateResponse(
        request,
        "board_members.html",
        {
            "board_code": board_code,
            "board_name": board_name,
            "kind_label": page["kind_label"],
            "as_of": as_of.isoformat(),
            "back_href": (
                f"{page['kline_prefix']}/{board_code}/kline"
                f"?end_date={as_of.isoformat()}"
            ),
            "rows": _member_rows_view(ranked),
            "heat_html": heat_html,
            "heat_empty": heat_empty,
            "heat_axis_note": heat_axis_note,
            "heat_board_count": heat_board_count,
            "heat_board_codes": heat.get("board_codes") or [],
            "heat_board_names": heat.get("board_names") or [],
            "heat_date_count": len(heat.get("dates") or []),
        },
    )


def _member_rows_view(rows) -> list[dict]:
    top, bottom = ratio_highlight_codes(rows)
    return [_member_row_view(row, top=top, bottom=bottom) for row in rows]


def _member_row_view(row, *, top: set[str] | None = None, bottom: set[str] | None = None) -> dict:
    if row.ratio is not None:
        ratio_text = f"{row.ratio:.2f} : 1"
    elif row.note:
        ratio_text = row.note
    else:
        ratio_text = "—"
    row_class = ""
    if top and row.code in top:
        row_class = "ratio-top"
    elif bottom and row.code in bottom:
        row_class = "ratio-bottom"
    if row.target is not None and row.stop is not None:
        target_stop_text = f"{_plan_price(row.target)} / {_plan_price(row.stop)}"
    else:
        target_stop_text = "—"
    return {
        "code": row.code,
        "name": row.name,
        "analyze_href": _analyze_href(row.code),
        "close_text": _plan_price(row.close),
        "day_return_text": _percent_text(row.day_return),
        "heat_text": _heat_text(row.heat),
        "ratio_text": ratio_text,
        "target_yield_text": _percent_text(row.target_yield),
        "target_stop_text": target_stop_text,
        "row_class": row_class,
    }


def _analyze_href(code: str, *, start: date | None = None, end: date | None = None) -> str:
    """Point at /analyze with the Tonghuashun six-character code."""
    from urllib.parse import urlencode

    from app.market_data.codes import to_akshare_em

    try:
        ths = to_akshare_em(code)
    except ValueError:
        ths = str(code).split(".")[-1]
    query: dict[str, str] = {"code": ths}
    if start is not None:
        query["start_date"] = start.isoformat()
    if end is not None:
        query["end_date"] = end.isoformat()
    return f"/analyze?{urlencode(query)}"


def _percent_text(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.2f}%"


def _heat_text(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f}"


@app.get("/boards/industry/{board_code}/kline", response_class=HTMLResponse)
def board_kline_page(
    request: Request,
    board_code: str,
    start_date: str | None = None,
    end_date: str | None = None,
) -> HTMLResponse:
    return _board_kline_page(request, "industry", board_code, start_date, end_date)


@app.get("/boards/concept/{board_code}/kline", response_class=HTMLResponse)
def concept_kline_page(
    request: Request,
    board_code: str,
    start_date: str | None = None,
    end_date: str | None = None,
) -> HTMLResponse:
    return _board_kline_page(request, "concept", board_code, start_date, end_date)


def _stock_display_name(code: str) -> str:
    names = fetch_stock_code_names([code])
    return names.get(code) or code


@app.get("/stocks/{code}/kline")
def stock_kline_page(
    code: str,
    start_date: str | None = None,
    end_date: str | None = None,
) -> RedirectResponse:
    """Old stock K-line URL; send the browser to the analyze page."""
    today = date.today()
    start = None
    end = None
    try:
        if start_date is not None or end_date is not None:
            end = _parse_day(end_date, today)
            start = _parse_day(start_date, end)
    except ValueError:
        start = None
        end = None
    return RedirectResponse(
        url=_analyze_href(code, start=start, end=end),
        status_code=302,
    )


@app.get("/api/stocks/{code}/kline-embed")
def stock_kline_embed_api(
    code: str,
    start_date: str = Query(...),
    end_date: str = Query(...),
) -> dict:
    stock_name = _stock_display_name(code)
    try:
        start = _parse_day(start_date, date.today())
        end = _parse_day(end_date, date.today())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD") from exc
    if start > end:
        raise HTTPException(status_code=400, detail="开始日期不能晚于结束日期")
    title = f"{stock_name} {code}"
    records = fetch_daily_bars_from_db(code, start, end)
    if not records:
        return {
            "board_code": code,
            "board_name": stock_name,
            "kind_label": "个股",
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "kline_href": _analyze_href(code, start=start, end=end),
            "summary": f"{title} · 所选区间无数据",
            "chart_html": None,
            "error": None,
        }
    chart_html = render_kline(
        records,
        title=title,
        code=code,
        include_plotlyjs=False,
    )
    return {
        "board_code": code,
        "board_name": stock_name,
        "kind_label": "个股",
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "kline_href": _analyze_href(code, start=start, end=end),
        "summary": f"{title} · {len(records)} 根K线 · {start} ~ {end}",
        "chart_html": chart_html,
        "error": None,
    }


@app.get("/charts/kline-demo", response_class=HTMLResponse)
def kline_demo_page(
    request: Request,
    source: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> HTMLResponse:
    today = date.today()
    default_end = today - timedelta(days=1)
    default_start = default_end - timedelta(days=60)
    start = _parse_day(start_date, default_start)
    end = _parse_day(end_date, default_end)
    selected_source = source or "online_index"
    submitted = source is not None

    chart_html = None
    summary = None
    error = None

    if submitted:
        try:
            if start > end:
                raise RuntimeError("开始日期不能晚于结束日期")

            heats = None
            if selected_source == "online_index":
                records = _load_online_index(start, end)
                title = "上证指数 sh.000001（在线）"
                code = "sh.000001"
            elif selected_source == "local_stock":
                records = fetch_daily_bars_from_db("sh.600000", start, end)
                title = "浦发银行 sh.600000（本地库）"
                code = "sh.600000"
            elif selected_source == "local_board_industry":
                records = fetch_board_daily_bars_from_db(
                    "industry", "881121", start, end
                )
                heats = fetch_board_heat_series("industry", "881121", start, end)
                title = "半导体 881121（本地行业）"
                code = "881121"
            elif selected_source == "local_board_concept":
                records = fetch_board_daily_bars_from_db(
                    "concept", "300084", start, end
                )
                heats = fetch_board_heat_series("concept", "300084", start, end)
                title = "煤化工概念 300084（本地概念）"
                code = "300084"
            else:
                raise RuntimeError(f"未知数据来源: {selected_source}")

            if records:
                chart_html = render_kline(
                    records, title=title, code=code, heats=heats
                )
                summary = f"{title} · {len(records)} 根K线 · {start} ~ {end}"
            else:
                summary = f"{title} · 所选区间无数据"
        except Exception as exc:  # noqa: BLE001 - page boundary
            error = str(exc)

    return templates.TemplateResponse(
        request,
        "kline_demo.html",
        {
            "source": selected_source,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "submitted": submitted,
            "chart_html": chart_html,
            "summary": summary,
            "error": error,
        },
    )
