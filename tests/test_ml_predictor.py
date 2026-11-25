from math import sin
from types import SimpleNamespace

import numpy as np

from ml_predictor import MLPredictor


def make_rates(count=220):
    rates = []
    previous_close = 1.1
    for index in range(count):
        close = 1.1 + index * 0.00002 + 0.0003 * sin(index / 4)
        open_price = previous_close
        rates.append(
            {
                "open": open_price,
                "high": max(open_price, close) + 0.0001,
                "low": min(open_price, close) - 0.0001,
                "close": close,
                "spread": 2,
                "tick_volume": 100 + index % 20,
            }
        )
        previous_close = close
    return rates


def test_training_data_matches_realtime_feature_schema():
    features, labels = MLPredictor.prepare_training_data(
        make_rates(),
        SimpleNamespace(point=0.00001),
        {
            "ema_fast_period": 7,
            "ema_slow_period": 21,
            "rsi_period": 7,
            "atr_period": 14,
            "momentum_period": 5,
        },
    )

    assert features.shape == (120, len(MLPredictor.FEATURE_NAMES))
    assert labels.shape == (120,)
    assert set(np.unique(labels)) == {0, 1}
    assert np.isfinite(features).all()


def test_train_models_trains_from_prepared_feature_matrix():
    features, labels = MLPredictor.prepare_training_data(
        make_rates(),
        SimpleNamespace(point=0.00001),
        {},
    )
    predictor = MLPredictor("EURUSD")

    result = predictor.train_models(features, labels)

    assert result["status"] == "success"
    assert predictor.is_trained
    assert predictor.expected_feature_count == len(MLPredictor.FEATURE_NAMES)
