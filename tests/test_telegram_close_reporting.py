from types import SimpleNamespace
from unittest.mock import Mock

import aventa_hft_core as core
import Aventa_HFT_Pro_v11_0_2027 as gui_app


def make_engine():
    engine = object.__new__(core.UltraLowLatencyEngine)
    engine.symbol = "XAUUSD"
    engine.config = {"magic_number": 2026002}
    engine._tracked_owned_positions = {}
    engine.telegram_callback = Mock()
    engine.get_today_total_volume = lambda: 0.03
    return engine


def test_external_take_profit_close_sends_telegram_report_once(monkeypatch):
    engine = make_engine()
    position = SimpleNamespace(
        identifier=1234,
        ticket=5678,
        magic=2026002,
        symbol="XAUUSD",
        volume=0.03,
    )
    close_deal = SimpleNamespace(
        ticket=9999,
        entry=core.mt5.DEAL_ENTRY_OUT,
        symbol="XAUUSD",
        profit=12.5,
        commission=-0.2,
        swap=0.1,
        volume=0.03,
        reason=core.mt5.DEAL_REASON_TP,
        time=100,
    )
    monkeypatch.setattr(
        core.mt5,
        "history_deals_get",
        lambda **kwargs: [close_deal] if kwargs == {"position": 1234} else None,
    )
    monkeypatch.setattr(
        core.mt5,
        "account_info",
        lambda: SimpleNamespace(
            balance=1012.4,
            equity=1012.4,
            margin_free=1012.4,
            margin=0,
        ),
    )
    engine._remember_owned_positions([position])

    engine._report_closed_owned_positions([])
    engine._report_closed_owned_positions([])

    engine.telegram_callback.assert_called_once()
    report = engine.telegram_callback.call_args.kwargs
    assert report["signal_type"] == "close_position"
    assert report["ticket"] == 5678
    assert report["profit"] == 12.4
    assert report["volume"] == 0.03
    assert report["close_reason"] == "Take Profit"


def test_external_close_history_failure_is_retried(monkeypatch):
    engine = make_engine()
    position = SimpleNamespace(
        identifier=1234,
        ticket=5678,
        magic=2026002,
        symbol="XAUUSD",
        volume=0.03,
    )
    close_deal = SimpleNamespace(
        ticket=9999,
        entry=core.mt5.DEAL_ENTRY_OUT,
        symbol="XAUUSD",
        profit=1.0,
        commission=0.0,
        swap=0.0,
        volume=0.03,
        reason=core.mt5.DEAL_REASON_SL,
        time=100,
    )
    history_results = iter((None, [close_deal]))
    monkeypatch.setattr(
        core.mt5, "history_deals_get", lambda **kwargs: next(history_results)
    )
    monkeypatch.setattr(core.mt5, "last_error", lambda: "temporary history error")
    monkeypatch.setattr(
        core.mt5,
        "account_info",
        lambda: SimpleNamespace(
            balance=1001.0,
            equity=1001.0,
            margin_free=1001.0,
            margin=0,
        ),
    )
    engine._remember_owned_positions([position])

    engine._report_closed_owned_positions([])
    engine.telegram_callback.assert_not_called()
    assert 1234 in engine._tracked_owned_positions

    engine._report_closed_owned_positions([])

    report = engine.telegram_callback.call_args.kwargs
    assert report["signal_type"] == "close_position"
    assert report["close_reason"] == "Stop Loss"


def test_close_telegram_format_includes_external_close_reason():
    message = gui_app.HFTProGUI.format_close_position_signal(
        None,
        bot_id="Bot_1",
        symbol="XAUUSD",
        ticket=5678,
        profit=12.4,
        volume=0.03,
        close_reason="Take Profit",
    )

    assert "CLOSE POSITION SIGNAL" in message
    assert "Close Reason: Take Profit" in message
