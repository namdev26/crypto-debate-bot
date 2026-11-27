from datetime import datetime, timezone

import pytest

from cdbot.config import RiskCfg
from cdbot.models import Position
from cdbot.risk.ledger import DayLedger, day_bounds, day_floor
from cdbot.storage.db import DB

TZ = "Asia/Ho_Chi_Minh"


def _ms(iso):
    return int(datetime.fromisoformat(iso).replace(tzinfo=timezone.utc).timestamp() * 1000)


T = _ms("2026-11-27T05:00:00")


@pytest.fixture
def risk_cfg():
    return RiskCfg(loss_floor=-1.0, lock_threshold=1.0, lock_ratio=0.10, lock_step=1.0, safety_factor=0.85,
                   risk_per_trade=0.5, sl_atr_min=0.5, sl_atr_max=3.0, min_rr=1.5, max_positions=3,
                   max_leverage=5.0, min_confidence=0.60, min_edge_r=0.15)


@pytest.fixture
def ledger(risk_cfg):
    led = DayLedger(risk_cfg, TZ)
    led.rollover_if_needed(T)
    return led


@pytest.mark.parametrize("peak,floor", [(0, -1), (0.99, -1), (1.0, 1), (1.5, 1), (3, 1), (10, 1), (19.99, 1),
                                        (20, 2), (35, 3), (30, 3)])
def test_day_floor(peak, floor, risk_cfg):
    assert day_floor(peak, risk_cfg) == floor


def test_budget_fresh_day(ledger):
    assert ledger.budget() == pytest.approx(0.85)


def test_budget_after_loss(ledger):
    ledger.on_close(-0.6, T)
    assert ledger.budget() == pytest.approx(0.34)


def test_budget_never_negative(ledger):
    ledger.on_close(-5, T)
    assert ledger.budget() == 0.0


def test_lock_after_profit(ledger):
    ledger.on_close(3.0, T)
    ledger.on_close(-1.5, T)
    assert ledger.floor == 1 and ledger.budget() == pytest.approx(0.425)


def test_float_noise_does_not_hide_the_lock(ledger):
    for pnl in (0.7, 0.2, 0.1):  # sums to 0.9999999999999999 in raw floats
        ledger.on_close(pnl, T)
    assert ledger.P == 1.0 and ledger.peak == 1.0 and ledger.floor == 1


def test_floor_never_decreases(ledger):
    ledger.on_close(20, T)
    ledger.on_close(-15, T)
    assert ledger.floor == 2


def test_day_bounds_vn():
    s, e = day_bounds(_ms("2026-11-27T16:59:59"), TZ)
    assert s == _ms("2026-11-26T17:00:00") and e == _ms("2026-11-27T17:00:00")


def test_midnight_rollover_vn(risk_cfg):
    led = DayLedger(risk_cfg, TZ)
    assert led.rollover_if_needed(_ms("2026-11-27T16:59:58")) is True  # first use initialises the day
    led.on_close(3.0, _ms("2026-11-27T16:59:59"))
    assert led.P == 3.0 and led.floor == 1
    assert led.on_close(1.0, _ms("2026-11-27T16:59:59")) is None
    assert led.P == 4.0
    led.on_close(0.5, _ms("2026-11-27T17:00:00"))  # next VN day: old P discarded, new pnl counted
    assert led.day_start_ms == _ms("2026-11-27T17:00:00")
    assert led.P == 0.5 and led.peak == 0.5 and led.floor == -1


def test_rollover_resets(ledger):
    ledger.on_close(3.0, T)
    assert ledger.rollover_if_needed(T + 1000) is False
    assert ledger.rollover_if_needed(_ms("2026-11-27T17:00:00")) is True
    assert (ledger.P, ledger.peak, ledger.floor) == (0.0, 0.0, -1.0)


def test_ledger_rebuilt_from_db(tmp_path, risk_cfg):
    db = DB(tmp_path / "t.db")
    db.init()

    def add(pnl, closed_at):
        db.upsert_position(Position(id=0, symbol="BTCUSDT", side="long", qty=0.01, entry_price=100.0,
                                    stop_loss=95.0, take_profit=110.0, opened_at=1000, expires_at=9000,
                                    status="closed", exit_price=100.0, closed_at=closed_at, pnl=pnl))

    add(-1.5, _ms("2026-11-27T04:00:00"))  # inserted out of order on purpose
    add(3.0, _ms("2026-11-27T03:00:00"))
    add(-5.0, _ms("2026-11-26T16:59:59"))  # yesterday (VN)
    led = DayLedger(risk_cfg, TZ)
    led.rebuild(db, T)
    assert (led.P, led.peak, led.floor) == (1.5, 3.0, 1)
