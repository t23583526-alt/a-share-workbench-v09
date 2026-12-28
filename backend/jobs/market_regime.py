from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from backend.config import CSI1000_CODE, HS300_CODE, SH_COMP_CODE, SZ_COMP_CODE
from backend.db import db_session


def run_market_regime(
    trade_date: str,
    data_health: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    [17:25] 大盘三档仓位灯计算：
    - green  (进攻市, <=70%): 沪深300 与 中证1000 均站上 MA20，且两市真实成交额(上证+深证) >= 近20日均量
    - yellow (震荡市, <=30%): 仅其一站上 MA20（或双站上但两市成交缩量）
    - red    (防守市,   0%): 双双跌破 MA20
    同时记录双指数相对 MA20 偏离度与两市成交额(亿元)供前端下钻分析。
    """
    with db_session() as conn:
        def _ma20_status(ts_code: str) -> Tuple[bool, float]:
            rows = conn.execute(
                """
                SELECT close FROM daily_bars
                WHERE ts_code = ? AND trade_date <= ?
                ORDER BY trade_date DESC LIMIT 20
                """,
                (ts_code, trade_date),
            ).fetchall()
            if len(rows) < 20:
                return False, 0.0
            closes = [float(r["close"]) for r in rows]
            ma20 = sum(closes) / 20.0
            bias_pct = round((closes[0] - ma20) / ma20 * 100.0, 2) if ma20 > 0 else 0.0
            return closes[0] >= ma20, bias_pct

        hs300_above, hs300_bias = _ma20_status(HS300_CODE)
        csi1000_above, csi1000_bias = _ma20_status(CSI1000_CODE)

        # 优先采用真实两市口径：上证指数(000001.SH) + 深证成指(399001.SZ) 成交额求和
        amt_rows = conn.execute(
            """
            SELECT trade_date, SUM(amount) AS total_amount
            FROM daily_bars
            WHERE ts_code IN (?, ?) AND trade_date <= ?
            GROUP BY trade_date
            HAVING COUNT(DISTINCT ts_code) = 2
            ORDER BY trade_date DESC LIMIT 20
            """,
            (SH_COMP_CODE, SZ_COMP_CODE, trade_date),
        ).fetchall()

        # 若兼容旧库未含上证/深证，回退至所有指数成交额求和
        if not amt_rows:
            amt_rows = conn.execute(
                """
                SELECT trade_date, SUM(amount) AS total_amount
                FROM daily_bars
                WHERE is_index = 1 AND trade_date <= ?
                GROUP BY trade_date
                ORDER BY trade_date DESC LIMIT 20
                """,
                (trade_date,),
            ).fetchall()

        volume_ok = False
        today_amt_yi = 0.0
        avg_amt_20d_yi = 0.0
        if amt_rows:
            today_amt = float(amt_rows[0]["total_amount"])
            avg_amt_20d = sum(float(r["total_amount"]) for r in amt_rows) / len(amt_rows)
            today_amt_yi = round(today_amt / 1e8, 1)
            avg_amt_20d_yi = round(avg_amt_20d / 1e8, 1)
            volume_ok = today_amt >= avg_amt_20d * 0.98

        if hs300_above and csi1000_above and volume_ok:
            light, label, max_pos = "green", "进攻市", 70
        elif not hs300_above and not csi1000_above:
            light, label, max_pos = "red", "防守市", 0
        else:
            light, label, max_pos = "yellow", "震荡市", 30

        if data_health is None:
            existing = conn.execute(
                "SELECT data_health_json FROM daily_market_status WHERE trade_date = ?",
                (trade_date,),
            ).fetchone()
            health_json = existing["data_health_json"] if existing else "[]"
        else:
            health_json = json.dumps(data_health, ensure_ascii=False)

        conn.execute(
            """
            INSERT OR REPLACE INTO daily_market_status (
                trade_date, market_light, market_label, max_position_pct,
                hs300_above_ma20, csi1000_above_ma20,
                hs300_bias_ma20, csi1000_bias_ma20,
                total_market_amount, avg_market_amount_20d,
                data_health_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trade_date,
                light,
                label,
                max_pos,
                int(hs300_above),
                int(csi1000_above),
                hs300_bias,
                csi1000_bias,
                today_amt_yi,
                avg_amt_20d_yi,
                health_json,
            ),
        )

    return {
        "trade_date": trade_date,
        "market_light": light,
        "market_label": label,
        "max_position_pct": max_pos,
        "hs300_above_ma20": hs300_above,
        "csi1000_above_ma20": csi1000_above,
        "hs300_bias_ma20": hs300_bias,
        "csi1000_bias_ma20": csi1000_bias,
        "total_market_amount": today_amt_yi,
        "avg_market_amount_20d": avg_amt_20d_yi,
        "volume_ok": volume_ok,
    }
