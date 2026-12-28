from __future__ import annotations

import datetime as dt
import statistics
from typing import Any, Dict, List, Tuple

from backend.config import DIAGNOSIS_THRESHOLDS, VERIFY_THRESHOLDS
from backend.db import db_session


def _compute_max_drawdown(returns_pct: List[float]) -> float:
    """基于逐笔已结算收益（按单笔等权 20% 仓位贡献）估算组合净值最大回撤(%)。"""
    if not returns_pct:
        return 0.0
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in returns_pct:
        equity *= 1.0 + (r / 100.0) * 0.25
        if equity > peak:
            peak = equity
        dd = (peak - equity) / peak * 100.0
        if dd > max_dd:
            max_dd = dd
    return round(max_dd, 2)


def _diagnose_strategy(
    settled_samples: int,
    avg_return: float,
    avg_alpha: float,
    median_mfe: float,
    median_mae: float,
    stop_loss_rate: float,
    washout_rate: float,
    verify_status: str,
) -> Tuple[str, str, str]:
    """按归因规则输出 (diagnosis_code, summary_text, suggestion_text)。"""
    th = DIAGNOSIS_THRESHOLDS

    if settled_samples < 5:
        return (
            "HEALTHY",
            f"当前累计已结算样本 {settled_samples} 笔，尚处早期积累观察期，样本均值波动属正常现象。",
            "保持当前参数锁定，待累计结算满 30 笔后启动固化或迭代评审。",
        )

    if median_mfe < th["factor_weak_max_mfe"]:
        return (
            "FACTOR_WEAK",
            f"最大浮盈中位数仅 {median_mfe:.1f}%（<4%），入选标的缺乏持续主升动能，选股因子区分度偏弱。",
            "建议提高 RPS 门槛至 90+、延长 RPS 周期至 120 日，或叠加行业板块强度过滤。",
        )

    if median_mfe >= th["exit_slow_min_mfe"] and avg_return < th["exit_slow_max_return"]:
        return (
            "EXIT_SLOW",
            f"过程最大浮盈中位数达 +{median_mfe:.1f}%，但最终平均收益回落至 {avg_return:+.1f}%，存在明显利润回吐。",
            "建议收紧过热止盈乖离率（由 +18% 下调至 +14%~15%），或增加盈利 10% 后的移动止盈保护。",
        )

    if (
        stop_loss_rate > th["stop_tight_min_stop_rate"]
        and washout_rate > th["stop_tight_min_washout_rate"]
    ):
        return (
            "STOP_TIGHT",
            f"止损触发率 {stop_loss_rate:.1f}% 偏高，且止损后10日内反涨超8%的洗盘率高达 {washout_rate:.1f}%，频繁被震荡洗出。",
            "建议将硬止损放宽至 8%~8.5%（参考影子策略配置），并将回踩买点收严至贴近 MA20 缩量处。",
        )

    if verify_status == "verified" or (avg_alpha >= 3.0 and stop_loss_rate <= 40.0):
        return (
            "HEALTHY",
            f"策略运行健康：已结算 {settled_samples} 笔，平均超额 Alpha {avg_alpha:+.2f}%，"
            f"浮盈中位数 +{median_mfe:.1f}%，洗盘率 {washout_rate:.1f}% 处于可控区间。",
            "核心逻辑与风控节奏匹配良好，可维持参数固化运行并持续用影子策略探索增量优化。",
        )

    if washout_rate > 28.0:
        return (
            "STOP_TIGHT",
            f"当前止损率 {stop_loss_rate:.1f}%、洗盘率 {washout_rate:.1f}%，部分强势主升标的在洗盘深蹲时过早触发硬止损。",
            "建议参考影子策略 A：适当放宽止损幅度至 8.5%，同时将过热止盈乖离率收紧至 +15% 以提升风险收益比。",
        )

    return (
        "TIMING_LOOSE",
        f"当前已结算 {settled_samples} 笔，平均 Alpha {avg_alpha:+.2f}%，最大浮亏中位数 {median_mae:.1f}%，入场时机仍有收紧空间。",
        "建议缩小回踩低吸偏离度区间（至 -1%~+2.5%），并过滤大盘黄灯期的追高入场。",
    )


def run_eval_and_diagnose(trade_date: str) -> Dict[str, Any]:
    """
    [17:55] 样本结算统计、固化毕业判定与自动归因诊断。
    """
    results: Dict[str, Any] = {}

    with db_session() as conn:
        versions = conn.execute(
            "SELECT version_id, role, frozen_at FROM strategy_versions WHERE role IN ('active', 'shadow')"
        ).fetchall()

        for vrow in versions:
            ver_id = str(vrow["version_id"])
            frozen_at = vrow["frozen_at"]

            settled = conn.execute(
                """
                SELECT * FROM signal_tracking_ledger
                WHERE version_id = ? AND status != 'holding'
                ORDER BY COALESCE(exit_date, entry_date) ASC, ledger_id ASC
                """,
                (ver_id,),
            ).fetchall()

            n = len(settled)
            if n == 0:
                avg_alpha = 0.0
                avg_ret = 0.0
                median_mfe = 0.0
                median_mae = 0.0
                win_rate = 0.0
                plr = 0.0
                max_dd = 0.0
                stop_loss_rate = 0.0
                washout_rate = 0.0
            else:
                returns = [float(r["current_return"] or 0.0) for r in settled]
                alphas = [float(r["alpha"] or 0.0) for r in settled]
                mfes = [float(r["mfe"] or 0.0) for r in settled]
                maes = [float(r["mae"] or 0.0) for r in settled]

                avg_ret = round(sum(returns) / n, 2)
                avg_alpha = round(sum(alphas) / n, 2)
                median_mfe = round(float(statistics.median(mfes)), 2)
                median_mae = round(float(statistics.median(maes)), 2)

                wins = [r for r in returns if r > 0]
                losses = [r for r in returns if r <= 0]
                win_rate = round(len(wins) / n * 100.0, 1)
                avg_win = sum(wins) / len(wins) if wins else 0.0
                avg_loss = abs(sum(losses) / len(losses)) if losses else 0.0
                plr = round(avg_win / avg_loss, 2) if avg_loss > 0 else round(avg_win / 2.0, 2)
                max_dd = _compute_max_drawdown(returns)

                stop_rows = [r for r in settled if str(r["status"]) == "stop_loss"]
                stop_loss_rate = round(len(stop_rows) / n * 100.0, 1)
                washout_cnt = sum(
                    1
                    for r in stop_rows
                    if r["post_stop_rebound"] is not None
                    and float(r["post_stop_rebound"]) > DIAGNOSIS_THRESHOLDS["washout_rebound_pct"]
                )
                washout_rate = round(washout_cnt / len(stop_rows) * 100.0, 1) if stop_rows else 0.0

            # 判定 verify_status
            vt = VERIFY_THRESHOLDS
            if n < vt["min_settled_samples"]:
                verify_status = "pending"
            elif (
                avg_alpha > vt["verified_min_alpha"]
                and plr >= vt["verified_min_plr"]
                and win_rate >= vt["verified_min_win_rate"]
            ):
                verify_status = "verified"
                if not frozen_at:
                    frozen_at = f"{trade_date} 17:55:00"
            elif avg_alpha < vt["falsified_max_alpha"]:
                verify_status = "falsified"
            else:
                verify_status = "need_iterate"

            conn.execute(
                """
                UPDATE strategy_versions
                SET verify_status = ?,
                    settled_samples = ?,
                    avg_alpha_20d = ?,
                    median_mfe = ?,
                    median_mae = ?,
                    win_rate = ?,
                    profit_loss_ratio = ?,
                    max_drawdown = ?,
                    frozen_at = ?
                WHERE version_id = ?
                """,
                (
                    verify_status,
                    n,
                    avg_alpha,
                    median_mfe,
                    median_mae,
                    win_rate,
                    plr,
                    max_dd,
                    frozen_at,
                    ver_id,
                ),
            )

            diag_code, summary_text, suggestion_text = _diagnose_strategy(
                settled_samples=n,
                avg_return=avg_ret,
                avg_alpha=avg_alpha,
                median_mfe=median_mfe,
                median_mae=median_mae,
                stop_loss_rate=stop_loss_rate,
                washout_rate=washout_rate,
                verify_status=verify_status,
            )

            # 当日同版本幂等覆盖
            conn.execute(
                "DELETE FROM strategy_attribution_reports WHERE version_id = ? AND report_date = ?",
                (ver_id, trade_date),
            )
            conn.execute(
                """
                INSERT INTO strategy_attribution_reports (
                    version_id, report_date, settled_samples, median_mfe, median_mae,
                    stop_loss_rate, washout_rate, diagnosis_code, summary_text, suggestion_text
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ver_id,
                    trade_date,
                    n,
                    median_mfe,
                    median_mae,
                    stop_loss_rate,
                    washout_rate,
                    diag_code,
                    summary_text,
                    suggestion_text,
                ),
            )

            results[ver_id] = {
                "verify_status": verify_status,
                "settled_samples": n,
                "avg_alpha_20d": avg_alpha,
                "win_rate": win_rate,
                "profit_loss_ratio": plr,
                "max_drawdown": max_dd,
                "diagnosis_code": diag_code,
            }

    return {"trade_date": trade_date, "versions": results}
