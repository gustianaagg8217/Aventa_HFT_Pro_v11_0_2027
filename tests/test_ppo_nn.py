import numpy as np
import pytest

from ppo_nn import (
    MLP,
    Adam,
    clip_global_norm,
    compute_gae,
    masked_softmax,
    policy_loss_and_grad,
    value_loss_and_grad,
)

N_ACTIONS = 4


def make_batch(rng, batch=12, obs_dim=5):
    obs = rng.normal(size=(batch, obs_dim))
    masks = rng.random((batch, N_ACTIONS)) > 0.3
    masks[:, 0] = True  # HOLD is always valid, like in the real environment
    actions = np.array([rng.choice(np.flatnonzero(m)) for m in masks])
    adv = rng.normal(size=batch)
    return obs, masks, actions, adv


def numeric_grad(loss_fn, param, index, eps=1e-6):
    original = param[index]
    param[index] = original + eps
    plus = loss_fn()
    param[index] = original - eps
    minus = loss_fn()
    param[index] = original
    return (plus - minus) / (2 * eps)


def test_policy_gradient_matches_finite_differences():
    rng = np.random.default_rng(0)
    net = MLP([5, 8, 8, N_ACTIONS], rng, out_std=0.5)
    obs, masks, actions, adv = make_batch(rng)
    _, logp_all = masked_softmax(net.forward(obs), masks)
    logp_old = logp_all[np.arange(len(obs)), actions] + rng.normal(0, 0.05, len(obs))

    def loss_fn():
        return policy_loss_and_grad(net, obs, masks, actions, logp_old, adv, 0.2, 0.02)[0]

    _, grads, _ = policy_loss_and_grad(net, obs, masks, actions, logp_old, adv, 0.2, 0.02)
    checked = 0
    for param, grad in zip(net.params(), grads):
        for flat in rng.choice(param.size, size=min(6, param.size), replace=False):
            index = np.unravel_index(flat, param.shape)
            numeric = numeric_grad(loss_fn, param, index)
            assert grad[index] == pytest.approx(numeric, rel=1e-4, abs=1e-7)
            checked += 1
    assert checked > 20


def test_policy_gradient_is_zero_for_clipped_samples():
    rng = np.random.default_rng(1)
    net = MLP([5, 8, N_ACTIONS], rng, out_std=0.5)
    obs, masks, actions, _ = make_batch(rng, batch=6)
    _, logp_all = masked_softmax(net.forward(obs), masks)
    logp = logp_all[np.arange(6), actions]
    adv = np.ones(6)          # positive advantage ...
    logp_old = logp - 1.0     # ... and ratio e^1 >> 1 + eps: objective is clipped
    _, grads, stats = policy_loss_and_grad(net, obs, masks, actions, logp_old, adv, 0.2, 0.0)

    assert stats["clip_fraction"] == 1.0
    assert all(np.allclose(g, 0.0) for g in grads)


def test_value_gradient_matches_finite_differences():
    rng = np.random.default_rng(2)
    net = MLP([5, 8, 1], rng, out_std=1.0)
    obs = rng.normal(size=(10, 5))
    returns = rng.normal(size=10)

    def loss_fn():
        return value_loss_and_grad(net, obs, returns)[0]

    _, grads = value_loss_and_grad(net, obs, returns)
    for param, grad in zip(net.params(), grads):
        for flat in rng.choice(param.size, size=min(5, param.size), replace=False):
            index = np.unravel_index(flat, param.shape)
            assert grad[index] == pytest.approx(numeric_grad(loss_fn, param, index), rel=1e-4, abs=1e-7)


def test_masked_softmax_gives_zero_probability_to_invalid_actions():
    logits = np.array([[5.0, 100.0, -3.0, 2.0]])
    mask = np.array([[True, False, True, True]])
    p, logp = masked_softmax(logits, mask)

    assert p[0, 1] == 0.0
    assert p.sum() == pytest.approx(1.0)
    assert np.isfinite(logp).all()


def test_gae_matches_hand_computation():
    rewards = np.array([0.0, 0.0, 1.0])
    values = np.array([0.5, 0.4, 0.3])
    dones = np.array([0.0, 0.0, 1.0])
    gamma, lam = 0.9, 0.8

    adv, ret = compute_gae(rewards, values, dones, last_value=9.9, gamma=gamma, lam=lam)

    delta2 = 1.0 - 0.3                       # terminal: no bootstrap, last_value ignored
    delta1 = 0.0 + gamma * 0.3 - 0.4
    delta0 = 0.0 + gamma * 0.4 - 0.5
    a2 = delta2
    a1 = delta1 + gamma * lam * a2
    a0 = delta0 + gamma * lam * a1
    assert adv == pytest.approx([a0, a1, a2])
    assert ret == pytest.approx(adv + values)


def test_gae_does_not_leak_across_episode_boundary():
    rewards = np.array([0.0, 5.0, 0.0])
    values = np.zeros(3)
    dones = np.array([0.0, 1.0, 0.0])        # episode ends at t=1, new one starts at t=2

    adv, _ = compute_gae(rewards, values, dones, last_value=0.0, gamma=1.0, lam=1.0)

    assert adv[1] == pytest.approx(5.0)
    assert adv[0] == pytest.approx(5.0)
    assert adv[2] == pytest.approx(0.0)


def test_adam_minimises_a_quadratic():
    param = np.array([3.0, -2.0])
    optimiser = Adam([param], lr=0.1)
    for _ in range(400):
        optimiser.step([2 * param])
    assert np.abs(param).max() < 1e-2


def test_clip_global_norm_scales_only_when_needed():
    grads = [np.array([3.0, 4.0])]
    norm = clip_global_norm(grads, 1.0)
    assert norm == pytest.approx(5.0)
    assert np.linalg.norm(grads[0]) == pytest.approx(1.0)

    small = [np.array([0.3, 0.4])]
    clip_global_norm(small, 1.0)
    assert np.linalg.norm(small[0]) == pytest.approx(0.5)
