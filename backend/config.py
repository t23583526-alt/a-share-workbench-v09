from __future__ import annotations

import warnings
from pathlib import Path
from typing import Any, Dict

# 抑制 Python 3.9 + LibreSSL 下 urllib3 v2 的无关警告
warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL.*")

# 动态解析项目根目录，确保从项目根目录或 backend/ 目录运行均能正确找到 data 与 frontend
BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
DATA_DIR = PROJECT_ROOT / "data"
FRONTEND_DIR = PROJECT_ROOT / "frontend"
DB_PATH = DATA_DIR / "workbench_v09.db"

# 行情数据源模式: "live" (真实A股前复权日线+实时快照) | "mock" (离线模拟生成器)
DATA_SOURCE_MODE = "live"

# 实时行情快照缓存秒数（防高频请求）
REALTIME_CACHE_SECONDS = 8

# 关键宽基指数代码
HS300_CODE = "000300.SH"
CSI1000_CODE = "000852.SH"
# 两市总成交额真实口径（上证指数 + 深证成指）
SH_COMP_CODE = "000001.SH"
SZ_COMP_CODE = "399001.SZ"

# 交易成本假设（双边总计：佣金+过户费+卖出印花税+冲击滑点，单位 %）
ROUND_TRIP_COST_PCT = 0.18

# 盘后自动调度开关与时间（交易日 17:15 自动增量同步）
ENABLE_AUTO_SCHEDULER = True
AUTO_SYNC_HOUR = 17
AUTO_SYNC_MINUTE = 15

# 初始主策略与影子策略参数
DEFAULT_STRATEGIES: Dict[str, Dict[str, Any]] = {
    "trend_v0.9_main": {
        "role": "active",
        "params": {
            "name": "中线趋势主策略 v0.9",
            "rps_min": 85.0,
            "min_score": 80.0,
            "stop_loss_pct": 0.07,
            "ma20_stop_factor": 0.98,
            "overheat_bias": 0.18,
            "partial_take_profit_ratio": 0.50,
            "trailing_stop_pct": 0.08,
            "max_single_drop": 0.07,
            "pullback_bias_min": -0.015,
            "pullback_bias_max": 0.035,
            "pullback_vol_ratio_max": 0.75,
            "breakout_gain_min": 0.03,
            "breakout_gain_max": 0.075,
            "min_avg_amount_20d": 2e8,
            "min_list_days": 120,
            "max_unlock_ratio_30d": 5.0,
            "hold_days_limit": 20,
            "top_n": 5,
        },
    },
    "trend_v0.9_shadow_a": {
        "role": "shadow",
        "params": {
            "name": "中线趋势影子策略 A（紧止盈+宽止损）",
            "rps_min": 85.5,
            "min_score": 80.5,
            "stop_loss_pct": 0.09,
            "ma20_stop_factor": 0.955,
            "overheat_bias": 0.14,
            "partial_take_profit_ratio": 0.50,
            "trailing_stop_pct": 0.07,
            "max_single_drop": 0.07,
            "pullback_bias_min": -0.015,
            "pullback_bias_max": 0.035,
            "pullback_vol_ratio_max": 0.75,
            "breakout_gain_min": 0.03,
            "breakout_gain_max": 0.075,
            "min_avg_amount_20d": 2e8,
            "min_list_days": 120,
            "max_unlock_ratio_30d": 5.0,
            "hold_days_limit": 20,
            "top_n": 5,
        },
    },
}

# 策略验证与固化门槛
VERIFY_THRESHOLDS = {
    "min_settled_samples": 30,
    "verified_min_alpha": 3.0,
    "verified_min_plr": 1.5,
    "verified_min_win_rate": 45.0,
    "falsified_max_alpha": -2.0,
}

# 归因诊断阈值
DIAGNOSIS_THRESHOLDS = {
    "factor_weak_max_mfe": 4.0,
    "exit_slow_min_mfe": 10.0,
    "exit_slow_max_return": 2.0,
    "stop_tight_min_stop_rate": 45.0,
    "stop_tight_min_washout_rate": 30.0,
    "washout_rebound_pct": 8.0,
}
