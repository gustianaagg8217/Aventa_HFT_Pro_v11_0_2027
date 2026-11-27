"""Trade-management environment and the logic shared by training and live trading.

Everything that decides *what an action means* or *what the agent sees* lives here,
so the simulator used for training and the live ``PPOAgent`` cannot drift apart:

* ``plan_action`` / ``action_mask``  - validity and resulting SL of each action
* ``build_features``                 - observation vector (ATR-normalised, symbol agnostic)
* ``TradeManagementEnv``             - bar-by-bar simulator of one open position
* ``evaluate_policy``                - paired comparison against "just hold" on held-out bars

Actions (same numbering the engine already uses in ``_execute_ppo_action``):
    0 HOLD, 1 CLOSE, 2 MOVE SL TO BREAKEVEN, 3 TRAIL SL
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Callable, Dict, Optional, Sequence, Tuple

import numpy as np

HOLD, CLOSE, BREAKEVEN, TRAIL = 0, 1, 2, 3
N_ACTIONS = 4
ACTION_NAMES = {
    HOLD: "HOLD",
    CLOSE: "CLOSE",
    BREAKEVEN: "MOVE_SL_TO_BREAKEVEN",
    TRAIL: "TRAIL_SL",
}
OBS_DIM = 9
RETURN_LAGS = (1, 3, 10)


def _clip(value: float, low: float, high: float) -> float:
    return low if value < low else high if value > high else value


@dataclass(frozen=True)
class ManagementParams:
    """Rules of the simulated trade. Saved inside the model so live use matches training."""

    rr_ratio: float = 3.0            # TP distance = rr_ratio * SL distance
    sl_atr_min: float = 1.0          # initial SL distance is drawn per episode in [min, max] ATR
    sl_atr_max: float = 2.5
    be_buffer_atr: float = 0.10      # breakeven SL = entry +/- buffer
    be_min_profit_atr: float = 0.50  # breakeven only allowed once this far in profit
    trail_atr: float = 1.0           # trailing SL sits this many ATR behind price
    trail_min_step_atr: float = 0.05 # a trail must tighten the SL by at least this much
    max_steps: int = 60              # position age limit, in decision steps (bars)
    spread_cost: float = 0.0         # price units charged once per trade
    atr_period: int = 14

    def __post_init__(self):
        if self.rr_ratio <= 0:
            raise ValueError("rr_ratio must be positive")
        if not 0 < self.sl_atr_min <= self.sl_atr_max:
            raise ValueError("require 0 < sl_atr_min <= sl_atr_max")
        if self.be_buffer_atr < 0 or self.be_min_profit_atr <= self.be_buffer_atr:
            raise ValueError("be_min_profit_atr must exceed be_buffer_atr")
        if self.trail_atr <= 0 or self.trail_min_step_atr < 0:
            raise ValueError("invalid trailing parameters")
        if int(self.max_steps) < 2:
            raise ValueError("max_steps must be at least 2")
        if self.atr_period < 2:
            raise ValueError("atr_period must be at least 2")
        if self.spread_cost < 0:
            raise ValueError("spread_cost cannot be negative")

    def to_dict(self) -> Dict[str, float]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict) -> "ManagementParams":
        known = set(cls.__dataclass_fields__)
        return cls(**{key: value for key, value in dict(data).items() if key in known})

    @classmethod
    def from_config(cls, config: Dict, bar_seconds: float = 60.0,
                    spread_cost: float = 0.0) -> "ManagementParams":
        max_age = float(config.get("ppo_max_position_age", 3600) or 3600)
        sl_mult = float(config.get("ppo_train_sl_atr", 1.75) or 1.75)
        return cls(
            rr_ratio=float(config.get("risk_management_rr_ratio", 3.0) or 3.0),
            sl_atr_min=max(0.25, sl_mult * 0.6),
            sl_atr_max=max(0.5, sl_mult * 1.4),
            trail_atr=float(config.get("ppo_trail_atr", 1.0) or 1.0),
            max_steps=max(2, int(round(max_age / float(bar_seconds)))),
            spread_cost=float(spread_cost),
        )


def direction_sign(direction: str) -> int:
    text = str(direction or "").strip().upper()
    if text in ("BUY", "LONG", "1", "+1"):
        return 1
    if text in ("SELL", "SHORT", "-1"):
        return -1
    return 0


# --------------------------------------------------------------------------- actions


def plan_action(action: int, d: int, entry: float, price: float, sl: float, atr: float,
                params: ManagementParams) -> Tuple[bool, Optional[float]]:
    """Return ``(valid, new_sl)``. ``new_sl`` is only set for BREAKEVEN / TRAIL.

    An SL is only ever moved in the protective direction, never loosened.
    """
    if action in (HOLD, CLOSE):
        return True, None
    if atr <= 0 or d == 0:
        return False, None
    profit_atr = d * (price - entry) / atr
    if action == BREAKEVEN:
        if profit_atr < params.be_min_profit_atr:
            return False, None
        target = entry + d * params.be_buffer_atr * atr
        if d * (target - sl) <= 1e-12:
            return False, None
        return True, target
    if action == TRAIL:
        if profit_atr <= 0:
            return False, None
        target = price - d * params.trail_atr * atr
        if d * (target - sl) < params.trail_min_step_atr * atr:
            return False, None
        return True, target
    return False, None


def action_mask(d: int, entry: float, price: float, sl: float, atr: float,
                params: ManagementParams) -> np.ndarray:
    mask = np.zeros(N_ACTIONS, dtype=bool)
    for action in range(N_ACTIONS):
        mask[action] = plan_action(action, d, entry, price, sl, atr, params)[0]
    return mask


# ------------------------------------------------------------------------- features


def build_features(d: int, entry: float, price: float, sl: float, tp: float, atr: float,
                   steps: float, hist: Sequence[float], params: ManagementParams) -> np.ndarray:
    """Observation vector. ``hist`` holds prices since entry, *including* the current one."""
    a = atr if atr > 0 else 1e-12
    n = len(hist)
    rel = (atr / price * 1000.0) if price > 0 else 0.0
    values = [
        _clip(d * (price - entry) / a, -5.0, 5.0) / 5.0,   # unrealised P&L in ATR
        _clip(d * (price - sl) / a, 0.0, 6.0) / 3.0,       # room to the stop
        _clip(d * (tp - price) / a, -2.0, 10.0) / 5.0,     # distance to target
        _clip(d * (sl - entry) / a, -4.0, 4.0) / 2.0,      # profit already locked by the SL
        _clip(steps / params.max_steps, 0.0, 1.5),          # age relative to the horizon
        _clip(rel, 0.0, 10.0) / 5.0,                        # volatility level
    ]
    for lag in RETURN_LAGS:
        past = hist[max(0, n - 1 - lag)] if n else price
        values.append(_clip(d * (price - past) / a, -3.0, 3.0) / 3.0)
    vector = np.asarray(values, dtype=np.float64)
    return np.nan_to_num(vector, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)


# ----------------------------------------------------------------------------- bars


@dataclass
class BarData:
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    atr: np.ndarray

    @property
    def n(self) -> int:
        return int(self.close.shape[0])


def prepare_bars(open_, high, low, close, atr_period: int = 14) -> BarData:
    arrays = [np.ascontiguousarray(np.asarray(x, dtype=np.float64)) for x in (open_, high, low, close)]
    o, h, l, c = arrays
    n = c.shape[0]
    if not (o.shape[0] == h.shape[0] == l.shape[0] == n):
        raise ValueError("open/high/low/close must have the same length")
    if n <= atr_period + 2:
        raise ValueError(f"not enough bars ({n}) for ATR period {atr_period}")
    if not all(np.isfinite(x).all() for x in arrays):
        raise ValueError("bars contain NaN or infinite values")
    prev_close = np.concatenate(([c[0]], c[:-1]))
    true_range = np.maximum.reduce([h - l, np.abs(h - prev_close), np.abs(l - prev_close)])
    cumulative = np.cumsum(true_range)
    atr = np.full(n, np.nan)
    atr[atr_period - 1] = cumulative[atr_period - 1] / atr_period
    atr[atr_period:] = (cumulative[atr_period:] - cumulative[:-atr_period]) / atr_period
    return BarData(o, h, l, c, atr)


# --------------------------------------------------------------------- environment


class TradeManagementEnv:
    """One open position, one decision per bar close, SL/TP checked on the next bar.

    Conservative fills: if SL and TP are both touched inside one bar the SL wins; a gap
    through the SL fills at the (worse) open. Reward is paid only when the trade ends and
    equals realised P&L in units of the initial risk (R multiples), costs included.
    """

    def __init__(self, bars: BarData, params: ManagementParams, lo: int = 0,
                 hi: Optional[int] = None, seed: int = 0):
        self.bars = bars
        self.params = params
        self.lo = max(int(lo), params.atr_period)
        self.hi = bars.n if hi is None else min(int(hi), bars.n)
        self.last_entry = self.hi - params.max_steps - 2
        if self.last_entry <= self.lo:
            raise ValueError(
                f"not enough bars: need more than {params.atr_period + params.max_steps + 2} "
                f"in the range, got {self.hi - int(lo)}"
            )
        self._rng = np.random.default_rng(seed)
        self.mask = np.ones(N_ACTIONS, dtype=bool)
        self._last_obs = np.zeros(OBS_DIM, dtype=np.float32)
        self._done = True

    # -- episode setup -------------------------------------------------------------
    def valid_entry(self, index: int) -> bool:
        atr = self.bars.atr[index]
        return self.lo <= index <= self.last_entry and bool(np.isfinite(atr)) and atr > 0

    def reset(self, entry_idx: Optional[int] = None, direction: Optional[int] = None,
              sl_atr: Optional[float] = None) -> Tuple[np.ndarray, np.ndarray]:
        if entry_idx is None:
            for _ in range(1000):
                candidate = int(self._rng.integers(self.lo, self.last_entry + 1))
                if self.valid_entry(candidate):
                    entry_idx = candidate
                    break
            else:
                raise ValueError("could not find an entry bar with positive ATR")
        elif not self.valid_entry(int(entry_idx)):
            raise ValueError(f"invalid entry index {entry_idx}")
        if direction is None:
            direction = 1 if self._rng.random() < 0.5 else -1
        if sl_atr is None:
            sl_atr = float(self._rng.uniform(self.params.sl_atr_min, self.params.sl_atr_max))

        i = int(entry_idx)
        atr = float(self.bars.atr[i])
        self._dir = int(direction)
        self._entry = float(self.bars.close[i])
        self._risk = float(sl_atr) * atr
        self._sl = self._entry - self._dir * self._risk
        self._tp = self._entry + self._dir * self._risk * self.params.rr_ratio
        self._j = i
        self._steps = 0
        self._hist = [self._entry]
        self._done = False
        return self._observe()

    def _observe(self) -> Tuple[np.ndarray, np.ndarray]:
        j = self._j
        price = float(self.bars.close[j])
        atr = float(self.bars.atr[j])
        obs = build_features(self._dir, self._entry, price, self._sl, self._tp, atr,
                             self._steps, self._hist, self.params)
        self.mask = action_mask(self._dir, self._entry, price, self._sl, atr, self.params)
        if self._steps == 0:
            # Closing on the entry bar would just cancel the trade. The live engine never
            # decides at step 0, and allowing it teaches "avoid exposure", not management.
            self.mask[CLOSE] = False
        self._last_obs = obs
        return obs, self.mask

    def _finish(self, exit_price: float, reason: str):
        gross = self._dir * (exit_price - self._entry) - self.params.spread_cost
        reward = gross / self._risk
        self._done = True
        info = {"r": reward, "reason": reason, "steps": self._steps, "exit": exit_price}
        return self._last_obs, reward, True, info

    # -- dynamics ------------------------------------------------------------------
    def step(self, action: int):
        if self._done:
            raise RuntimeError("step() called on a finished episode; call reset()")
        p = self.params
        d = self._dir
        j = self._j
        price = float(self.bars.close[j])

        if action == CLOSE:
            return self._finish(price, "agent_close")
        if action in (BREAKEVEN, TRAIL):
            ok, new_sl = plan_action(action, d, self._entry, price, self._sl,
                                     float(self.bars.atr[j]), p)
            if ok:
                self._sl = float(new_sl)

        j += 1
        self._j = j
        self._steps += 1
        bar_open = float(self.bars.open[j])
        bar_high = float(self.bars.high[j])
        bar_low = float(self.bars.low[j])
        bar_close = float(self.bars.close[j])

        if d == 1:
            if bar_low <= self._sl:
                return self._finish(min(self._sl, bar_open), "stop_loss")
            if bar_high >= self._tp:
                return self._finish(self._tp, "take_profit")
        else:
            if bar_high >= self._sl:
                return self._finish(max(self._sl, bar_open), "stop_loss")
            if bar_low <= self._tp:
                return self._finish(self._tp, "take_profit")

        self._hist.append(bar_close)
        if self._steps >= p.max_steps:
            self._observe()
            return self._finish(bar_close, "timeout")
        obs, mask = self._observe()
        return obs, 0.0, False, {}


# --------------------------------------------------------------------- evaluation

PolicyFn = Callable[[np.ndarray, np.ndarray], int]


def hold_policy(obs: np.ndarray, mask: np.ndarray) -> int:
    return HOLD


def paired_bootstrap_ci(diffs: np.ndarray, n_boot: int = 2000, seed: int = 0,
                        alpha: float = 0.05) -> Tuple[float, float]:
    diffs = np.asarray(diffs, dtype=np.float64)
    if diffs.size == 0:
        return float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    samples = rng.choice(diffs, size=(n_boot, diffs.size), replace=True).mean(axis=1)
    return float(np.quantile(samples, alpha / 2)), float(np.quantile(samples, 1 - alpha / 2))


def run_episode(env: TradeManagementEnv, policy_fn: PolicyFn, entry_idx: int,
                direction: int, sl_atr: float):
    obs, mask = env.reset(entry_idx, direction, sl_atr)
    counts = np.zeros(N_ACTIONS, dtype=np.int64)
    while True:
        action = int(policy_fn(obs, mask))
        counts[action] += 1
        obs, reward, done, info = env.step(action)
        if done:
            return info["r"], info["reason"], counts
        mask = env.mask


def run_fixed_exit(env: TradeManagementEnv, entry_idx: int, direction: int, sl_atr: float,
                   k: Optional[int]) -> float:
    """Information-free baseline: leave SL/TP alone and close after ``k`` bars (None = never)."""
    env.reset(entry_idx, direction, sl_atr)
    steps = 0
    while True:
        action = CLOSE if (k is not None and steps >= k) else HOLD
        _, _, done, info = env.step(action)
        if done:
            return info["r"]
        steps += 1


# Close-after-k-bars baselines. A learned policy has to beat the best of these, otherwise
# "reduce exposure" would be mistaken for skill whenever the strategy itself loses money.
FIXED_EXIT_STEPS = (1, 2, 3, 5, 8, 13, 21, 34, 55)


def evaluate_policy(bars: BarData, params: ManagementParams, policy_fn: PolicyFn,
                    lo: int, hi: int, max_episodes: int = 400, seed: int = 123,
                    n_boot: int = 2000) -> Dict:
    """Compare ``policy_fn`` with HOLD and with every close-after-k baseline.

    All runs use the same non-overlapping entries (spaced a full trade-length apart so
    episodes share no bars, which keeps the paired bootstrap interval honest). The headline
    difference is against the *best* baseline on this very segment, which is deliberately
    tough on the policy.
    """
    env = TradeManagementEnv(bars, params, lo=lo, hi=hi, seed=seed)
    stride = params.max_steps + 2
    indices = [i for i in range(env.lo, env.last_entry + 1, stride) if env.valid_entry(i)]
    if len(indices) > max_episodes:
        picks = np.linspace(0, len(indices) - 1, max_episodes).astype(int)
        indices = [indices[k] for k in picks]
    rng = np.random.default_rng(seed)
    directions = rng.choice([-1, 1], size=len(indices))
    sl_atrs = rng.uniform(params.sl_atr_min, params.sl_atr_max, size=len(indices))

    baseline_ks = [None] + [k for k in FIXED_EXIT_STEPS if k < params.max_steps]
    baseline_r: Dict[Optional[int], list] = {k: [] for k in baseline_ks}
    policy_r = []
    counts = np.zeros(N_ACTIONS, dtype=np.int64)
    reasons: Dict[str, int] = {}
    for idx, direction, sl_atr in zip(indices, directions, sl_atrs):
        d, s = int(direction), float(sl_atr)
        for k in baseline_ks:
            baseline_r[k].append(run_fixed_exit(env, idx, d, s, k))
        r_pol, reason, used = run_episode(env, policy_fn, idx, d, s)
        policy_r.append(r_pol)
        counts += used
        reasons[reason] = reasons.get(reason, 0) + 1

    pol = np.asarray(policy_r)
    names = {k: ("HOLD" if k is None else f"CLOSE_AFTER_{k}") for k in baseline_ks}
    means = {names[k]: (float(np.mean(v)) if v else float("nan")) for k, v in baseline_r.items()}
    if len(pol) == 0:
        best_k = None
    else:
        best_k = max(baseline_ks, key=lambda k: float(np.mean(baseline_r[k])))
    best = np.asarray(baseline_r[best_k]) if len(pol) else np.asarray([])
    hold = np.asarray(baseline_r[None]) if len(pol) else np.asarray([])
    diffs = pol - best
    ci_low, ci_high = paired_bootstrap_ci(diffs, n_boot=n_boot, seed=seed)
    return {
        "n_episodes": int(len(indices)),
        "mean_policy_r": float(pol.mean()) if pol.size else float("nan"),
        "mean_hold_r": float(hold.mean()) if hold.size else float("nan"),
        "best_baseline": names[best_k],
        "best_baseline_r": float(best.mean()) if best.size else float("nan"),
        "mean_diff_vs_hold_r": float((pol - hold).mean()) if pol.size else float("nan"),
        "mean_diff_r": float(diffs.mean()) if diffs.size else float("nan"),
        "ci_low": ci_low,
        "ci_high": ci_high,
        "baselines": means,
        "action_counts": {ACTION_NAMES[i]: int(counts[i]) for i in range(N_ACTIONS)},
        "exit_reasons": reasons,
    }


def validation_gate(report: Dict, min_episodes: int = 100, min_improvement: float = 0.0,
                    require_ci: bool = True) -> Tuple[bool, str]:
    """A policy is only trusted if it beats plain HOLD on held-out data with confidence."""
    n = int(report.get("n_episodes", 0))
    if n < min_episodes:
        return False, f"insufficient held-out episodes: {n} < {min_episodes}"
    best = report.get("best_baseline", "baseline")
    diff = report.get("mean_diff_r", float("nan"))
    if not math.isfinite(diff) or diff <= min_improvement:
        return False, f"does not beat the best baseline ({best}) on held-out data (mean diff {diff:+.3f} R)"
    if require_ci:
        low = report.get("ci_low", float("nan"))
        if not math.isfinite(low) or low <= 0:
            return False, (
                f"improvement over {best} ({diff:+.3f} R) is not statistically distinguishable "
                f"from zero (95% CI lower bound {low:+.3f} R)"
            )
    return True, f"beats the best baseline ({best}) by {diff:+.3f} R on {n} held-out trades"
