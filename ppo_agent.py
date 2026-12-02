"""PPO position manager: trained on simulated trades, used live by the engine.

Public API kept from the old compatibility module so the engine and GUI keep working:
``PPOTradeState``, ``PPOActionResult``, ``PPOAgent`` (``predict`` / ``load_model`` /
``save_model`` / ``evaluate``) and ``PPOTrainer``.

What is different from the old stub
-----------------------------------
* It really learns (``ppo_nn.py``, numpy only: no PyTorch needed).
* Training uses a bar-by-bar simulator (``ppo_env.py``) because the trade table cannot
  reconstruct entries (``trade_type`` is always ``CLOSE`` and ``duration`` is 0).
* A model is only trusted when it beats plain HOLD on held-out bars with 95% confidence
  (``validation_gate``). ``load_model`` refuses unvalidated models unless
  ``ppo_require_validation`` is false.
* ``ppo_shadow_mode`` (default **true**): decisions are computed and logged but never
  executed, until you set it to false.
* Models are plain ``.npz`` arrays plus JSON metadata, loaded with ``allow_pickle=False``.
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import numpy as np

from ppo_env import (
    ACTION_NAMES,
    BREAKEVEN,
    CLOSE,
    HOLD,
    N_ACTIONS,
    OBS_DIM,
    TRAIL,
    ManagementParams,
    TradeManagementEnv,
    action_mask,
    build_features,
    direction_sign,
    evaluate_policy,
    plan_action,
    prepare_bars,
    validation_gate,
)
from ppo_nn import MLP, PPOHyper, masked_softmax, train_ppo

logger = logging.getLogger(__name__)

MODEL_FORMAT = "aventa_ppo_np_v1"


@dataclass
class PPOTradeState:
    """State handed over by the engine. ``direction`` is 'BUY' or 'SELL'."""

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
    current_volatility: float = 0.0   # ATR in price units
    time_in_trade: float = 0.0        # seconds
    ml_confidence: float = 0.0
    market_regime: int = 1
    entry_price: float = 0.0
    current_price: float = 0.0
    stop_loss: float = 0.0            # current SL
    take_profit: float = 0.0          # original TP
    direction: str = ""

    def as_vector(self) -> List[float]:
        base = [
            float(self.price), float(self.bid), float(self.ask),
            float(self.signal_strength), float(self.volatility), float(self.position_age),
            float(self.equity), float(self.balance), float(self.pnl), float(self.risk_level),
            float(self.floating_pnl), float(self.price_distance_from_entry),
            float(self.current_volatility), float(self.time_in_trade), float(self.ml_confidence),
            float(self.market_regime), float(self.entry_price), float(self.current_price),
            float(self.stop_loss), float(self.take_profit),
        ]
        return base + list(self.features)


@dataclass
class PPOActionResult:
    action_taken: int = 0
    confidence: float = 0.0
    reason: str = "model unavailable"
    new_sl: Optional[float] = None
    shadow: bool = False


@dataclass
class TrainingReport:
    passed: bool
    reason: str
    n_bars: int
    n_train_bars: int
    total_timesteps: int
    train_seconds: float
    final_train_mean_r: float
    evaluation: Dict[str, Any]
    seed: int
    symbol: str = ""
    bar_seconds: float = 60.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "reason": self.reason,
            "n_bars": self.n_bars,
            "n_train_bars": self.n_train_bars,
            "total_timesteps": self.total_timesteps,
            "train_seconds": self.train_seconds,
            "final_train_mean_r": self.final_train_mean_r,
            "evaluation": self.evaluation,
            "seed": self.seed,
            "symbol": self.symbol,
            "bar_seconds": self.bar_seconds,
        }


class PPOAgent:
    """Greedy policy over a masked action set, with shadow mode and a trained-horizon guard."""

    def __init__(self, config: Optional[Dict[str, Any]] = None, model_path: Optional[str] = None):
        self.config = dict(config or {})
        self.model_path = model_path or self.config.get("ppo_model_path", "models/ppo_agent.pth")
        self.shadow = bool(self.config.get("ppo_shadow_mode", True))
        self.require_validation = bool(self.config.get("ppo_require_validation", True))
        self.is_trained = False
        self.validated = False
        self.training_history: List[Dict[str, Any]] = []
        self.last_action = 0
        self.params = ManagementParams.from_config(self.config)
        self.bar_seconds = 60.0
        self.meta: Dict[str, Any] = {}
        self._policy: Optional[MLP] = None
        self._hist: deque = deque(maxlen=64)
        self._trade_key: Optional[Tuple[int, float]] = None
        self._last_time_in_trade = -1.0

    # ------------------------------------------------------------------ persistence
    def _install(self, policy: MLP, params: ManagementParams, bar_seconds: float,
                 meta: Dict[str, Any], validated: bool) -> None:
        self._policy = policy
        self.params = params
        self.bar_seconds = float(bar_seconds)
        self.meta = meta
        self.validated = bool(validated)
        self.is_trained = True

    def save_model(self, path: Optional[str] = None) -> bool:
        if not self.is_trained or self._policy is None:
            raise RuntimeError("Cannot save an untrained PPO model.")
        target = Path(path or self.model_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        meta = dict(self.meta)
        meta.update({
            "format": MODEL_FORMAT,
            "obs_dim": OBS_DIM,
            "n_actions": N_ACTIONS,
            "params": self.params.to_dict(),
            "bar_seconds": self.bar_seconds,
            "validated": self.validated,
            "saved_at": datetime.now().isoformat(timespec="seconds"),
        })
        arrays: Dict[str, np.ndarray] = {}
        for index, (w, b) in enumerate(zip(self._policy.W, self._policy.b)):
            arrays[f"W{index}"] = w
            arrays[f"b{index}"] = b
        arrays["meta"] = np.frombuffer(json.dumps(meta, default=str).encode("utf-8"), dtype=np.uint8)
        temp = target.with_name(target.name + ".tmp")
        with open(temp, "wb") as handle:
            np.savez(handle, **arrays)
        os.replace(temp, target)
        return True

    def load_model(self, path: Optional[str] = None) -> bool:
        """True only for a compatible model that passed validation (unless disabled)."""
        target = Path(path or self.model_path)
        if not target.exists():
            return False
        try:
            with np.load(target, allow_pickle=False) as data:
                meta = json.loads(bytes(data["meta"]).decode("utf-8"))
                if meta.get("format") != MODEL_FORMAT:
                    raise ValueError(f"unsupported model format {meta.get('format')!r}")
                if int(meta.get("obs_dim", -1)) != OBS_DIM or int(meta.get("n_actions", -1)) != N_ACTIONS:
                    raise ValueError("model was trained with a different observation/action space")
                layers = sum(1 for key in data.files if key.startswith("W"))
                policy = MLP.from_arrays([data[f"W{i}"] for i in range(layers)],
                                         [data[f"b{i}"] for i in range(layers)])
                if policy.sizes[0] != OBS_DIM or policy.sizes[-1] != N_ACTIONS:
                    raise ValueError("network shape does not match the observation/action space")
            params = ManagementParams.from_dict(meta["params"])
            bar_seconds = float(meta.get("bar_seconds", 60.0))
        except Exception as exc:
            logger.warning("PPO model %s could not be loaded: %s", target, exc)
            return False

        validated = bool(meta.get("validated", False))
        if self.require_validation and not validated:
            logger.warning(
                "PPO model %s was not validated on held-out data (%s); refusing to use it. "
                "Retrain with more data, or set ppo_require_validation=false to override.",
                target, (meta.get("validation") or {}).get("reason", "no validation record"),
            )
            return False

        self._install(policy, params, bar_seconds, meta, validated)
        self._warn_on_config_mismatch()
        if self.shadow:
            logger.warning("PPO runs in SHADOW mode: decisions are logged but not executed "
                           "(set ppo_shadow_mode=false to let it manage positions)")
        return True

    def _warn_on_config_mismatch(self) -> None:
        horizon = self.params.max_steps * self.bar_seconds
        configured = float(self.config.get("ppo_max_position_age", horizon) or horizon)
        if abs(configured - horizon) > 0.01 * horizon:
            logger.warning(
                "ppo_max_position_age=%.0fs differs from the trained horizon %.0fs; "
                "the trained horizon is used", configured, horizon)
        interval = float(self.config.get("ppo_action_interval", self.bar_seconds) or self.bar_seconds)
        if abs(interval - self.bar_seconds) > 0.25 * self.bar_seconds:
            logger.warning(
                "ppo_action_interval=%.0fs differs from the training bar length %.0fs; "
                "momentum features will be off-distribution", interval, self.bar_seconds)

    # ----------------------------------------------------------------------- legacy
    def train(self, trades: Optional[Iterable[Dict[str, Any]]] = None) -> bool:
        count = len(list(trades)) if trades is not None else 0
        self.training_history.append({
            "status": "unsupported",
            "trades_seen": count,
            "error": "PPO is trained on market bars (PPOTrainer.train_from_bars); the trade "
                     "table cannot reconstruct entries.",
        })
        return False

    def evaluate(self, state: Any) -> Tuple[int, float]:
        result = self.predict(state)
        return result.action_taken, result.confidence

    # ---------------------------------------------------------------------- predict
    def _track_trade(self, d: int, entry: float, time_in_trade: float) -> None:
        key = (d, round(entry, 10))
        if key != self._trade_key or time_in_trade + 1e-6 < self._last_time_in_trade:
            self._trade_key = key
            self._hist.clear()
            self._hist.append(entry)
        self._last_time_in_trade = time_in_trade

    @staticmethod
    def _infer_direction(state: Any) -> int:
        d = direction_sign(getattr(state, "direction", ""))
        if d:
            return d
        entry = float(getattr(state, "entry_price", 0.0) or 0.0)
        sl = float(getattr(state, "stop_loss", 0.0) or 0.0)
        tp = float(getattr(state, "take_profit", 0.0) or 0.0)
        if sl and sl != entry:
            return 1 if sl < entry else -1
        if tp and tp != entry:
            return 1 if tp > entry else -1
        return 0

    def predict(self, state: Any) -> PPOActionResult:
        self.last_action = 0
        if not self.is_trained or self._policy is None or state is None:
            return PPOActionResult(reason="trained PPO policy unavailable; holding position")

        d = self._infer_direction(state)
        entry = float(state.entry_price or 0.0)
        price = float(state.current_price or 0.0)
        sl = float(state.stop_loss or 0.0)
        tp = float(state.take_profit or 0.0)
        atr = float(state.current_volatility or 0.0)
        age = float(state.time_in_trade or 0.0)
        values = (entry, price, sl, tp, atr, age)
        if d == 0:
            return PPOActionResult(reason="position direction unknown; holding position")
        if not all(math.isfinite(v) for v in values) or min(entry, price, sl, atr) <= 0:
            return PPOActionResult(reason="invalid trade state; holding position")

        self._track_trade(d, entry, age)
        self._hist.append(price)

        horizon = self.params.max_steps * self.bar_seconds
        new_sl: Optional[float] = None
        if age >= horizon:
            action, confidence = CLOSE, 1.0
            reason = f"max position age reached ({age:.0f}s >= {horizon:.0f}s)"
        else:
            obs = build_features(d, entry, price, sl, tp, atr, age / self.bar_seconds,
                                 self._hist, self.params)
            mask = action_mask(d, entry, price, sl, atr, self.params)
            logits = self._policy.forward(obs[None, :])
            probs, _ = masked_softmax(logits, mask[None, :])
            action = int(np.argmax(probs[0]))
            confidence = float(probs[0, action])
            if action in (BREAKEVEN, TRAIL):
                _, new_sl = plan_action(action, d, entry, price, sl, atr, self.params)
            reason = f"PPO {ACTION_NAMES[action]} (p={confidence:.2f})"

        if self.shadow:
            if action != HOLD:
                logger.info("PPO shadow decision: would %s%s | %s", ACTION_NAMES[action],
                            f" -> SL {new_sl:.5f}" if new_sl is not None else "", reason)
            return PPOActionResult(action_taken=HOLD, confidence=confidence,
                                   reason=f"shadow mode: would {ACTION_NAMES[action]}", shadow=True)

        self.last_action = action
        return PPOActionResult(action_taken=action, confidence=confidence, reason=reason, new_sl=new_sl)


class PPOTrainer:
    """Trains a policy on historical bars and validates it on a later, untouched segment."""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = dict(config or {})
        self.agent = PPOAgent(self.config, self.config.get("ppo_model_path", "models/ppo_agent.pth"))
        self.last_report: Optional[TrainingReport] = None

    def save_training_model(self, path: Optional[str] = None) -> Path:
        """Save validated policies as active; retain rejected policies as separate candidates."""
        if self.last_report is None:
            raise RuntimeError("Cannot save a PPO model before training and validation.")

        target = Path(path or self.agent.model_path)
        if self.last_report.passed:
            destination = target
        else:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            destination = target.with_name(
                f"{target.stem}_rejected_{timestamp}{target.suffix}"
            )

        self.agent.save_model(str(destination))
        return destination

    def train_from_historical_trades(self, trades_df: Any) -> bool:
        logger.error("PPO cannot be trained from the trade table (entries cannot be "
                     "reconstructed). Use PPOTrainer.train_from_bars with market bars.")
        return False

    def train_from_bars(self, open_, high, low, close, *, bar_seconds: float = 60.0,
                        symbol: str = "", spread_cost: float = 0.0,
                        total_timesteps: Optional[int] = None, seed: Optional[int] = None,
                        train_fraction: float = 0.7,
                        hyper: Optional[PPOHyper] = None,
                        progress_cb: Optional[Callable[[float, str], None]] = None) -> TrainingReport:
        cfg = self.config
        seed = int(cfg.get("ppo_seed", 7) if seed is None else seed)
        total_timesteps = int(total_timesteps or cfg.get("ppo_train_timesteps", 200_000))
        params = ManagementParams.from_config(cfg, bar_seconds, spread_cost)
        bars = prepare_bars(open_, high, low, close, params.atr_period)

        split = int(bars.n * train_fraction)
        eval_lo = split + params.max_steps + 2   # gap so no trade spans the split
        try:
            env = TradeManagementEnv(bars, params, lo=0, hi=split, seed=seed)
        except ValueError as exc:
            raise ValueError(
                f"not enough bars to train: have {bars.n}, need at least "
                f"{int((params.atr_period + params.max_steps + 10) / train_fraction)}"
            ) from exc

        started = time.time()
        rng = np.random.default_rng(seed)
        policy, history = train_ppo(env, hyper or PPOHyper(), total_timesteps, rng, progress_cb)
        train_seconds = time.time() - started

        def policy_fn(obs: np.ndarray, mask: np.ndarray) -> int:
            probs, _ = masked_softmax(policy.forward(obs[None, :]), mask[None, :])
            return int(np.argmax(probs[0]))

        try:
            evaluation = evaluate_policy(bars, params, policy_fn, lo=eval_lo, hi=bars.n, seed=seed + 1)
            passed, reason = validation_gate(
                evaluation,
                min_episodes=int(cfg.get("ppo_min_eval_episodes", 100)),
                min_improvement=float(cfg.get("ppo_min_improvement_r", 0.0)),
            )
        except ValueError as exc:
            evaluation = {"n_episodes": 0}
            passed, reason = False, f"held-out segment too small to validate: {exc}"

        final_r = next((h["mean_episode_r"] for h in reversed(history)
                        if math.isfinite(h["mean_episode_r"])), float("nan"))
        report = TrainingReport(
            passed=passed, reason=reason, n_bars=bars.n, n_train_bars=split,
            total_timesteps=int(history[-1]["timesteps"]) if history else 0,
            train_seconds=train_seconds, final_train_mean_r=final_r,
            evaluation=evaluation, seed=seed, symbol=symbol, bar_seconds=float(bar_seconds),
        )
        meta = {
            "symbol": symbol,
            "trained_at": datetime.now().isoformat(timespec="seconds"),
            "validation": {"passed": passed, "reason": reason, **evaluation},
            "train": {"seed": seed, "timesteps": report.total_timesteps, "n_bars": bars.n,
                      "train_fraction": train_fraction},
        }
        self.agent._install(policy, params, float(bar_seconds), meta, passed)
        self.agent.training_history.extend(history)
        self.last_report = report
        return report
