from __future__ import annotations

import datetime as dt
import time
from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter

from backend.config import (
    CSI1000_CODE,
    DATA_SOURCE_MODE,
    HS300_CODE,
    REALTIME_CACHE_SECONDS,
    SH_COMP_CODE,
    SZ_COMP_CODE,
)
from backend.db import db_session


def ts_code_to_tx(ts_code: str) -> str:
    """将 '300394.SZ' / '600519.SH' 转换为腾讯代码 'sz300394' / 'sh600519'。"""
    code, suffix = ts_code.upper().split(".")
    prefix = "sh" if suffix == "SH" else "sz"
    return f"{prefix}{code}"


def tx_to_ts_code(tx_code: str) -> str:
    """将 'sz300394' / 'sh600519' 转换为 '300394.SZ' / '600519.SH'。"""
    low = tx_code.lower()
    suffix = "SH" if low.startswith("sh") else "SZ"
    return f"{low[2:]}.{suffix}"


def normalize_ts_code(raw: str) -> str:
    """将 '300394' / 'sz300394' / '300394.SZ' 标准化为 '300394.SZ'。"""
    s = raw.strip().upper()
    if "." in s:
        return s
    if s.startswith("SH") and len(s) == 8:
        return f"{s[2:]}.SH"
    if s.startswith("SZ") and len(s) == 8:
        return f"{s[2:]}.SZ"
    if len(s) == 6 and s.isdigit():
        suffix = "SH" if s.startswith(("5", "6", "9")) else "SZ"
        return f"{s}.{suffix}"
    return s


def get_cn_market_session_info(now: Optional[dt.datetime] = None) -> Dict[str, Any]:
    """返回当前 A 股交易时段状态（基于北京时间本地时钟）。"""
    cur = now or dt.datetime.now()
    if cur.weekday() >= 5:
        return {"isTrading": False, "sessionLabel": "周末休市"}
    hm = cur.hour * 100 + cur.minute
    if 915 <= hm < 930:
        return {"isTrading": True, "sessionLabel": "集合竞价"}
    if 930 <= hm <= 1130:
        return {"isTrading": True, "sessionLabel": "上午交易中"}
    if 1130 < hm < 1300:
        return {"isTrading": False, "sessionLabel": "午间休市"}
    if 1300 <= hm <= 1502:
        return {"isTrading": True, "sessionLabel": "下午交易中"}
    return {"isTrading": False, "sessionLabel": "已收盘"}


def generate_trading_dates(end_date: str = "2026-12-28", count: int = 175) -> List[str]:
    """生成不含周末的连续交易日字符串列表（升序）。"""
    cur = dt.date.fromisoformat(end_date)
    dates: List[str] = []
    while len(dates) < count:
        if cur.weekday() < 5:
            dates.append(cur.isoformat())
        cur -= dt.timedelta(days=1)
    dates.reverse()
    return dates


def _limit_up_ratio(ts_code: str, is_st: bool) -> float:
    if is_st:
        return 0.05
    if ts_code.startswith("300") or ts_code.startswith("301") or ts_code.startswith("688"):
        return 0.20
    return 0.10


# 核心行业标签与离线兜底股票池（当无法获取中证官方成分股时兜底）
CORE_INDUSTRY_MAP: Dict[str, Tuple[str, str]] = {
    "300394.SZ": ("天孚通信", "光模块"),
    "300308.SZ": ("中际旭创", "光模块"),
    "300502.SZ": ("新易盛", "光模块"),
    "002463.SZ": ("沪电股份", "算力PCB"),
    "300476.SZ": ("胜宏科技", "算力PCB"),
    "002916.SZ": ("深南电路", "高端PCB"),
    "600183.SH": ("生益科技", "覆铜板"),
    "601138.SH": ("工业富联", "AI服务器"),
    "000977.SZ": ("浪潮信息", "AI服务器"),
    "603019.SH": ("中科曙光", "国产算力"),
    "000063.SZ": ("中兴通讯", "通信设备"),
    "600941.SH": ("中国移动", "电信运营"),
    "688120.SH": ("华海清科", "半导体设备"),
    "002371.SZ": ("北方华创", "半导体设备"),
    "688012.SH": ("中微公司", "刻蚀设备"),
    "688041.SH": ("海光信息", "国产算力"),
    "688256.SH": ("寒武纪", "AI芯片"),
    "688981.SH": ("中芯国际", "晶圆代工"),
    "688008.SH": ("澜起科技", "内存接口芯片"),
    "603986.SH": ("兆易创新", "存储芯片"),
    "603501.SH": ("韦尔股份", "CIS芯片"),
    "688111.SH": ("金山办公", "AI应用"),
    "002475.SZ": ("立讯精密", "消费电子"),
    "300124.SZ": ("汇川技术", "工控自动化"),
    "002050.SZ": ("三花智控", "机器人热管理"),
    "601689.SH": ("拓普集团", "机器人/汽零"),
    "688169.SH": ("石头科技", "智能硬件"),
    "300750.SZ": ("宁德时代", "锂电龙头"),
    "002594.SZ": ("比亚迪", "新能源汽车"),
    "601127.SH": ("赛力斯", "智能汽车"),
    "300274.SZ": ("阳光电源", "光伏逆变器"),
    "600406.SH": ("国电南瑞", "电网自动化"),
    "002028.SZ": ("思源电气", "电网设备"),
    "600276.SH": ("恒瑞医药", "创新药"),
    "300760.SZ": ("迈瑞医疗", "医疗器械"),
    "603259.SH": ("药明康德", "CXO"),
    "688271.SH": ("联影医疗", "高端影像"),
    "688235.SH": ("百济神州", "创新药"),
    "002422.SZ": ("科伦药业", "创新药"),
    "601919.SH": ("中远海控", "航运龙头"),
    "601899.SH": ("紫金矿业", "有色金属"),
    "600938.SH": ("中国海油", "油气红利"),
    "601088.SH": ("中国神华", "煤炭红利"),
    "600900.SH": ("长江电力", "水电红利"),
    "600519.SH": ("贵州茅台", "白酒"),
    "000858.SZ": ("五粮液", "白酒"),
    "600809.SH": ("山西汾酒", "白酒"),
    "000333.SZ": ("美的集团", "白色家电"),
    "000651.SZ": ("格力电器", "白色家电"),
    "600887.SH": ("伊利股份", "乳制品"),
    "002027.SZ": ("分众传媒", "梯媒广告"),
    "600036.SH": ("招商银行", "股份行"),
    "601318.SH": ("中国平安", "综合保险"),
    "600030.SH": ("中信证券", "头部券商"),
}

REAL_A_SHARE_UNIVERSE: List[Tuple[str, str, str]] = [
    (code, name, ind) for code, (name, ind) in CORE_INDUSTRY_MAP.items()
]


class BaseMarketDataAdapter(ABC):
    """行情数据适配层抽象基类，统一输出前复权(qfq)日线 DataFrame 与实时报价。"""

    @abstractmethod
    def fetch_all_daily_bars(self, end_date: Optional[str] = None, lookback_days: int = 165) -> pd.DataFrame:
        raise NotImplementedError

    @abstractmethod
    def fetch_daily_bars_for_date(self, trade_date: str) -> pd.DataFrame:
        raise NotImplementedError

    @abstractmethod
    def get_source_metadata(self) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def fetch_realtime_quotes(self, ts_codes: List[str], force: bool = False) -> Dict[str, Dict[str, Any]]:
        return {}


class LiveMarketDataAdapter(BaseMarketDataAdapter):
    """
    真实 A 股行情适配层（方案 1+2 完整增强版）：
    - 动态股票池：自动拉取中证官方 沪深300(300只) + 中证500前100高活性成分股 + 核心龙头 + 用户自定义自选池（合计约 400+ 只活跃标的）
    - 真实指数与两市成交额：同步 沪深300、中证1000、上证指数(000001.SH)、深证成指(399001.SZ)
    - 真实排雷元数据：对接 akshare 未来 30 日限售解禁明细与真实 ST/上市日数检测，落库 stock_risk_metadata
    - 盘中实时快照：腾讯财经 qt.gtimg.cn 批量毫秒级实时报价（人民币元，带秒级时间戳与缓存）
    """

    KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
    RT_URL = "https://qt.gtimg.cn/q="

    def __init__(self, csi500_extra_limit: int = 120) -> None:
        self.csi500_extra_limit = csi500_extra_limit
        self._session = requests.Session()
        adapter = HTTPAdapter(pool_connections=32, pool_maxsize=32)
        self._session.mount("https://", adapter)
        self._session.mount("http://", adapter)
        self._session.headers.update(
            {
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
                "Referer": "https://gu.qq.com/",
            }
        )
        self._rt_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}

    def refresh_risk_and_universe_metadata(self) -> Dict[str, Dict[str, Any]]:
        """
        拉取并更新：
        1) 沪深300 + 中证500 真实成分股列表（动态扩展股票池）
        2) 未来 30 日真实限售解禁明细（akshare 东财解禁详情，失败时优雅降级）
        并持久化至 stock_risk_metadata。
        """
        universe_map: Dict[str, Tuple[str, str]] = dict(CORE_INDUSTRY_MAP)

        # 合并用户自定义自选股池
        try:
            with db_session() as conn:
                for r in conn.execute("SELECT ts_code, stock_name, industry FROM user_watchlist").fetchall():
                    code = normalize_ts_code(str(r["ts_code"]))
                    if code not in universe_map:
                        universe_map[code] = (str(r["stock_name"] or code), str(r["industry"] or "自选监控"))
        except Exception:
            pass

        # 动态拉取中证官方沪深300 + 中证500 成分股
        try:
            import akshare as ak

            for idx_code, limit_n, default_ind in [
                ("000300", 300, "沪深300成分"),
                ("000905", self.csi500_extra_limit, "中证500成长"),
            ]:
                df_cons = ak.index_stock_cons_csindex(symbol=idx_code)
                if df_cons is not None and not df_cons.empty:
                    code_col = "成分券代码" if "成分券代码" in df_cons.columns else df_cons.columns[4]
                    name_col = "成分券名称" if "成分券名称" in df_cons.columns else df_cons.columns[5]
                    for _, row in df_cons.head(limit_n).iterrows():
                        code = normalize_ts_code(str(row[code_col]).zfill(6))
                        name = str(row[name_col]).strip()
                        if code not in universe_map:
                            universe_map[code] = (name, default_ind)
        except Exception:
            pass

        # 尝试拉取未来 30 日真实限售解禁个股比例
        unlock_map: Dict[str, Tuple[float, str]] = {}
        try:
            import akshare as ak

            today_s = dt.date.today().strftime("%Y%m%d")
            end_s = (dt.date.today() + dt.timedelta(days=30)).strftime("%Y%m%d")
            df_unlock = ak.stock_restricted_release_detail_em(start_date=today_s, end_date=end_s)
            if df_unlock is not None and not df_unlock.empty:
                for _, row in df_unlock.iterrows():
                    raw_c = str(row.get("股票代码", "")).strip()
                    if not raw_c:
                        continue
                    code = normalize_ts_code(raw_c.zfill(6))
                    ratio_val = row.get("占解禁前流通市值比例", row.get("占总股本比例", 0.0))
                    try:
                        ratio = float(ratio_val) if pd.notna(ratio_val) else 0.0
                    except (ValueError, TypeError):
                        ratio = 0.0
                    prev_ratio = unlock_map.get(code, (0.0, ""))[0]
                    if ratio > prev_ratio:
                        rel_date = str(row.get("解禁时间", ""))[:10]
                        unlock_map[code] = (round(ratio, 2), f"未来30日解禁({rel_date})占比{ratio:.1f}%")
        except Exception:
            pass

        # 落库 stock_risk_metadata
        meta_out: Dict[str, Dict[str, Any]] = {}
        records = []
        for code, (name, ind) in universe_map.items():
            is_st = 1 if "ST" in name.upper() else 0
            u_ratio, u_detail = unlock_map.get(code, (0.0, ""))
            has_risk = 1 if (u_ratio > 5.0) else 0
            meta_out[code] = {
                "ts_code": code,
                "stock_name": name,
                "industry": ind,
                "is_st": is_st,
                "has_risk_event": has_risk,
                "risk_detail": u_detail,
                "unlock_ratio_30d": u_ratio,
            }
            records.append((code, name, ind, is_st, has_risk, u_detail, u_ratio))

        try:
            with db_session() as conn:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO stock_risk_metadata (
                        ts_code, stock_name, industry, is_st, has_risk_event,
                        risk_detail, unlock_ratio_30d, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    records,
                )
        except Exception:
            pass

        return meta_out

    def _get_cached_universe(self) -> Dict[str, Dict[str, Any]]:
        """优先读取库中缓存的股票池与排雷元数据，不足时动态刷新。"""
        with db_session() as conn:
            rows = conn.execute("SELECT * FROM stock_risk_metadata").fetchall()
            watch_rows = conn.execute("SELECT ts_code, stock_name, industry FROM user_watchlist").fetchall()

        if len(rows) >= 120:
            meta: Dict[str, Dict[str, Any]] = {str(r["ts_code"]): dict(r) for r in rows}
            for w in watch_rows:
                c = normalize_ts_code(str(w["ts_code"]))
                if c not in meta:
                    meta[c] = {
                        "ts_code": c,
                        "stock_name": str(w["stock_name"] or c),
                        "industry": str(w["industry"] or "自选监控"),
                        "is_st": 0,
                        "has_risk_event": 0,
                        "risk_detail": "",
                        "unlock_ratio_30d": 0.0,
                    }
            return meta
        return self.refresh_risk_and_universe_metadata()

    def _fetch_single_kline(
        self,
        ts_code: str,
        stock_name: str,
        industry: str,
        is_index: bool,
        lookback_days: int,
        risk_meta: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        tx = ts_code_to_tx(ts_code)
        fetch_len = lookback_days + 10 if lookback_days > 20 else lookback_days + 2
        param = f"{tx},day,,,{fetch_len},qfq"
        resp = self._session.get(self.KLINE_URL, params={"param": param}, timeout=8)
        resp.raise_for_status()
        payload = resp.json()
        node = payload.get("data", {}).get(tx, {})
        raw_days = node.get("qfqday") or node.get("day") or []
        qt_arr = node.get("qt", {}).get(tx, [])

        real_name = stock_name
        rt_date = None
        rt_exact_amount: Optional[float] = None
        rt_limit_up: Optional[float] = None
        if isinstance(qt_arr, list) and len(qt_arr) > 48:
            if qt_arr[1]:
                real_name = str(qt_arr[1]).strip()
            if qt_arr[30] and len(str(qt_arr[30])) >= 8:
                t = str(qt_arr[30])
                rt_date = f"{t[0:4]}-{t[4:6]}-{t[6:8]}"
            if qt_arr[35] and "/" in str(qt_arr[35]):
                seg = str(qt_arr[35]).split("/")
                if len(seg) >= 3 and seg[2]:
                    try:
                        rt_exact_amount = float(seg[2])
                    except ValueError:
                        pass
            if not is_index and qt_arr[47]:
                try:
                    val = float(qt_arr[47])
                    if val > 0:
                        rt_limit_up = val
                except ValueError:
                    pass

        rm = risk_meta or {}
        is_st = 1 if ("ST" in real_name.upper() or int(rm.get("is_st", 0)) == 1) else 0
        has_risk_event = int(rm.get("has_risk_event", 0))
        unlock_ratio_30d = float(rm.get("unlock_ratio_30d", 0.0))
        lu_ratio = _limit_up_ratio(ts_code, bool(is_st))

        # 精确估算真实上市交易日数：若拉取长周期(<150)返回条数不足 fetch_len，说明属于次新股
        if lookback_days >= 130:
            est_list_days = len(raw_days) if len(raw_days) < fetch_len - 5 else max(len(raw_days), 250)
        else:
            est_list_days = 250

        # 对宽基指数计算历史成交额/成交量换算系数（用当日真实精确成交额校准历史均价比例，大幅提升历史两市成交额精度）
        idx_yuan_per_hand = 1400.0
        if is_index and rt_exact_amount and rt_exact_amount > 0 and raw_days:
            try:
                last_hands = float(raw_days[-1][5])
                if last_hands > 0:
                    idx_yuan_per_hand = rt_exact_amount / last_hands
            except (ValueError, IndexError):
                pass

        rows: List[Dict[str, Any]] = []
        prev_close: Optional[float] = None
        for item in raw_days:
            if len(item) < 6:
                continue
            d = str(item[0])
            open_p = float(item[1])
            close_p = float(item[2])
            high_p = float(item[3])
            low_p = float(item[4])
            vol_hands = float(item[5])

            if open_p <= 0 or close_p <= 0 or high_p <= 0 or low_p <= 0:
                continue

            pre_c = prev_close if prev_close is not None else open_p
            volume_shares = vol_hands * 100.0
            avg_p = (open_p + close_p + high_p + low_p) / 4.0

            if is_index:
                if rt_date == d and rt_exact_amount and rt_exact_amount > 0:
                    amount_yuan = rt_exact_amount
                else:
                    amount_yuan = vol_hands * idx_yuan_per_hand
            else:
                if rt_date == d and rt_exact_amount and rt_exact_amount > 0:
                    amount_yuan = rt_exact_amount
                else:
                    amount_yuan = volume_shares * avg_p

            if rt_date == d and rt_limit_up:
                limit_up = round(rt_limit_up, 2)
            else:
                limit_up = round(pre_c * (1.0 + lu_ratio), 2)

            rows.append(
                {
                    "ts_code": ts_code,
                    "stock_name": real_name,
                    "trade_date": d,
                    "open": round(open_p, 2),
                    "high": round(high_p, 2),
                    "low": round(low_p, 2),
                    "close": round(close_p, 2),
                    "pre_close": round(pre_c, 2),
                    "volume": round(volume_shares, 2),
                    "amount": round(amount_yuan, 2),
                    "limit_up": limit_up,
                    "is_st": is_st,
                    "list_days": est_list_days,
                    "has_risk_event": has_risk_event,
                    "unlock_ratio_30d": unlock_ratio_30d,
                    "is_index": 1 if is_index else 0,
                    "industry": industry,
                }
            )
            prev_close = close_p

        return rows[-lookback_days:]

    def fetch_all_daily_bars(
        self,
        end_date: Optional[str] = None,
        lookback_days: int = 165,
        max_workers: int = 20,
        refresh_meta: bool = False,
    ) -> pd.DataFrame:
        universe_meta = (
            self.refresh_risk_and_universe_metadata()
            if refresh_meta
            else self._get_cached_universe()
        )

        # 4 个核心指数：沪深300 & 中证1000（趋势定调）+ 上证指数 & 深证成指（两市真实成交额）
        tasks: List[Tuple[str, str, str, bool, Optional[Dict[str, Any]]]] = [
            (HS300_CODE, "沪深300", "宽基指数", True, None),
            (CSI1000_CODE, "中证1000", "宽基指数", True, None),
            (SH_COMP_CODE, "上证指数", "宽基指数", True, None),
            (SZ_COMP_CODE, "深证成指", "宽基指数", True, None),
        ]
        for code, rm in universe_meta.items():
            tasks.append((code, str(rm.get("stock_name", code)), str(rm.get("industry", "")), False, rm))

        all_rows: List[Dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            fut_map = {
                pool.submit(
                    self._fetch_single_kline, code, name, ind, is_idx, lookback_days, rm
                ): code
                for code, name, ind, is_idx, rm in tasks
            }
            for fut in as_completed(fut_map):
                try:
                    rows = fut.result()
                    if rows:
                        all_rows.extend(rows)
                except Exception:
                    continue

        if not all_rows:
            raise RuntimeError("无法从实盘行情源获取日线数据，请检查网络连接。")

        df = pd.DataFrame(all_rows)
        if end_date:
            df = df[df["trade_date"] <= end_date]
        df.sort_values(["trade_date", "ts_code"], inplace=True)
        df.reset_index(drop=True, inplace=True)
        return df

    def fetch_daily_bars_for_date(self, trade_date: str) -> pd.DataFrame:
        df = self.fetch_all_daily_bars(end_date=trade_date, lookback_days=5)
        return df[df["trade_date"] == trade_date].copy()

    def fetch_realtime_quotes(self, ts_codes: List[str], force: bool = False) -> Dict[str, Dict[str, Any]]:
        """批量拉取真实盘中/盘后实时快照（人民币元，带秒级时间戳与缓存）。"""
        unique_codes = list(dict.fromkeys(normalize_ts_code(c) for c in ts_codes if c))
        if not unique_codes:
            return {}

        now = time.time()
        result: Dict[str, Dict[str, Any]] = {}
        need_fetch: List[str] = []

        for c in unique_codes:
            cached = self._rt_cache.get(c)
            if (not force) and cached and (now - cached[0] < REALTIME_CACHE_SECONDS):
                result[c] = cached[1]
            else:
                need_fetch.append(c)

        batch_size = 60
        for i in range(0, len(need_fetch), batch_size):
            batch = need_fetch[i : i + batch_size]
            tx_list = [ts_code_to_tx(c) for c in batch]
            url = f"{self.RT_URL}{','.join(tx_list)}"
            resp = self._session.get(url, timeout=6)
            resp.raise_for_status()
            resp.encoding = "gbk"
            text = resp.text

            for line in text.strip().splitlines():
                if '="' not in line:
                    continue
                head, body = line.split('="', 1)
                tx_key = head.replace("v_", "").strip()
                body = body.rstrip('";')
                parts = body.split("~")
                if len(parts) < 38:
                    continue
                try:
                    ts_c = tx_to_ts_code(tx_key)
                    price = float(parts[3]) if parts[3] else 0.0
                    pre_close = float(parts[4]) if parts[4] else 0.0
                    open_p = float(parts[5]) if parts[5] else 0.0
                    vol_hands = float(parts[6]) if parts[6] else 0.0
                    chg_val = float(parts[31]) if parts[31] else 0.0
                    chg_pct = float(parts[32]) if parts[32] else 0.0
                    high_p = float(parts[33]) if parts[33] else price
                    low_p = float(parts[34]) if parts[34] else price
                    amt_yuan = float(parts[37]) * 1e4 if parts[37] else 0.0
                    if parts[35] and "/" in parts[35]:
                        segs = parts[35].split("/")
                        if len(segs) >= 3 and segs[2]:
                            try:
                                amt_yuan = float(segs[2])
                            except ValueError:
                                pass
                    raw_time = str(parts[30]) if len(parts) > 30 else ""
                    if len(raw_time) >= 14:
                        quote_time = (
                            f"{raw_time[0:4]}-{raw_time[4:6]}-{raw_time[6:8]} "
                            f"{raw_time[8:10]}:{raw_time[10:12]}:{raw_time[12:14]}"
                        )
                    else:
                        quote_time = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                    quote_obj = {
                        "tsCode": ts_c,
                        "stockName": str(parts[1]).strip(),
                        "price": round(price, 2),
                        "preClose": round(pre_close, 2),
                        "open": round(open_p, 2),
                        "high": round(high_p, 2),
                        "low": round(low_p, 2),
                        "change": round(chg_val, 2),
                        "changePct": round(chg_pct, 2),
                        "volume": round(vol_hands * 100.0, 2),
                        "amount": round(amt_yuan, 2),
                        "quoteTime": quote_time,
                        "currency": "CNY",
                    }
                    self._rt_cache[ts_c] = (now, quote_obj)
                    result[ts_c] = quote_obj
                except (ValueError, IndexError):
                    continue

        return result

    def get_source_metadata(self) -> List[Dict[str, Any]]:
        return [
            {"source": "qfq_daily_kline", "label": "中证活跃股池前复权日线(qfq)", "critical": True},
            {"source": "index_daily_kline", "label": "宽基指数与上证/深证成交额", "critical": True},
            {"source": "realtime_quote_feed", "label": "盘中实时快照(qt.gtimg.cn)", "critical": False},
            {"source": "risk_event_feed", "label": "限售解禁与ST排雷日历", "critical": False},
        ]


AkshareMarketDataAdapter = LiveMarketDataAdapter


class MockMarketDataAdapter(BaseMarketDataAdapter):
    """离线前复权(qfq)模拟行情生成器（供无网演示与单元测试使用）。"""

    def __init__(self, end_date: str = "2026-12-28", total_days: int = 165, seed: int = 202609) -> None:
        self.end_date = end_date
        self.total_days = total_days
        self.seed = seed

    def fetch_all_daily_bars(self, end_date: Optional[str] = None, lookback_days: int = 165) -> pd.DataFrame:
        target_end = end_date or self.end_date
        dates = generate_trading_dates(end_date=target_end, count=lookback_days)
        rng = np.random.default_rng(self.seed)
        rows: List[Dict[str, Any]] = []

        for code, name, base, amt in [
            (HS300_CODE, "沪深300", 3900.0, 3.1e11),
            (CSI1000_CODE, "中证1000", 5900.0, 2.4e11),
            (SH_COMP_CODE, "上证指数", 3550.0, 5.2e11),
            (SZ_COMP_CODE, "深证成指", 10280.0, 6.1e11),
        ]:
            p = base
            for d in dates:
                pre = p
                p = round(pre * (1.0 + float(rng.normal(0.0005, 0.006))), 2)
                rows.append(
                    {
                        "ts_code": code,
                        "stock_name": name,
                        "trade_date": d,
                        "open": round(pre, 2),
                        "high": round(max(pre, p) * 1.004, 2),
                        "low": round(min(pre, p) * 0.996, 2),
                        "close": p,
                        "pre_close": pre,
                        "volume": 1.5e8,
                        "amount": round(amt * float(rng.uniform(0.9, 1.15)), 2),
                        "limit_up": round(pre * 1.1, 2),
                        "is_st": 0,
                        "list_days": 3000,
                        "has_risk_event": 0,
                        "unlock_ratio_30d": 0.0,
                        "is_index": 1,
                        "industry": "宽基指数",
                    }
                )

        for idx, (code, name, ind) in enumerate(REAL_A_SHARE_UNIVERSE):
            p = round(15.0 + (idx % 18) * 10.0, 2)
            for d in dates:
                pre = p
                p = round(max(2.0, pre * (1.0 + float(rng.normal(0.001, 0.017)))), 2)
                rows.append(
                    {
                        "ts_code": code,
                        "stock_name": name,
                        "trade_date": d,
                        "open": round(pre, 2),
                        "high": round(max(pre, p) * 1.01, 2),
                        "low": round(min(pre, p) * 0.99, 2),
                        "close": p,
                        "pre_close": pre,
                        "volume": 2e7,
                        "amount": round(2e7 * p, 2),
                        "limit_up": round(pre * 1.1, 2),
                        "is_st": 0,
                        "list_days": 1000,
                        "has_risk_event": 0,
                        "unlock_ratio_30d": 0.0,
                        "is_index": 0,
                        "industry": ind,
                    }
                )
        df = pd.DataFrame(rows)
        df.sort_values(["trade_date", "ts_code"], inplace=True)
        df.reset_index(drop=True, inplace=True)
        return df

    def fetch_daily_bars_for_date(self, trade_date: str) -> pd.DataFrame:
        df = self.fetch_all_daily_bars(end_date=trade_date, lookback_days=5)
        return df[df["trade_date"] == trade_date].copy()

    def get_source_metadata(self) -> List[Dict[str, Any]]:
        return [
            {"source": "qfq_daily_kline", "label": "A股前复权日线(离线模拟源)", "critical": True},
            {"source": "index_daily_kline", "label": "宽基指数日线", "critical": True},
        ]


_LIVE_ADAPTER_SINGLETON: Optional[LiveMarketDataAdapter] = None


def get_market_data_adapter(mode: Optional[str] = None) -> BaseMarketDataAdapter:
    global _LIVE_ADAPTER_SINGLETON
    target = mode or DATA_SOURCE_MODE
    if target == "mock":
        return MockMarketDataAdapter()
    if _LIVE_ADAPTER_SINGLETON is None:
        _LIVE_ADAPTER_SINGLETON = LiveMarketDataAdapter()
    return _LIVE_ADAPTER_SINGLETON
