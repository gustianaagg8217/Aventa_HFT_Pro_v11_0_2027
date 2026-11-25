from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import Aventa_HFT_Pro_v11_0_2027 as app
from aventa_hft_core import UltraLowLatencyEngine, mt5


def _engine():
    engine = object.__new__(UltraLowLatencyEngine)
    engine.symbol = "BTCUSD"
    engine.config = {"magic_number": 7}
    engine.bot_initial_balance = 0.0
    engine.session_started_at = None
    engine.session_start_balance = None
    engine.session_start_floating = 0.0
    engine.session_start_position_ids = set()
    return engine


def test_session_baseline_records_balance_and_only_owned_open_positions(monkeypatch):
    engine = _engine()
    positions = (
        SimpleNamespace(
            identifier=99,
            ticket=99,
            magic=7,
            symbol="BTCUSD",
            profit=1.5,
            swap=-0.25,
        ),
        SimpleNamespace(
            identifier=100,
            ticket=100,
            magic=8,
            symbol="BTCUSD",
            profit=30.0,
            swap=0.0,
        ),
        SimpleNamespace(
            identifier=101,
            ticket=101,
            magic=7,
            symbol="XAUUSD",
            profit=5.0,
            swap=0.0,
        ),
    )
    monkeypatch.setattr(
        mt5,
        "account_info",
        lambda: SimpleNamespace(balance=2500.0),
    )
    monkeypatch.setattr(mt5, "positions_get", lambda symbol: positions)

    engine._capture_session_baseline()

    assert engine.session_start_balance == 2500.0
    assert engine.bot_initial_balance == 2500.0
    assert engine.session_start_floating == pytest.approx(1.25)
    assert engine.session_start_position_ids == {99}
    assert engine.session_started_at.tzinfo == timezone.utc


def test_session_profit_snapshot_uses_magic_attributed_cashflows_and_floating_delta(
    monkeypatch,
):
    engine = _engine()
    engine.session_started_at = datetime.now(timezone.utc)
    engine.session_start_balance = 2500.0
    engine.session_start_floating = 2.0
    engine.session_start_position_ids = {99}
    deals = (
        SimpleNamespace(
            position_id=201,
            magic=7,
            symbol="BTCUSD",
            profit=10.0,
            commission=-1.0,
            swap=0.0,
            fee=-0.1,
        ),
        SimpleNamespace(
            position_id=99,
            magic=0,
            symbol="BTCUSD",
            profit=4.0,
            commission=-0.4,
            swap=0.0,
            fee=0.0,
        ),
        SimpleNamespace(
            position_id=202,
            magic=8,
            symbol="BTCUSD",
            profit=100.0,
            commission=0.0,
            swap=0.0,
            fee=0.0,
        ),
        SimpleNamespace(
            position_id=203,
            magic=7,
            symbol="XAUUSD",
            profit=200.0,
            commission=0.0,
            swap=0.0,
            fee=0.0,
        ),
    )
    positions = (
        SimpleNamespace(
            magic=7,
            symbol="BTCUSD",
            profit=8.0,
            swap=-1.0,
        ),
        SimpleNamespace(
            magic=8,
            symbol="BTCUSD",
            profit=50.0,
            swap=0.0,
        ),
    )
    monkeypatch.setattr(
        mt5,
        "history_deals_get",
        lambda start, end, group: deals,
    )
    monkeypatch.setattr(mt5, "positions_get", lambda symbol: positions)
    monkeypatch.setattr(
        mt5,
        "account_info",
        lambda: SimpleNamespace(balance=2489.25, equity=2511.25),
    )
    monkeypatch.setattr(mt5, "last_error", lambda: (0, ""))

    snapshot = engine.get_session_profit_snapshot()

    assert snapshot["start_balance"] == 2500.0
    assert snapshot["balance_change"] == pytest.approx(-10.75)
    assert snapshot["equity_change"] == pytest.approx(11.25)
    assert snapshot["realized_pnl"] == pytest.approx(12.5)
    assert snapshot["net_pnl"] == pytest.approx(17.5)

@pytest.mark.parametrize(
    ("balance_change", "equity_change", "expected_balance", "expected_equity"),
    [
        (-10.75, -20.0, "Rp -161.250", "Rp -300.000"),
        (10.75, 20.0, "Rp 161.250", "Rp 300.000"),
    ],
)
def test_session_profit_display_uses_actual_balance_change(
    balance_change,
    equity_change,
    expected_balance,
    expected_equity,
):
    session_profit = Mock()
    net_profit = Mock()
    gui = SimpleNamespace(
        perf_vars={
            "session_profit_idr": session_profit,
            "net_profit_idr": net_profit,
        },
        usd_idr_rate_var=SimpleNamespace(get=lambda: "15000"),
        log_message=Mock(),
    )

    app.HFTProGUI.update_session_profit_idr(
        gui,
        {"engine": object()},
        session_pnl={
            "balance_change": balance_change,
            "equity_change": equity_change,
        },
    )

    session_profit.set.assert_called_once_with(expected_balance)
    net_profit.set.assert_called_once_with(expected_equity)
