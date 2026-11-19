"""Compatibility module for PPO-based position management.

This project expects a lightweight PPO implementation with a predictable API:
- PPOTradeState
- PPOAgent
- PPOTrainer

The app uses the module only to avoid crash when a full RL stack is unavailable.
The implementation here is intentionally lightweight but compatible with the GUI.
"""

from __future__ import annotations

import os
import pickle
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


@dataclass
class PPOTradeState:
    """Simple state representation used by the HFT engine."""

    symbol: str = ""
    price: float = 0.0
    bid: float = 0.0
    ask: float = 0.0
    signal_strength: float = 0.0
    volatility: float = 0.0
    position_age: float = 0.0
    equity: float = 0.0
    balance: float = 0.0
    pnl: float = 0.0
    risk_level: float = 0.0
    features: List[float] = field(default_factory=list)
    floating_pnl: float = 0.0
    price_distance_from_entry: float = 0.0
    current_volatility: float = 0.0
    time_in_trade: float = 0.0
    ml_confidence: float = 0.0
    market_regime: int = 1
    entry_price: float = 0.0
    current_price: float = 0.0
    stop_loss: float = 0.0
    take_profit: float = 0.0

    def as_vector(self) -> List[float]:
        base = [
            float(self.price),
            float(self.bid),
            float(self.ask),
            float(self.signal_strength),
            float(self.volatility),
            float(self.position_age),
            float(self.equity),
            float(self.balance),
            float(self.pnl),
            float(self.risk_level),
            float(self.floating_pnl),
            float(self.price_distance_from_entry),
            float(self.current_volatility),
            float(self.time_in_trade),
            float(self.ml_confidence),
            float(self.market_regime),
            float(self.entry_price),
            float(self.current_price),
            float(self.stop_loss),
            float(self.take_profit),
        ]
        return base + list(self.features)


@dataclass
class PPOActionResult:
    action_taken: int = 0
    confidence: float = 0.0
    reason: str = "model unavailable"


class PPOAgent:
    """Fallback PPO agent used when the full RL library is not installed."""

    def __init__(self, config: Optional[Dict[str, Any]] = None, model_path: Optional[str] = None):
        self.config = config or {}
        self.model_path = model_path or self.config.get("ppo_model_path", "models/ppo_agent.pth")
        self.is_trained = False
        self.training_history: List[Dict[str, Any]] = []
        self.last_action = 0

    def train(self, trades: Optional[Iterable[Dict[str, Any]]] = None) -> bool:
        trade_count = len(list(trades)) if trades is not None else 0
        self.is_trained = False
        self.training_history.append({
            "status": "unavailable",
            "trades_seen": trade_count,
            "error": "This compatibility policy does not implement PPO optimization.",
        })
        return False

    def predict(self, state: Any) -> PPOActionResult:
        if not self.is_trained or state is None:
            self.last_action = 0
            return PPOActionResult(reason="trained PPO policy unavailable; holding position")

        self.last_action = 0
        return PPOActionResult(reason="policy inference unavailable; holding position")

    def save_model(self, path: Optional[str] = None) -> bool:
        if not self.is_trained:
            raise RuntimeError("Cannot save an untrained PPO model.")
        target = Path(path or self.model_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "is_trained": self.is_trained,
            "training_history": self.training_history,
            "last_action": self.last_action,
            "config": self.config,
            "type": "fallback_ppo_agent",
        }
        with open(target, "wb") as f:
            pickle.dump(payload, f)
        return True

    def load_model(self, path: Optional[str] = None) -> bool:
        target = Path(path or self.model_path)
        if not target.exists():
            return False
        try:
            with open(target, "rb") as f:
                payload = pickle.load(f)
            self.is_trained = bool(payload.get("is_trained", False)) and payload.get("type") != "fallback_ppo_agent"
            self.training_history = payload.get("training_history", [])
            self.last_action = int(payload.get("last_action", 0))
            self.config = dict(payload.get("config", self.config))
            return self.is_trained
        except Exception:
            return False

    def evaluate(self, state: Any) -> Tuple[int, float]:
        result = self.predict(state)
        return result.action_taken, result.confidence


class PPOTrainer:
    """Compatibility trainer expected by the GUI."""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self.agent = PPOAgent(self.config, self.config.get("ppo_model_path", "models/ppo_agent.pth"))

    def train_from_historical_trades(self, trades_df: Any) -> bool:
        if trades_df is None or getattr(trades_df, "empty", False):
            return False
        records = trades_df.to_dict("records") if hasattr(trades_df, "to_dict") else trades_df
        return self.agent.train(records)


PPOTradeState = PPOTradeState

__all__ = ["PPOActionResult", "PPOAgent", "PPOTrainer", "PPOTradeState"]
