from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from backend.db import db_session


def _compute_rps_maps(df: pd.DataFrame, trade_date: str) -> Tuple[Dict[str, float], Dict[str, float]]:
    """计算全市场个股在 trade_date 当日的 RPS_60 和 RPS_120（0~100 百分位）。"""
    ret60: Dict[str, float] = {}
    ret120: Dict[str, float] = {}

    for ts_code, grp in df.groupby("ts_code"):
        closes = grp["close"].to_numpy(dtype=float)
        if len(closes) >= 61 and closes[-61] > 0:
            ret60[str(ts_code)] = (closes[-1] - closes[-61]) / closes[-61]
        if len(closes) >= 121 and closes[-121] > 0:
            ret120[str(ts_code)] = (closes[-1] - closes[-121]) / closes[-121]

    def _to_percentile(ret_map: Dict[str, float]) -> Dict[str, float]:
        if not ret_map:
            return {}
        s = pd.Series(ret_map)
        pct = s.rank(pct=True) * 100.0
        return {str(k): round(float(v), 2) for k, v in pct.items()}

    return _to_percentile(ret60), _to_percentile(ret120)


def _score_and_match_stock(
    grp: pd.DataFrame,
    rps_60: float,
    rps_120: float,
    market_light: str,
    params: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """执行第二层排雷、第三层100分趋势打分与第四层买点匹配。"""
    if len(grp) < 65:
        return None

    latest = grp.iloc[-1]
    # --- 第二层: 排雷与流动性硬闸门 ---
    if int(latest["is_st"]) == 1:
        return None
    if int(latest["list_days"]) < int(params.get("min_list_days", 120)):
        return None
    if int(latest["has_risk_event"]) == 1:
        return None
    if float(latest["unlock_ratio_30d"]) > float(params.get("max_unlock_ratio_30d", 5.0)):
        return None

    avg_amount_20d = float(grp["amount"].tail(20).mean())
    if avg_amount_20d < float(params.get("min_avg_amount_20d", 2e8)):
        return None

    closes = grp["close"].to_numpy(dtype=float)
    opens = grp["open"].to_numpy(dtype=float)
    highs = grp["high"].to_numpy(dtype=float)
    lows = grp["low"].to_numpy(dtype=float)
    vols = grp["volume"].to_numpy(dtype=float)

    close_now = float(closes[-1])
    pre_close = float(closes[-2])
    ma10 = float(np.mean(closes[-10:]))
    ma20 = float(np.mean(closes[-20:]))
    ma20_prev5 = float(np.mean(closes[-25:-5]))
    ma60 = float(np.mean(closes[-60:]))
    vol_ma20 = float(np.mean(vols[-20:]))
    vol_now = float(vols[-1])
    vol_ratio = vol_now / vol_ma20 if vol_ma20 > 0 else 1.0

    # --- 第三层: 核心趋势打分 (满分 100, >= min_score 入 S 档) ---
    rps_min = float(params.get("rps_min", 85.0))
    rps_best = max(rps_60, rps_120)
    if rps_best < rps_min:
        return None
    # RPS 40分: rps_min..100 线性映射到 30..40
    rps_span = max(100.0 - rps_min, 1.0)
    rps_score = 30.0 + min(1.0, (rps_best - rps_min) / rps_span) * 10.0

    # 趋势流畅度 35分: close > MA20 > MA60 且 MA20 斜率向上，且近20日最大单日跌幅 <= 7%
    if not (close_now > ma20 * 0.99 and ma20 > ma60 and ma20 > ma20_prev5):
        return None
    daily_rets_20 = np.diff(closes[-21:]) / closes[-21:-1]
    max_drop_20 = float(abs(min(0.0, float(np.min(daily_rets_20)))))
    max_single_drop = float(params.get("max_single_drop", 0.07))
    if max_drop_20 > max_single_drop:
        return None
    slope_pct = (ma20 - ma20_prev5) / ma20_prev5 * 100.0
    smoothness_bonus = max(0.0, (max_single_drop - max_drop_20) / max_single_drop) * 5.0
    slope_bonus = min(5.0, max(0.0, slope_pct * 2.2))
    trend_score = 25.0 + smoothness_bonus + slope_bonus

    # 量价健康度 25分: 近20日上涨日均量 > 下跌日均量，且近5日无高位放量滞涨
    up_mask = daily_rets_20 >= 0
    down_mask = daily_rets_20 < 0
    vols_20 = vols[-20:]
    up_vol_mean = float(np.mean(vols_20[up_mask])) if np.any(up_mask) else vol_ma20
    down_vol_mean = float(np.mean(vols_20[down_mask])) if np.any(down_mask) else vol_ma20 * 0.8
    if up_vol_mean <= down_vol_mean:
        return None

    # 近5日高位放量滞涨检查（量比>3且收长上影或大阴线）
    has_climax_stall = False
    for k in range(-5, 0):
        day_vr = vols[k] / vol_ma20 if vol_ma20 > 0 else 1.0
        upper_shadow = (highs[k] - max(opens[k], closes[k])) / max(closes[k], 1e-6)
        day_ret = (closes[k] - closes[k - 1]) / max(closes[k - 1], 1e-6)
        if day_vr > 3.0 and (upper_shadow > 0.03 or day_ret < -0.025):
            has_climax_stall = True
            break
    if has_climax_stall:
        return None

    vol_health_ratio = up_vol_mean / max(down_vol_mean, 1.0)
    vp_score = 18.0 + min(7.0, max(0.0, (vol_health_ratio - 1.0) * 14.0))

    total_score = round(min(99.5, rps_score + trend_score + vp_score), 1)
    min_score = float(params.get("min_score", 80.0))
    if total_score < min_score:
        return None

    # --- 第四层: 买点匹配 ---
    # 近30日横盘箱体（不含当日）
    box_window = closes[-31:-1] if len(closes) >= 31 else closes[:-1]
    ref_box_low = round(float(np.min(box_window)), 2)
    ref_box_high = round(float(np.max(box_window)), 2)

    bias_ma20 = (close_now - ma20) / ma20
    bias_ma10 = (close_now - ma10) / ma10
    today_gain = (close_now - pre_close) / pre_close

    pb_min = float(params.get("pullback_bias_min", -0.015))
    pb_max = float(params.get("pullback_bias_max", 0.035))
    pb_vol_max = float(params.get("pullback_vol_ratio_max", 0.75))

    bo_gain_min = float(params.get("breakout_gain_min", 0.03))
    bo_gain_max = float(params.get("breakout_gain_max", 0.075))

    is_pullback = (
        (pb_min <= bias_ma20 <= pb_max or pb_min <= bias_ma10 <= pb_max)
        and vol_ratio <= pb_vol_max
    )
    is_breakout = (
        market_light == "green"
        and close_now >= ref_box_high * 0.998
        and bo_gain_min <= today_gain <= bo_gain_max
        and vol_ratio >= 1.25
    )

    if is_pullback:
        entry_type = "pullback"
        ref_buy_low = round(min(close_now, ma20 * 1.005), 2)
        ref_buy_high = round(close_now * 1.018, 2)
    elif is_breakout:
        entry_type = "breakout"
        ref_buy_low = round(ref_box_high * 0.995, 2)
        ref_buy_high = round(close_now * 1.015, 2)
    else:
        return None

    stop_pct_param = float(params.get("stop_loss_pct", 0.07))
    ma20_stop_factor = float(params.get("ma20_stop_factor", 0.98))
    stop_loss_price = round(max(ma20 * ma20_stop_factor, close_now * (1.0 - stop_pct_param)), 2)
    # 防止极端情况止损高于现价
    if stop_loss_price >= close_now * 0.985:
        stop_loss_price = round(close_now * (1.0 - min(stop_pct_param, 0.06)), 2)
    stop_loss_pct = round((close_now - stop_loss_price) / close_now * 100.0, 2)

    # 盈亏比估算（用于同分排序）
    expected_upside_pct = max(12.0, (rps_best - 75.0) * 0.9)
    rr_ratio = expected_upside_pct / max(stop_loss_pct, 2.0)

    # 入选理由标签
    rps_tag_name = "RPS_60" if rps_60 >= rps_120 else "RPS_120"
    top_pct = max(1, int(round(100.0 - rps_best)))
    reasons = [
        f"{rps_tag_name} 前{top_pct}%",
        "MA20>MA60多头向上",
    ]
    if entry_type == "pullback":
        reasons.append(f"缩量回踩均线(量比{vol_ratio:.2f})")
    else:
        reasons.append(f"放量突破30日箱体(+{today_gain * 100.0:.1f}%)")
    if latest.get("industry"):
        reasons.append(f"{latest['industry']}龙头")

    return {
        "ts_code": str(latest["ts_code"]),
        "stock_name": str(latest["stock_name"]),
        "market_light": market_light,
        "entry_type": entry_type,
        "score": total_score,
        "rr_ratio": rr_ratio,
        "ref_buy_low": ref_buy_low,
        "ref_buy_high": ref_buy_high,
        "stop_loss_price": stop_loss_price,
        "stop_loss_pct": stop_loss_pct,
        "ref_box_low": ref_box_low,
        "ref_box_high": ref_box_high,
        "reasons": reasons,
    }


def run_trend_scan(trade_date: str) -> Dict[str, Any]:
    """
    [17:45] 四步中线趋势漏斗打分（并行跑 active 与 shadow 策略）。
    - 红灯期直接跳过新信号生成
    - 全量 S 档落库 focus_signals，前 5 名标记 is_top5 = 1
    """
    with db_session() as conn:
        status_row = conn.execute(
            "SELECT market_light FROM daily_market_status WHERE trade_date = ?",
            (trade_date,),
        ).fetchone()
        market_light = str(status_row["market_light"]) if status_row else "red"

        if market_light == "red":
            return {"trade_date": trade_date, "market_light": "red", "skipped": True, "versions": {}}

        # 加载截至 trade_date 的近 130 个交易日全部个股日线
        date_rows = conn.execute(
            """
            SELECT DISTINCT trade_date FROM daily_bars
            WHERE trade_date <= ?
            ORDER BY trade_date DESC LIMIT 130
            """,
            (trade_date,),
        ).fetchall()
        if not date_rows:
            return {"trade_date": trade_date, "market_light": market_light, "skipped": True, "versions": {}}
        min_date = str(date_rows[-1]["trade_date"])

        bars_rows = conn.execute(
            """
            SELECT ts_code, stock_name, trade_date, open, high, low, close, volume, amount,
                   is_st, list_days, has_risk_event, unlock_ratio_30d, industry
            FROM daily_bars
            WHERE is_index = 0 AND trade_date >= ? AND trade_date <= ?
            ORDER BY ts_code, trade_date ASC
            """,
            (min_date, trade_date),
        ).fetchall()
        if not bars_rows:
            return {"trade_date": trade_date, "market_light": market_light, "skipped": True, "versions": {}}

        df = pd.DataFrame([dict(r) for r in bars_rows])
        rps60_map, rps120_map = _compute_rps_maps(df, trade_date)
        grouped = {str(code): grp for code, grp in df.groupby("ts_code")}

        versions = conn.execute(
            "SELECT version_id, params_json FROM strategy_versions WHERE role IN ('active', 'shadow')"
        ).fetchall()

        summary: Dict[str, Any] = {}
        for vrow in versions:
            ver_id = str(vrow["version_id"])
            params = json.loads(vrow["params_json"])
            top_n = int(params.get("top_n", 5))

            candidates: List[Dict[str, Any]] = []
            for ts_code, grp in grouped.items():
                if str(grp.iloc[-1]["trade_date"]) != trade_date:
                    continue
                res = _score_and_match_stock(
                    grp=grp,
                    rps_60=rps60_map.get(ts_code, 0.0),
                    rps_120=rps120_map.get(ts_code, 0.0),
                    market_light=market_light,
                    params=params,
                )
                if res:
                    candidates.append(res)

            # 按综合分与盈亏比排序
            candidates.sort(key=lambda x: (x["score"] * 0.75 + min(x["rr_ratio"], 5.0) * 5.0), reverse=True)

            # 清理当日该版本旧记录实现幂等重跑
            conn.execute(
                "DELETE FROM focus_signals WHERE trade_date = ? AND version_id = ?",
                (trade_date, ver_id),
            )

            for idx, item in enumerate(candidates, start=1):
                is_top5 = 1 if idx <= top_n else 0
                conn.execute(
                    """
                    INSERT INTO focus_signals (
                        trade_date, version_id, ts_code, stock_name, market_light,
                        entry_type, score, ref_buy_low, ref_buy_high,
                        stop_loss_price, stop_loss_pct, ref_box_low, ref_box_high,
                        reasons_json, is_top5, rank_in_day
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        trade_date,
                        ver_id,
                        item["ts_code"],
                        item["stock_name"],
                        item["market_light"],
                        item["entry_type"],
                        item["score"],
                        item["ref_buy_low"],
                        item["ref_buy_high"],
                        item["stop_loss_price"],
                        item["stop_loss_pct"],
                        item["ref_box_low"],
                        item["ref_box_high"],
                        json.dumps(item["reasons"], ensure_ascii=False),
                        is_top5,
                        idx,
                    ),
                )

            summary[ver_id] = {
                "all_s_count": len(candidates),
                "top5_count": min(len(candidates), top_n),
            }

    return {
        "trade_date": trade_date,
        "market_light": market_light,
        "skipped": False,
        "versions": summary,
    }
