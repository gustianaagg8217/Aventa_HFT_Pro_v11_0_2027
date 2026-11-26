from datetime import datetime, timedelta

import pytest

from risk_manager import RiskManager, TradeRecord


def make_manager(tmp_path, **overrides):
    config = {
        "db_path": str(tmp_path / "trades.db"),
        "max_position_size": 2.0,
        "max_daily_loss": 1000,
        "max_drawdown_pct": 10,
    }
    config.update(overrides)
    manager = RiskManager(config)
    manager.reset_daily_stats(1000.0)
    return manager


def make_trade(profit, volume=0.01):
    return TradeRecord(
        timestamp=datetime.now(),
        symbol="XAUUSD",
        trade_type="CLOSE",
        volume=volume,
        open_price=1.0,
        close_price=1.0,
        profit=profit,
        duration=0,
        reason="test",
    )


# ---------------------------------------------------------------- get_risk_metrics


def test_get_risk_metrics_works_with_more_than_ten_trades(tmp_path):
    """trade_history is a deque; slicing it raised TypeError from the 11th trade on."""
    manager = make_manager(tmp_path)
    for index in range(25):
        manager.record_trade(make_trade(1.0 if index % 2 else -1.0))

    metrics = manager.get_risk_metrics(1000.0)

    assert metrics.daily_trades == 25
    assert metrics.win_rate == pytest.approx(12 / 25)


# ---------------------------------------------------------------- get_trading_summary


def test_get_trading_summary_returns_consistent_numbers(tmp_path):
    manager = make_manager(tmp_path)
    manager.record_trade(make_trade(30.0))
    manager.record_trade(make_trade(-10.0))

    summary = manager.get_trading_summary()

    assert summary["total_trades"] == 2
    assert summary["wins"] == 1
    assert summary["losses"] == 1
    assert summary["total_profit"] == pytest.approx(30.0)
    assert summary["total_loss"] == pytest.approx(10.0)
    assert summary["net_profit"] == pytest.approx(20.0)
    assert summary["profit_factor"] == pytest.approx(3.0)
    assert summary["win_rate"] == pytest.approx(0.5)


def test_get_trading_summary_without_trades(tmp_path):
    summary = make_manager(tmp_path).get_trading_summary()

    assert summary["total_trades"] == 0
    assert summary["net_profit"] == 0
    assert summary["profit_factor"] == 0


# ---------------------------------------------------------------- total_loss sign


def test_total_loss_is_a_positive_magnitude_for_both_entry_points(tmp_path):
    record_dir = tmp_path / "record"
    record_dir.mkdir()
    via_record = make_manager(record_dir)
    via_record.record_trade(make_trade(-10.0))

    update_dir = tmp_path / "update"
    update_dir.mkdir()
    via_update = make_manager(update_dir)
    via_update.update_pnl(-10.0)

    assert via_record.total_loss == pytest.approx(10.0)
    assert via_update.total_loss == pytest.approx(10.0)


def test_update_pnl_zero_is_neither_win_nor_loss(tmp_path):
    manager = make_manager(tmp_path)
    manager.update_pnl(0.0)

    assert manager.wins == 0
    assert manager.losses == 0


# ---------------------------------------------------------------- predictive breaker


def spike(manager, start_ts, base_dd=0.0, rise=2.0):
    """One calm sample then a sudden rise one second later; returns the next free timestamp."""
    manager.check_predictive_circuit_breaker(base_dd, now=start_ts)
    manager.check_predictive_circuit_breaker(base_dd + rise, now=start_ts + 1)
    # drawdown recovers and the window empties, so the next spike is a fresh event
    manager.check_predictive_circuit_breaker(base_dd, now=start_ts + 200)
    return start_ts + 400


def test_repeated_spikes_do_not_ratchet_position_size_down(tmp_path):
    manager = make_manager(tmp_path)
    ts = 1_000_000.0
    for _ in range(12):
        ts = spike(manager, ts)

    assert manager.max_position_size == 2.0  # configured limit is never mutated
    assert manager.size_multiplier == pytest.approx(0.7)  # level 1 applied once, not cumulatively
    assert manager.effective_max_position_size == pytest.approx(1.4)


def test_bot_is_never_locked_out_of_minimum_lot_by_alerts(tmp_path):
    manager = make_manager(tmp_path, max_position_size=0.05)
    ts = 1_000_000.0
    for _ in range(30):
        ts = spike(manager, ts, rise=5.0)

    allowed, reason = manager.validate_trade("BUY", 0.01, 0, 1000.0)

    assert allowed, reason
    assert manager.effective_max_position_size >= 0.01


def test_level_two_is_reachable_directly(tmp_path):
    manager = make_manager(tmp_path)
    manager.check_predictive_circuit_breaker(0.0, now=1000.0)

    ok, message = manager.check_predictive_circuit_breaker(5.0, now=1001.0)

    assert ok is False
    assert "Level 2" in message
    assert manager.warning_level_2_triggered
    assert manager.size_multiplier == pytest.approx(0.4)


def test_slow_drift_is_not_flagged_even_when_sampled_often(tmp_path):
    """Velocity is measured in time, not in 'updates': +2% spread over minutes is not a spike."""
    manager = make_manager(tmp_path)
    ts = 1_000_000.0
    drawdown = 0.0
    for _ in range(10):
        manager.check_predictive_circuit_breaker(drawdown, now=ts)
        drawdown += 2.0
        ts += 120.0  # two minutes apart, window is 60 s

    assert manager.size_multiplier == 1.0
    assert not manager.warning_level_1_triggered


def test_size_multiplier_restores_after_cooldown(tmp_path):
    manager = make_manager(tmp_path, size_restore_after_sec=600)
    manager.check_predictive_circuit_breaker(0.0, now=1000.0)
    manager.check_predictive_circuit_breaker(2.0, now=1001.0)
    assert manager.size_multiplier == pytest.approx(0.7)

    manager.check_predictive_circuit_breaker(2.0, now=1300.0)  # still inside cooldown
    assert manager.size_multiplier == pytest.approx(0.7)

    manager.check_predictive_circuit_breaker(2.0, now=1700.0)  # cooldown elapsed
    assert manager.size_multiplier == 1.0


def test_new_day_restores_size_multiplier(tmp_path):
    manager = make_manager(tmp_path)
    manager.check_predictive_circuit_breaker(0.0, now=1000.0)
    manager.check_predictive_circuit_breaker(5.0, now=1001.0)
    assert manager.size_multiplier < 1.0

    manager.last_reset_date = manager.last_reset_date - timedelta(days=1)
    manager.reset_daily_stats(1000.0)

    assert manager.size_multiplier == 1.0
    assert manager.effective_max_position_size == 2.0


def test_validate_trade_and_sizing_use_effective_limit(tmp_path):
    manager = make_manager(tmp_path)
    manager.check_predictive_circuit_breaker(0.0, now=1000.0)
    manager.check_predictive_circuit_breaker(2.0, now=1001.0)  # multiplier 0.7 -> limit 1.4

    allowed, _ = manager.validate_trade("BUY", 1.4, 0, 1000.0)
    blocked, reason = manager.validate_trade("BUY", 1.5, 0, 1000.0)

    assert allowed
    assert not blocked
    assert "exceeds limit" in reason
    # tiny stop distance would ask for a huge lot; sizing must respect the reduced cap
    assert manager.calculate_position_size(1000.0, 100.0, 99.999) == pytest.approx(1.4)


def test_gui_style_config_update_changes_base_limit_only(tmp_path):
    """The GUI assigns rm.max_position_size from config; that must stay the base value."""
    manager = make_manager(tmp_path)
    manager.check_predictive_circuit_breaker(0.0, now=1000.0)
    manager.check_predictive_circuit_breaker(2.0, now=1001.0)

    manager.max_position_size = 3.0

    assert manager.effective_max_position_size == pytest.approx(3.0 * 0.7)
