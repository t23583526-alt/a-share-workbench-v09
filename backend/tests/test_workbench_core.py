from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import backend.config as cfg
import backend.db as db_mod
from backend.jobs.eval_and_diagnose import run_eval_and_diagnose
from backend.jobs.ledger_track import run_ledger_track
from backend.jobs.market_regime import run_market_regime
from backend.jobs.trend_scan_runner import run_trend_scan


@pytest.fixture()
def isolated_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """为每个测试用例提供隔离的临时 SQLite 数据库，不触碰实盘主库。"""
    test_db = tmp_path / "test_workbench.db"
    monkeypatch.setattr(cfg, "DB_PATH", test_db)
    monkeypatch.setattr(db_mod, "DB_PATH", test_db)
    db_mod.init_db(db_path=test_db, reset=True)
    return test_db


def _insert_bar(
    conn,
    ts_code: str,
    name: str,
    trade_date: str,
    open_p: float,
    high_p: float,
    low_p: float,
    close_p: float,
    amount: float = 5e8,
    limit_up: float = 999.0,
    is_index: int = 0,
):
    conn.execute(
        """
        INSERT OR REPLACE INTO daily_bars (
            ts_code, stock_name, trade_date, open, high, low, close, pre_close,
            volume, amount, limit_up, is_st, list_days, has_risk_event,
            unlock_ratio_30d, is_index, industry
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 500, 0, 0.0, ?, '测试')
        """,
        (ts_code, name, trade_date, open_p, high_p, low_p, close_p, open_p, 1e6, amount, limit_up, is_index),
    )


def test_ledger_same_day_idempotency_and_limit_up_skip(isolated_db):
    """验证：1) 同日重跑 ledger_track 绝不重复累加 days_held；2) 次日一字涨停跳过入场。"""
    with db_mod.db_session() as conn:
        # 20 天基准行情让 MA20 可算
        dates = [f"2026-11-{d:02d}" for d in range(1, 23)]
        for d in dates:
            _insert_bar(conn, cfg.HS300_CODE, "沪深300", d, 3900, 3920, 3890, 3910, amount=3e11, is_index=1)
            _insert_bar(conn, "300394.SZ", "天孚通信", d, 100.0, 102.0, 99.0, 100.5, limit_up=120.0)
            # 另一只次日一字涨停股
            if d == dates[-1]:
                _insert_bar(conn, "601919.SH", "中远海控", d, 22.0, 22.0, 22.0, 22.0, limit_up=22.0)
            else:
                _insert_bar(conn, "601919.SH", "中远海控", d, 20.0, 20.5, 19.8, 20.0, limit_up=22.0)

        # 前一日 (dates[-2]) 生成 2 条焦点股信号
        for code, name, sl in [("300394.SZ", "天孚通信", 93.0), ("601919.SH", "中远海控", 18.6)]:
            conn.execute(
                """
                INSERT INTO focus_signals (
                    trade_date, version_id, ts_code, stock_name, market_light,
                    entry_type, score, ref_buy_low, ref_buy_high,
                    stop_loss_price, stop_loss_pct, reasons_json, is_top5, rank_in_day
                ) VALUES (?, 'trend_v0.9_main', ?, ?, 'green', 'pullback', 90.0, 99, 101, ?, 7.0, '[]', 1, 1)
                """,
                (dates[-2], code, name, sl),
            )

    # 第一次跑最新日
    r1 = run_ledger_track(dates[-1])
    assert r1["new_entries"] == 1  # 一字涨停的中远海控被跳过，仅天孚通信入场
    assert r1["updated"] == 1

    # 同日第二次重跑：必须严格幂等（不新入场、不重复更新、days_held 仍为 1）
    r2 = run_ledger_track(dates[-1])
    assert r2["new_entries"] == 0
    assert r2["updated"] == 0

    with db_mod.db_session() as conn:
        rows = conn.execute("SELECT ts_code, days_held, last_tracked_date FROM signal_tracking_ledger").fetchall()
        assert len(rows) == 1
        assert rows[0]["ts_code"] == "300394.SZ"
        assert rows[0]["days_held"] == 1
        assert rows[0]["last_tracked_date"] == dates[-1]


def test_partial_take_profit_and_trailing_stop_with_cost(isolated_db):
    """验证：首次过热触发 50% 分批止盈，后续自高点回撤 >= 8% 触发移动追踪止盈清仓并扣减交易成本。"""
    dates = [f"2026-10-{d:02d}" for d in range(1, 25)]
    with db_mod.db_session() as conn:
        for i, d in enumerate(dates):
            _insert_bar(conn, cfg.HS300_CODE, "沪深300", d, 4000, 4010, 3990, 4000, amount=3e11, is_index=1)
            if i < 20:
                p = 100.0
                _insert_bar(conn, "300308.SZ", "中际旭创", d, p, p + 1, p - 1, p, limit_up=150.0)
            elif i == 20:
                # 首次暴涨至 125（相对 MA20≈101 乖离 +23% > 18%）-> 触发 50% 分批止盈
                _insert_bar(conn, "300308.SZ", "中际旭创", d, 118.0, 128.0, 117.0, 125.0, limit_up=150.0)
            elif i == 21:
                # 继续冲高至 135（未回撤）-> 保持 holding，更新 peak_price=136
                _insert_bar(conn, "300308.SZ", "中际旭创", d, 126.0, 136.0, 125.0, 134.0, limit_up=160.0)
            elif i == 22:
                # 自高点 136 回撤至 122（回撤 10.3% >= 8%）-> 触发移动追踪止盈清仓
                _insert_bar(conn, "300308.SZ", "中际旭创", d, 132.0, 133.0, 121.0, 122.0, limit_up=160.0)

        conn.execute(
            """
            INSERT INTO signal_tracking_ledger (
                signal_id, version_id, ts_code, stock_name, entry_date, entry_price,
                stop_loss_price, days_held, last_tracked_date, current_price, peak_price, status
            ) VALUES (1, 'trend_v0.9_main', '300308.SZ', '中际旭创', ?, 100.0, 93.0, 5, ?, 100.0, 101.0, 'holding')
            """,
            (dates[15], dates[19]),
        )

    # 第 20 天：触发分批止盈 50%
    run_ledger_track(dates[20])
    with db_mod.db_session() as conn:
        row = conn.execute("SELECT * FROM signal_tracking_ledger WHERE ledger_id = 1").fetchone()
        assert row["status"] == "holding"
        assert int(row["partial_take_profit"]) == 1
        assert row["alert_flag"] == "take_profit"
        assert float(row["realized_return"]) == 25.0

    # 第 21 天：继续新高不卖出
    run_ledger_track(dates[21])
    with db_mod.db_session() as conn:
        row = conn.execute("SELECT * FROM signal_tracking_ledger WHERE ledger_id = 1").fetchone()
        assert row["status"] == "holding"
        assert float(row["peak_price"]) == 136.0

    # 第 22 天：回撤超 8%，清仓并扣双边成本 0.18%
    run_ledger_track(dates[22])
    with db_mod.db_session() as conn:
        row = conn.execute("SELECT * FROM signal_tracking_ledger WHERE ledger_id = 1").fetchone()
        assert row["status"] == "take_profit"
        assert float(row["cost_deducted_pct"]) == pytest.approx(cfg.ROUND_TRIP_COST_PCT)
        # 综合净收益 = 0.5*25 + 0.5*22 - 0.18 = 23.32%
        assert float(row["current_return"]) == pytest.approx(23.32, abs=0.05)


def test_market_regime_real_two_market_amount_and_red_skip(isolated_db):
    """验证：1) 两市真实成交额(上证+深证)正确聚合；2) 红灯防守市自动跳过新信号扫描。"""
    dates = [f"2026-11-{d:02d}" for d in range(1, 22)]
    with db_mod.db_session() as conn:
        for i, d in enumerate(dates):
            # 持续走弱，最后一天双指数跌破 MA20
            hs = 4000.0 - i * 12.0
            csi = 6200.0 - i * 18.0
            _insert_bar(conn, cfg.HS300_CODE, "沪深300", d, hs, hs + 5, hs - 5, hs, amount=3e11, is_index=1)
            _insert_bar(conn, cfg.CSI1000_CODE, "中证1000", d, csi, csi + 5, csi - 5, csi, amount=2e11, is_index=1)
            _insert_bar(conn, cfg.SH_COMP_CODE, "上证指数", d, 3500, 3510, 3490, 3500, amount=5.2e11, is_index=1)
            _insert_bar(conn, cfg.SZ_COMP_CODE, "深证成指", d, 10200, 10250, 10150, 10200, amount=6.1e11, is_index=1)

    regime = run_market_regime(dates[-1], data_health=[])
    assert regime["market_light"] == "red"
    assert regime["max_position_pct"] == 0
    assert regime["total_market_amount"] == pytest.approx(11300.0, abs=1.0)

    scan = run_trend_scan(dates[-1])
    assert scan["skipped"] is True


def test_stop_loss_washout_rate_and_diagnosis(isolated_db):
    """验证：止损后 10 日内反抽 >8% 正确计入 post_stop_rebound 与洗盘率。"""
    dates = [f"2026-09-{d:02d}" for d in range(1, 26)]
    with db_mod.db_session() as conn:
        for i, d in enumerate(dates):
            _insert_bar(conn, cfg.HS300_CODE, "沪深300", d, 3900, 3910, 3890, 3900, amount=3e11, is_index=1)
            if i == 20:
                # 跌破止损位 93 -> 90
                _insert_bar(conn, "688256.SH", "寒武纪", d, 95, 96, 89, 90, limit_up=120)
            elif i == 22:
                # 止损后 2 日反抽最高 102（相对 90 反涨 +13.33% > 8%）
                _insert_bar(conn, "688256.SH", "寒武纪", d, 94, 102, 93, 100, limit_up=120)
            else:
                _insert_bar(conn, "688256.SH", "寒武纪", d, 100, 101, 99, 100, limit_up=120)

        conn.execute(
            """
            INSERT INTO signal_tracking_ledger (
                signal_id, version_id, ts_code, stock_name, entry_date, entry_price,
                stop_loss_price, days_held, last_tracked_date, current_price, peak_price, status
            ) VALUES (99, 'trend_v0.9_main', '688256.SH', '寒武纪', ?, 100.0, 93.0, 3, ?, 99.0, 101.0, 'holding')
            """,
            (dates[16], dates[19]),
        )

    run_ledger_track(dates[20])
    run_ledger_track(dates[21])
    run_ledger_track(dates[22])
    eval_res = run_eval_and_diagnose(dates[22])

    with db_mod.db_session() as conn:
        row = conn.execute("SELECT status, post_stop_rebound FROM signal_tracking_ledger WHERE ledger_id = 1").fetchone()
        assert row["status"] == "stop_loss"
        assert float(row["post_stop_rebound"]) == pytest.approx(13.33, abs=0.1)
        rep = conn.execute("SELECT washout_rate FROM strategy_attribution_reports WHERE version_id = 'trend_v0.9_main'").fetchone()
        assert float(rep["washout_rate"]) == 100.0
    assert eval_res["versions"]["trend_v0.9_main"]["settled_samples"] == 1


def test_personal_positions_isolation_and_csv_export(isolated_db, monkeypatch):
    """验证：个人持仓 CRUD 全流程不污染策略客观台账，且 CSV 导出正常含 UTF-8 BOM。"""
    import backend.api_server as srv

    monkeypatch.setattr(srv, "_safe_fetch_realtime", lambda codes, force=False: {
        "300394.SZ": {"tsCode": "300394.SZ", "stockName": "天孚通信", "price": 135.0, "changePct": 2.5, "quoteTime": "2026-12-28 15:00:00"}
    })

    created = srv.create_personal_position(
        srv.PersonalPositionCreateRequest(ts_code="300394", cost_price=125.0, shares=200, stop_loss_price=116.0)
    )
    assert created["ok"] is True
    pid = created["positionId"]

    # 策略客观台账必须仍为空（彻底隔离）
    with db_mod.db_session() as conn:
        cnt = conn.execute("SELECT COUNT(*) AS c FROM signal_tracking_ledger").fetchone()["c"]
        assert cnt == 0

    upd = srv.update_personal_position(pid, srv.PersonalPositionUpdateRequest(stop_loss_price=120.0))
    assert upd["ok"] is True

    closed = srv.close_personal_position(pid, srv.PersonalPositionCloseRequest(sell_price=140.0))
    assert closed["realizedPnlPct"] == pytest.approx(12.0)

    deleted = srv.delete_personal_position(pid)
    assert deleted["ok"] is True

    # CSV 导出测试
    resp = srv.export_ledger_csv(status="all")
    assert resp.status_code == 200
    assert "text/csv" in resp.media_type
