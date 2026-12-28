from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from backend.config import CSI1000_CODE, HS300_CODE
from backend.data_adapter import BaseMarketDataAdapter, get_market_data_adapter
from backend.db import db_session


def classify_health_level(bad_ratio: float) -> str:
    """按坏行占比四档定级: ok(0%) / minor(<=0.5%) / degraded(0.5%~5%) / failed(>5%)."""
    if bad_ratio <= 0.0:
        return "ok"
    if bad_ratio <= 0.005:
        return "minor"
    if bad_ratio <= 0.05:
        return "degraded"
    return "failed"


def _validate_bar_df(df: pd.DataFrame) -> Tuple[pd.DataFrame, float, int]:
    """校验单日行情数据质量，返回 (清洗后有效行, 坏行占比, 坏行数)。"""
    if df.empty:
        return df, 1.0, 0
    required_cols = ["open", "high", "low", "close", "volume", "amount"]
    bad_mask = df[required_cols].isna().any(axis=1)
    bad_mask = bad_mask | (df["open"] <= 0) | (df["high"] <= 0) | (df["low"] <= 0) | (df["close"] <= 0)
    bad_mask = bad_mask | (df["volume"] < 0) | (df["amount"] < 0) | (df["high"] < df["low"])
    bad_count = int(bad_mask.sum())
    bad_ratio = bad_count / float(len(df))
    clean_df = df[~bad_mask].copy()
    return clean_df, bad_ratio, bad_count


def run_sync_and_validate(
    trade_date: str,
    bars_df: Optional[pd.DataFrame] = None,
    adapter: Optional[BaseMarketDataAdapter] = None,
    persist_bars: bool = True,
) -> Dict[str, Any]:
    """
    [17:10] 数据同步与四档健康度校验。
    返回 {trade_date, can_continue, data_health, saved_rows}。
    """
    adapter = adapter or get_market_data_adapter()
    if bars_df is None:
        bars_df = adapter.fetch_daily_bars_for_date(trade_date)

    stock_df = bars_df[bars_df["is_index"] == 0] if not bars_df.empty else pd.DataFrame()
    index_df = bars_df[bars_df["is_index"] == 1] if not bars_df.empty else pd.DataFrame()

    clean_stock, stock_bad_ratio, stock_bad_cnt = _validate_bar_df(stock_df)
    clean_index, index_bad_ratio, index_bad_cnt = _validate_bar_df(index_df)

    # 检查沪深300与中证1000是否存在
    idx_codes = set(clean_index["ts_code"].tolist()) if not clean_index.empty else set()
    if HS300_CODE not in idx_codes or CSI1000_CODE not in idx_codes:
        index_bad_ratio = 1.0

    stock_level = classify_health_level(stock_bad_ratio)
    index_level = classify_health_level(index_bad_ratio)

    # 公告排雷与成交额监控健康度评估
    risk_bad_ratio = 0.0
    if not clean_stock.empty and clean_stock[["is_st", "list_days", "unlock_ratio_30d"]].isna().any().any():
        risk_bad_ratio = 0.004
    cap_bad_ratio = 0.0 if (not clean_stock.empty and float(clean_stock["amount"].sum()) > 0) else 0.08

    meta_labels = {m["source"]: m["label"] for m in adapter.get_source_metadata()}
    data_health: List[Dict[str, Any]] = [
        {
            "source": "qfq_daily_kline",
            "label": meta_labels.get("qfq_daily_kline", "A股前复权日线(qfq)"),
            "level": stock_level,
            "bad_ratio_pct": round(stock_bad_ratio * 100.0, 3),
            "bad_rows": stock_bad_cnt,
            "total_rows": int(len(stock_df)),
            "critical": True,
        },
        {
            "source": "index_daily_kline",
            "label": meta_labels.get("index_daily_kline", "宽基指数日线(沪深300/中证1000)"),
            "level": index_level,
            "bad_ratio_pct": round(index_bad_ratio * 100.0, 3),
            "bad_rows": index_bad_cnt,
            "total_rows": int(len(index_df)),
            "critical": True,
        },
        {
            "source": "realtime_quote_feed",
            "label": meta_labels.get("realtime_quote_feed", "盘中实时快照(qt.gtimg.cn)"),
            "level": classify_health_level(risk_bad_ratio),
            "bad_ratio_pct": round(risk_bad_ratio * 100.0, 3),
            "bad_rows": 0,
            "total_rows": int(len(clean_stock)),
            "critical": False,
        },
        {
            "source": "capital_flow_feed",
            "label": meta_labels.get("capital_flow_feed", "两市量能与资金监控"),
            "level": classify_health_level(cap_bad_ratio),
            "bad_ratio_pct": round(cap_bad_ratio * 100.0, 3),
            "bad_rows": 0,
            "total_rows": int(len(clean_stock)),
            "critical": False,
        },
    ]

    can_continue = stock_level != "failed" and index_level != "failed"
    clean_all = pd.concat([clean_index, clean_stock], ignore_index=True)

    saved_rows = 0
    if persist_bars and not clean_all.empty:
        records = [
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
                int(row.get("is_st", 0)),
                int(row.get("list_days", 1000)),
                int(row.get("has_risk_event", 0)),
                float(row.get("unlock_ratio_30d", 0.0)),
                int(row.get("is_index", 0)),
                str(row.get("industry", "")),
            )
            for _, row in clean_all.iterrows()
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
                records,
            )
            saved_rows = len(records)

    # 若主数据源 failed，写入防守异常记录并中止后续任务
    if not can_continue:
        with db_session() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO daily_market_status (
                    trade_date, market_light, market_label, max_position_pct,
                    hs300_above_ma20, csi1000_above_ma20, data_health_json
                ) VALUES (?, 'red', '防守市', 0, 0, 0, ?)
                """,
                (trade_date, json.dumps(data_health, ensure_ascii=False)),
            )

    return {
        "trade_date": trade_date,
        "can_continue": can_continue,
        "data_health": data_health,
        "saved_rows": saved_rows,
    }
