from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 允许以 `python backend/seed_mock_data.py` 方式直接执行
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.config import DATA_SOURCE_MODE
from backend.data_adapter import LiveMarketDataAdapter, MockMarketDataAdapter, get_market_data_adapter
from backend.db import db_session, init_db
from backend.run_daily_pipeline import run_daily_pipeline


def sync_and_replay(mode: str = DATA_SOURCE_MODE, lookback_days: int = 165, replay_days: int = 45) -> None:
    print("============================================================")
    print(f"  A股中线趋势决策工作台 v0.9 —— 行情初始化与全链路回放 (mode={mode})")
    print("============================================================")

    db_path = init_db(reset=True)
    print(f"[1/3] 已重建并初始化 SQLite 数据库: {db_path}")

    adapter = get_market_data_adapter(mode=mode)
    try:
        if mode == "live":
            all_df = adapter.fetch_all_daily_bars(lookback_days=lookback_days, refresh_meta=True)
        else:
            all_df = adapter.fetch_all_daily_bars(lookback_days=lookback_days)
    except Exception as exc:
        if mode != "mock":
            print(f"[警告] 拉取实盘行情失败({exc})，自动回退离线模拟源...")
            adapter = MockMarketDataAdapter()
            all_df = adapter.fetch_all_daily_bars(lookback_days=lookback_days)
            mode = "mock"
        else:
            raise

    all_dates = sorted(all_df["trade_date"].unique().tolist())
    actual_replay = min(replay_days, max(1, len(all_dates) - 65))
    warmup_dates = all_dates[:-actual_replay]
    replay_window = all_dates[-actual_replay:]

    warmup_df = all_df[all_df["trade_date"].isin(warmup_dates)]
    warmup_records = [
        (
            row["ts_code"],
            row["stock_name"],
            row["trade_date"],
            float(row["open"]),
            float(row["high"]),
            float(row["low"]),
            float(row["close"]),
            float(row["pre_close"]),
            float(row["volume"]),
            float(row["amount"]),
            float(row["limit_up"]),
            int(row["is_st"]),
            int(row["list_days"]),
            int(row["has_risk_event"]),
            float(row["unlock_ratio_30d"]),
            int(row["is_index"]),
            str(row["industry"]),
        )
        for _, row in warmup_df.iterrows()
    ]
    with db_session() as conn:
        conn.executemany(
            """
            INSERT OR REPLACE INTO daily_bars (
                ts_code, stock_name, trade_date, open, high, low, close, pre_close,
                volume, amount, limit_up, is_st, list_days, has_risk_event,
                unlock_ratio_30d, is_index, industry
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            warmup_records,
        )
    print(
        f"[2/3] 已写入 {len(warmup_dates)} 个预热交易日前复权日线（共 {len(warmup_records)} 条，"
        f"{all_df['ts_code'].nunique()} 只标的+指数）"
    )

    print(
        f"[3/3] 正在逐日回放近 {len(replay_window)} 个交易日实盘流水线 ({replay_window[0]} -> {replay_window[-1]})..."
    )
    grouped_by_date = {
        str(d): grp.copy()
        for d, grp in all_df[all_df["trade_date"].isin(replay_window)].groupby("trade_date")
    }
    for idx, d in enumerate(replay_window, start=1):
        is_last = idx == len(replay_window)
        run_daily_pipeline(
            trade_date=d,
            bars_df=grouped_by_date[d],
            adapter=adapter,
            persist_bars=True,
            verbose=is_last,
        )

    latest_date = replay_window[-1]
    with db_session() as conn:
        mkt = conn.execute(
            "SELECT * FROM daily_market_status WHERE trade_date = ?", (latest_date,)
        ).fetchone()
        vers = conn.execute("SELECT * FROM strategy_versions ORDER BY role ASC").fetchall()
        focus_cnt = conn.execute(
            """
            SELECT COUNT(*) AS c FROM focus_signals
            WHERE trade_date = ? AND version_id = 'trend_v0.9_main' AND is_top5 = 1
            """,
            (latest_date,),
        ).fetchone()["c"]
        all_s_cnt = conn.execute(
            """
            SELECT COUNT(*) AS c FROM focus_signals
            WHERE trade_date = ? AND version_id = 'trend_v0.9_main'
            """,
            (latest_date,),
        ).fetchone()["c"]
        holding_cnt = conn.execute(
            """
            SELECT COUNT(*) AS c FROM signal_tracking_ledger
            WHERE version_id = 'trend_v0.9_main' AND status = 'holding'
            """
        ).fetchone()["c"]
        recent_alerts = conn.execute(
            """
            SELECT COUNT(*) AS c FROM signal_tracking_ledger
            WHERE version_id = 'trend_v0.9_main' AND alert_flag IS NOT NULL
            """
        ).fetchone()["c"]

        print("\n--- 实盘数据初始化体检 ---")
        print(
            f"数据源模式: {mode} | 最新交易日: {latest_date} | 仓位灯: {mkt['market_light']} ({mkt['market_label']} ≤ {mkt['max_position_pct']}%)"
        )
        print(
            f"今日主策略: Top 5 焦点股 {focus_cnt} 只 / 全量 S 档 {all_s_cnt} 只 | 历史警报 {recent_alerts} 条 | 当前持仓 {holding_cnt} 只"
        )
        for v in vers:
            rep = conn.execute(
                """
                SELECT diagnosis_code, stop_loss_rate, washout_rate
                FROM strategy_attribution_reports
                WHERE version_id = ? ORDER BY report_date DESC LIMIT 1
                """,
                (v["version_id"],),
            ).fetchone()
            diag = rep["diagnosis_code"] if rep else "-"
            wr = rep["washout_rate"] if rep else 0.0
            print(
                f"  - [{v['role']}] {v['version_id']}: 状态={v['verify_status']}, "
                f"已结算={v['settled_samples']}笔, Alpha={v['avg_alpha_20d']:+.2f}%, "
                f"胜率={v['win_rate']:.1f}%, 盈亏比={v['profit_loss_ratio']:.2f}, "
                f"最大回撤={v['max_drawdown']:.2f}%, 洗盘率={wr:.1f}%, 诊断={diag}"
            )


# 保持向后兼容的函数名
seed_all = sync_and_replay


def main() -> None:
    parser = argparse.ArgumentParser(description="同步真实 A 股前复权日线并回放策略流水线")
    parser.add_argument("--mode", choices=["live", "mock"], default=DATA_SOURCE_MODE, help="数据源模式 (live/mock)")
    parser.add_argument("--days", type=int, default=165, help="历史日线拉取交易日数")
    parser.add_argument("--replay", type=int, default=45, help="逐日流水线回放天数")
    args = parser.parse_args()
    sync_and_replay(mode=args.mode, lookback_days=args.days, replay_days=args.replay)


if __name__ == "__main__":
    main()
