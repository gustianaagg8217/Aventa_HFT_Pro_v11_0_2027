import sys
from types import SimpleNamespace

import numpy as np

from exit_ml_predictor import EXIT_FEATURE_NAMES, ExitMLPredictor, ExitTradeState
from train_exit_ml_model import _load_mt5_rates, build_exit_training_dataset


def _rates(count=20):
    candles = np.zeros(count, dtype=[
        ("time", "i8"),
        ("open", "f8"),
        ("high", "f8"),
        ("low", "f8"),
        ("close", "f8"),
    ])
    candles["time"] = np.arange(count) * 60
    candles["open"] = 100.0
    candles["high"] = 100.1
    candles["low"] = 99.9
    candles["close"] = 100.0
    candles["low"][4:6] = 99.7
    return candles


def test_exit_dataset_labels_adverse_moves_and_uses_configured_holding_time():
    config = {
        "timeframe": "M5",
        "atr_period": 2,
        "momentum_period": 1,
        "exit_ml_look_ahead": 2,
        "exit_ml_min_holding": 2,
    }

    features, labels, indices = build_exit_training_dataset(_rates(), config)

    assert features.shape[1] == len(EXIT_FEATURE_NAMES)
    assert len(features) == len(labels) == len(indices)
    assert np.all(features[:, 2] >= 10)
    assert labels[np.flatnonzero(indices == 3)[0]] == 1
    assert labels[np.flatnonzero(indices == 3)[0] + 1] == 0


def test_exit_model_trains_saves_loads_and_applies_confidence_threshold(tmp_path):
    rng = np.random.default_rng(42)
    features = rng.normal(size=(240, len(EXIT_FEATURE_NAMES)))
    labels = (features[:, 0] + features[:, 4] > 0).astype(np.int8)
    config = {"exit_ml_confidence_threshold": 1.0}
    predictor = ExitMLPredictor(config)

    assert predictor.train(
        features,
        labels,
        sample_indices=np.arange(len(labels)),
        purge_bars=10,
    )
    model_path = tmp_path / "exit_model.pkl"
    assert predictor.save_model(str(model_path))

    loaded = ExitMLPredictor(config)
    assert loaded.load_model(str(model_path))
    decision = loaded.should_exit_position(ExitTradeState())

    assert decision.confidence < 1.0
    assert not decision.should_exit
    assert loaded.get_performance_stats()["validation_samples"] > 0


def test_training_uses_selected_timeframe_without_shutting_down_existing_mt5(monkeypatch):
    calls = []
    fake_mt5 = SimpleNamespace(
        TIMEFRAME_M15=15,
        terminal_info=lambda: object(),
        symbol_select=lambda symbol, selected: calls.append(("symbol", symbol, selected)) or True,
        copy_rates_from_pos=lambda symbol, timeframe, start, count: (
            calls.append(("rates", symbol, timeframe, start, count)) or _rates()
        ),
        shutdown=lambda: calls.append(("shutdown",)),
        last_error=lambda: (0, "ok"),
    )
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake_mt5)

    rates, initialized_here = _load_mt5_rates(
        {
            "symbol": "GOLD",
            "timeframe": "M15",
            "exit_ml_look_ahead": 10,
            "exit_ml_min_holding": 3,
        },
        days=1,
    )

    assert len(rates) > 0
    assert not initialized_here
    assert ("rates", "GOLD", 15, 1, 127) in calls
    assert ("shutdown",) not in calls
