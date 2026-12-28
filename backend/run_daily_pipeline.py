from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

# 允许以 `python backend/run_daily_pipeline.py` 方式直接执行
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.data_adapter import BaseMarketDataAdapter, get_market_data_adapter
from backend.db import db_session, init_db
from backend.jobs.eval_and_diagnose import run_eval_and_diagnose
from backend.jobs.ledger_track import run_ledger_track
from backend.jobs.market_regime import run_market_regime
from backend.jobs.sync_and_validate import run_sync_and_validate
from backend.jobs.trend_scan_runner import run_trend_scan


def run_daily_pipeline(
    trade_date: Optional[str] = None,
    bars_df: Optional[pd.DataFrame] = None,
    adapter: Optional[BaseMarketDataAdapter] = None,
    persist_bars: bool = True,
    verbose: bool = True,
) -> Dict[str, Any]:
    """按顺序执行每日盘后 5 个定时任务（17:10 -> 17:25 -> 17:35 -> 17:45 -> 17:55）。"""
    init_db()
    adapter = adapter or get_market_data_adapter()

    if trade_date is None:
        with db_session() as conn:
            row = conn.execute("SELECT MAX(trade_date) AS d FROM daily_bars").fetchone()
            trade_date = str(row["d"]) if (row and row["d"]) else "2026-12-28"

    # [17:10] 数据同步与四档健康校验
    sync_res = run_sync_and_validate(
        trade_date=trade_date,
        bars_df=bars_df,
        adapter=adapter,
        persist_bars=persist_bars,
    )
    if not sync_res["can_continue"]:
        if verbose:
            print(f"[{trade_date}] 主数据源校验失败(failed)，已中止当日后续扫描任务。")
        return {"trade_date": trade_date, "aborted": True, "sync": sync_res}

    # [17:25] 大盘三档仓位灯
    regime_res = run_market_regime(
        trade_date=trade_date,
        data_health=sync_res["data_health"],
    )

    # [17:35] 持仓台账跟踪（严格同日幂等，含 T+1 入场、分批+移动止盈、硬止损、洗盘率）
    ledger_res = run_ledger_track(trade_date=trade_date)

    # [17:45] 四步中线趋势漏斗（并行主策略与影子策略）
    scan_res = run_trend_scan(trade_date=trade_date)

    # [17:55] 样本结算、固化判定与自动归因诊断
    eval_res = run_eval_and_diagnose(trade_date=trade_date)

    if verbose:
        print(
            f"[{trade_date}] 仓位灯={regime_res['market_light']}({regime_res['market_label']} "
            f"两市{regime_res['total_market_amount']:.0f}亿) | "
            f"新入账={ledger_res['new_entries']} 更新={ledger_res['updated']} 警报={ledger_res['alerts']} | "
            f"扫描={scan_res['versions']}"
        )

    return {
        "trade_date": trade_date,
        "aborted": False,
        "sync": sync_res,
        "regime": regime_res,
        "ledger": ledger_res,
        "scan": scan_res,
        "eval": eval_res,
    }


def sync_incremental_missing_days(
    adapter: Optional[BaseMarketDataAdapter] = None,
    lookback_days: int = 25,
    refresh_meta: bool = False,
    verbose: bool = True,
) -> Dict[str, Any]:
    """
    断点多日增量补齐：
    检测本地 daily_market_status 最新日期与实盘最新交易日之间的全部缺失交易日，
    按日期升序逐日补跑完整 5 步流水线（若当日已同步则幂等刷新最新一日）。
    """
    init_db()
    adapter = adapter or get_market_data_adapter("live")

    with db_session() as conn:
        row = conn.execute("SELECT MAX(trade_date) AS d FROM daily_market_status").fetchone()
        last_done_date = str(row["d"]) if (row and row["d"]) else None

    recent_df = adapter.fetch_all_daily_bars(
        lookback_days=lookback_days,
        refresh_meta=refresh_meta,
    )
    if recent_df.empty:
        raise RuntimeError("未拉取到最新实盘日线数据")

    all_dates = sorted(str(d) for d in recent_df["trade_date"].unique().tolist())
    if last_done_date:
        missing_dates = [d for d in all_dates if d > last_done_date]
        # 若今天已是最新日，仍然幂等刷新最新一日数据
        target_dates = missing_dates if missing_dates else [all_dates[-1]]
    else:
        target_dates = [all_dates[-1]]

    grouped = {str(d): grp.copy() for d, grp in recent_df.groupby("trade_date")}
    synced_dates: List[str] = []
    last_result: Dict[str, Any] = {}

    for d in target_dates:
        day_df = grouped.get(d)
        if day_df is None or day_df.empty:
            continue
        last_result = run_daily_pipeline(
            trade_date=d,
            bars_df=day_df,
            adapter=adapter,
            persist_bars=True,
            verbose=verbose,
        )
        synced_dates.append(d)

    return {
        "ok": True,
        "syncedDates": synced_dates,
        "latestDate": synced_dates[-1] if synced_dates else last_done_date,
        "daysCount": len(synced_dates),
        "marketLight": last_result.get("regime", {}).get("market_light"),
        "syncedRows": int(len(grouped.get(synced_dates[-1], []))) if synced_dates else 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="A股趋势决策工作台 v0.9 每日盘后定时任务入口")
    parser.add_argument("--date", dest="trade_date", default=None, help="指定交易日 YYYY-MM-DD（默认最新交易日）")
    parser.add_argument("--incremental", action="store_true", help="断点多日增量补齐至实盘最新交易日")
    args = parser.parse_args()
    if args.incremental:
        res = sync_incremental_missing_days(verbose=True)
        print("增量补齐完成:", res)
    else:
        run_daily_pipeline(trade_date=args.trade_date, verbose=True)


if __name__ == "__main__":
    main()
