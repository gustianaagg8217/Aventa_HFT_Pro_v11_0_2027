"""End-to-end checks that PPO really learns, and that the validation gate is not fooled by noise.

The "structured" market is a strongly mean-reverting (Ornstein-Uhlenbeck) series: after a
favourable move, a pullback is likely, so closing winners selectively has real value. The
"noise" market is a pure random walk where no management rule can have an edge.
"""

import json

import numpy as np
import pytest

import train_ppo_model
from ppo_agent import PPOAgent, PPOTrainer

CONFIG = {"ppo_max_position_age": 1800}   # 30 one-minute bars


def make_bars(n, seed, theta, sigma=1.0, base=2000.0):
    rng = np.random.default_rng(seed)
    x = np.zeros(n)
    for t in range(1, n):
        x[t] = x[t - 1] - theta * x[t - 1] + sigma * rng.normal()
    close = base + x
    open_ = np.concatenate(([close[0]], close[:-1]))
    high = np.maximum(open_, close) + np.abs(rng.normal(0, 0.4 * sigma, n))
    low = np.minimum(open_, close) - np.abs(rng.normal(0, 0.4 * sigma, n))
    return open_, high, low, close


def train(theta, data_seed, train_seed):
    open_, high, low, close = make_bars(40_000, data_seed, theta)
    trainer = PPOTrainer(CONFIG)
    report = trainer.train_from_bars(open_, high, low, close, bar_seconds=60.0, symbol="SYN",
                                     spread_cost=0.1, seed=train_seed, total_timesteps=60_000)
    return trainer, report


@pytest.fixture(scope="module")
def structured():
    return train(theta=0.7, data_seed=3, train_seed=11)


@pytest.fixture(scope="module")
def noise():
    return train(theta=0.0, data_seed=3, train_seed=11)


def test_policy_beats_the_best_information_free_baseline_on_structured_data(structured):
    _, report = structured
    ev = report.evaluation
    assert report.passed, report.reason
    assert ev["n_episodes"] >= 300
    # observed margin is about +0.17 R; require half of it so the test is not knife-edge
    assert ev["mean_diff_r"] > 0.08
    assert ev["ci_low"] > 0.0
    assert ev["mean_policy_r"] > ev["best_baseline_r"]


def test_learned_behaviour_is_management_not_cancelling_the_trade(structured):
    _, report = structured
    counts = report.evaluation["action_counts"]
    total = sum(counts.values())
    assert counts["HOLD"] > 0.1 * total, "policy never holds: it just closes everything"
    assert counts["CLOSE"] > 0, "policy never closes: it learned nothing"
    assert report.evaluation["exit_reasons"].get("agent_close", 0) < report.evaluation["n_episodes"]


def test_training_actually_improved_on_the_untrained_network(structured):
    trainer, _ = structured
    history = [h for h in trainer.agent.training_history if np.isfinite(h["mean_episode_r"])]
    first = np.mean([h["mean_episode_r"] for h in history[:3]])
    last = np.mean([h["mean_episode_r"] for h in history[-3:]])
    assert last > first + 0.1


def test_gate_does_not_endorse_a_policy_trained_on_pure_noise(noise):
    _, report = noise
    ev = report.evaluation
    # With nothing to learn, any apparent edge is noise. A genuine pass here would need an
    # improvement far outside the sampling error, so this bound is not realisation-dependent.
    assert ev["mean_diff_r"] < 0.25
    if report.passed:
        pytest.fail(f"gate endorsed a noise-trained policy: {report.reason}")


def test_validated_model_loads_and_a_rejected_one_does_not(structured, noise, tmp_path):
    good_path, bad_path = tmp_path / "good.pth", tmp_path / "bad.pth"
    structured[0].agent.save_model(str(good_path))
    noise[0].agent.save_model(str(bad_path))

    assert PPOAgent({}).load_model(str(good_path)) is True
    assert PPOAgent({}).load_model(str(bad_path)) is False
    assert PPOAgent({"ppo_require_validation": False}).load_model(str(bad_path)) is True


def test_training_is_reproducible_for_a_fixed_seed():
    open_, high, low, close = make_bars(8_000, 9, 0.7)
    runs = []
    for _ in range(2):
        trainer = PPOTrainer(CONFIG)
        report = trainer.train_from_bars(open_, high, low, close, seed=5, spread_cost=0.1,
                                         total_timesteps=4_096)
        runs.append((report.evaluation["mean_policy_r"], report.final_train_mean_r))
    assert runs[0] == runs[1]


# ------------------------------------------------------------------------ CLI


def write_csv(path, bars, header, sep):
    open_, high, low, close = bars
    lines = [sep.join(header)]
    for row in zip(open_, high, low, close):
        lines.append(sep.join(f"{v:.5f}" for v in row))
    path.write_text("\n".join(lines), encoding="utf-8")


def test_csv_loader_accepts_common_layouts(tmp_path):
    bars = make_bars(50, 1, 0.5)
    plain = tmp_path / "plain.csv"
    write_csv(plain, bars, ["open", "high", "low", "close"], ",")
    mt5 = tmp_path / "mt5.csv"
    write_csv(mt5, bars, ["<OPEN>", "<HIGH>", "<LOW>", "<CLOSE>"], "\t")
    semi = tmp_path / "semi.csv"
    write_csv(semi, bars, ["Open", "High", "Low", "Close"], ";")

    for path in (plain, mt5, semi):
        frame = train_ppo_model.load_bars_csv(str(path))
        assert list(frame.columns) == ["open", "high", "low", "close"] and len(frame) == 50
        assert frame["close"].iloc[0] == pytest.approx(bars[3][0], abs=1e-4)

    broken = tmp_path / "broken.csv"
    broken.write_text("a,b\n1,2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing required columns"):
        train_ppo_model.load_bars_csv(str(broken))


def test_cli_trains_saves_and_reports_validation(tmp_path, capsys):
    csv_path, model_path = tmp_path / "bars.csv", tmp_path / "model.pth"
    write_csv(csv_path, make_bars(8_000, 2, 0.7), ["open", "high", "low", "close"], ",")

    code = train_ppo_model.main([
        "--csv", str(csv_path), "--out", str(model_path), "--symbol", "SYN", "--spread", "0.1",
        "--max-age", "1800", "--timesteps", "2048",
    ])

    output = capsys.readouterr().out
    assert code in (0, 2)                       # 0 = validated, 2 = trained but not validated
    assert model_path.exists()
    assert ("VALIDATED" in output) if code == 0 else ("NOT VALIDATED" in output)
    summary = json.loads(output[output.index("{"):output.rindex("}") + 1])
    assert summary["symbol"] == "SYN" and "evaluation" in summary
