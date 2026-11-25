from types import SimpleNamespace
from unittest.mock import Mock

import Aventa_HFT_Pro_v11_0_2027 as app


def test_closed_trade_statistics_survive_missing_entry_for_open_position(monkeypatch):
    mt5 = app.mt5
    deals = (
        SimpleNamespace(
            position_id=101,
            magic=7,
            symbol="BTCUSD",
            entry=mt5.DEAL_ENTRY_IN,
            type=mt5.DEAL_TYPE_BUY,
            volume=0.01,
            time=100,
            profit=0.0,
            commission=0.0,
            swap=0.0,
            fee=0.0,
        ),
        SimpleNamespace(
            position_id=101,
            magic=7,
            symbol="BTCUSD",
            entry=mt5.DEAL_ENTRY_OUT,
            type=mt5.DEAL_TYPE_SELL,
            volume=0.01,
            time=200,
            profit=10.0,
            commission=-1.0,
            swap=0.0,
            fee=0.0,
        ),
    )
    open_positions = (
        SimpleNamespace(
            identifier=999,
            magic=7,
            symbol="BTCUSD",
            volume=0.01,
        ),
    )
    monkeypatch.setattr(mt5, "history_deals_get", lambda *args, **kwargs: deals)
    monkeypatch.setattr(mt5, "positions_get", lambda symbol: open_positions)

    gui = SimpleNamespace(
        root=Mock(),
        _dashboard_account_currency="USD",
        calculate_dashboard_trade_statistics=(
            app.HFTProGUI.calculate_dashboard_trade_statistics
        ),
        _format_dashboard_trade_statistics=(
            app.HFTProGUI._format_dashboard_trade_statistics
        ),
        _finish_dashboard_trade_statistics=(
            app.HFTProGUI._finish_dashboard_trade_statistics
        ),
    )
    app.HFTProGUI._load_dashboard_trade_statistics(
        gui,
        "bot-1",
        "BTCUSD",
        7,
    )

    callback_args = gui.root.after.call_args.args
    assert callback_args[0] == 0
    assert callback_args[-1] is None
    assert callback_args[-2]["total_trades"] == "1"
    assert callback_args[-2]["total_net_profit"] == "9.00 USD"
