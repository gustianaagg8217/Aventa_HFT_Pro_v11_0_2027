import numpy as np
import pytest

from ppo_env import (
    BREAKEVEN,
    CLOSE,
    FIXED_EXIT_STEPS,
    HOLD,
    N_ACTIONS,
    OBS_DIM,
    TRAIL,
    ManagementParams,
    TradeManagementEnv,
    action_mask,
    build_features,
    evaluate_policy,
    paired_bootstrap_ci,
    plan_action,
    prepare_bars,
    validation_gate,
)

PARAMS = ManagementParams(
    rr_ratio=2.0, sl_atr_min=1.0, sl_atr_max=1.0, be_buffer_atr=0.1, be_min_profit_atr=0.5,
    trail_atr=1.0, trail_min_step_atr=0.05, max_steps=5, spread_cost=0.0, atr_period=2,
)


def flat_arrays(n=40, price=100.0, half_range=1.0):
    close = np.full(n, price)
    return {
        "open": close.copy(),
        "high": close + half_range,
        "low": close - half_range,
        "close": close.copy(),
    }


def make_env(arrays, params=PARAMS):
    bars = prepare_bars(arrays["open"], arrays["high"], arrays["low"], arrays["close"], params.atr_period)
    return TradeManagementEnv(bars, params, seed=0)


# With flat bars ATR is exactly 2. Entry at bar 10, BUY, sl_atr=1 => entry 100, SL 98, TP 104, risk 2.
def buy_episode(arrays, params=PARAMS):
    env = make_env(arrays, params)
    env.reset(entry_idx=10, direction=1, sl_atr=1.0)
    return env


def sell_episode(arrays, params=PARAMS):
    env = make_env(arrays, params)
    env.reset(entry_idx=10, direction=-1, sl_atr=1.0)
    return env


# ---------------------------------------------------------------- plan_action / mask


def test_breakeven_needs_profit_and_only_improves_the_stop():
    kw = dict(atr=2.0, params=PARAMS)
    assert plan_action(BREAKEVEN, 1, 100.0, 100.5, 98.0, **kw) == (False, None)  # 0.25 ATR profit
    ok, new_sl = plan_action(BREAKEVEN, 1, 100.0, 102.0, 98.0, **kw)
    assert ok and new_sl == pytest.approx(100.2)
    assert plan_action(BREAKEVEN, 1, 100.0, 102.0, 100.5, **kw) == (False, None)  # SL already better

    ok, new_sl = plan_action(BREAKEVEN, -1, 100.0, 98.0, 102.0, **kw)
    assert ok and new_sl == pytest.approx(99.8)


def test_trail_requires_profit_and_a_real_tightening():
    kw = dict(atr=2.0, params=PARAMS)
    assert plan_action(TRAIL, 1, 100.0, 99.0, 98.0, **kw) == (False, None)  # in loss
    ok, new_sl = plan_action(TRAIL, 1, 100.0, 103.0, 98.0, **kw)
    assert ok and new_sl == pytest.approx(101.0)
    assert plan_action(TRAIL, 1, 100.0, 103.0, 100.95, **kw) == (False, None)  # step < 0.05 ATR
    ok, new_sl = plan_action(TRAIL, -1, 100.0, 97.0, 102.0, **kw)
    assert ok and new_sl == pytest.approx(99.0)


def test_hold_and_close_always_valid_and_bad_atr_blocks_sl_moves():
    assert plan_action(HOLD, 1, 100, 100, 98, 2.0, PARAMS) == (True, None)
    assert plan_action(CLOSE, -1, 100, 100, 102, 2.0, PARAMS) == (True, None)
    assert plan_action(TRAIL, 1, 100, 103, 98, 0.0, PARAMS) == (False, None)


def test_action_mask_matches_plan_action():
    mask = action_mask(1, 100.0, 102.0, 98.0, 2.0, PARAMS)
    assert mask.tolist() == [True, True, True, True]
    mask = action_mask(1, 100.0, 100.5, 98.0, 2.0, PARAMS)
    assert mask.tolist() == [True, True, False, True]  # 0.25 ATR profit: no BE, trail allowed
    mask = action_mask(1, 100.0, 99.0, 98.0, 2.0, PARAMS)
    assert mask.tolist() == [True, True, False, False]  # in loss: neither


# ---------------------------------------------------------------------- features


def test_features_are_finite_bounded_and_have_the_declared_size():
    vec = build_features(1, 2000.0, 2010.0, 1995.0, 2030.0, 1.5, 7, [2000, 2004, 2010], PARAMS)
    assert vec.shape == (OBS_DIM,)
    assert np.isfinite(vec).all()
    assert np.abs(vec).max() <= 2.0


def test_features_are_direction_symmetric():
    buy = build_features(1, 100.0, 102.0, 98.0, 104.0, 0.05, 3, [100.0, 101.0, 102.0], PARAMS)
    sell = build_features(-1, 100.0, 98.0, 102.0, 96.0, 0.05, 3, [100.0, 99.0, 98.0], PARAMS)
    # index 5 is the absolute volatility level (atr/price), which legitimately differs slightly
    assert np.delete(buy, 5) == pytest.approx(np.delete(sell, 5))


def test_features_survive_garbage_inputs():
    vec = build_features(1, 100.0, float("nan"), 98.0, 104.0, 0.0, 3, [], PARAMS)
    assert np.isfinite(vec).all()


# ------------------------------------------------------------------ env mechanics


def test_stop_loss_hit_gives_minus_one_r():
    arrays = flat_arrays()
    arrays["low"][11] = 97.0
    env = buy_episode(arrays)
    _, reward, done, info = env.step(HOLD)
    assert done and info["reason"] == "stop_loss"
    assert reward == pytest.approx(-1.0)


def test_take_profit_hit_gives_rr_multiple():
    arrays = flat_arrays()
    arrays["high"][11] = 105.0
    _, reward, done, info = buy_episode(arrays).step(HOLD)
    assert done and info["reason"] == "take_profit"
    assert reward == pytest.approx(2.0)


def test_stop_wins_when_both_levels_are_touched_in_one_bar():
    arrays = flat_arrays()
    arrays["low"][11] = 97.0
    arrays["high"][11] = 105.0
    _, reward, _, info = buy_episode(arrays).step(HOLD)
    assert info["reason"] == "stop_loss" and reward == pytest.approx(-1.0)


def test_gap_through_the_stop_fills_at_the_open():
    arrays = flat_arrays()
    arrays["open"][11] = 96.0
    arrays["low"][11] = 95.0
    _, reward, _, info = buy_episode(arrays).step(HOLD)
    assert info["reason"] == "stop_loss" and reward == pytest.approx(-2.0)


def test_sell_side_mirrors_buy_side():
    arrays = flat_arrays()
    arrays["high"][11] = 103.0
    _, reward, _, info = sell_episode(arrays).step(HOLD)
    assert info["reason"] == "stop_loss" and reward == pytest.approx(-1.0)

    arrays = flat_arrays()
    arrays["low"][11] = 95.0
    _, reward, _, info = sell_episode(arrays).step(HOLD)
    assert info["reason"] == "take_profit" and reward == pytest.approx(2.0)


def test_timeout_closes_at_market_and_charges_the_spread():
    params = ManagementParams(**{**PARAMS.to_dict(), "spread_cost": 0.2})
    env = buy_episode(flat_arrays(), params)
    for _ in range(4):
        _, reward, done, _ = env.step(HOLD)
        assert not done and reward == 0.0
    _, reward, done, info = env.step(HOLD)
    assert done and info["reason"] == "timeout" and info["steps"] == 5
    assert reward == pytest.approx(-0.2 / 2.0)


def test_close_is_masked_on_the_entry_bar_and_pays_the_realised_r_afterwards():
    arrays = flat_arrays()
    arrays["close"][11] = 101.0
    env = make_env(arrays)
    obs, mask = env.reset(entry_idx=10, direction=1, sl_atr=1.0)
    assert mask.tolist()[HOLD] and not mask[CLOSE]   # closing at step 0 would just cancel the trade

    env.step(HOLD)
    assert env.mask[CLOSE]
    _, reward, done, info = env.step(CLOSE)
    assert done and info["reason"] == "agent_close"
    assert reward == pytest.approx(0.5)


def test_breakeven_then_stop_out_locks_a_small_profit():
    arrays = flat_arrays()
    arrays["close"][11] = 102.0
    arrays["high"][11] = 103.0
    arrays["open"][12] = 102.0
    arrays["low"][12] = 100.1            # trades through the new SL at 100.2
    env = buy_episode(arrays)
    env.step(HOLD)
    _, reward, done, info = env.step(BREAKEVEN)
    assert done and info["reason"] == "stop_loss"
    # The decision is taken on bar 11, whose wide range lifts ATR(2) from 2 to (2+4)/2 = 3 (the
    # live engine also uses the ATR at decision time). Breakeven = entry + 0.1*3 = 100.3, and
    # the trade's initial risk is still 2 (ATR 2 at entry), so R = 0.3 / 2.
    assert reward == pytest.approx(0.15)


def test_step_after_done_is_an_error():
    arrays = flat_arrays()
    arrays["low"][11] = 97.0
    env = buy_episode(arrays)
    env.step(HOLD)
    with pytest.raises(RuntimeError):
        env.step(HOLD)


def test_env_rejects_ranges_that_are_too_short():
    arrays = flat_arrays(n=8)
    bars = prepare_bars(arrays["open"], arrays["high"], arrays["low"], arrays["close"], 2)
    with pytest.raises(ValueError):
        TradeManagementEnv(bars, PARAMS)


def test_prepare_bars_validates_input():
    arrays = flat_arrays()
    arrays["close"][5] = np.nan
    with pytest.raises(ValueError):
        prepare_bars(arrays["open"], arrays["high"], arrays["low"], arrays["close"], 2)
    with pytest.raises(ValueError):
        prepare_bars([1, 2], [1, 2], [1, 2], [1, 2, 3], 2)


def test_params_validation():
    with pytest.raises(ValueError):
        ManagementParams(be_buffer_atr=0.6, be_min_profit_atr=0.5)
    with pytest.raises(ValueError):
        ManagementParams(sl_atr_min=3.0, sl_atr_max=1.0)
    config = {"ppo_max_position_age": 1800, "risk_management_rr_ratio": 2.5}
    params = ManagementParams.from_config(config, bar_seconds=60.0, spread_cost=0.3)
    assert params.max_steps == 30 and params.rr_ratio == 2.5 and params.spread_cost == 0.3
    assert ManagementParams.from_dict(params.to_dict()) == params


# ------------------------------------------------------------------- evaluation


def random_walk_bars(n=6000, seed=0):
    rng = np.random.default_rng(seed)
    close = 100.0 + np.cumsum(rng.normal(0, 1.0, n))
    open_ = np.concatenate(([close[0]], close[:-1]))
    high = np.maximum(open_, close) + np.abs(rng.normal(0, 0.3, n))
    low = np.minimum(open_, close) - np.abs(rng.normal(0, 0.3, n))
    return prepare_bars(open_, high, low, close, 14)


EVAL_PARAMS = ManagementParams(max_steps=20, spread_cost=0.05)


def test_hold_policy_cannot_beat_the_baselines_it_is_part_of():
    bars = random_walk_bars()
    report = evaluate_policy(bars, EVAL_PARAMS, lambda obs, mask: HOLD, 0, bars.n)
    assert report["mean_diff_vs_hold_r"] == pytest.approx(0.0)
    assert report["mean_diff_r"] <= 1e-12
    assert report["n_episodes"] > 100


def test_close_asap_policy_equals_the_close_after_one_baseline():
    """Guards the information-free baseline: it must reproduce env.step exactly."""
    bars = random_walk_bars()

    def close_asap(obs, mask):
        return CLOSE if mask[CLOSE] else HOLD

    report = evaluate_policy(bars, EVAL_PARAMS, close_asap, 0, bars.n)
    assert report["baselines"]["CLOSE_AFTER_1"] == pytest.approx(report["mean_policy_r"])
    assert report["mean_diff_r"] <= 1e-12


def test_evaluation_episodes_do_not_overlap_and_are_reproducible():
    bars = random_walk_bars()
    first = evaluate_policy(bars, EVAL_PARAMS, lambda o, m: HOLD, 0, bars.n, seed=5)
    second = evaluate_policy(bars, EVAL_PARAMS, lambda o, m: HOLD, 0, bars.n, seed=5)
    assert first == second
    assert first["n_episodes"] <= (bars.n - 14) // (EVAL_PARAMS.max_steps + 2)
    assert set(first["baselines"]) >= {"HOLD", "CLOSE_AFTER_1"}
    assert all(f"CLOSE_AFTER_{k}" in first["baselines"] for k in FIXED_EXIT_STEPS if k < EVAL_PARAMS.max_steps)


def test_bootstrap_interval_behaves():
    rng = np.random.default_rng(0)
    data = rng.normal(0.3, 1.0, 400)
    low, high = paired_bootstrap_ci(data, seed=1)
    assert low < data.mean() < high
    small_low, small_high = paired_bootstrap_ci(data[:40], seed=1)
    assert (small_high - small_low) > (high - low)
    assert paired_bootstrap_ci(data, seed=1) == (low, high)
    assert all(np.isnan(v) for v in paired_bootstrap_ci(np.array([])))


def test_validation_gate_rules():
    good = {"n_episodes": 300, "mean_diff_r": 0.12, "ci_low": 0.04, "best_baseline": "CLOSE_AFTER_2"}
    assert validation_gate(good)[0] is True
    assert validation_gate({**good, "n_episodes": 50})[0] is False
    assert validation_gate({**good, "mean_diff_r": -0.01})[0] is False
    noisy = validation_gate({**good, "ci_low": -0.02})
    assert noisy[0] is False and "statistically" in noisy[1]
    assert validation_gate({**good, "ci_low": -0.02}, require_ci=False)[0] is True
    assert validation_gate({**good, "mean_diff_r": 0.12}, min_improvement=0.2)[0] is False
    assert N_ACTIONS == 4
