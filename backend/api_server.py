from __future__ import annotations

import csv
import datetime as dt
import io
import json
import sqlite3
import sys
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

# 确保从任意工作目录启动 uvicorn 时均能正确导入 backend 包
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.config import (
    AUTO_SYNC_HOUR,
    AUTO_SYNC_MINUTE,
    CSI1000_CODE,
    DATA_SOURCE_MODE,
    ENABLE_AUTO_SCHEDULER,
    FRONTEND_DIR,
    HS300_CODE,
    SH_COMP_CODE,
    SZ_COMP_CODE,
    VERIFY_THRESHOLDS,
)
from backend.data_adapter import (
    get_cn_market_session_info,
    get_market_data_adapter,
    normalize_ts_code,
)
from backend.db import db_session, init_db
from backend.jobs.eval_and_diagnose import run_eval_and_diagnose
from backend.jobs.ledger_track import run_ledger_track
from backend.jobs.trend_scan_runner import run_trend_scan
from backend.run_daily_pipeline import sync_incremental_missing_days

init_db()

_scheduler_stop_event = threading.Event()


def _auto_scheduler_loop() -> None:
    """后台轻量盘后定时调度线程：工作日 17:15 自动断点增量同步最新实盘数据。"""
    last_run_date = ""
    while not _scheduler_stop_event.wait(timeout=45):
        try:
            now = dt.datetime.now()
            if now.weekday() >= 5:
                continue
            today_str = now.date().isoformat()
            if last_run_date == today_str:
                continue
            if (now.hour > AUTO_SYNC_HOUR) or (now.hour == AUTO_SYNC_HOUR and now.minute >= AUTO_SYNC_MINUTE):
                with db_session() as conn:
                    row = conn.execute("SELECT MAX(trade_date) AS d FROM daily_market_status").fetchone()
                    latest_db = str(row["d"]) if (row and row["d"]) else ""
                if latest_db < today_str and DATA_SOURCE_MODE == "live":
                    sync_incremental_missing_days(lookback_days=15, refresh_meta=False, verbose=False)
                last_run_date = today_str
        except Exception:
            continue


@asynccontextmanager
async def lifespan(_app: FastAPI):
    thread: Optional[threading.Thread] = None
    if ENABLE_AUTO_SCHEDULER:
        _scheduler_stop_event.clear()
        thread = threading.Thread(target=_auto_scheduler_loop, name="after_hours_scheduler", daemon=True)
        thread.start()
    yield
    _scheduler_stop_event.set()
    if thread and thread.is_alive():
        thread.join(timeout=1.0)


app = FastAPI(
    title="A股中线趋势决策与自我进化工作台 v0.9",
    version="0.9.5",
    description="中证动态活跃股池 + 实盘前复权日线 + 盘中实时报价 + 个人持仓风控 + 策略自我进化闭环",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ========== Pydantic 请求模型 ==========
class TrackingAddRequest(BaseModel):
    signal_id: int
    cost_price: Optional[float] = None
    shares: int = Field(default=100, ge=1)
    stop_loss_price: Optional[float] = None
    notes: str = ""


class PersonalPositionCreateRequest(BaseModel):
    ts_code: str
    stock_name: Optional[str] = None
    cost_price: Optional[float] = None
    shares: int = Field(default=100, ge=1)
    stop_loss_price: Optional[float] = None
    buy_date: Optional[str] = None
    notes: str = ""


class PersonalPositionUpdateRequest(BaseModel):
    cost_price: Optional[float] = Field(default=None, gt=0)
    shares: Optional[int] = Field(default=None, ge=1)
    stop_loss_price: Optional[float] = Field(default=None, gt=0)
    notes: Optional[str] = None


class PersonalPositionCloseRequest(BaseModel):
    sell_price: Optional[float] = Field(default=None, gt=0)
    notes: Optional[str] = None


class StrategyPromoteRequest(BaseModel):
    shadow_version_id: str


class ShadowCreateRequest(BaseModel):
    name: Optional[str] = None
    rps_min: float = Field(default=86.0, ge=60.0, le=99.0)
    min_score: float = Field(default=81.0, ge=60.0, le=98.0)
    stop_loss_pct: float = Field(default=0.08, ge=0.03, le=0.20)
    overheat_bias: float = Field(default=0.15, ge=0.08, le=0.40)
    pullback_bias_max: float = Field(default=0.025, ge=0.01, le=0.08)
    partial_take_profit_ratio: float = Field(default=0.50, ge=0.0, le=1.0)
    trailing_stop_pct: float = Field(default=0.08, ge=0.03, le=0.20)
    from_diagnosis: bool = False


class WatchlistAddRequest(BaseModel):
    ts_code: str
    stock_name: Optional[str] = None
    industry: str = "自选监控"


# ========== 公共查询辅助 ==========
def _get_latest_trade_date(conn: sqlite3.Connection) -> Optional[str]:
    row = conn.execute("SELECT MAX(trade_date) AS d FROM daily_market_status").fetchone()
    if row and row["d"]:
        return str(row["d"])
    row2 = conn.execute("SELECT MAX(trade_date) AS d FROM daily_bars").fetchone()
    return str(row2["d"]) if (row2 and row2["d"]) else None


def _get_active_and_shadow(conn: sqlite3.Connection) -> Dict[str, Optional[sqlite3.Row]]:
    active = conn.execute(
        "SELECT * FROM strategy_versions WHERE role = 'active' ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    shadow = conn.execute(
        "SELECT * FROM strategy_versions WHERE role = 'shadow' ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    return {"active": active, "shadow": shadow}


def _get_ma20_map(conn: sqlite3.Connection, ts_codes: List[str], trade_date: str) -> Dict[str, float]:
    ma_map: Dict[str, float] = {}
    for code in set(ts_codes):
        rows = conn.execute(
            """
            SELECT close FROM daily_bars
            WHERE ts_code = ? AND trade_date <= ?
            ORDER BY trade_date DESC LIMIT 20
            """,
            (code, trade_date),
        ).fetchall()
        if len(rows) >= 15:
            ma_map[code] = round(sum(float(r["close"]) for r in rows) / len(rows), 2)
    return ma_map


def _safe_fetch_realtime(ts_codes: List[str], force: bool = False) -> Dict[str, Dict[str, Any]]:
    if DATA_SOURCE_MODE != "live":
        return {}
    try:
        adapter = get_market_data_adapter("live")
        return adapter.fetch_realtime_quotes(ts_codes, force=force)
    except Exception:
        return {}


def _format_signal_row(
    row: sqlite3.Row,
    latest_bar: Optional[sqlite3.Row],
    personal_holding_codes: set,
    verify_status: str,
    rt_quote: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    close_p = (
        float(latest_bar["close"])
        if latest_bar
        else round((float(row["ref_buy_low"]) + float(row["ref_buy_high"])) / 2.0, 2)
    )
    pre_close = float(latest_bar["pre_close"]) if latest_bar else close_p
    change_pct = round((close_p - pre_close) / pre_close * 100.0, 2) if pre_close > 0 else 0.0
    industry = str(latest_bar["industry"]) if (latest_bar and latest_bar["industry"]) else "行业龙头"

    is_rt = False
    quote_time = str(row["trade_date"])
    if rt_quote and float(rt_quote.get("price", 0)) > 0:
        close_p = float(rt_quote["price"])
        change_pct = float(rt_quote["changePct"])
        quote_time = str(rt_quote.get("quoteTime", quote_time))
        is_rt = True

    return {
        "signalId": int(row["signal_id"]),
        "tradeDate": str(row["trade_date"]),
        "versionId": str(row["version_id"]),
        "tsCode": str(row["ts_code"]),
        "stockName": str(row["stock_name"]),
        "industry": industry,
        "marketLight": str(row["market_light"]),
        "entryType": str(row["entry_type"]),
        "entryTypeLabel": "回踩低吸" if str(row["entry_type"]) == "pullback" else "箱体突破",
        "score": round(float(row["score"]), 1),
        "latestPrice": round(close_p, 2),
        "changePct": round(change_pct, 2),
        "isRealtime": is_rt,
        "quoteTime": quote_time,
        "refBuyLow": round(float(row["ref_buy_low"]), 2),
        "refBuyHigh": round(float(row["ref_buy_high"]), 2),
        "stopLossPrice": round(float(row["stop_loss_price"]), 2),
        "stopLossPct": round(float(row["stop_loss_pct"]), 2),
        "refBoxLow": round(float(row["ref_box_low"]), 2) if row["ref_box_low"] is not None else None,
        "refBoxHigh": round(float(row["ref_box_high"]), 2) if row["ref_box_high"] is not None else None,
        "reasons": json.loads(row["reasons_json"]) if row["reasons_json"] else [],
        "isTop5": bool(row["is_top5"]),
        "rank": int(row["rank_in_day"] or 1),
        "verifyStatus": verify_status,
        "isTracked": str(row["ts_code"]) in personal_holding_codes,
    }


def _build_equity_curve(
    conn: sqlite3.Connection, active_id: Optional[str], shadow_id: Optional[str]
) -> Dict[str, Any]:
    date_rows = conn.execute(
        "SELECT DISTINCT trade_date FROM daily_market_status ORDER BY trade_date DESC LIMIT 45"
    ).fetchall()
    dates = list(reversed([str(r["trade_date"]) for r in date_rows]))
    if not dates:
        return {"dates": [], "active": [], "shadow": [], "hs300": []}

    hs_rows = conn.execute(
        """
        SELECT trade_date, close FROM daily_bars
        WHERE ts_code = ? AND trade_date >= ? AND trade_date <= ?
        ORDER BY trade_date ASC
        """,
        (HS300_CODE, dates[0], dates[-1]),
    ).fetchall()
    hs_map = {str(r["trade_date"]): float(r["close"]) for r in hs_rows}
    hs_base = hs_map.get(dates[0], 1.0)
    hs_series = [
        round((hs_map.get(d, hs_base) - hs_base) / hs_base * 100.0, 2) if hs_base > 0 else 0.0
        for d in dates
    ]

    def _compute_version_curve(ver_id: Optional[str]) -> List[float]:
        if not ver_id:
            return [0.0 for _ in dates]
        ledgers = conn.execute(
            """
            SELECT ts_code, entry_date, entry_price, exit_date
            FROM signal_tracking_ledger
            WHERE version_id = ?
            ORDER BY entry_date ASC
            """,
            (ver_id,),
        ).fetchall()
        if not ledgers:
            return [0.0 for _ in dates]

        codes = list({str(r["ts_code"]) for r in ledgers})
        placeholders = ",".join("?" for _ in codes)
        bar_rows = conn.execute(
            f"""
            SELECT ts_code, trade_date, close, pre_close
            FROM daily_bars
            WHERE ts_code IN ({placeholders}) AND trade_date >= ? AND trade_date <= ?
            """,
            (*codes, dates[0], dates[-1]),
        ).fetchall()
        bar_map: Dict[tuple, tuple] = {
            (str(r["ts_code"]), str(r["trade_date"])): (float(r["close"]), float(r["pre_close"]))
            for r in bar_rows
        }

        equity = 1.0
        series: List[float] = []
        for d in dates:
            daily_contribs: List[float] = []
            for ld in ledgers:
                e_date = str(ld["entry_date"])
                x_date = str(ld["exit_date"]) if ld["exit_date"] else "9999-12-31"
                if e_date <= d <= x_date:
                    bar = bar_map.get((str(ld["ts_code"]), d))
                    if not bar:
                        continue
                    close_p, pre_close = bar
                    if d == e_date:
                        ep = float(ld["entry_price"])
                        day_ret = (close_p - ep) / ep if ep > 0 else 0.0
                    else:
                        day_ret = (close_p - pre_close) / pre_close if pre_close > 0 else 0.0
                    daily_contribs.append(day_ret)
            if daily_contribs:
                port_ret = sum(daily_contribs) / max(len(daily_contribs), 4)
                equity *= 1.0 + port_ret
            series.append(round((equity - 1.0) * 100.0, 2))
        return series

    return {
        "dates": dates,
        "active": _compute_version_curve(active_id),
        "shadow": _compute_version_curve(shadow_id),
        "hs300": hs_series,
    }


def _format_strategy_card(
    conn: sqlite3.Connection, row: Optional[sqlite3.Row]
) -> Optional[Dict[str, Any]]:
    if not row:
        return None
    ver_id = str(row["version_id"])
    params = json.loads(row["params_json"]) if row["params_json"] else {}
    rep = conn.execute(
        """
        SELECT * FROM strategy_attribution_reports
        WHERE version_id = ?
        ORDER BY report_date DESC, report_id DESC LIMIT 1
        """,
        (ver_id,),
    ).fetchone()
    return {
        "versionId": ver_id,
        "name": params.get("name", ver_id),
        "role": str(row["role"]),
        "verifyStatus": str(row["verify_status"]),
        "params": params,
        "settledSamples": int(row["settled_samples"] or 0),
        "targetSamples": int(VERIFY_THRESHOLDS["min_settled_samples"]),
        "avgAlpha20d": round(float(row["avg_alpha_20d"] or 0.0), 2),
        "medianMfe": round(float(row["median_mfe"] or 0.0), 2),
        "medianMae": round(float(row["median_mae"] or 0.0), 2),
        "winRate": round(float(row["win_rate"] or 0.0), 1),
        "profitLossRatio": round(float(row["profit_loss_ratio"] or 0.0), 2),
        "maxDrawdown": round(float(row["max_drawdown"] or 0.0), 2),
        "stopLossRate": round(float(rep["stop_loss_rate"] or 0.0), 1) if rep else 0.0,
        "washoutRate": round(float(rep["washout_rate"] or 0.0), 1) if rep else 0.0,
        "frozenAt": str(row["frozen_at"]) if row["frozen_at"] else None,
    }


# ========== 核心决策与实时接口 ==========
@app.get("/api/v09/dashboard")
def get_dashboard(force_rt: bool = Query(False, description="是否强制刷新实时行情")) -> Dict[str, Any]:
    with db_session() as conn:
        latest_date = _get_latest_trade_date(conn)
        if not latest_date:
            raise HTTPException(
                status_code=404, detail="尚未初始化行情数据，请先运行 python backend/seed_mock_data.py"
            )

        mkt = conn.execute(
            "SELECT * FROM daily_market_status WHERE trade_date = ?", (latest_date,)
        ).fetchone()
        history_mkt = conn.execute(
            """
            SELECT trade_date, market_light, market_label, max_position_pct,
                   hs300_bias_ma20, csi1000_bias_ma20, total_market_amount, avg_market_amount_20d
            FROM daily_market_status
            ORDER BY trade_date DESC LIMIT 20
            """
        ).fetchall()

        vers = _get_active_and_shadow(conn)
        active = vers["active"]
        if not active:
            raise HTTPException(status_code=500, detail="未找到 active 主策略")

        active_id = str(active["version_id"])
        active_verify = str(active["verify_status"])
        active_params = json.loads(active["params_json"]) if active["params_json"] else {}
        overheat_bias = float(active_params.get("overheat_bias", 0.18))

        sig_rows = conn.execute(
            """
            SELECT * FROM focus_signals
            WHERE trade_date = ? AND version_id = ?
            ORDER BY rank_in_day ASC
            """,
            (latest_date, active_id),
        ).fetchall()
        signal_date = latest_date
        is_fallback_signal_date = False

        if not sig_rows:
            last_sig_row = conn.execute(
                "SELECT MAX(trade_date) AS d FROM focus_signals WHERE version_id = ? AND trade_date < ?",
                (active_id, latest_date),
            ).fetchone()
            if last_sig_row and last_sig_row["d"]:
                signal_date = str(last_sig_row["d"])
                is_fallback_signal_date = True
                sig_rows = conn.execute(
                    """
                    SELECT * FROM focus_signals
                    WHERE trade_date = ? AND version_id = ?
                    ORDER BY rank_in_day ASC
                    """,
                    (signal_date, active_id),
                ).fetchall()

        # 策略客观在途持仓
        holding_rows = conn.execute(
            """
            SELECT * FROM signal_tracking_ledger
            WHERE version_id = ? AND status = 'holding'
            ORDER BY alpha DESC, days_held DESC
            """,
            (active_id,),
        ).fetchall()

        # 个人实盘持仓（与策略回测台账分离）
        personal_rows = conn.execute(
            "SELECT * FROM personal_positions ORDER BY status ASC, position_id DESC"
        ).fetchall()
        personal_holding_codes = {
            str(p["ts_code"]) for p in personal_rows if str(p["status"]) == "holding"
        }

        # 近 5 个交易日警报（含当日触发分批止盈仍在 holding 中的标的）
        recent_dates_rows = conn.execute(
            "SELECT DISTINCT trade_date FROM daily_market_status ORDER BY trade_date DESC LIMIT 5"
        ).fetchall()
        alert_since = str(recent_dates_rows[-1]["trade_date"]) if recent_dates_rows else latest_date

        alert_rows = conn.execute(
            """
            SELECT * FROM signal_tracking_ledger
            WHERE version_id = ?
              AND alert_flag IS NOT NULL
              AND COALESCE(exit_date, last_tracked_date, entry_date) >= ?
            ORDER BY COALESCE(exit_date, last_tracked_date) DESC, ledger_id DESC
            """,
            (active_id, alert_since),
        ).fetchall()

        # 实时报价批量拉取
        need_rt_codes = [HS300_CODE, CSI1000_CODE, SH_COMP_CODE, SZ_COMP_CODE]
        need_rt_codes.extend(str(r["ts_code"]) for r in sig_rows if int(r["is_top5"]) == 1)
        need_rt_codes.extend(str(h["ts_code"]) for h in holding_rows)
        need_rt_codes.extend(str(p["ts_code"]) for p in personal_rows if str(p["status"]) == "holding")
        need_rt_codes.extend(str(a["ts_code"]) for a in alert_rows)
        rt_map = _safe_fetch_realtime(need_rt_codes, force=force_rt)

        bar_rows = conn.execute(
            "SELECT * FROM daily_bars WHERE trade_date = ?", (latest_date,)
        ).fetchall()
        bar_map = {str(r["ts_code"]): r for r in bar_rows}

        universe_cnt_row = conn.execute(
            "SELECT COUNT(DISTINCT ts_code) AS c FROM daily_bars WHERE is_index = 0 AND trade_date = ?",
            (latest_date,),
        ).fetchone()
        universe_count = int(universe_cnt_row["c"]) if universe_cnt_row else 0

        focus_stocks = [
            _format_signal_row(
                r,
                bar_map.get(str(r["ts_code"])),
                personal_holding_codes,
                active_verify,
                rt_quote=rt_map.get(str(r["ts_code"])),
            )
            for r in sig_rows
            if int(r["is_top5"]) == 1
        ]

        # 计算所有在途持仓(个人+策略)的 MA20 供盘中实时预警扫描
        all_holding_codes = [str(h["ts_code"]) for h in holding_rows] + list(personal_holding_codes)
        ma20_map = _get_ma20_map(conn, all_holding_codes, latest_date)

        take_profit_alerts: List[Dict[str, Any]] = []
        stop_loss_alerts: List[Dict[str, Any]] = []

        # 1) 个人实盘持仓列表格式化 + 盘中实时风控警报（最高优先级）
        personal_positions: List[Dict[str, Any]] = []
        for p in personal_rows:
            code = str(p["ts_code"])
            cost_p = float(p["cost_price"])
            stop_p = float(p["stop_loss_price"])
            shares = int(p["shares"] or 100)
            st = str(p["status"])
            rt = rt_map.get(code)
            bar = bar_map.get(code)

            if st == "holding":
                if rt and float(rt.get("price", 0)) > 0:
                    cur_p = float(rt["price"])
                    day_chg = float(rt["changePct"])
                    is_rt = True
                elif bar:
                    cur_p = float(bar["close"])
                    day_chg = 0.0
                    is_rt = False
                else:
                    cur_p = cost_p
                    day_chg = 0.0
                    is_rt = False
                pnl_pct = round((cur_p - cost_p) / cost_p * 100.0, 2) if cost_p > 0 else 0.0
                pnl_yuan = round((cur_p - cost_p) * shares, 2)
                ma20 = ma20_map.get(code, 0.0)
                bias_ma20 = (cur_p - ma20) / ma20 if ma20 > 0 else 0.0

                if cur_p < stop_p:
                    stop_loss_alerts.append(
                        {
                            "ledgerId": f"pos_{p['position_id']}",
                            "tsCode": code,
                            "stockName": str(p["stock_name"]),
                            "entryDate": str(p["buy_date"]),
                            "exitDate": latest_date,
                            "isToday": True,
                            "isLiveIntraday": is_rt,
                            "isPersonal": True,
                            "entryPrice": round(cost_p, 2),
                            "currentPrice": round(cur_p, 2),
                            "currentReturn": pnl_pct,
                            "alpha": pnl_pct,
                            "daysHeld": 0,
                            "alertFlag": "stop_loss",
                            "alertDetail": f"[个人实盘持仓预警] 现价 ¥{cur_p:.2f} 已跌破您的硬止损位 ¥{stop_p:.2f}（盈亏 {pnl_pct:+.2f}%），请注意严格风控！",
                        }
                    )
                elif ma20 > 0 and bias_ma20 > overheat_bias:
                    take_profit_alerts.append(
                        {
                            "ledgerId": f"pos_{p['position_id']}",
                            "tsCode": code,
                            "stockName": str(p["stock_name"]),
                            "entryDate": str(p["buy_date"]),
                            "exitDate": latest_date,
                            "isToday": True,
                            "isLiveIntraday": is_rt,
                            "isPersonal": True,
                            "entryPrice": round(cost_p, 2),
                            "currentPrice": round(cur_p, 2),
                            "currentReturn": pnl_pct,
                            "alpha": pnl_pct,
                            "daysHeld": 0,
                            "alertFlag": "take_profit",
                            "alertDetail": f"[个人实盘持仓预警] 现价 ¥{cur_p:.2f} 偏离MA20达 +{bias_ma20 * 100:.1f}%，建议分批止盈 1/3~1/2",
                        }
                    )
            else:
                cur_p = float(p["sell_price"] or cost_p)
                day_chg = 0.0
                is_rt = False
                pnl_pct = round(float(p["realized_pnl_pct"] or 0.0), 2)
                pnl_yuan = round((cur_p - cost_p) * shares, 2)

            personal_positions.append(
                {
                    "positionId": int(p["position_id"]),
                    "tsCode": code,
                    "stockName": str(p["stock_name"]),
                    "buyDate": str(p["buy_date"]),
                    "costPrice": round(cost_p, 2),
                    "shares": shares,
                    "stopLossPrice": round(stop_p, 2),
                    "currentPrice": round(cur_p, 2),
                    "changePct": round(day_chg, 2),
                    "pnlPct": pnl_pct,
                    "pnlYuan": pnl_yuan,
                    "marketValue": round(cur_p * shares, 2),
                    "isRealtime": is_rt,
                    "status": st,
                    "sellDate": str(p["sell_date"]) if p["sell_date"] else None,
                    "sellPrice": round(float(p["sell_price"]), 2) if p["sell_price"] is not None else None,
                    "notes": str(p["notes"] or ""),
                }
            )

        # 2) 策略在途持仓实时盘中预警 + 盘后已触发警报
        for h in holding_rows:
            code = str(h["ts_code"])
            rt = rt_map.get(code)
            if not rt or float(rt.get("price", 0)) <= 0:
                continue
            rt_price = float(rt["price"])
            entry_price = float(h["entry_price"])
            stop_p = float(h["stop_loss_price"])
            rt_ret = round((rt_price - entry_price) / entry_price * 100.0, 2) if entry_price > 0 else 0.0
            ma20 = ma20_map.get(code, 0.0)
            bias_ma20 = (rt_price - ma20) / ma20 if ma20 > 0 else 0.0
            already_partial = bool(h["partial_take_profit"] or 0)

            if (not already_partial) and rt_price < stop_p:
                stop_loss_alerts.append(
                    {
                        "ledgerId": int(h["ledger_id"]),
                        "tsCode": code,
                        "stockName": str(h["stock_name"]),
                        "entryDate": str(h["entry_date"]),
                        "exitDate": str(rt["quoteTime"])[:10],
                        "isToday": True,
                        "isLiveIntraday": True,
                        "isPersonal": False,
                        "entryPrice": round(entry_price, 2),
                        "currentPrice": round(rt_price, 2),
                        "currentReturn": rt_ret,
                        "alpha": round(float(h["alpha"] or 0.0), 2),
                        "daysHeld": int(h["days_held"] or 0),
                        "alertFlag": "stop_loss",
                        "alertDetail": f"[实时预警] 最新价 ¥{rt_price:.2f} 已跌破硬止损位 ¥{stop_p:.2f}（{rt_ret:+.2f}%），请严格执行止损",
                    }
                )
            elif (not already_partial) and ma20 > 0 and bias_ma20 > overheat_bias:
                take_profit_alerts.append(
                    {
                        "ledgerId": int(h["ledger_id"]),
                        "tsCode": code,
                        "stockName": str(h["stock_name"]),
                        "entryDate": str(h["entry_date"]),
                        "exitDate": str(rt["quoteTime"])[:10],
                        "isToday": True,
                        "isLiveIntraday": True,
                        "isPersonal": False,
                        "entryPrice": round(entry_price, 2),
                        "currentPrice": round(rt_price, 2),
                        "currentReturn": rt_ret,
                        "alpha": round(float(h["alpha"] or 0.0), 2),
                        "daysHeld": int(h["days_held"] or 0),
                        "alertFlag": "take_profit",
                        "alertDetail": f"[实时预警] 最新价 ¥{rt_price:.2f} 偏离MA20达 +{bias_ma20 * 100.0:.1f}%，触发实时过热止盈，建议分批落袋 50%",
                    }
                )

        seen_alert_ids = {str(x["ledgerId"]) for x in take_profit_alerts + stop_loss_alerts}
        for a in alert_rows:
            if str(a["ledger_id"]) in seen_alert_ids:
                continue
            code = str(a["ts_code"])
            rt = rt_map.get(code)
            cur_p = float(rt["price"]) if (rt and float(rt.get("price", 0)) > 0) else float(a["current_price"] or 0.0)
            trigger_date = str(a["exit_date"] or a["last_tracked_date"] or a["entry_date"])
            item = {
                "ledgerId": int(a["ledger_id"]),
                "tsCode": code,
                "stockName": str(a["stock_name"]),
                "entryDate": str(a["entry_date"]),
                "exitDate": trigger_date,
                "isToday": trigger_date == latest_date,
                "isLiveIntraday": False,
                "isPersonal": False,
                "entryPrice": round(float(a["entry_price"]), 2),
                "currentPrice": round(cur_p, 2),
                "currentReturn": round(float(a["current_return"] or 0.0), 2),
                "alpha": round(float(a["alpha"] or 0.0), 2),
                "daysHeld": int(a["days_held"] or 0),
                "alertFlag": str(a["alert_flag"]),
                "alertDetail": str(a["alert_detail"] or a["exit_reason"] or ""),
            }
            if str(a["alert_flag"]) == "take_profit":
                take_profit_alerts.append(item)
            elif str(a["alert_flag"]) == "stop_loss":
                stop_loss_alerts.append(item)

        # 3) 策略客观在途持仓简表
        active_holdings = []
        for h in holding_rows:
            code = str(h["ts_code"])
            rt = rt_map.get(code)
            ep = float(h["entry_price"])
            if rt and float(rt.get("price", 0)) > 0:
                cur_p = float(rt["price"])
                cur_ret = round((cur_p - ep) / ep * 100.0, 2) if ep > 0 else 0.0
                day_chg = float(rt["changePct"])
                is_rt = True
            else:
                cur_p = float(h["current_price"] or ep)
                cur_ret = round(float(h["current_return"] or 0.0), 2)
                day_chg = 0.0
                is_rt = False
            active_holdings.append(
                {
                    "ledgerId": int(h["ledger_id"]),
                    "tsCode": code,
                    "stockName": str(h["stock_name"]),
                    "entryDate": str(h["entry_date"]),
                    "entryPrice": round(ep, 2),
                    "currentPrice": round(cur_p, 2),
                    "changePct": round(day_chg, 2),
                    "isRealtime": is_rt,
                    "partialTakeProfit": bool(h["partial_take_profit"] or 0),
                    "stopLossPrice": round(float(h["stop_loss_price"]), 2),
                    "daysHeld": int(h["days_held"] or 0),
                    "currentReturn": cur_ret,
                    "alpha": round(float(h["alpha"] or 0.0), 2),
                    "mfe": round(float(h["mfe"] or 0.0), 2),
                    "mae": round(float(h["mae"] or 0.0), 2),
                }
            )

        data_sources = json.loads(mkt["data_health_json"]) if (mkt and mkt["data_health_json"]) else []
        any_rt_time = next((q.get("quoteTime") for q in rt_map.values() if q.get("quoteTime")), None)
        session_info = get_cn_market_session_info()

        total_amt_yi = round(float(mkt["total_market_amount"] or 0.0), 1) if mkt else 0.0
        avg_amt_yi = round(float(mkt["avg_market_amount_20d"] or 0.0), 1) if mkt else 0.0
        vol_ratio_20d = round(total_amt_yi / avg_amt_yi, 2) if avg_amt_yi > 0 else 1.0

        return {
            "meta": {
                "tradeDate": latest_date,
                "signalDate": signal_date,
                "isFallbackSignalDate": is_fallback_signal_date,
                "dataSourceMode": DATA_SOURCE_MODE,
                "universeCount": universe_count,
                "isRealtimeConnected": bool(rt_map),
                "quoteTime": any_rt_time or f"{latest_date} 15:00:00",
                "marketSession": session_info,
                "indices": {
                    "hs300": rt_map.get(HS300_CODE),
                    "csi1000": rt_map.get(CSI1000_CODE),
                    "shComp": rt_map.get(SH_COMP_CODE),
                    "szComp": rt_map.get(SZ_COMP_CODE),
                },
                "marketLight": str(mkt["market_light"]) if mkt else "yellow",
                "marketLabel": str(mkt["market_label"]) if mkt else "震荡市",
                "maxPositionPct": int(mkt["max_position_pct"]) if mkt else 30,
                "hs300AboveMa20": bool(mkt["hs300_above_ma20"]) if mkt else False,
                "csi1000AboveMa20": bool(mkt["csi1000_above_ma20"]) if mkt else False,
                "regimeDetail": {
                    "hs300BiasMa20": round(float(mkt["hs300_bias_ma20"] or 0.0), 2) if mkt else 0.0,
                    "csi1000BiasMa20": round(float(mkt["csi1000_bias_ma20"] or 0.0), 2) if mkt else 0.0,
                    "totalMarketAmountYi": total_amt_yi,
                    "avgMarketAmount20dYi": avg_amt_yi,
                    "amountRatio20d": vol_ratio_20d,
                    "history20d": [
                        {
                            "tradeDate": str(r["trade_date"]),
                            "light": str(r["market_light"]),
                            "label": str(r["market_label"]),
                            "maxPos": int(r["max_position_pct"]),
                            "totalAmtYi": round(float(r["total_market_amount"] or 0.0), 0),
                        }
                        for r in reversed(history_mkt)
                    ],
                },
                "activeVersionId": active_id,
                "activeVerifyStatus": active_verify,
                "dataSources": data_sources,
            },
            "focusStocks": focus_stocks,
            "allSCandidatesCount": len(sig_rows),
            "alerts": {
                "totalCount": len(take_profit_alerts) + len(stop_loss_alerts),
                "takeProfit": take_profit_alerts,
                "stopLoss": stop_loss_alerts,
            },
            "personalPositions": personal_positions,
            "activeHoldings": active_holdings,
        }


@app.get("/api/v09/realtime/quotes")
def get_realtime_quotes(
    codes: Optional[str] = Query(None, description="逗号分隔的 ts_code 列表"),
    force: bool = Query(True, description="是否绕过缓存强制拉取最新价"),
) -> Dict[str, Any]:
    """轻量盘中实时报价快照接口（供前端局部无闪屏刷新使用）。"""
    with db_session() as conn:
        if codes:
            target_codes = [normalize_ts_code(c) for c in codes.split(",") if c.strip()]
        else:
            latest_date = _get_latest_trade_date(conn)
            vers = _get_active_and_shadow(conn)
            active_id = str(vers["active"]["version_id"]) if vers["active"] else "trend_v0.9_main"
            target_codes = [HS300_CODE, CSI1000_CODE, SH_COMP_CODE, SZ_COMP_CODE]
            if latest_date:
                sig_d = latest_date
                cnt = conn.execute(
                    "SELECT COUNT(*) AS c FROM focus_signals WHERE trade_date = ? AND version_id = ?",
                    (latest_date, active_id),
                ).fetchone()["c"]
                if cnt == 0:
                    last_r = conn.execute(
                        "SELECT MAX(trade_date) AS d FROM focus_signals WHERE version_id = ?",
                        (active_id,),
                    ).fetchone()
                    if last_r and last_r["d"]:
                        sig_d = str(last_r["d"])
                for r in conn.execute(
                    "SELECT ts_code FROM focus_signals WHERE trade_date = ? AND version_id = ?",
                    (sig_d, active_id),
                ).fetchall():
                    target_codes.append(str(r["ts_code"]))
            for r in conn.execute(
                "SELECT ts_code FROM signal_tracking_ledger WHERE version_id = ? AND status = 'holding'",
                (active_id,),
            ).fetchall():
                target_codes.append(str(r["ts_code"]))
            for r in conn.execute(
                "SELECT ts_code FROM personal_positions WHERE status = 'holding'"
            ).fetchall():
                target_codes.append(str(r["ts_code"]))

    quotes = _safe_fetch_realtime(target_codes, force=force)
    quote_time = next((q.get("quoteTime") for q in quotes.values() if q.get("quoteTime")), None)
    return {
        "ok": bool(quotes),
        "isLive": bool(quotes),
        "marketSession": get_cn_market_session_info(),
        "quoteTime": quote_time or dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(quotes),
        "quotes": quotes,
    }


@app.post("/api/v09/sync/real")
def sync_real_market_data(refresh_meta: bool = Query(False)) -> Dict[str, Any]:
    """一键断点增量补齐所有缺失交易日的实盘前复权日线并逐日跑通 5 步流水线。"""
    try:
        res = sync_incremental_missing_days(
            lookback_days=25,
            refresh_meta=refresh_meta,
            verbose=False,
        )
        dates_str = "、".join(res["syncedDates"]) if res["syncedDates"] else "-"
        return {
            **res,
            "message": f"已断点同步 {res['daysCount']} 个交易日（{dates_str}，共 {res['syncedRows']} 只标的）并完成策略扫描",
        }
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"实盘日线同步失败：{exc}")


@app.get("/api/v09/candidates")
def get_candidates() -> Dict[str, Any]:
    with db_session() as conn:
        latest_date = _get_latest_trade_date(conn)
        vers = _get_active_and_shadow(conn)
        active = vers["active"]
        if not latest_date or not active:
            return {"tradeDate": latest_date, "total": 0, "candidates": []}

        active_id = str(active["version_id"])
        active_verify = str(active["verify_status"])
        sig_rows = conn.execute(
            """
            SELECT * FROM focus_signals
            WHERE trade_date = ? AND version_id = ?
            ORDER BY rank_in_day ASC
            """,
            (latest_date, active_id),
        ).fetchall()
        signal_date = latest_date
        if not sig_rows:
            last_row = conn.execute(
                "SELECT MAX(trade_date) AS d FROM focus_signals WHERE version_id = ? AND trade_date < ?",
                (active_id, latest_date),
            ).fetchone()
            if last_row and last_row["d"]:
                signal_date = str(last_row["d"])
                sig_rows = conn.execute(
                    """
                    SELECT * FROM focus_signals
                    WHERE trade_date = ? AND version_id = ?
                    ORDER BY rank_in_day ASC
                    """,
                    (signal_date, active_id),
                ).fetchall()

        rt_map = _safe_fetch_realtime([str(r["ts_code"]) for r in sig_rows], force=False)
        bar_rows = conn.execute(
            "SELECT * FROM daily_bars WHERE trade_date = ?", (latest_date,)
        ).fetchall()
        bar_map = {str(r["ts_code"]): r for r in bar_rows}

        pos_codes = {
            str(r["ts_code"])
            for r in conn.execute("SELECT ts_code FROM personal_positions WHERE status = 'holding'").fetchall()
        }

        candidates = [
            _format_signal_row(
                r,
                bar_map.get(str(r["ts_code"])),
                pos_codes,
                active_verify,
                rt_quote=rt_map.get(str(r["ts_code"])),
            )
            for r in sig_rows
        ]
        return {
            "tradeDate": signal_date,
            "versionId": active_id,
            "total": len(candidates),
            "candidates": candidates,
        }


# ========== 个人实盘持仓管理接口（与客观算法台账彻底隔离） ==========
@app.post("/api/v09/tracking/add")
def add_tracking(payload: TrackingAddRequest) -> Dict[str, Any]:
    """将某只焦点股加入『个人实盘持仓风控』列表（不污染策略体检室的客观算法台账）。"""
    with db_session() as conn:
        sig = conn.execute(
            "SELECT * FROM focus_signals WHERE signal_id = ?", (payload.signal_id,)
        ).fetchone()
        if not sig:
            raise HTTPException(status_code=404, detail=f"未找到 signal_id={payload.signal_id}")

        code = str(sig["ts_code"])
        existing = conn.execute(
            "SELECT position_id FROM personal_positions WHERE ts_code = ? AND status = 'holding'",
            (code,),
        ).fetchone()
        if existing:
            return {
                "ok": True,
                "alreadyTracked": True,
                "positionId": int(existing["position_id"]),
                "message": f"{sig['stock_name']} 已在您的个人实盘持仓中",
            }

        rt_map = _safe_fetch_realtime([code], force=False)
        rt = rt_map.get(code)
        if payload.cost_price and payload.cost_price > 0:
            cost_p = round(float(payload.cost_price), 2)
        elif rt and float(rt.get("price", 0)) > 0:
            cost_p = round(float(rt["price"]), 2)
        else:
            bar = conn.execute(
                "SELECT close FROM daily_bars WHERE ts_code = ? ORDER BY trade_date DESC LIMIT 1",
                (code,),
            ).fetchone()
            cost_p = round(float(bar["close"]), 2) if bar else round(float(sig["ref_buy_high"]), 2)

        stop_p = (
            round(float(payload.stop_loss_price), 2)
            if payload.stop_loss_price and payload.stop_loss_price > 0
            else round(float(sig["stop_loss_price"]), 2)
        )
        buy_date = dt.date.today().isoformat()

        cur = conn.execute(
            """
            INSERT INTO personal_positions (
                ts_code, stock_name, signal_id, buy_date, cost_price,
                shares, stop_loss_price, status, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'holding', ?)
            """,
            (
                code,
                str(sig["stock_name"]),
                int(sig["signal_id"]),
                buy_date,
                cost_p,
                int(payload.shares),
                stop_p,
                payload.notes or f"源自焦点股({sig['trade_date']})",
            ),
        )
        return {
            "ok": True,
            "alreadyTracked": False,
            "positionId": int(cur.lastrowid),
            "message": f"已将 {sig['stock_name']}({code}) 按成本 ¥{cost_p:.2f} 加入个人持仓风控",
        }


@app.post("/api/v09/positions/add")
def create_personal_position(payload: PersonalPositionCreateRequest) -> Dict[str, Any]:
    """手动录入任意 A 股个人持仓，同时自动加入自定义监控池。"""
    code = normalize_ts_code(payload.ts_code)
    if "." not in code or len(code) != 9:
        raise HTTPException(status_code=400, detail="请输入正确的 6 位 A 股代码（如 300394 或 600519.SH）")

    rt_map = _safe_fetch_realtime([code], force=True)
    rt = rt_map.get(code)
    name = (
        payload.stock_name.strip()
        if (payload.stock_name and payload.stock_name.strip())
        else (str(rt["stockName"]) if rt else code)
    )
    cost_p = (
        round(float(payload.cost_price), 2)
        if (payload.cost_price and payload.cost_price > 0)
        else (round(float(rt["price"]), 2) if (rt and float(rt.get("price", 0)) > 0) else 0.0)
    )
    if cost_p <= 0:
        raise HTTPException(status_code=400, detail="未能自动获取到现价，请手动填写买入成本价")

    stop_p = (
        round(float(payload.stop_loss_price), 2)
        if (payload.stop_loss_price and payload.stop_loss_price > 0)
        else round(cost_p * 0.93, 2)
    )
    buy_date = payload.buy_date or dt.date.today().isoformat()

    with db_session() as conn:
        cur = conn.execute(
            """
            INSERT INTO personal_positions (
                ts_code, stock_name, buy_date, cost_price, shares,
                stop_loss_price, status, notes
            ) VALUES (?, ?, ?, ?, ?, ?, 'holding', ?)
            """,
            (code, name, buy_date, cost_p, int(payload.shares), stop_p, payload.notes),
        )
        conn.execute(
            "INSERT OR IGNORE INTO user_watchlist (ts_code, stock_name, industry) VALUES (?, ?, '自选持仓')",
            (code, name),
        )
        pos_id = int(cur.lastrowid)

    return {
        "ok": True,
        "positionId": pos_id,
        "message": f"已录入个人持仓 {name}({code})，成本 ¥{cost_p:.2f}，止损 ¥{stop_p:.2f}",
    }


@app.patch("/api/v09/positions/{position_id}")
def update_personal_position(position_id: int, payload: PersonalPositionUpdateRequest) -> Dict[str, Any]:
    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM personal_positions WHERE position_id = ?", (position_id,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="未找到该个人持仓记录")

        cost_p = round(float(payload.cost_price), 2) if payload.cost_price is not None else float(row["cost_price"])
        shares = int(payload.shares) if payload.shares is not None else int(row["shares"])
        stop_p = (
            round(float(payload.stop_loss_price), 2)
            if payload.stop_loss_price is not None
            else float(row["stop_loss_price"])
        )
        notes = payload.notes if payload.notes is not None else str(row["notes"] or "")

        conn.execute(
            """
            UPDATE personal_positions
            SET cost_price = ?, shares = ?, stop_loss_price = ?, notes = ?, updated_at = CURRENT_TIMESTAMP
            WHERE position_id = ?
            """,
            (cost_p, shares, stop_p, notes, position_id),
        )
    return {"ok": True, "message": "已更新个人持仓成本与止损线"}


@app.post("/api/v09/positions/{position_id}/close")
def close_personal_position(position_id: int, payload: PersonalPositionCloseRequest) -> Dict[str, Any]:
    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM personal_positions WHERE position_id = ?", (position_id,)
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="未找到该个人持仓记录")

        code = str(row["ts_code"])
        cost_p = float(row["cost_price"])
        if payload.sell_price and payload.sell_price > 0:
            sell_p = round(float(payload.sell_price), 2)
        else:
            rt = _safe_fetch_realtime([code], force=False).get(code)
            sell_p = round(float(rt["price"]), 2) if (rt and float(rt.get("price", 0)) > 0) else cost_p

        pnl_pct = round((sell_p - cost_p) / cost_p * 100.0, 2) if cost_p > 0 else 0.0
        sell_date = dt.date.today().isoformat()
        notes = payload.notes if payload.notes is not None else str(row["notes"] or "")

        conn.execute(
            """
            UPDATE personal_positions
            SET status = 'closed', sell_date = ?, sell_price = ?,
                realized_pnl_pct = ?, notes = ?, updated_at = CURRENT_TIMESTAMP
            WHERE position_id = ?
            """,
            (sell_date, sell_p, pnl_pct, notes, position_id),
        )
    return {
        "ok": True,
        "realizedPnlPct": pnl_pct,
        "message": f"已平仓 {row['stock_name']}，卖出价 ¥{sell_p:.2f}（实现收益 {pnl_pct:+.2f}%）",
    }


@app.delete("/api/v09/positions/{position_id}")
def delete_personal_position(position_id: int) -> Dict[str, Any]:
    with db_session() as conn:
        cur = conn.execute("DELETE FROM personal_positions WHERE position_id = ?", (position_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="未找到该持仓记录")
    return {"ok": True, "message": "已移除该持仓记录"}


@app.post("/api/v09/watchlist/add")
def add_to_watchlist(payload: WatchlistAddRequest) -> Dict[str, Any]:
    """将任意 A 股加入自定义监控池，并立即补拉其前复权 K 线入库。"""
    code = normalize_ts_code(payload.ts_code)
    if "." not in code or len(code) != 9:
        raise HTTPException(status_code=400, detail="请输入 6 位 A 股代码（如 300394 或 600519.SH）")

    adapter = get_market_data_adapter("live")
    name = payload.stock_name.strip() if (payload.stock_name and payload.stock_name.strip()) else code
    saved_bars = 0
    try:
        rows = adapter._fetch_single_kline(code, name, payload.industry, False, 165)
        if rows:
            name = rows[-1]["stock_name"]
            with db_session() as conn:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO daily_bars (
                        ts_code, stock_name, trade_date, open, high, low, close, pre_close,
                        volume, amount, limit_up, is_st, list_days, has_risk_event,
                        unlock_ratio_30d, is_index, industry
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            r["ts_code"], r["stock_name"], r["trade_date"], r["open"], r["high"],
                            r["low"], r["close"], r["pre_close"], r["volume"], r["amount"],
                            r["limit_up"], r["is_st"], r["list_days"], r["has_risk_event"],
                            r["unlock_ratio_30d"], r["is_index"], r["industry"],
                        )
                        for r in rows
                    ],
                )
            saved_bars = len(rows)
    except Exception:
        pass

    with db_session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO user_watchlist (ts_code, stock_name, industry) VALUES (?, ?, ?)",
            (code, name, payload.industry),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO stock_risk_metadata (ts_code, stock_name, industry, is_st, has_risk_event, unlock_ratio_30d)
            VALUES (?, ?, ?, ?, 0, 0.0)
            """,
            (code, name, payload.industry, 1 if "ST" in name.upper() else 0),
        )
    return {
        "ok": True,
        "tsCode": code,
        "stockName": name,
        "savedBars": saved_bars,
        "message": f"已将 {name}({code}) 加入监控池并同步 {saved_bars} 根前复权日线",
    }


# ========== 策略体检室、影子策略创建与 CSV 导出 ==========
@app.get("/api/v09/strategy-lab")
def get_strategy_lab() -> Dict[str, Any]:
    with db_session() as conn:
        vers = _get_active_and_shadow(conn)
        active_card = _format_strategy_card(conn, vers["active"])
        shadow_card = _format_strategy_card(conn, vers["shadow"])

        if not active_card:
            raise HTTPException(status_code=500, detail="未找到 active 主策略")

        if shadow_card:
            can_promote = (
                shadow_card["settledSamples"] >= VERIFY_THRESHOLDS["min_settled_samples"]
                and shadow_card["avgAlpha20d"] > active_card["avgAlpha20d"]
                and shadow_card["maxDrawdown"] <= active_card["maxDrawdown"]
            )
            shadow_card["canPromote"] = can_promote

        active_id = active_card["versionId"]
        shadow_id = shadow_card["versionId"] if shadow_card else None

        equity_curve = _build_equity_curve(conn, active_id, shadow_id)

        diag_row = conn.execute(
            """
            SELECT * FROM strategy_attribution_reports
            WHERE version_id = ?
            ORDER BY report_date DESC, report_id DESC LIMIT 1
            """,
            (active_id,),
        ).fetchone()
        diagnosis = (
            {
                "versionId": str(diag_row["version_id"]),
                "reportDate": str(diag_row["report_date"]),
                "settledSamples": int(diag_row["settled_samples"] or 0),
                "medianMfe": round(float(diag_row["median_mfe"] or 0.0), 2),
                "medianMae": round(float(diag_row["median_mae"] or 0.0), 2),
                "stopLossRate": round(float(diag_row["stop_loss_rate"] or 0.0), 1),
                "washoutRate": round(float(diag_row["washout_rate"] or 0.0), 1),
                "diagnosisCode": str(diag_row["diagnosis_code"]),
                "summaryText": str(diag_row["summary_text"] or ""),
                "suggestionText": str(diag_row["suggestion_text"] or ""),
            }
            if diag_row
            else None
        )

        ledger_rows = conn.execute(
            """
            SELECT * FROM signal_tracking_ledger
            WHERE version_id = ?
            ORDER BY entry_date DESC, ledger_id DESC
            """,
            (active_id,),
        ).fetchall()
        ledger_history = [
            {
                "ledgerId": int(r["ledger_id"]),
                "signalId": int(r["signal_id"]),
                "versionId": str(r["version_id"]),
                "tsCode": str(r["ts_code"]),
                "stockName": str(r["stock_name"]),
                "entryDate": str(r["entry_date"]),
                "entryPrice": round(float(r["entry_price"]), 2),
                "stopLossPrice": round(float(r["stop_loss_price"]), 2),
                "daysHeld": int(r["days_held"] or 0),
                "currentPrice": round(float(r["current_price"] or r["entry_price"]), 2),
                "partialTakeProfit": bool(r["partial_take_profit"] or 0),
                "costDeductedPct": round(float(r["cost_deducted_pct"] or 0.0), 2),
                "currentReturn": round(float(r["current_return"] or 0.0), 2),
                "benchReturn": round(float(r["bench_return"] or 0.0), 2),
                "alpha": round(float(r["alpha"] or 0.0), 2),
                "mfe": round(float(r["mfe"] or 0.0), 2),
                "mae": round(float(r["mae"] or 0.0), 2),
                "status": str(r["status"]),
                "alertFlag": str(r["alert_flag"]) if r["alert_flag"] else None,
                "exitDate": str(r["exit_date"]) if r["exit_date"] else None,
                "exitReason": str(r["exit_reason"]) if r["exit_reason"] else "",
                "postStopRebound": round(float(r["post_stop_rebound"]), 2)
                if r["post_stop_rebound"] is not None
                else None,
            }
            for r in ledger_rows
        ]

        return {
            "activeVersion": active_card,
            "shadowVersion": shadow_card,
            "equityCurve": equity_curve,
            "diagnosis": diagnosis,
            "ledgerHistory": ledger_history,
        }


@app.post("/api/v09/strategy/shadow/create")
def create_shadow_strategy(payload: ShadowCreateRequest) -> Dict[str, Any]:
    """
    创建新的影子策略（支持按最新归因诊断建议自动预设参数或自定义参数），
    并基于本地近 45 日真实行情自动完成历史回放赛马计算。
    """
    with db_session() as conn:
        active = conn.execute(
            "SELECT * FROM strategy_versions WHERE role = 'active' ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        if not active:
            raise HTTPException(status_code=500, detail="未找到 active 主策略")

        base_params = json.loads(active["params_json"])
        new_params = dict(base_params)

        if payload.from_diagnosis:
            diag = conn.execute(
                """
                SELECT diagnosis_code FROM strategy_attribution_reports
                WHERE version_id = ? ORDER BY report_date DESC, report_id DESC LIMIT 1
                """,
                (str(active["version_id"]),),
            ).fetchone()
            code = str(diag["diagnosis_code"]) if diag else "HEALTHY"
            if code == "TIMING_LOOSE":
                new_params["pullback_bias_max"] = 0.022
                new_params["pullback_vol_ratio_max"] = 0.68
                new_params["rps_min"] = min(92.0, float(base_params.get("rps_min", 85.0)) + 2.0)
                auto_name = "影子变体（归因优化：收严买点）"
            elif code == "STOP_TIGHT":
                new_params["stop_loss_pct"] = 0.085
                new_params["ma20_stop_factor"] = 0.96
                auto_name = "影子变体（归因优化：防洗盘宽止损）"
            elif code == "EXIT_SLOW":
                new_params["overheat_bias"] = 0.14
                new_params["trailing_stop_pct"] = 0.065
                auto_name = "影子变体（归因优化：紧止盈锁利）"
            elif code == "FACTOR_WEAK":
                new_params["rps_min"] = 90.0
                new_params["min_score"] = 84.0
                auto_name = "影子变体（归因优化：强化RPS因子）"
            else:
                new_params["overheat_bias"] = 0.15
                new_params["stop_loss_pct"] = 0.08
                auto_name = "影子变体（稳健探索版）"
            new_params["name"] = payload.name.strip() if (payload.name and payload.name.strip()) else auto_name
        else:
            new_params["rps_min"] = payload.rps_min
            new_params["min_score"] = payload.min_score
            new_params["stop_loss_pct"] = payload.stop_loss_pct
            new_params["overheat_bias"] = payload.overheat_bias
            new_params["pullback_bias_max"] = payload.pullback_bias_max
            new_params["partial_take_profit_ratio"] = payload.partial_take_profit_ratio
            new_params["trailing_stop_pct"] = payload.trailing_stop_pct
            new_params["name"] = (
                payload.name.strip()
                if (payload.name and payload.name.strip())
                else f"自定义影子策略(止损{int(payload.stop_loss_pct*100)}%/过热{int(payload.overheat_bias*100)}%)"
            )

        ver_id = f"trend_v0.9_sh_{int(time.time()) % 100000}"
        # 归档旧影子策略
        conn.execute("UPDATE strategy_versions SET role = 'archived' WHERE role = 'shadow'")
        conn.execute(
            """
            INSERT INTO strategy_versions (version_id, role, verify_status, params_json)
            VALUES (?, 'shadow', 'pending', ?)
            """,
            (ver_id, json.dumps(new_params, ensure_ascii=False)),
        )

        # 获取近 45 个已回放的交易日列表，仅针对新影子策略做轻量补算
        date_rows = conn.execute(
            "SELECT trade_date FROM daily_market_status ORDER BY trade_date DESC LIMIT 45"
        ).fetchall()
        replay_dates = list(reversed([str(r["trade_date"]) for r in date_rows]))

    # 逐日跑新影子策略的扫描、台账（老策略严格幂等跳过）与结算评估
    for d in replay_dates:
        run_ledger_track(d)
        run_trend_scan(d)
    if replay_dates:
        run_eval_and_diagnose(replay_dates[-1])

    with db_session() as conn:
        row = conn.execute("SELECT * FROM strategy_versions WHERE version_id = ?", (ver_id,)).fetchone()
        card = _format_strategy_card(conn, row)

    return {
        "ok": True,
        "shadowVersion": card,
        "message": f"已创建影子策略 [{new_params['name']}] 并完成近 {len(replay_dates)} 日历史回放赛马",
    }


@app.post("/api/v09/strategy/promote")
def promote_strategy(payload: StrategyPromoteRequest) -> Dict[str, Any]:
    with db_session() as conn:
        shadow = conn.execute(
            "SELECT * FROM strategy_versions WHERE version_id = ? AND role = 'shadow'",
            (payload.shadow_version_id,),
        ).fetchone()
        if not shadow:
            raise HTTPException(
                status_code=404,
                detail=f"未找到可晋升的影子策略: {payload.shadow_version_id}",
            )

        now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute("UPDATE strategy_versions SET role = 'archived' WHERE role = 'active'")
        conn.execute(
            """
            UPDATE strategy_versions
            SET role = 'active',
                verify_status = 'verified',
                frozen_at = COALESCE(frozen_at, ?)
            WHERE version_id = ?
            """,
            (now_str, payload.shadow_version_id),
        )
        new_active = conn.execute(
            "SELECT * FROM strategy_versions WHERE version_id = ?",
            (payload.shadow_version_id,),
        ).fetchone()
        return {
            "ok": True,
            "message": f"已将影子策略 {payload.shadow_version_id} 切换并固化为主策略",
            "activeVersion": _format_strategy_card(conn, new_active),
        }


@app.get("/api/v09/ledger/export.csv")
def export_ledger_csv(status: str = Query("all")) -> StreamingResponse:
    """导出主策略全周期跟踪台账明细 CSV（带 UTF-8 BOM，Excel 直接打开不乱码）。"""
    with db_session() as conn:
        active = conn.execute(
            "SELECT version_id FROM strategy_versions WHERE role = 'active' ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        ver_id = str(active["version_id"]) if active else "trend_v0.9_main"
        if status and status != "all":
            rows = conn.execute(
                """
                SELECT * FROM signal_tracking_ledger
                WHERE version_id = ? AND status = ?
                ORDER BY entry_date DESC, ledger_id DESC
                """,
                (ver_id, status),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM signal_tracking_ledger
                WHERE version_id = ?
                ORDER BY entry_date DESC, ledger_id DESC
                """,
                (ver_id,),
            ).fetchall()

    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(
        [
            "策略版本", "代码", "名称", "入场日", "入场价(元)", "硬止损(元)",
            "现价/结算价(元)", "持有天数", "综合净收益(%)", "沪深300同期(%)",
            "超额Alpha(%)", "最大浮盈MFE(%)", "最大浮亏MAE(%)", "交易成本(%)",
            "状态", "退出日", "退出原因", "止损后10日反抽(%)",
        ]
    )
    for r in rows:
        writer.writerow(
            [
                r["version_id"], r["ts_code"], r["stock_name"], r["entry_date"],
                r["entry_price"], r["stop_loss_price"], r["current_price"], r["days_held"],
                r["current_return"], r["bench_return"], r["alpha"], r["mfe"], r["mae"],
                r["cost_deducted_pct"] or 0.0, r["status"], r["exit_date"] or "",
                r["exit_reason"] or "", r["post_stop_rebound"] if r["post_stop_rebound"] is not None else "",
            ]
        )

    filename = f"a_share_ledger_{ver_id}_{dt.date.today().isoformat()}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/v09/stock/{ts_code}/kline")
def get_stock_kline(ts_code: str, limit: int = 60) -> Dict[str, Any]:
    """供全站所有标的（焦点股/警报股/个人持仓/台账行）弹窗渲染增强日K线 + 成交量 + MA10/20/60 + 成本/止损标线。"""
    code = normalize_ts_code(ts_code)
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT trade_date, stock_name, industry, open, high, low, close, volume, amount
            FROM daily_bars
            WHERE ts_code = ?
            ORDER BY trade_date DESC LIMIT ?
            """,
            (code, max(20, min(limit, 120)) + 60),
        ).fetchall()

        # 若本地尚未收录（如刚手工添加的自选股），现场实时拉取一次
        if not rows and DATA_SOURCE_MODE == "live":
            try:
                adapter = get_market_data_adapter("live")
                fetched = adapter._fetch_single_kline(code, code, "自选监控", False, 120)
                if fetched:
                    rows = list(reversed(fetched))
            except Exception:
                pass

        if not rows:
            raise HTTPException(status_code=404, detail=f"未找到标的 {code} 行情")

        asc = list(reversed(rows))
        closes = [float(r["close"]) for r in asc]
        amts_yi = [round(float(r["amount"]) / 1e8, 2) for r in asc]
        ma10_full: List[Optional[float]] = []
        ma20_full: List[Optional[float]] = []
        ma60_full: List[Optional[float]] = []
        vol_ma20_full: List[Optional[float]] = []
        for i in range(len(asc)):
            ma10_full.append(round(sum(closes[i - 9 : i + 1]) / 10.0, 2) if i >= 9 else None)
            ma20_full.append(round(sum(closes[i - 19 : i + 1]) / 20.0, 2) if i >= 19 else None)
            ma60_full.append(round(sum(closes[i - 59 : i + 1]) / 60.0, 2) if i >= 59 else None)
            vol_ma20_full.append(round(sum(amts_yi[i - 19 : i + 1]) / 20.0, 2) if i >= 19 else None)

        view_rows = asc[-limit:]
        view_ma10 = ma10_full[-limit:]
        view_ma20 = ma20_full[-limit:]
        view_ma60 = ma60_full[-limit:]
        view_vols = amts_yi[-limit:]
        view_vol_ma20 = vol_ma20_full[-limit:]

        sig = conn.execute(
            "SELECT * FROM focus_signals WHERE ts_code = ? ORDER BY trade_date DESC, signal_id DESC LIMIT 1",
            (code,),
        ).fetchone()
        pos = conn.execute(
            "SELECT cost_price, stop_loss_price, buy_date FROM personal_positions WHERE ts_code = ? AND status = 'holding' ORDER BY position_id DESC LIMIT 1",
            (code,),
        ).fetchone()
        if not pos:
            pos = conn.execute(
                "SELECT entry_price AS cost_price, stop_loss_price, entry_date AS buy_date FROM signal_tracking_ledger WHERE ts_code = ? AND status = 'holding' ORDER BY ledger_id DESC LIMIT 1",
                (code,),
            ).fetchone()

        return {
            "tsCode": code,
            "stockName": str(view_rows[-1]["stock_name"]),
            "industry": str(view_rows[-1]["industry"] or ""),
            "dates": [str(r["trade_date"]) for r in view_rows],
            "ohlc": [
                [
                    round(float(r["open"]), 2),
                    round(float(r["close"]), 2),
                    round(float(r["low"]), 2),
                    round(float(r["high"]), 2),
                ]
                for r in view_rows
            ],
            "volumes": view_vols,
            "volMa20": view_vol_ma20,
            "ma10": view_ma10,
            "ma20": view_ma20,
            "ma60": view_ma60,
            "holding": {
                "costPrice": round(float(pos["cost_price"]), 2),
                "stopLossPrice": round(float(pos["stop_loss_price"]), 2),
                "buyDate": str(pos["buy_date"]),
            }
            if pos
            else None,
            "signal": {
                "refBuyLow": round(float(sig["ref_buy_low"]), 2),
                "refBuyHigh": round(float(sig["ref_buy_high"]), 2),
                "stopLossPrice": round(float(sig["stop_loss_price"]), 2),
                "stopLossPct": round(float(sig["stop_loss_pct"]), 2),
                "refBoxLow": round(float(sig["ref_box_low"]), 2) if sig["ref_box_low"] is not None else None,
                "refBoxHigh": round(float(sig["ref_box_high"]), 2) if sig["ref_box_high"] is not None else None,
                "entryType": str(sig["entry_type"]),
                "score": round(float(sig["score"]), 1),
                "reasons": json.loads(sig["reasons_json"]) if sig["reasons_json"] else [],
            }
            if sig
            else None,
        }


# 挂载纯静态前端页面目录（放在所有 API 路由之后）
if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
