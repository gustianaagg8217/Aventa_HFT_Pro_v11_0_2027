"""Directional classifier used by the Aventa trading engine."""

from __future__ import annotations

import json
import pickle
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np


class MLPredictor:
    """Train and run a directional classifier using a stable feature schema."""

    FEATURE_NAMES = (
        "mid_price",
        "bid",
        "ask",
        "spread",
        "ema_fast",
        "ema_slow",
        "rsi",
        "atr",
        "momentum",
        "avg_delta",
        "price_velocity",
        "volatility",
        "trend_score",
    )

    def __init__(self, symbol: str = "UNKNOWN", config: Optional[Dict[str, Any]] = None):
        self.symbol = symbol
        self.config = config or {}
        self.model = None
        self.scaler = None
        self.feature_names = []
        self.training_history: Dict[str, Any] = {}
        self.is_trained = False
        self.expected_feature_count = len(self.FEATURE_NAMES)
        self.last_confidence = 0.0
        self.last_predicted_direction = 0
        self.last_features = None
        self.last_error = ""

    def _to_numpy(self, X: Union[List, np.ndarray]) -> np.ndarray:
        arr = np.asarray(X, dtype=float)
        if arr.ndim == 1:
            arr = arr.reshape(1, -1)
        return arr

    @classmethod
    def prepare_training_data(cls, rates, symbol_info, config: Dict[str, Any]) -> Tuple[np.ndarray, np.ndarray]:
        """Build chronological training samples using the predictor's realtime feature schema."""
        import pandas as pd

        df = pd.DataFrame(rates)
        required_columns = {'open', 'high', 'low', 'close', 'spread', 'tick_volume'}
        missing_columns = required_columns.difference(df.columns)
        if missing_columns:
            raise ValueError(
                f"Historical data is missing required columns: {', '.join(sorted(missing_columns))}"
            )

        point = float(getattr(symbol_info, 'point', 0.0) or 0.0)
        if not np.isfinite(point) or point <= 0:
            raise ValueError("Symbol point must be finite and positive for ML training.")

        ema_fast_period = int(config.get('ema_fast_period', 7))
        ema_slow_period = int(config.get('ema_slow_period', 21))
        rsi_period = int(config.get('rsi_period', 7))
        atr_period = int(config.get('atr_period', 14))
        momentum_period = int(config.get('momentum_period', 5))
        if ema_fast_period <= 0 or ema_fast_period >= ema_slow_period:
            raise ValueError("EMA periods must be positive and fast EMA must be below slow EMA.")
        if min(rsi_period, atr_period, momentum_period) <= 0:
            raise ValueError("RSI, ATR, and momentum periods must be positive.")

        close = df['close'].astype(float)
        df['ema_fast'] = close.ewm(span=ema_fast_period, adjust=False).mean()
        df['ema_slow'] = close.ewm(span=ema_slow_period, adjust=False).mean()

        delta = close.diff()
        gain = delta.where(delta > 0, 0).rolling(window=rsi_period).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(window=rsi_period).mean()
        rs = gain.div(loss.replace(0, np.nan))
        df['rsi'] = 100 - (100 / (1 + rs))
        df.loc[(loss == 0) & (gain > 0), 'rsi'] = 100.0
        df.loc[(loss == 0) & (gain == 0), 'rsi'] = 50.0

        high_low = df['high'].astype(float) - df['low'].astype(float)
        high_close = (df['high'].astype(float) - close.shift()).abs()
        low_close = (df['low'].astype(float) - close.shift()).abs()
        true_range = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
        df['atr'] = true_range.rolling(atr_period).mean()
        df['momentum'] = close.diff(momentum_period)

        spread_price = df['spread'].astype(float).clip(lower=0) * point
        df['ask'] = close
        df['bid'] = df['ask'] - spread_price
        df['mid_price'] = (df['bid'] + df['ask']) / 2.0
        df['spread'] = spread_price
        df['price_velocity'] = close.diff(99) / 100.0
        df['volatility'] = close.diff().rolling(99).std(ddof=0)
        signed_volume = np.sign(close - df['open'].astype(float)) * df['tick_volume'].astype(float)
        df['avg_delta'] = signed_volume.rolling(50).mean()
        df['trend_score'] = (df['ema_fast'] - df['ema_slow']) / df['ema_slow'].abs().clip(lower=1e-6)

        next_close = close.shift(-1)
        df['target'] = np.where(next_close.notna(), (next_close > close).astype(float), np.nan)
        df = df.dropna(subset=[*cls.FEATURE_NAMES, 'target'])
        if len(df) < 20:
            raise ValueError(f"Insufficient historical data for ML training: {len(df)} usable samples.")

        features = df[list(cls.FEATURE_NAMES)].to_numpy(dtype=float)
        labels = df['target'].to_numpy(dtype=int)
        if not np.isfinite(features).all():
            raise ValueError("Prepared ML features contain NaN or infinite values.")
        return features, labels

    def train_models(self, X: Union[List, np.ndarray], y: Union[List, np.ndarray]) -> Dict[str, Any]:
        """Train a lightweight directional model from market features and target labels."""
        if X is None or y is None:
            raise ValueError("Training requires both features and labels.")

        X_arr = self._to_numpy(X)
        y_arr = np.asarray(y).ravel()

        if X_arr.ndim != 2 or X_arr.shape[0] < 20 or X_arr.shape[1] == 0:
            raise ValueError("Training requires at least 20 samples and one feature.")
        if X_arr.shape[0] != y_arr.shape[0]:
            raise ValueError(
                f"Feature/label length mismatch: X={X_arr.shape[0]}, y={y_arr.shape[0]}"
            )
        if not np.isfinite(X_arr).all():
            raise ValueError("Training features contain NaN or infinite values.")
        if not np.isfinite(y_arr.astype(float)).all():
            raise ValueError("Training labels contain NaN or infinite values.")
        if not np.isin(y_arr, (0, 1)).all():
            raise ValueError("Directional labels must be 0 (down) or 1 (up).")
        y_arr = y_arr.astype(int)
        if np.unique(y_arr).size != 2:
            raise ValueError("Training data must contain both up and down labels.")

        test_count = max(1, int(np.ceil(len(X_arr) * 0.2)))
        split_at = len(X_arr) - test_count
        X_train, X_test = X_arr[:split_at], X_arr[split_at:]
        y_train, y_test = y_arr[:split_at], y_arr[split_at:]
        if np.unique(y_train).size != 2:
            raise ValueError("The chronological training partition must contain both labels.")

        from sklearn.linear_model import LogisticRegression
        from sklearn.metrics import accuracy_score
        from sklearn.preprocessing import StandardScaler

        scaler = StandardScaler()
        X_train_scaled = scaler.fit_transform(X_train)
        X_test_scaled = scaler.transform(X_test)
        model = LogisticRegression(max_iter=2000, class_weight="balanced", random_state=42)
        model.fit(X_train_scaled, y_train)

        metrics = {
            "direction_model": {
                "train_score": float(accuracy_score(y_train, model.predict(X_train_scaled))),
                "test_score": float(accuracy_score(y_test, model.predict(X_test_scaled))),
            }
        }
        self.model = model
        self.scaler = scaler
        self.expected_feature_count = int(X_arr.shape[1])
        self.feature_names = (
            list(self.FEATURE_NAMES)
            if X_arr.shape[1] == len(self.FEATURE_NAMES)
            else [f"feature_{i}" for i in range(X_arr.shape[1])]
        )
        self.training_history = {
            "status": "success",
            "metrics": metrics,
            "train_samples": int(len(X_train)),
            "test_samples": int(len(X_test)),
            "split": "chronological",
        }
        self.is_trained = True
        self.last_error = ""
        return {**self.training_history, "metrics": metrics}

    def train_model(self, X: Union[List, np.ndarray], y: Union[List, np.ndarray]) -> Dict[str, Any]:
        return self.train_models(X, y)

    def predict(self, features: Union[List, np.ndarray]) -> Tuple[int, float]:
        """Return direction (0/1) and confidence (0..1)."""
        if not self.is_trained or self.model is None:
            return 0, 0.5

        X_arr = self._align_feature_shape(features, getattr(self, 'expected_feature_count', None))
        if not np.isfinite(X_arr).all():
            raise ValueError("Prediction features contain NaN or infinite values.")

        # sklearn model path
        if hasattr(self.model, "predict_proba"):
            if self.scaler is not None:
                X_arr = self.scaler.transform(X_arr)
            probabilities = self.model.predict_proba(X_arr)[0]
            direction = int(np.argmax(probabilities))
            confidence = float(np.max(probabilities))
            return direction, confidence

        raise RuntimeError("The loaded ML model does not support probability predictions.")

    def predict_signal(self, features: Union[List, np.ndarray]) -> Tuple[int, float]:
        return self.predict(features)

    def _align_feature_shape(self, X: Union[List, np.ndarray], target_count: Optional[int] = None) -> np.ndarray:
        arr = np.asarray(X, dtype=float)
        if arr.ndim == 1:
            arr = arr.reshape(1, -1)

        target = int(target_count if target_count is not None else self.expected_feature_count)
        if target <= 0:
            target = arr.shape[1]

        if arr.ndim != 2 or arr.shape[1] != target:
            raise ValueError(
                f"Feature count mismatch: model expects {target}, received "
                f"{arr.shape[1] if arr.ndim == 2 else 'invalid input'}."
            )
        return arr

    def _coerce_feature_vector(self, current_tick: Any, microstructure: Optional[Dict[str, Any]] = None) -> np.ndarray:
        microstructure = microstructure or {}

        def safe_float(value, default=0.0):
            try:
                return float(value)
            except (TypeError, ValueError):
                return float(default)

        if current_tick is None:
            current_tick = type('TickStub', (), {
                'bid': 0.0,
                'ask': 0.0,
                'last': 0.0,
                'mid_price': 0.0,
            })()

        bid = safe_float(getattr(current_tick, 'bid', None), 0.0)
        ask = safe_float(getattr(current_tick, 'ask', None), 0.0)
        last = safe_float(getattr(current_tick, 'last', None), 0.0)
        mid = safe_float(getattr(current_tick, 'mid_price', None), (bid + ask) / 2.0 if bid or ask else last)
        spread = max(0.0, ask - bid)

        ema_fast = safe_float(microstructure.get('ema_fast', np.nan), mid)
        ema_slow = safe_float(microstructure.get('ema_slow', np.nan), mid)
        rsi = safe_float(microstructure.get('rsi', np.nan), 50.0)
        atr = safe_float(microstructure.get('atr', np.nan), max(spread, 1e-6))
        momentum = safe_float(microstructure.get('momentum', np.nan), 0.0)
        delta = safe_float(
            microstructure.get('avg_delta', microstructure.get('cumulative_delta', 0.0)),
            0.0,
        )
        velocity = safe_float(microstructure.get('price_velocity', 0.0), 0.0)
        volatility = safe_float(microstructure.get('volatility', 0.0), 0.0)
        trend_score = safe_float(microstructure.get('trend_score', 0.0), (ema_fast - ema_slow) / max(abs(ema_slow) or 1.0, 1e-6))

        feature_vector = np.asarray([
            mid,
            bid,
            ask,
            spread,
            ema_fast,
            ema_slow,
            rsi,
            atr,
            momentum,
            delta,
            velocity,
            volatility,
            trend_score,
        ], dtype=float)

        target_count = int(self.expected_feature_count)
        if target_count <= 0:
            target_count = feature_vector.shape[0]
        return self._align_feature_shape(feature_vector, target_count)

    def prepare_realtime_features(self, current_tick: Any, microstructure: Optional[Dict[str, Any]] = None) -> np.ndarray:
        """Compatibility API expected by the trading engine. Returns a real-time feature vector."""
        features = self._coerce_feature_vector(current_tick, microstructure)
        self.last_features = features
        return features

    def approve_signal(self, signal_type: str, features: Union[List, np.ndarray, Dict[str, Any]], entry_price: float = 0.0) -> Tuple[bool, float]:
        """Compatibility API used by the engine to gate signals before execution."""
        if not self.is_trained:
            self.last_confidence = 0.0
            return True, 0.0

        if isinstance(features, dict):
            features_array = self._coerce_feature_vector(None, features)
        else:
            features_array = self._align_feature_shape(features, getattr(self, 'expected_feature_count', None))

        direction, confidence = self.predict(features_array)
        self.last_confidence = float(confidence)
        self.last_predicted_direction = int(direction)

        predicted_signal = 'BUY' if direction == 1 else 'SELL'
        desired_signal = str(signal_type).upper()
        if predicted_signal == desired_signal:
            return True, float(confidence)

        # If the model disagrees, still allow the signal through but reduce confidence.
        return False, float(confidence)

    def save_models(self, folder_path: Union[str, Path]) -> bool:
        if not self.is_trained or self.model is None:
            raise RuntimeError("Cannot save an untrained ML model.")

        path = Path(folder_path)
        path.mkdir(parents=True, exist_ok=True)

        payload = {
            "symbol": self.symbol,
            "config": self.config,
            "feature_names": self.feature_names,
            "model": self.model,
            "scaler": self.scaler,
            "training_history": self.training_history,
            "is_trained": self.is_trained,
            "expected_feature_count": self.expected_feature_count,
            "version": "1.0",
        }

        model_file = path / "ml_predictor_model.pkl"
        with open(model_file, "wb") as f:
            pickle.dump(payload, f)

        # Legacy compatibility: some UI pieces expect split pickle files.
        if self.model is not None:
            legacy_direction = path / "direction_model.pkl"
            with open(legacy_direction, "wb") as f:
                pickle.dump(self.model, f)

            legacy_confidence = path / "confidence_model.pkl"
            with open(legacy_confidence, "wb") as f:
                pickle.dump(self.model, f)

        if self.scaler is not None:
            legacy_scaler = path / "scaler.pkl"
            with open(legacy_scaler, "wb") as f:
                pickle.dump(self.scaler, f)

        meta_file = path / "ml_predictor_meta.json"
        with open(meta_file, "w", encoding="utf-8") as f:
            json.dump({
                "symbol": self.symbol,
                "is_trained": self.is_trained,
                "training_history": self.training_history,
            }, f, indent=2)

        return True

    def load_models(self, folder_path: Union[str, Path]) -> bool:
        path = Path(folder_path)
        model_file = path / "ml_predictor_model.pkl"

        try:
            if model_file.exists():
                with open(model_file, "rb") as f:
                    payload = pickle.load(f)

                self.symbol = payload.get("symbol", self.symbol)
                self.config = payload.get("config", self.config)
                self.feature_names = payload.get("feature_names", self.feature_names)
                self.model = payload.get("model", self.model)
                self.scaler = payload.get("scaler", self.scaler)
                self.training_history = payload.get("training_history", self.training_history)
                self.is_trained = bool(payload.get("is_trained", self.model is not None))
                self.expected_feature_count = int(
                    payload.get(
                        "expected_feature_count",
                        getattr(self.model, "n_features_in_", len(self.feature_names)),
                    )
                )
                if self.expected_feature_count != len(self.FEATURE_NAMES):
                    self.is_trained = False
                    self.last_error = (
                        "This saved model uses an incompatible feature schema. "
                        "Train a new model with the current version."
                    )
                    return False
                if self.feature_names and tuple(self.feature_names) != self.FEATURE_NAMES:
                    self.is_trained = False
                    self.last_error = (
                        "This saved model uses an incompatible feature schema. "
                        "Train a new model with the current version."
                    )
                    return False
                if self.model is None:
                    self.is_trained = False
                    self.last_error = "The saved model file does not contain a trained classifier."
                    return False
                if not hasattr(self.model, "predict_proba") or self.scaler is None:
                    self.is_trained = False
                    self.last_error = "The saved model is missing its classifier or feature scaler."
                    return False
                if not self.is_trained:
                    self.last_error = "The saved model is marked as untrained."
                    return False
                self.last_error = ""
                return self.is_trained

            direction_file = path / "direction_model.pkl"
            scaler_file = path / "scaler.pkl"

            if direction_file.exists() and scaler_file.exists():
                self.model = None
                with open(direction_file, "rb") as f:
                    self.model = pickle.load(f)
                with open(scaler_file, "rb") as f:
                    self.scaler = pickle.load(f)

                self.is_trained = (
                    self.model is not None
                    and int(getattr(self.model, "n_features_in_", 0)) == len(self.FEATURE_NAMES)
                    and hasattr(self.model, "predict_proba")
                )
                if self.is_trained:
                    self.feature_names = list(self.FEATURE_NAMES)
                    self.expected_feature_count = len(self.FEATURE_NAMES)
                    self.training_history = {"status": "loaded", "legacy_format": True}
                else:
                    self.last_error = (
                        "Legacy model feature schema is incompatible. "
                        "Train a new model with the current version."
                    )
                return self.is_trained

            self.last_error = f"No supported ML model files found in {path}."
            return False
        except (
            OSError,
            EOFError,
            ImportError,
            pickle.UnpicklingError,
            AttributeError,
            TypeError,
            ValueError,
        ) as exc:
            self.last_error = f"Could not load ML model: {exc}"
            return False

    def save_model(self, folder_path: Union[str, Path]) -> bool:
        return self.save_models(folder_path)

    def load_model(self, folder_path: Union[str, Path]) -> bool:
        return self.load_models(folder_path)


__all__ = ["MLPredictor"]
