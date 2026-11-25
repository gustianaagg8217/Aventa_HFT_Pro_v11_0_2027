from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import strategy_backtester as backtester_module
from strategy_backtester import StrategyBacktester


BASE_CONFIG = {
    "symbol": "EURUSD",
    "default_volume": 1.0,
    "magic_number": 1,
    "timeframe": "M5",
    "ema_fast_period": 3,
    "ema_slow_period": 5,
    "rsi_period": 3,
    "atr_period": 3,
    "momentum_period": 2,
    "sl_multiplier": 2,
    "tp_mode": "RiskReward",
    "risk_reward_ratio": 2,
    "max_floating_loss": 100000,
    "max_floating_profit": 100000,
}


class FakeMT5:
    TIMEFRAME_M1 = 1
    TIMEFRAME_M5 = 5

    def __init__(self, *, connected, rates):
        self.connected = connected
        self.rates = rates
        self.initialize_calls = 0
        self.shutdown_calls = 0
        self.request = None

    def terminal_info(self):
        return object() if self.connected else None

    def initialize(self):
        self.initialize_calls += 1
        self.connected = True
        return True

    def shutdown(self):
        self.shutdown_calls += 1
        self.connected = False

    def symbols_get(self):
        return [SimpleNamespace(name="EURUSD")]

    def symbol_info(self, symbol):
        return SimpleNamespace(
            point=0.00001,
            digits=5,
            trade_tick_size=0.00001,
            trade_tick_value_profit=1.0,
            trade_tick_value_loss=1.0,
            trade_tick_value=1.0,
        )

    def copy_rates_range(self, symbol, timeframe, start_date, end_date):
        self.request = (symbol, timeframe, start_date, end_date)
        return self.rates


def make_rates(count=120):
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    return [
        {
            "time": int((start + timedelta(minutes=5 * index)).timestamp()),
            "open": 1.1,
            "high": 1.1001,
            "low": 1.0999,
            "close": 1.1,
            "tick_volume": 100,
            "spread": 2,
        }
        for index in range(count)
    ]


@pytest.mark.parametrize("connected", [True, False])
def test_run_uses_requested_timeframe_and_only_shuts_down_owned_connection(
    monkeypatch, connected
):
    fake_mt5 = FakeMT5(connected=connected, rates=make_rates())
    monkeypatch.setattr(backtester_module, "mt5", fake_mt5)
    backtester = StrategyBacktester(BASE_CONFIG, initial_balance=1000)

    results = backtester.run_backtest(
        datetime(2024, 1, 1, tzinfo=timezone.utc),
        datetime(2024, 1, 2, 23, 59, 59, tzinfo=timezone.utc),
    )

    assert fake_mt5.request[1] == FakeMT5.TIMEFRAME_M5
    assert fake_mt5.request[2].tzinfo == timezone.utc
    assert fake_mt5.request[3].tzinfo == timezone.utc
    assert results["timeframe"] == "M5"
    assert "not a replay" in results["strategy_model"]
    assert fake_mt5.shutdown_calls == (0 if connected else 1)
    assert fake_mt5.initialize_calls == (0 if connected else 1)


def test_commission_is_charged_once_and_net_pnl_matches_balance(monkeypatch):
    fake_mt5 = FakeMT5(connected=True, rates=[])
    monkeypatch.setattr(backtester_module, "mt5", fake_mt5)
    config = {**BASE_CONFIG, "commission_per_trade": 0.9}
    backtester = StrategyBacktester(config, initial_balance=1000)
    backtester.point = 0.0001
    backtester.pip_size = 0.0001
    backtester.tick_size = 0.0001
    backtester.tick_value = 10
    backtester.open_position = {
        "type": "BUY",
        "entry_price": 1.0,
        "entry_time": datetime(2024, 1, 1),
        "volume": 1.0,
        "commission": 0.9,
        "sl": 0.9,
        "tp": 1.1,
    }

    backtester.close_position(
        {"close": 1.001, "spread": 0, "time": datetime(2024, 1, 1, 0, 1)},
        "test",
        exit_price=1.001,
    )
    results = backtester.calculate_results()

    assert backtester.balance - backtester.initial_balance == pytest.approx(99.1)
    assert backtester.trades[0]["profit"] == pytest.approx(99.1)
    assert backtester.trades[0]["gross_profit"] == pytest.approx(100)
    assert backtester.trades[0]["commission"] == pytest.approx(0.9)
    assert results["total_commission"] == pytest.approx(0.9)
    assert results["net_pnl"] == pytest.approx(results["total_pnl"])
    assert results["initial_balance"] == pytest.approx(1000)
    assert results["final_balance"] == pytest.approx(1099.1)


def test_empty_backtest_reports_initial_balance_as_final_balance():
    backtester = StrategyBacktester(BASE_CONFIG, initial_balance=1234.5)

    results = backtester.calculate_results()

    assert results["total_trades"] == 0
    assert results["total_pnl"] == 0
    assert results["initial_balance"] == pytest.approx(1234.5)
    assert results["final_balance"] == pytest.approx(1234.5)


def test_entry_uses_next_bar_open_and_historical_spread():
    backtester = StrategyBacktester(BASE_CONFIG, initial_balance=1000)
    backtester.point = 0.0001
    backtester.pip_size = 0.0001
    backtester.tick_size = 0.0001
    backtester.tick_value = 1
    backtester.calculate_signal = lambda bar, index, df: (0.6, "BUY")
    signal_bar = {
        "close": 1.0,
        "spread": 2,
        "volatility": 0.001,
        "volume": 100,
        "time": datetime(2024, 1, 1),
        "atr": 0.01,
    }
    execution_bar = {
        "open": 1.1,
        "spread": 3,
        "time": datetime(2024, 1, 1, 0, 5),
    }

    backtester.check_entry(
        signal_bar,
        0,
        None,
        execution_bar=execution_bar,
        execution_index=1,
    )

    assert backtester.open_position["entry_price"] == pytest.approx(1.1003)
    assert backtester.open_position["entry_time"] == execution_bar["time"]
    assert backtester.open_position["entry_bar"] == 1


def test_tick_value_pnl_supports_non_forex_contracts(monkeypatch):
    fake_mt5 = FakeMT5(connected=True, rates=[])
    fake_mt5.symbol_info = lambda symbol: SimpleNamespace(
        point=0.01,
        digits=2,
        trade_tick_size=0.01,
        trade_tick_value_profit=1.0,
        trade_tick_value_loss=2.0,
        trade_tick_value=1.0,
    )
    monkeypatch.setattr(backtester_module, "mt5", fake_mt5)
    config = {**BASE_CONFIG, "symbol": "XAUUSD", "default_volume": 0.1}
    backtester = StrategyBacktester(config, initial_balance=1000)
    backtester._get_symbol_info("XAUUSD")
    backtester.open_position = {
        "type": "BUY",
        "entry_price": 2000.0,
        "entry_time": datetime(2024, 1, 1),
        "volume": 0.1,
        "commission": 0,
        "sl": 1990,
        "tp": 2010,
    }

    assert backtester.calculate_profit(2000.1) == pytest.approx(1.0)
    assert backtester.calculate_profit(1999.9) == pytest.approx(-2.0)


@pytest.mark.parametrize(
    ("low", "high", "expected_reason", "expected_exit"),
    [
        (0.95, 1.25, "Take Profit", 1.2),
        (0.85, 1.25, "Stop Loss", 0.9),
    ],
)
def test_intrabar_exit_uses_candle_extremes_and_conservative_stop(
    low, high, expected_reason, expected_exit
):
    backtester = StrategyBacktester(BASE_CONFIG, initial_balance=1000)
    backtester.point = 0.0001
    backtester.pip_size = 0.0001
    backtester.tick_size = 0.0001
    backtester.tick_value = 1
    backtester.open_position = {
        "type": "BUY",
        "entry_price": 1.0,
        "entry_time": datetime(2024, 1, 1),
        "volume": 1.0,
        "commission": 0,
        "sl": 0.9,
        "tp": 1.2,
    }
    bar = {
        "open": 1.0,
        "high": high,
        "low": low,
        "close": 1.1,
        "spread": 0,
        "time": datetime(2024, 1, 1, 0, 5),
    }

    backtester.check_exit(bar, 1, None)

    assert backtester.open_position is None
    assert backtester.trades[0]["reason"] == expected_reason
    assert backtester.trades[0]["exit_price"] == pytest.approx(expected_exit)


def test_unsupported_timeframe_fails_before_initializing_mt5(monkeypatch):
    fake_mt5 = FakeMT5(connected=False, rates=[])
    monkeypatch.setattr(backtester_module, "mt5", fake_mt5)
    config = {**BASE_CONFIG, "timeframe": "M7"}
    backtester = StrategyBacktester(config, initial_balance=1000)

    with pytest.raises(Exception, match="Unsupported MT5 timeframe"):
        backtester.run_backtest(
            datetime(2024, 1, 1, tzinfo=timezone.utc),
            datetime(2024, 1, 2, tzinfo=timezone.utc),
        )

    assert fake_mt5.initialize_calls == 0
    assert fake_mt5.shutdown_calls == 0


def test_ml_enabled_without_trained_predictor_fails_before_mt5(monkeypatch):
    fake_mt5 = FakeMT5(connected=False, rates=[])
    monkeypatch.setattr(backtester_module, "mt5", fake_mt5)
    config = {**BASE_CONFIG, "enable_ml": True}
    backtester = StrategyBacktester(config, initial_balance=1000)

    with pytest.raises(Exception, match="no trained predictor"):
        backtester.run_backtest(
            datetime(2024, 1, 1, tzinfo=timezone.utc),
            datetime(2024, 1, 2, tzinfo=timezone.utc),
        )

    assert fake_mt5.initialize_calls == 0
    assert fake_mt5.shutdown_calls == 0


def test_ml_entry_uses_thirteen_feature_predictor_schema():
    class FakePredictor:
        FEATURE_NAMES = tuple(f"feature_{index}" for index in range(13))
        expected_feature_count = len(FEATURE_NAMES)
        is_trained = True
        symbol = "EURUSD"

        def __init__(self):
            self.received_features = None

        def prepare_realtime_features(self, tick, microstructure):
            return list(range(self.expected_feature_count))

        def predict(self, features):
            self.received_features = features
            return 1, 0.9

    predictor = FakePredictor()
    backtester = StrategyBacktester(
        {**BASE_CONFIG, "enable_ml": True, "ml_confidence_threshold": 60},
        initial_balance=1000,
        ml_predictor=predictor,
    )
    backtester.point = 0.00001
    backtester.pip_size = 0.0001
    backtester.tick_size = 0.00001
    backtester.tick_value = 1
    backtester.calculate_signal = lambda bar, index, df: (0.6, "BUY")
    bar = {
        "close": 1.1,
        "spread": 2,
        "volatility": 0.001,
        "volume": 100,
        "time": datetime(2024, 1, 1),
        "atr": 0.001,
        "ema_fast": 1.101,
        "ema_slow": 1.099,
        "rsi": 60,
        "momentum": 0.0001,
        "ml_bid": 1.09998,
        "ml_ask": 1.1,
        "ml_mid_price": 1.09999,
        "ml_avg_delta": 10,
        "ml_price_velocity": 0.0001,
        "ml_volatility": 0.0002,
        "ml_trend_score": 0.001,
    }

    backtester.check_entry(bar, 0, None)

    assert predictor.received_features == list(range(13))
    assert backtester.open_position["ml_prediction"] == "BUY"
    assert backtester.open_position["ml_confidence"] == pytest.approx(90)
