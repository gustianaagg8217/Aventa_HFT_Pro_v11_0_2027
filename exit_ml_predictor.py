"""Compatibility module for exit-timing ML predictor.

This keeps the app functional when a dedicated exit model is not present,
while exposing the same API expected by the trading engine and GUI.
"""

from __future__ import annotations

import pickle
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from config_manager import timeframe_to_minutes

logger = logging.getLogger(__name__)
EXIT_MODEL_TYPE = "exit_ml_logistic_v1"
EXIT_FEATURE_NAMES = (
    "floating_pnl",
    "price_distance_from_entry",
    "time_in_trade",
    "current_volatility",
    "candle_momentum",
)


@dataclass
class ExitTradeState:
    """Feature bundle used by the exit-timing model."""

    floating_pnl: float = 0.0
    price_distance_from_entry: float = 0.0
    time_in_trade: float = 0.0
    current_volatility: float = 0.0
    momentum_change: float = 0.0
    market_regime: int = 1
    entry_price: float = 0.0
    current_price: float = 0.0
    candle_momentum: float = 0.0
    signal_strength: float = 0.0
    risk_level: float = 0.0
    trend_strength: float = 0.0
    holding_time: float = 0.0
    profit: float = 0.0
    loss: float = 0.0
    symbol: str = ""


@dataclass
class ExitDecision:
    should_exit: bool = False
    confidence: float = 0.0
    reason: str = "hold"


class ExitMLPredictor:
    """Lightweight exit-timing fallback predictor."""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self.model_path = self.config.get("exit_ml_model_path", "models/exit_ml_model.pkl")
        self.is_trained = False
        self.model = None
        self.training_history: Dict[str, Any] = {}

    def _state_value(self, state: Any, name: str, default: float = 0.0) -> float:
        if state is None:
            return float(default)
        if isinstance(state, dict):
            value = state.get(name, default)
        else:
            value = getattr(state, name, default)
        try:
            return float(value or default)
        except Exception:
            return float(default)

    def predict(self, features: Any) -> ExitDecision:
        return self.should_exit_position(features)

    def should_exit_position(self, state: Any) -> ExitDecision:
        if state is None:
            return ExitDecision(False, 0.5, "no state")

        floating_pnl = self._state_value(state, "floating_pnl", 0.0)
        price_distance = abs(self._state_value(state, "price_distance_from_entry", 0.0))
        time_in_trade = self._state_value(state, "time_in_trade", 0.0)
        volatility = self._state_value(state, "current_volatility", 0.0)
        momentum_change = self._state_value(state, "momentum_change", 0.0)
        market_regime = int(self._state_value(state, "market_regime", 1))
        trend_strength = self._state_value(state, "trend_strength", 0.0)
        risk_level = self._state_value(state, "risk_level", 0.0)

        if self.is_trained and self.model is not None:
            import numpy as np

            confidence_threshold = float(
                self.config.get("exit_ml_confidence_threshold", 0.65)
            )
            if not 0.0 <= confidence_threshold <= 1.0:
                raise ValueError("Exit ML confidence threshold must be between 0 and 1.")
            modeled_holding_bars = max(
                int(self.config.get("exit_ml_min_holding", 3)),
                int(self.config.get("exit_ml_look_ahead", 10)),
            )
            modeled_holding_minutes = (
                modeled_holding_bars
                * timeframe_to_minutes(self.config.get("timeframe", "M5"))
            )
            features = np.asarray([[
                floating_pnl,
                price_distance,
                min(time_in_trade, modeled_holding_minutes),
                volatility,
                self._state_value(state, "candle_momentum", 0.0),
            ]], dtype=np.float64)
            probabilities = self.model.predict_proba(features)[0]
            classes = self.model.classes_
            exit_probability = float(probabilities[list(classes).index(1)])
            should_exit = exit_probability >= confidence_threshold
            reason = (
                f"trained model adverse-move probability {exit_probability:.3f} "
                f"{'>=' if should_exit else '<'} threshold {confidence_threshold:.3f}"
            )
            return ExitDecision(
                should_exit=should_exit,
                confidence=exit_probability,
                reason=reason,
            )

        risk_score = 0.0
        if floating_pnl < -0.5:
            risk_score += 0.35
        if price_distance > 1.5:
            risk_score += 0.25
        if time_in_trade > 60 and floating_pnl <= 0:
            risk_score += 0.2
        if volatility > 0.7:
            risk_score += 0.15
        if momentum_change < -0.25:
            risk_score += 0.15
        if market_regime == 2 and floating_pnl <= 0:
            risk_score += 0.2
        if trend_strength < 0.15 and floating_pnl > 0:
            risk_score += 0.15
        if risk_level > 0.75:
            risk_score += 0.15

        should_exit = risk_score >= 0.6 or (floating_pnl <= -1.0 and time_in_trade > 30)
        confidence = min(0.99, 0.5 + risk_score)
        reason = "take profit / risk threshold reached" if should_exit else "trend remains favorable"
        return ExitDecision(should_exit=bool(should_exit), confidence=float(confidence), reason=reason)

    def train(self, features, labels, sample_indices=None, purge_bars=0) -> bool:
        """Fit a chronological, class-balanced classifier from labeled exit states."""
        import numpy as np
        from sklearn.linear_model import LogisticRegression
        from sklearn.metrics import accuracy_score, balanced_accuracy_score
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler

        x = np.asarray(features, dtype=np.float64)
        y = np.asarray(labels, dtype=np.int8).reshape(-1)
        if x.ndim != 2 or x.shape[1] != len(EXIT_FEATURE_NAMES):
            raise ValueError(
                f"Exit training features must have {len(EXIT_FEATURE_NAMES)} columns."
            )
        if len(x) != len(y):
            raise ValueError("Exit training features and labels must have equal lengths.")
        if len(y) < 50:
            raise ValueError(f"Not enough exit training samples: {len(y)} (need at least 50).")
        if not np.isfinite(x).all():
            raise ValueError("Exit training features contain non-finite values.")
        if not np.isin(y, (0, 1)).all():
            raise ValueError("Exit training labels must be binary values 0 or 1.")

        if sample_indices is None:
            split = int(len(y) * 0.8)
            train_mask = np.arange(len(y)) < split
            validation_mask = ~train_mask
        else:
            indices = np.asarray(sample_indices, dtype=np.int64).reshape(-1)
            if len(indices) != len(y):
                raise ValueError("Sample indices and labels must have equal lengths.")
            split_bar = int(np.max(indices) * 0.8)
            train_mask = indices < split_bar - max(0, int(purge_bars))
            validation_mask = indices >= split_bar

        if not train_mask.any() or not validation_mask.any():
            raise ValueError("Not enough chronological data for a training/validation split.")
        if set(np.unique(y[train_mask])) != {0, 1}:
            raise ValueError("Training data must contain both EXIT and HOLD labels.")
        if set(np.unique(y[validation_mask])) != {0, 1}:
            raise ValueError("Validation data must contain both EXIT and HOLD labels.")

        model = make_pipeline(
            StandardScaler(),
            LogisticRegression(
                class_weight="balanced",
                max_iter=1000,
                random_state=42,
            ),
        )
        model.fit(x[train_mask], y[train_mask])
        validation_probabilities = model.predict_proba(x[validation_mask])[
            :, list(model.classes_).index(1)
        ]
        threshold = float(self.config.get("exit_ml_confidence_threshold", 0.65))
        if not 0.0 <= threshold <= 1.0:
            raise ValueError("Exit ML confidence threshold must be between 0 and 1.")
        validation_predictions = (validation_probabilities >= threshold).astype(np.int8)
        validation_labels = y[validation_mask]

        self.model = model
        self.is_trained = True
        self.training_history = {
            "status": "trained",
            "model_type": EXIT_MODEL_TYPE,
            "feature_names": list(EXIT_FEATURE_NAMES),
            "samples": int(len(y)),
            "training_samples": int(train_mask.sum()),
            "validation_samples": int(validation_mask.sum()),
            "exit_samples": int(np.count_nonzero(y)),
            "exit_rate": float(np.mean(y)),
            "confidence_threshold": threshold,
            "validation_accuracy": float(
                accuracy_score(validation_labels, validation_predictions)
            ),
            "validation_balanced_accuracy": float(
                balanced_accuracy_score(validation_labels, validation_predictions)
            ),
            "purge_bars": max(0, int(purge_bars)),
        }
        return True

    def save_model(self, path: Optional[str] = None) -> bool:
        if not self.is_trained or self.model is None:
            raise RuntimeError("Cannot save an untrained exit model.")
        target = Path(path or self.model_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as f:
            pickle.dump({
                "type": EXIT_MODEL_TYPE,
                "is_trained": self.is_trained,
                "feature_names": EXIT_FEATURE_NAMES,
                "model": self.model,
                "training_history": self.training_history,
            }, f)
        self.model_path = str(target)
        return True

    def load_model(self, path: Optional[str] = None) -> bool:
        target = Path(path or self.model_path)
        if not target.exists():
            return False
        try:
            with open(target, "rb") as f:
                payload = pickle.load(f)
            if (
                payload.get("type") != EXIT_MODEL_TYPE
                or tuple(payload.get("feature_names", ())) != EXIT_FEATURE_NAMES
                or not hasattr(payload.get("model"), "predict_proba")
            ):
                logger.warning("Exit ML model at %s is incompatible; using fallback.", target)
                return False
            self.model = payload["model"]
            self.is_trained = bool(payload.get("is_trained", False))
            self.training_history = dict(payload.get("training_history", {}))
            self.model_path = str(target)
            return self.is_trained
        except (OSError, EOFError, pickle.PickleError, AttributeError, TypeError, ValueError) as exc:
            logger.warning("Could not load Exit ML model from %s: %s", target, exc)
            return False

    def get_performance_stats(self) -> Dict[str, Any]:
        """Return the metrics captured during the most recent training run."""
        return dict(self.training_history)


__all__ = ["ExitMLPredictor", "ExitTradeState", "ExitDecision"]
