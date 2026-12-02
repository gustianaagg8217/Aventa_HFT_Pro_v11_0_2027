import json
import logging
import pickle
from types import SimpleNamespace

import numpy as np
import pytest

import ppo_agent as ppo_agent_module
from ppo_agent import PPOActionResult, PPOAgent, PPOTradeState, PPOTrainer
from ppo_env import (
    BREAKEVEN,
    CLOSE,
    HOLD,
    N_ACTIONS,
    OBS_DIM,
    TRAIL,
    ManagementParams,
    TradeManagementEnv,
    prepare_bars,
)
from ppo_nn import MLP, PPOHyper

BAR_SECONDS = 60.0
PARAMS = ManagementParams(max_steps=10)  # 10 bars * 60 s = 600 s horizon


def biased_policy(preferred: int, strength: float = 10.0) -> MLP:
    """Linear net that always prefers one action (the mask still removes invalid ones)."""
    weights = np.zeros((OBS_DIM, N_ACTIONS))
    bias = np.zeros(N_ACTIONS)
    bias[preferred] = strength
    return MLP.from_arrays([weights], [bias])


def make_agent(preferred=None, *, shadow=False, validated=True, config=None):
    cfg = {"ppo_shadow_mode": shadow, **(config or {})}
    agent = PPOAgent(cfg)
    policy = biased_policy(HOLD if preferred is None else preferred)
    agent._install(policy, PARAMS, BAR_SECONDS, {"symbol": "TEST"}, validated)
    return agent


def buy_state(price=102.0, sl=98.0, age=60.0, **overrides):
    values = dict(entry_price=100.0, current_price=price, stop_loss=sl, take_profit=104.0,
                  current_volatility=2.0, time_in_trade=age, direction="BUY")
    values.update(overrides)
    return PPOTradeState(**values)


def random_walk(n=6000, seed=0):
    rng = np.random.default_rng(seed)
    close = 100.0 + np.cumsum(rng.normal(0, 1.0, n))
    open_ = np.concatenate(([close[0]], close[:-1]))
    high = np.maximum(open_, close) + np.abs(rng.normal(0, 0.3, n))
    low = np.minimum(open_, close) - np.abs(rng.normal(0, 0.3, n))
    return open_, high, low, close


# ------------------------------------------------------------- engine contract


def test_untrained_agent_holds_and_reports_why():
    result = PPOAgent({}).predict(buy_state())
    assert isinstance(result, PPOActionResult)
    assert result.action_taken == HOLD and result.new_sl is None
    assert "unavailable" in result.reason


def test_state_accepts_every_field_the_engine_passes():
    state = PPOTradeState(
        floating_pnl=1.0, price_distance_from_entry=0.5, current_volatility=2.0,
        time_in_trade=60.0, ml_confidence=0.7, market_regime=1, entry_price=100.0,
        current_price=101.0, stop_loss=98.0, take_profit=104.0, direction="BUY",
    )
    assert len(state.as_vector()) == 20 + len(state.features)


def test_engine_is_wired_to_pass_direction_and_a_stable_take_profit():
    source = open("aventa_hft_core.py", encoding="utf-8").read()
    assert "direction=self.position_type" in source
    assert source.count("self.ppo_entry_tp = signal.take_profit") == 2  # dry run + live entry
    assert "new_sl = round(float(new_sl), int(symbol_info.digits))" in source


# ----------------------------------------------------------------- decisions


def test_close_preference_closes_and_returns_a_confident_result():
    result = make_agent(CLOSE).predict(buy_state())
    assert result.action_taken == CLOSE
    assert result.confidence > 0.99 and result.new_sl is None and not result.shadow


def test_breakeven_returns_a_better_sl_when_valid_and_falls_back_when_not():
    agent = make_agent(BREAKEVEN)
    result = agent.predict(buy_state(price=102.0))          # 1 ATR in profit
    assert result.action_taken == BREAKEVEN
    assert result.new_sl == pytest.approx(100.2) and result.new_sl > 98.0

    fallback = make_agent(BREAKEVEN).predict(buy_state(price=100.2))   # profit too small
    assert fallback.action_taken != BREAKEVEN
    assert fallback.new_sl is None


def test_trail_never_loosens_and_sell_side_is_mirrored():
    result = make_agent(TRAIL).predict(buy_state(price=103.0))
    assert result.action_taken == TRAIL and result.new_sl == pytest.approx(101.0)

    sell = PPOTradeState(entry_price=100.0, current_price=97.0, stop_loss=102.0, take_profit=96.0,
                         current_volatility=2.0, time_in_trade=60.0, direction="SELL")
    result = make_agent(TRAIL).predict(sell)
    assert result.action_taken == TRAIL and result.new_sl == pytest.approx(99.0)
    assert result.new_sl < 102.0


def test_direction_is_inferred_when_the_engine_does_not_send_it():
    state = buy_state(price=103.0, direction="")
    assert make_agent(TRAIL).predict(state).new_sl == pytest.approx(101.0)
    unknown = PPOTradeState(entry_price=100.0, current_price=101.0, stop_loss=100.0,
                            take_profit=100.0, current_volatility=2.0, direction="")
    result = make_agent(CLOSE).predict(unknown)
    assert result.action_taken == HOLD and "direction unknown" in result.reason


def test_invalid_states_hold_instead_of_crashing():
    agent = make_agent(CLOSE)
    for bad in (buy_state(current_volatility=0.0), buy_state(current_price=float("nan")),
                buy_state(stop_loss=0.0), buy_state(entry_price=-1.0)):
        result = agent.predict(bad)
        assert result.action_taken == HOLD and "invalid" in result.reason


def test_max_position_age_forces_a_close_even_when_the_policy_would_hold():
    horizon = PARAMS.max_steps * BAR_SECONDS
    agent = make_agent(HOLD)
    assert agent.predict(buy_state(age=horizon - 1)).action_taken == HOLD
    result = agent.predict(buy_state(age=horizon))
    assert result.action_taken == CLOSE and "max position age" in result.reason


# --------------------------------------------------------------- shadow mode


def test_shadow_mode_logs_the_decision_but_never_acts(caplog):
    agent = make_agent(CLOSE, shadow=True)
    with caplog.at_level(logging.INFO, logger=ppo_agent_module.logger.name):
        result = agent.predict(buy_state())
    assert result.action_taken == HOLD and result.shadow and result.new_sl is None
    assert "would CLOSE" in result.reason
    assert agent.last_action == 0
    assert any("shadow decision" in record.message for record in caplog.records)


def test_shadow_mode_is_the_default():
    assert PPOAgent({}).shadow is True
    assert PPOAgent({"ppo_shadow_mode": False}).shadow is False


# ------------------------------------------------------ train/serve consistency


def test_live_observations_match_the_training_environment_step_by_step():
    """The agent must build exactly the observation the simulator trained on."""
    open_, high, low, close = random_walk(400, seed=3)
    bars = prepare_bars(open_, high, low, close, PARAMS.atr_period)
    env = TradeManagementEnv(bars, PARAMS, seed=1)
    env.reset(entry_idx=100, direction=-1, sl_atr=1.5)

    agent = make_agent(HOLD)
    captured = []
    original = agent._policy.forward
    agent._policy.forward = lambda x, cache=False: (captured.append(np.array(x)), original(x, cache))[1]

    for step in range(1, 6):
        obs, _, done, _ = env.step(HOLD)
        if done:
            break
        j = 100 + step
        state = PPOTradeState(
            entry_price=env._entry, current_price=float(bars.close[j]), stop_loss=env._sl,
            take_profit=env._tp, current_volatility=float(bars.atr[j]),
            time_in_trade=step * BAR_SECONDS, direction="SELL",
        )
        agent.predict(state)
        assert captured[-1][0] == pytest.approx(obs), f"observation drift at step {step}"
    assert len(captured) >= 3


def test_history_resets_when_a_new_trade_starts():
    agent = make_agent(HOLD)
    agent.predict(buy_state(age=60.0))
    agent.predict(buy_state(age=120.0))
    assert len(agent._hist) == 3                      # entry + two observed prices
    agent.predict(buy_state(age=60.0, entry_price=105.0, current_price=106.0, stop_loss=103.0,
                            take_profit=109.0))
    assert len(agent._hist) == 2                      # new entry: history restarted


# ----------------------------------------------------------------- persistence


@pytest.fixture(scope="module")
def trained(tmp_path_factory):
    trainer = PPOTrainer({"ppo_max_position_age": 600})
    open_, high, low, close = random_walk()
    trainer.train_from_bars(open_, high, low, close, bar_seconds=BAR_SECONDS, symbol="RW", seed=3,
                            total_timesteps=512, hyper=PPOHyper(n_steps=256, epochs=1, minibatch=128))
    return trainer


def sample_states():
    return [buy_state(price=p, age=a) for p in (99.0, 100.5, 102.0, 103.5) for a in (60.0, 180.0, 300.0)]


def test_roundtrip_preserves_decisions_and_uses_no_pickle(trained, tmp_path):
    agent = trained.agent
    agent.validated = True
    path = tmp_path / "ppo_agent.pth"
    assert agent.save_model(str(path)) is True

    with np.load(path, allow_pickle=False) as data:      # would raise on pickled objects
        meta = json.loads(bytes(data["meta"]).decode("utf-8"))
        assert meta["format"] == "aventa_ppo_np_v1" and meta["symbol"] == "RW"
        assert meta["validated"] is True and "validation" in meta

    loaded = PPOAgent({"ppo_shadow_mode": False})
    assert loaded.load_model(str(path)) is True
    assert loaded.is_trained and loaded.validated
    assert loaded.params == agent.params and loaded.bar_seconds == BAR_SECONDS

    agent.shadow = False
    for state in sample_states():
        agent._hist.clear(); loaded._hist.clear()
        a, b = agent.predict(state), loaded.predict(state)
        assert (a.action_taken, a.new_sl) == (b.action_taken, b.new_sl)


def test_unvalidated_model_is_refused_unless_explicitly_allowed(trained, tmp_path, caplog):
    agent = trained.agent
    agent.validated = False
    path = tmp_path / "unvalidated.pth"
    agent.save_model(str(path))

    strict = PPOAgent({})
    with caplog.at_level(logging.WARNING, logger=ppo_agent_module.logger.name):
        assert strict.load_model(str(path)) is False
    assert not strict.is_trained
    assert any("not validated" in record.message for record in caplog.records)

    relaxed = PPOAgent({"ppo_require_validation": False})
    assert relaxed.load_model(str(path)) is True and relaxed.validated is False


def test_rejected_training_saves_candidate_without_replacing_active_model(tmp_path):
    target = tmp_path / "ppo_agent.pth"
    target.write_bytes(b"previous validated model")
    trainer = PPOTrainer({})
    trainer.agent = make_agent(HOLD, validated=False)
    trainer.last_report = SimpleNamespace(passed=False)

    candidate = trainer.save_training_model(str(target))

    assert candidate != target
    assert candidate.exists()
    assert target.read_bytes() == b"previous validated model"
    with np.load(candidate, allow_pickle=False) as data:
        meta = json.loads(bytes(data["meta"]).decode("utf-8"))
    assert meta["validated"] is False


def test_old_pickle_models_and_garbage_files_are_rejected_not_executed(tmp_path):
    legacy = tmp_path / "legacy.pth"
    legacy.write_bytes(pickle.dumps({"is_trained": True, "type": "fallback_ppo_agent"}))
    garbage = tmp_path / "garbage.pth"
    garbage.write_bytes(b"not a model at all")

    agent = PPOAgent({"ppo_require_validation": False})
    assert agent.load_model(str(legacy)) is False
    assert agent.load_model(str(garbage)) is False
    assert agent.load_model(str(tmp_path / "missing.pth")) is False
    assert not agent.is_trained


def test_model_with_a_different_observation_size_is_rejected(tmp_path):
    agent = make_agent(HOLD)
    path = tmp_path / "ok.pth"
    agent.save_model(str(path))
    with np.load(path, allow_pickle=False) as data:
        arrays = {key: data[key] for key in data.files}
    meta = json.loads(bytes(arrays["meta"]).decode())
    meta["obs_dim"] = OBS_DIM + 1
    arrays["meta"] = np.frombuffer(json.dumps(meta).encode(), dtype=np.uint8)
    bad = tmp_path / "bad.pth"
    with open(bad, "wb") as handle:
        np.savez(handle, **arrays)

    assert PPOAgent({}).load_model(str(bad)) is False


def test_saving_an_untrained_agent_is_an_error(tmp_path):
    with pytest.raises(RuntimeError):
        PPOAgent({}).save_model(str(tmp_path / "x.pth"))


def test_config_mismatch_with_the_trained_horizon_is_warned_about(tmp_path, caplog):
    path = tmp_path / "m.pth"
    make_agent(HOLD).save_model(str(path))
    agent = PPOAgent({"ppo_max_position_age": 3600, "ppo_action_interval": 5})
    with caplog.at_level(logging.WARNING, logger=ppo_agent_module.logger.name):
        assert agent.load_model(str(path)) is True
    messages = " ".join(record.message for record in caplog.records)
    assert "ppo_max_position_age" in messages and "ppo_action_interval" in messages
    assert "SHADOW" in messages


# ---------------------------------------------------------------- legacy paths


def test_trade_table_training_is_refused_with_an_explanation(caplog):
    trainer = PPOTrainer({})
    with caplog.at_level(logging.ERROR, logger=ppo_agent_module.logger.name):
        assert trainer.train_from_historical_trades(object()) is False
    assert "train_from_bars" in caplog.text
    assert PPOAgent({}).train([{"a": 1}]) is False


def test_too_few_bars_raise_a_clear_error():
    open_, high, low, close = random_walk(100)
    with pytest.raises(ValueError, match="not enough bars"):
        PPOTrainer({}).train_from_bars(open_, high, low, close, total_timesteps=256)
