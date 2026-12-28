from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from backend.config import DATA_DIR, DB_PATH, DEFAULT_STRATEGIES


SCHEMA_SQL = """
-- 1. 每日市场环境与数据源健康表
CREATE TABLE IF NOT EXISTS daily_market_status (
    trade_date            DATE PRIMARY KEY,
    market_light          VARCHAR(8) NOT NULL,   -- 'green' | 'yellow' | 'red'
    market_label          VARCHAR(16) NOT NULL,  -- '进攻市' | '震荡市' | '防守市'
    max_position_pct      INT NOT NULL,          -- 70 | 30 | 0
    hs300_above_ma20      BOOLEAN,
    csi1000_above_ma20    BOOLEAN,
    hs300_bias_ma20       REAL DEFAULT 0.0,      -- 沪深300相对MA20偏离度(%)
    csi1000_bias_ma20     REAL DEFAULT 0.0,      -- 中证1000相对MA20偏离度(%)
    total_market_amount   REAL DEFAULT 0.0,      -- 两市当日总成交额(亿元)
    avg_market_amount_20d REAL DEFAULT 0.0,      -- 两市近20日均额(亿元)
    data_health_json      TEXT NOT NULL
);

-- 2. 策略版本与赛马状态表
CREATE TABLE IF NOT EXISTS strategy_versions (
    version_id         VARCHAR(32) PRIMARY KEY,
    role               VARCHAR(16) NOT NULL,         -- 'active' | 'shadow' | 'archived'
    verify_status      VARCHAR(16) DEFAULT 'pending',-- 'pending' | 'verified' | 'need_iterate' | 'falsified'
    params_json        TEXT NOT NULL,
    settled_samples    INT DEFAULT 0,
    avg_alpha_20d      REAL DEFAULT 0.0,
    median_mfe         REAL DEFAULT 0.0,
    median_mae         REAL DEFAULT 0.0,
    win_rate           REAL DEFAULT 0.0,
    profit_loss_ratio  REAL DEFAULT 0.0,
    max_drawdown       REAL DEFAULT 0.0,
    created_at         DATETIME DEFAULT CURRENT_TIMESTAMP,
    frozen_at          DATETIME
);

-- 3. 每日焦点股推荐表（含全量 S 档与操作说明书）
CREATE TABLE IF NOT EXISTS focus_signals (
    signal_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date         DATE NOT NULL,
    version_id         VARCHAR(32) NOT NULL,
    ts_code            VARCHAR(16) NOT NULL,
    stock_name         VARCHAR(32) NOT NULL,
    market_light       VARCHAR(8) NOT NULL,
    entry_type         VARCHAR(16) NOT NULL,          -- 'pullback' | 'breakout'
    score              REAL NOT NULL,
    ref_buy_low        REAL NOT NULL,
    ref_buy_high       REAL NOT NULL,
    stop_loss_price    REAL NOT NULL,
    stop_loss_pct      REAL NOT NULL,
    ref_box_low        REAL,
    ref_box_high       REAL,
    reasons_json       TEXT NOT NULL,
    is_top5            BOOLEAN DEFAULT 1,
    rank_in_day        INT DEFAULT 1
);

-- 4. 策略客观全周期跟踪台账（自动 T+1 入场，含严格幂等与分批/移动止盈）
CREATE TABLE IF NOT EXISTS signal_tracking_ledger (
    ledger_id           INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id           INTEGER NOT NULL,
    version_id          VARCHAR(32) NOT NULL,
    ts_code             VARCHAR(16) NOT NULL,
    stock_name          VARCHAR(32) NOT NULL,
    entry_date          DATE NOT NULL,
    entry_price         REAL NOT NULL,
    stop_loss_price     REAL NOT NULL,
    days_held           INT DEFAULT 0,
    last_tracked_date   DATE,                          -- 幂等标记：最后一次更新该行所用的交易日
    current_price       REAL,
    peak_price          REAL,                          -- 持仓期间最高价（用于移动追踪止盈）
    partial_take_profit BOOLEAN DEFAULT 0,             -- 1=已触发过热分批止盈(50%落袋)
    realized_return     REAL DEFAULT 0.0,              -- 已落袋部分收益率(%)
    cost_deducted_pct   REAL DEFAULT 0.0,              -- 已扣双边交易摩擦成本(%)
    current_return      REAL DEFAULT 0.0,              -- 综合净收益率(%)
    bench_return        REAL DEFAULT 0.0,
    alpha               REAL DEFAULT 0.0,
    mfe                 REAL DEFAULT 0.0,
    mae                 REAL DEFAULT 0.0,
    status              VARCHAR(16) DEFAULT 'holding', -- 'holding' | 'take_profit' | 'stop_loss' | 'expired'
    alert_flag          VARCHAR(16),                   -- NULL | 'take_profit' | 'stop_loss'
    alert_detail        TEXT,
    exit_date           DATE,
    exit_reason         VARCHAR(64),
    post_stop_rebound   REAL,
    updated_at          DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- 5. 策略归因体检报告表
CREATE TABLE IF NOT EXISTS strategy_attribution_reports (
    report_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id         VARCHAR(32) NOT NULL,
    report_date        DATE NOT NULL,
    settled_samples    INT,
    median_mfe         REAL,
    median_mae         REAL,
    stop_loss_rate     REAL,
    washout_rate       REAL,
    diagnosis_code     VARCHAR(32),
    summary_text       TEXT,
    suggestion_text    TEXT
);

-- 6. 本地前复权(qfq)日线行情与排雷元数据表
CREATE TABLE IF NOT EXISTS daily_bars (
    ts_code            VARCHAR(16) NOT NULL,
    stock_name         VARCHAR(32) NOT NULL,
    trade_date         DATE NOT NULL,
    open               REAL NOT NULL,
    high               REAL NOT NULL,
    low                REAL NOT NULL,
    close              REAL NOT NULL,
    pre_close          REAL NOT NULL,
    volume             REAL NOT NULL,
    amount             REAL NOT NULL,
    limit_up           REAL NOT NULL,
    is_st              BOOLEAN DEFAULT 0,
    list_days          INT DEFAULT 1000,
    has_risk_event     BOOLEAN DEFAULT 0,
    unlock_ratio_30d   REAL DEFAULT 0.0,
    is_index           BOOLEAN DEFAULT 0,
    industry           VARCHAR(32) DEFAULT '',
    PRIMARY KEY (ts_code, trade_date)
);

-- 7. 个人实盘持仓与自选风控表（与策略客观回测台账分离，互不污染）
CREATE TABLE IF NOT EXISTS personal_positions (
    position_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_code            VARCHAR(16) NOT NULL,
    stock_name         VARCHAR(32) NOT NULL,
    signal_id          INTEGER,
    buy_date           DATE NOT NULL,
    cost_price         REAL NOT NULL,
    shares             INT DEFAULT 100,
    stop_loss_price    REAL NOT NULL,
    status             VARCHAR(16) DEFAULT 'holding',  -- 'holding' | 'closed'
    sell_date          DATE,
    sell_price         REAL,
    realized_pnl_pct   REAL,
    notes              TEXT DEFAULT '',
    created_at         DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at         DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- 8. 实盘排雷与上市日期元数据缓存表
CREATE TABLE IF NOT EXISTS stock_risk_metadata (
    ts_code            VARCHAR(16) PRIMARY KEY,
    stock_name         VARCHAR(32),
    industry           VARCHAR(32) DEFAULT '',
    list_date          DATE,
    is_st              BOOLEAN DEFAULT 0,
    has_risk_event     BOOLEAN DEFAULT 0,
    risk_detail        TEXT DEFAULT '',
    unlock_ratio_30d   REAL DEFAULT 0.0,
    updated_at         DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- 9. 用户自定义扩展监控股票池
CREATE TABLE IF NOT EXISTS user_watchlist (
    ts_code            VARCHAR(16) PRIMARY KEY,
    stock_name         VARCHAR(32) DEFAULT '',
    industry           VARCHAR(32) DEFAULT '自选监控',
    created_at         DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_daily_bars_date ON daily_bars(trade_date);
CREATE INDEX IF NOT EXISTS idx_focus_signals_date_ver ON focus_signals(trade_date, version_id);
CREATE INDEX IF NOT EXISTS idx_ledger_ver_status ON signal_tracking_ledger(version_id, status);
CREATE INDEX IF NOT EXISTS idx_ledger_signal_id ON signal_tracking_ledger(signal_id);
CREATE INDEX IF NOT EXISTS idx_attr_ver_date ON strategy_attribution_reports(version_id, report_date);
CREATE INDEX IF NOT EXISTS idx_personal_pos_status ON personal_positions(status);
"""

# 针对既有旧库自动平滑补列（向后兼容）
MIGRATION_COLUMNS = [
    ("daily_market_status", "hs300_bias_ma20", "REAL DEFAULT 0.0"),
    ("daily_market_status", "csi1000_bias_ma20", "REAL DEFAULT 0.0"),
    ("daily_market_status", "total_market_amount", "REAL DEFAULT 0.0"),
    ("daily_market_status", "avg_market_amount_20d", "REAL DEFAULT 0.0"),
    ("signal_tracking_ledger", "last_tracked_date", "DATE"),
    ("signal_tracking_ledger", "peak_price", "REAL"),
    ("signal_tracking_ledger", "partial_take_profit", "BOOLEAN DEFAULT 0"),
    ("signal_tracking_ledger", "realized_return", "REAL DEFAULT 0.0"),
    ("signal_tracking_ledger", "cost_deducted_pct", "REAL DEFAULT 0.0"),
]


def _ensure_migrations(conn: sqlite3.Connection) -> None:
    for table, col, col_def in MIGRATION_COLUMNS:
        existing_cols = {
            str(r["name"]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")


def get_connection(db_path: Optional[Path] = None) -> sqlite3.Connection:
    target = Path(db_path) if db_path else DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=OFF;")
    return conn


@contextmanager
def db_session(db_path: Optional[Path] = None) -> Iterator[sqlite3.Connection]:
    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Optional[Path] = None, reset: bool = False) -> Path:
    target = Path(db_path) if db_path else DB_PATH
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if reset and target.exists():
        target.unlink()
    with db_session(target) as conn:
        conn.executescript(SCHEMA_SQL)
        _ensure_migrations(conn)
        for version_id, meta in DEFAULT_STRATEGIES.items():
            exists = conn.execute(
                "SELECT 1 FROM strategy_versions WHERE version_id = ?",
                (version_id,),
            ).fetchone()
            if not exists:
                conn.execute(
                    """
                    INSERT INTO strategy_versions (version_id, role, verify_status, params_json)
                    VALUES (?, ?, 'pending', ?)
                    """,
                    (version_id, meta["role"], json.dumps(meta["params"], ensure_ascii=False)),
                )
    return target
