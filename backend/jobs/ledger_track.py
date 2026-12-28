from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from backend.config import HS300_CODE, ROUND_TRIP_COST_PCT
from backend.db import db_session


def _get_prev_trade_date(conn: sqlite3.Connection, trade_date: str) -> Optional[str]:
    row = conn.execute(
        """
        SELECT DISTINCT trade_date FROM daily_bars
        WHERE trade_date < ?
        ORDER BY trade_date DESC LIMIT 1
        """,
        (trade_date,),
    ).fetchone()
    return str(row["trade_date"]) if row else None


def _get_stock_ma20_series(
    conn: sqlite3.Connection, ts_code: str, trade_date: str, limit: int = 25
) -> List[Tuple[str, float, float]]:
    """返回降序 [(trade_date, close, ma20)]，至少需要 20 日计算有效 MA20。"""
    rows = conn.execute(
        """
        SELECT trade_date, close FROM daily_bars
        WHERE ts_code = ? AND trade_date <= ?
        ORDER BY trade_date DESC LIMIT ?
        """,
        (ts_code, trade_date, limit + 20),
    ).fetchall()
    if len(rows) < 20:
        return []
    asc = list(reversed([(str(r["trade_date"]), float(r["close"])) for r in rows]))
    res: List[Tuple[str, float, float]] = []
    closes = [x[1] for x in asc]
    for i in range(19, len(asc)):
        ma20 = sum(closes[i - 19 : i + 1]) / 20.0
        res.append((asc[i][0], closes[i], ma20))
    res.reverse()
    return res[:limit]


def _get_trading_days_between(conn: sqlite3.Connection, start_date: str, end_date: str) -> int:
    row = conn.execute(
        """
        SELECT COUNT(DISTINCT trade_date) AS cnt
        FROM daily_bars
        WHERE is_index = 1 AND trade_date > ? AND trade_date <= ?
        """,
        (start_date, end_date),
    ).fetchone()
    return int(row["cnt"]) if row else 0


def run_ledger_track(trade_date: str) -> Dict[str, Any]:
    """
    [17:35] 每日策略客观台账跟踪（严格同日幂等）：
    1. 将前一日焦点股(is_top5=1)按今日(T+1)开盘价入场（跳过一字涨停无法成交标的）
    2. 对 last_tracked_date < trade_date 的在途持仓执行指标更新、分批过热止盈 + 移动追踪止盈、硬止损与 T+20 到期结算（扣除双边交易摩擦成本）
    3. 持续追踪止损后10个交易日内的最大反涨幅度(post_stop_rebound)用于洗盘率归因
    """
    new_entries = 0
    updated_count = 0
    alerts_triggered = 0

    with db_session() as conn:
        ver_rows = conn.execute("SELECT version_id, params_json FROM strategy_versions").fetchall()
        ver_params: Dict[str, Dict[str, Any]] = {
            str(r["version_id"]): json.loads(r["params_json"]) for r in ver_rows
        }

        bar_rows = conn.execute(
            "SELECT * FROM daily_bars WHERE trade_date = ?",
            (trade_date,),
        ).fetchall()
        bars_today: Dict[str, sqlite3.Row] = {str(r["ts_code"]): r for r in bar_rows}
        hs300_today_row = bars_today.get(HS300_CODE)
        if not hs300_today_row:
            return {"trade_date": trade_date, "new_entries": 0, "updated": 0, "alerts": 0}
        hs300_today_close = float(hs300_today_row["close"])

        # --- Step 1: 前一交易日焦点股 T+1 开盘入场 ---
        prev_date = _get_prev_trade_date(conn, trade_date)
        if prev_date:
            prev_signals = conn.execute(
                """
                SELECT * FROM focus_signals
                WHERE trade_date = ? AND is_top5 = 1
                ORDER BY version_id, rank_in_day ASC
                """,
                (prev_date,),
            ).fetchall()

            for sig in prev_signals:
                sig_id = int(sig["signal_id"])
                ver_id = str(sig["version_id"])
                ts_code = str(sig["ts_code"])

                exists = conn.execute(
                    "SELECT 1 FROM signal_tracking_ledger WHERE signal_id = ?",
                    (sig_id,),
                ).fetchone()
                if exists:
                    continue

                holding_same = conn.execute(
                    """
                    SELECT 1 FROM signal_tracking_ledger
                    WHERE version_id = ? AND ts_code = ? AND status = 'holding'
                    """,
                    (ver_id, ts_code),
                ).fetchone()
                if holding_same:
                    continue

                bar = bars_today.get(ts_code)
                if not bar:
                    continue

                open_p = float(bar["open"])
                high_p = float(bar["high"])
                limit_up = float(bar["limit_up"])
                # 一字涨停无法成交，跳过不计入台账
                if open_p >= limit_up * 0.999 and abs(open_p - high_p) <= 0.01:
                    continue

                params = ver_params.get(ver_id, {})
                stop_pct = float(params.get("stop_loss_pct", 0.07))
                stop_loss_price = round(max(float(sig["stop_loss_price"]), open_p * (1.0 - stop_pct)), 2)

                conn.execute(
                    """
                    INSERT INTO signal_tracking_ledger (
                        signal_id, version_id, ts_code, stock_name,
                        entry_date, entry_price, stop_loss_price,
                        days_held, last_tracked_date, current_price, peak_price, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?, 'holding')
                    """,
                    (
                        sig_id,
                        ver_id,
                        ts_code,
                        str(sig["stock_name"]),
                        trade_date,
                        open_p,
                        stop_loss_price,
                        open_p,
                        open_p,
                    ),
                )
                new_entries += 1

        # --- Step 2: 更新所有 holding 记录并扫描止损 / 分批过热止盈 / 移动止盈 / 到期结算 ---
        holdings = conn.execute(
            "SELECT * FROM signal_tracking_ledger WHERE status = 'holding'"
        ).fetchall()

        for row in holdings:
            ledger_id = int(row["ledger_id"])
            last_tracked = str(row["last_tracked_date"]) if row["last_tracked_date"] else None
            # 严格幂等防护：同一交易日已结算更新过的行直接跳过，防止 days_held 重复累加
            if last_tracked is not None and last_tracked >= trade_date:
                continue

            ver_id = str(row["version_id"])
            ts_code = str(row["ts_code"])
            entry_date = str(row["entry_date"])
            entry_price = float(row["entry_price"])
            stop_loss_price = float(row["stop_loss_price"])
            already_partial = bool(row["partial_take_profit"] or 0)
            prev_realized = float(row["realized_return"] or 0.0)
            prev_peak = float(row["peak_price"] or entry_price)

            bar = bars_today.get(ts_code)
            if not bar:
                continue

            close_p = float(bar["close"])
            high_p = float(bar["high"])
            low_p = float(bar["low"])
            peak_price = round(max(prev_peak, high_p, close_p), 2)

            params = ver_params.get(ver_id, {})
            overheat_bias = float(params.get("overheat_bias", 0.18))
            partial_ratio = float(params.get("partial_take_profit_ratio", 0.50))
            trailing_stop_pct = float(params.get("trailing_stop_pct", 0.08))
            hold_limit = int(params.get("hold_days_limit", 20))

            bench_entry_row = conn.execute(
                "SELECT open, close FROM daily_bars WHERE ts_code = ? AND trade_date = ?",
                (HS300_CODE, entry_date),
            ).fetchone()
            hs300_entry_base = float(bench_entry_row["open"]) if bench_entry_row else hs300_today_close

            days_held = int(row["days_held"]) + 1
            raw_return = (close_p - entry_price) / entry_price * 100.0
            bench_return = round((hs300_today_close - hs300_entry_base) / hs300_entry_base * 100.0, 2)

            # 综合收益率（若已分批止盈过，按加权计算）
            if already_partial:
                gross_return = partial_ratio * prev_realized + (1.0 - partial_ratio) * raw_return
            else:
                gross_return = raw_return

            day_mfe = (high_p - entry_price) / entry_price * 100.0
            day_mae = (low_p - entry_price) / entry_price * 100.0
            mfe = round(max(float(row["mfe"] or 0.0), day_mfe), 2)
            mae = round(min(float(row["mae"] or 0.0), day_mae), 2)

            ma20_series = _get_stock_ma20_series(conn, ts_code, trade_date, limit=3)
            ma20_today = ma20_series[0][2] if ma20_series else close_p
            below_ma20_2days = (
                len(ma20_series) >= 2
                and ma20_series[0][1] < ma20_series[0][2]
                and ma20_series[1][1] < ma20_series[1][2]
            )
            bias_ma20 = (close_p - ma20_today) / ma20_today if ma20_today > 0 else 0.0
            drawdown_from_peak = (peak_price - close_p) / peak_price if peak_price > 0 else 0.0

            status = "holding"
            partial_flag = already_partial
            realized_ret = prev_realized
            cost_deducted = 0.0
            alert_flag: Optional[str] = row["alert_flag"]
            alert_detail: Optional[str] = row["alert_detail"]
            exit_date: Optional[str] = None
            exit_reason: Optional[str] = None

            # 优先级 1: 硬止损 / 连续2日破MA20（若已分批止盈则转入移动止盈逻辑）
            if (not already_partial) and (close_p < stop_loss_price or (below_ma20_2days and raw_return < -2.0)):
                status = "stop_loss"
                alert_flag = "stop_loss"
                exit_date = trade_date
                cost_deducted = ROUND_TRIP_COST_PCT
                if close_p < stop_loss_price:
                    exit_reason = "跌破硬止损/MA20"
                    alert_detail = (
                        f"收盘价 ¥{close_p:.2f} 跌破硬止损位 ¥{stop_loss_price:.2f}（净收益 {gross_return - cost_deducted:+.2f}%），"
                        "触发破位止损纪律"
                    )
                else:
                    exit_reason = "连续2日收盘跌破MA20"
                    alert_detail = (
                        f"连续2日收盘低于MA20(¥{ma20_today:.2f})，中线趋势转弱，建议执行风控止损"
                    )
                alerts_triggered += 1

            # 优先级 2A: 已分批止盈后的剩余仓位移动追踪止盈（最高价回撤 >= trailing_stop_pct 或跌破 MA20）
            elif already_partial and (drawdown_from_peak >= trailing_stop_pct or close_p < ma20_today):
                status = "take_profit"
                alert_flag = "take_profit"
                exit_date = trade_date
                cost_deducted = ROUND_TRIP_COST_PCT
                exit_reason = f"分批止盈+移动追踪止盈(回撤{drawdown_from_peak * 100.0:.1f}%)"
                alert_detail = (
                    f"前期已分批落袋 {int(partial_ratio * 100)}%，剩余仓位自高点 ¥{peak_price:.2f} 回撤 {drawdown_from_peak * 100.0:.1f}%，"
                    f"触发移动止盈清仓（综合净收益 {gross_return - cost_deducted:+.2f}%）"
                )
                alerts_triggered += 1

            # 优先级 2B: 首次触发过热止盈（旧追涨信号反转 -> 分批止盈 50% + 剩余仓位启用移动止盈）
            elif (not already_partial) and bias_ma20 > overheat_bias:
                if 0.0 < partial_ratio < 1.0:
                    partial_flag = True
                    realized_ret = round(raw_return, 2)
                    alert_flag = "take_profit"
                    alert_detail = (
                        f"偏离MA20达 +{bias_ma20 * 100.0:.1f}%（超阈值 +{overheat_bias * 100.0:.0f}%），"
                        f"已触发过热预警：建议分批止盈 {int(partial_ratio * 100)}%，剩余仓位按高点回撤 {int(trailing_stop_pct * 100)}% 移动止盈"
                    )
                else:
                    status = "take_profit"
                    alert_flag = "take_profit"
                    exit_date = trade_date
                    cost_deducted = ROUND_TRIP_COST_PCT
                    exit_reason = "触发情绪过热止盈预警"
                    alert_detail = (
                        f"偏离MA20达 +{bias_ma20 * 100.0:.1f}%（超阈值 +{overheat_bias * 100.0:.0f}%），"
                        "触发情绪过热预警，建议分批止盈 1/3~1/2"
                    )
                alerts_triggered += 1

            # 优先级 3: T+20 到期自然结算
            elif days_held >= hold_limit:
                status = "expired"
                exit_date = trade_date
                cost_deducted = ROUND_TRIP_COST_PCT
                exit_reason = "分批止盈后T+20余仓结算" if already_partial else "T+20到期自然结算"

            net_return = round(gross_return - cost_deducted, 2)
            alpha = round(net_return - bench_return, 2)

            conn.execute(
                """
                UPDATE signal_tracking_ledger
                SET days_held = ?,
                    last_tracked_date = ?,
                    current_price = ?,
                    peak_price = ?,
                    partial_take_profit = ?,
                    realized_return = ?,
                    cost_deducted_pct = ?,
                    current_return = ?,
                    bench_return = ?,
                    alpha = ?,
                    mfe = ?,
                    mae = ?,
                    status = ?,
                    alert_flag = ?,
                    alert_detail = ?,
                    exit_date = ?,
                    exit_reason = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE ledger_id = ?
                """,
                (
                    days_held,
                    trade_date,
                    close_p,
                    peak_price,
                    int(partial_flag),
                    realized_ret,
                    cost_deducted,
                    net_return,
                    bench_return,
                    alpha,
                    mfe,
                    mae,
                    status,
                    alert_flag,
                    alert_detail,
                    exit_date,
                    exit_reason,
                    ledger_id,
                ),
            )
            updated_count += 1

        # --- Step 3: 洗盘率追踪（止损后10日内最大反涨幅度） ---
        stopped_rows = conn.execute(
            """
            SELECT ledger_id, ts_code, exit_date, current_price, post_stop_rebound
            FROM signal_tracking_ledger
            WHERE status = 'stop_loss' AND exit_date IS NOT NULL AND exit_date < ?
            """,
            (trade_date,),
        ).fetchall()

        for srow in stopped_rows:
            exit_date = str(srow["exit_date"])
            days_after = _get_trading_days_between(conn, exit_date, trade_date)
            if days_after <= 0 or days_after > 10:
                continue
            bar = bars_today.get(str(srow["ts_code"]))
            if not bar:
                continue
            exit_price = float(srow["current_price"] or 0.0)
            if exit_price <= 0:
                continue
            rebound = round((float(bar["high"]) - exit_price) / exit_price * 100.0, 2)
            prev_rebound = float(srow["post_stop_rebound"]) if srow["post_stop_rebound"] is not None else -999.0
            best_rebound = round(max(prev_rebound, rebound), 2)
            conn.execute(
                """
                UPDATE signal_tracking_ledger
                SET post_stop_rebound = ?, updated_at = CURRENT_TIMESTAMP
                WHERE ledger_id = ?
                """,
                (best_rebound, int(srow["ledger_id"])),
            )

    return {
        "trade_date": trade_date,
        "new_entries": new_entries,
        "updated": updated_count,
        "alerts": alerts_triggered,
    }
