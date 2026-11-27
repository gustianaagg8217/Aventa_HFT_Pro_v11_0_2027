"""Minimal, dependency-free (numpy only) PPO: tanh MLPs, Adam, GAE, clipped objective.

Written without autograd on purpose, so the project does not need PyTorch for this
feature. Both gradient formulas are verified against finite differences in
``tests/test_ppo_nn.py``.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from ppo_env import N_ACTIONS, OBS_DIM, TradeManagementEnv

NEG_INF = -1e9


class MLP:
    """Fully connected network with tanh hidden layers and a linear output."""

    def __init__(self, sizes: Sequence[int], rng: Optional[np.random.Generator] = None,
                 out_std: float = 1.0):
        self.sizes = [int(s) for s in sizes]
        self.W: List[np.ndarray] = []
        self.b: List[np.ndarray] = []
        if rng is None:
            return
        for index, (n_in, n_out) in enumerate(zip(self.sizes[:-1], self.sizes[1:])):
            last = index == len(self.sizes) - 2
            std = out_std / math.sqrt(n_in) if last else 1.5 / math.sqrt(n_in)
            self.W.append(rng.normal(0.0, std, size=(n_in, n_out)))
            self.b.append(np.zeros(n_out))

    @classmethod
    def from_arrays(cls, weights: Sequence[np.ndarray], biases: Sequence[np.ndarray]) -> "MLP":
        sizes = [weights[0].shape[0]] + [w.shape[1] for w in weights]
        net = cls(sizes, rng=None)
        net.W = [np.asarray(w, dtype=np.float64).copy() for w in weights]
        net.b = [np.asarray(b, dtype=np.float64).copy() for b in biases]
        for w, b in zip(net.W, net.b):
            if w.ndim != 2 or b.shape != (w.shape[1],):
                raise ValueError("inconsistent layer shapes")
        return net

    def params(self) -> List[np.ndarray]:
        return self.W + self.b

    def forward(self, x: np.ndarray, cache: bool = False):
        h = np.asarray(x, dtype=np.float64)
        acts = [h]
        last = len(self.W) - 1
        for index, (w, b) in enumerate(zip(self.W, self.b)):
            z = h @ w + b
            if index < last:
                h = np.tanh(z)
                acts.append(h)
            else:
                h = z
        return (h, acts) if cache else h

    def backward(self, grad_out: np.ndarray, acts: List[np.ndarray]) -> List[np.ndarray]:
        """Gradients in ``params()`` order: all dW then all db."""
        n = len(self.W)
        gW: List[Optional[np.ndarray]] = [None] * n
        gb: List[Optional[np.ndarray]] = [None] * n
        g = grad_out
        for layer in reversed(range(n)):
            gW[layer] = acts[layer].T @ g
            gb[layer] = g.sum(axis=0)
            if layer > 0:
                g = (g @ self.W[layer].T) * (1.0 - acts[layer] ** 2)
        return gW + gb  # type: ignore[return-value]


class Adam:
    def __init__(self, params: List[np.ndarray], lr: float = 3e-4, beta1: float = 0.9,
                 beta2: float = 0.999, eps: float = 1e-8):
        self.params = params
        self.lr, self.b1, self.b2, self.eps = lr, beta1, beta2, eps
        self.m = [np.zeros_like(p) for p in params]
        self.v = [np.zeros_like(p) for p in params]
        self.t = 0

    def step(self, grads: List[np.ndarray]) -> None:
        self.t += 1
        for p, g, m, v in zip(self.params, grads, self.m, self.v):
            m *= self.b1
            m += (1 - self.b1) * g
            v *= self.b2
            v += (1 - self.b2) * g * g
            m_hat = m / (1 - self.b1 ** self.t)
            v_hat = v / (1 - self.b2 ** self.t)
            p -= self.lr * m_hat / (np.sqrt(v_hat) + self.eps)


def clip_global_norm(grads: List[np.ndarray], max_norm: float) -> float:
    total = math.sqrt(sum(float((g * g).sum()) for g in grads))
    if total > max_norm > 0:
        scale = max_norm / (total + 1e-12)
        for g in grads:
            g *= scale
    return total


def masked_softmax(logits: np.ndarray, mask: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Probabilities and log-probabilities with invalid actions forced to probability 0."""
    z = np.where(mask, logits, NEG_INF)
    z = z - z.max(axis=1, keepdims=True)
    e = np.exp(z)
    p = e / e.sum(axis=1, keepdims=True)
    logp = np.log(np.maximum(p, 1e-12))
    return p, logp


def policy_loss_and_grad(policy: MLP, obs: np.ndarray, masks: np.ndarray, actions: np.ndarray,
                         logp_old: np.ndarray, adv: np.ndarray, clip_eps: float,
                         ent_coef: float):
    """Clipped PPO objective plus entropy bonus; returns ``(loss, grads, stats)``."""
    logits, acts = policy.forward(obs, cache=True)
    p, logp_all = masked_softmax(logits, masks)
    batch = obs.shape[0]
    rows = np.arange(batch)
    logp = logp_all[rows, actions]
    ratio = np.exp(logp - logp_old)
    clipped = np.clip(ratio, 1.0 - clip_eps, 1.0 + clip_eps)
    surrogate = np.minimum(ratio * adv, clipped * adv)
    entropy = -(p * logp_all).sum(axis=1)
    loss = float(-surrogate.mean() - ent_coef * entropy.mean())

    active = ~(((adv >= 0) & (ratio > 1.0 + clip_eps)) | ((adv < 0) & (ratio < 1.0 - clip_eps)))
    g_logp = np.where(active, -adv * ratio, 0.0) / batch
    onehot = np.zeros_like(p)
    onehot[rows, actions] = 1.0
    g_logits = g_logp[:, None] * (onehot - p)
    g_logits += ent_coef * p * (logp_all + entropy[:, None]) / batch
    grads = policy.backward(g_logits, acts)
    stats = {
        "entropy": float(entropy.mean()),
        "clip_fraction": float((~active).mean()),
        "approx_kl": float((logp_old - logp).mean()),
    }
    return loss, grads, stats


def value_loss_and_grad(value: MLP, obs: np.ndarray, returns: np.ndarray):
    out, acts = value.forward(obs, cache=True)
    v = out[:, 0]
    batch = obs.shape[0]
    loss = float(0.5 * ((v - returns) ** 2).mean())
    grads = value.backward(((v - returns) / batch)[:, None], acts)
    return loss, grads


def compute_gae(rewards: np.ndarray, values: np.ndarray, dones: np.ndarray, last_value: float,
                gamma: float, lam: float) -> Tuple[np.ndarray, np.ndarray]:
    n = len(rewards)
    adv = np.zeros(n)
    last = 0.0
    for t in reversed(range(n)):
        nonterminal = 1.0 - float(dones[t])
        next_value = last_value if t == n - 1 else values[t + 1]
        delta = rewards[t] + gamma * next_value * nonterminal - values[t]
        last = delta + gamma * lam * nonterminal * last
        adv[t] = last
    return adv, adv + values


@dataclass
class PPOHyper:
    n_steps: int = 2048
    epochs: int = 4
    minibatch: int = 256
    lr: float = 3e-4
    gamma: float = 0.995
    lam: float = 0.95
    clip_eps: float = 0.2
    ent_coef: float = 0.01
    max_grad_norm: float = 0.5
    hidden: Tuple[int, ...] = (64, 64)


def train_ppo(env: TradeManagementEnv, hyper: PPOHyper, total_timesteps: int,
              rng: np.random.Generator,
              progress_cb: Optional[Callable[[float, str], None]] = None):
    """Train a masked-categorical actor-critic. Returns ``(policy_net, history)``."""
    policy = MLP([OBS_DIM, *hyper.hidden, N_ACTIONS], rng, out_std=0.01)
    value = MLP([OBS_DIM, *hyper.hidden, 1], rng, out_std=1.0)
    opt_p = Adam(policy.params(), hyper.lr)
    opt_v = Adam(value.params(), hyper.lr)
    history: List[Dict[str, float]] = []

    obs, mask = env.reset()
    n_updates = max(1, int(math.ceil(total_timesteps / hyper.n_steps)))
    started = time.time()

    for update in range(n_updates):
        T = hyper.n_steps
        b_obs = np.zeros((T, OBS_DIM))
        b_mask = np.zeros((T, N_ACTIONS), dtype=bool)
        b_act = np.zeros(T, dtype=np.int64)
        b_logp = np.zeros(T)
        b_val = np.zeros(T)
        b_rew = np.zeros(T)
        b_done = np.zeros(T)
        episode_r: List[float] = []

        for t in range(T):
            logits = policy.forward(obs[None, :])
            p, logp_all = masked_softmax(logits, mask[None, :])
            probs = p[0] / p[0].sum()
            action = int(rng.choice(N_ACTIONS, p=probs))
            b_obs[t] = obs
            b_mask[t] = mask
            b_act[t] = action
            b_logp[t] = logp_all[0, action]
            b_val[t] = value.forward(obs[None, :])[0, 0]
            next_obs, reward, done, info = env.step(action)
            b_rew[t] = reward
            b_done[t] = 1.0 if done else 0.0
            if done:
                episode_r.append(info["r"])
                obs, mask = env.reset()
            else:
                obs, mask = next_obs, env.mask

        last_value = float(value.forward(obs[None, :])[0, 0])
        adv, ret = compute_gae(b_rew, b_val, b_done, last_value, hyper.gamma, hyper.lam)
        adv = (adv - adv.mean()) / (adv.std() + 1e-8)

        stats_acc: Dict[str, List[float]] = {"entropy": [], "clip_fraction": [], "value_loss": []}
        for _ in range(hyper.epochs):
            order = rng.permutation(T)
            for start in range(0, T, hyper.minibatch):
                idx = order[start:start + hyper.minibatch]
                _, g_p, stats = policy_loss_and_grad(
                    policy, b_obs[idx], b_mask[idx], b_act[idx], b_logp[idx], adv[idx],
                    hyper.clip_eps, hyper.ent_coef)
                clip_global_norm(g_p, hyper.max_grad_norm)
                opt_p.step(g_p)
                v_loss, g_v = value_loss_and_grad(value, b_obs[idx], ret[idx])
                clip_global_norm(g_v, hyper.max_grad_norm)
                opt_v.step(g_v)
                stats_acc["entropy"].append(stats["entropy"])
                stats_acc["clip_fraction"].append(stats["clip_fraction"])
                stats_acc["value_loss"].append(v_loss)

        history.append({
            "update": update + 1,
            "timesteps": (update + 1) * T,
            "mean_episode_r": float(np.mean(episode_r)) if episode_r else float("nan"),
            "episodes": len(episode_r),
            "entropy": float(np.mean(stats_acc["entropy"])),
            "clip_fraction": float(np.mean(stats_acc["clip_fraction"])),
            "value_loss": float(np.mean(stats_acc["value_loss"])),
        })
        if progress_cb is not None:
            progress_cb((update + 1) / n_updates,
                        f"update {update + 1}/{n_updates}  mean R "
                        f"{history[-1]['mean_episode_r']:+.3f}  entropy {history[-1]['entropy']:.2f}  "
                        f"{time.time() - started:.0f}s")
    return policy, history
