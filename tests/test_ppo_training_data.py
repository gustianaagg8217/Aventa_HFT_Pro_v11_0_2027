from datetime import datetime, timedelta

from trade_database import TradeDatabase
from train_ppo_model import collect_historical_trades


def test_collect_historical_trades_filters_symbol_bot_and_period(tmp_path):
    database = TradeDatabase(str(tmp_path / "trades.db"))
    recent_timestamp = datetime.now().timestamp()
    common_data = {
        "trade_type": "CLOSE",
        "volume": 0.01,
        "open_price": 2000.0,
        "close_price": 2001.0,
        "profit": 12.5,
        "duration": 60,
    }
    try:
        database.record_trade(
            "Bot_1",
            {**common_data, "timestamp": recent_timestamp, "symbol": "XAUUSD"},
        )
        database.record_trade(
            "Bot_1",
            {**common_data, "timestamp": recent_timestamp, "symbol": "EURUSD"},
        )
        database.record_trade(
            "Bot_2",
            {**common_data, "timestamp": recent_timestamp, "symbol": "XAUUSD"},
        )
        database.record_trade(
            "Bot_1",
            {
                **common_data,
                "timestamp": (datetime.now() - timedelta(days=31)).timestamp(),
                "symbol": "XAUUSD",
            },
        )

        trades = collect_historical_trades(
            "xauusd",
            days=30,
            trade_db=database,
            bot_id="Bot_1",
        )
    finally:
        database.close()

    assert trades["symbol"].tolist() == ["XAUUSD"]


def test_collect_historical_trades_rejects_nonpositive_period():
    try:
        collect_historical_trades(days=0)
    except ValueError as exc:
        assert str(exc) == "days must be greater than zero"
    else:
        raise AssertionError("Expected a nonpositive history period to be rejected")


def test_risk_manager_uses_configured_bot_id_for_persisted_trades(tmp_path):
    from risk_manager import RiskManager

    manager = RiskManager(
        {
            "bot_id": "Bot_1",
            "db_path": str(tmp_path / "trades.db"),
        }
    )
    try:
        assert manager.bot_id == "Bot_1"
    finally:
        manager.db.close()
