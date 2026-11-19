from copy import deepcopy

from learn_by_history import build_recommended_config


def test_negative_history_recommends_safeguards_without_tuning_strategy():
    current_config = {
        "dry_run_enabled": False,
        "use_risk_per_trade": False,
        "use_consecutive_loss_protection": False,
        "use_floating_loss_protection": False,
        "use_total_open_risk_protection": False,
        "risk_per_trade_percent": 0.5,
        "max_consecutive_loss": 7,
        "max_daily_loss": 40.0,
        "max_daily_trades": 1000,
        "tp_dollar_amount": 0.5,
        "min_signal_strength": 0.1,
    }
    original_config = deepcopy(current_config)
    metrics = {
        "total_trades": 518,
        "expectancy": -0.55,
        "profit_factor": 0.40,
        "avg_win": 0.54,
        "avg_loss_abs": 2.89,
        "max_drawdown": -300.01,
        "max_consecutive_losses": 12,
    }

    recommendation, suggestions = build_recommended_config(
        current_config,
        metrics,
        history_days=1,
    )

    assert recommendation["dry_run_enabled"] is True
    assert recommendation["use_risk_per_trade"] is True
    assert recommendation["use_consecutive_loss_protection"] is True
    assert recommendation["use_floating_loss_protection"] is True
    assert recommendation["use_total_open_risk_protection"] is True
    assert recommendation["max_daily_trades"] == 72
    assert recommendation["max_consecutive_loss"] == 6
    assert recommendation["risk_per_trade_percent"] == 0.5
    assert recommendation["tp_dollar_amount"] == 0.5
    assert recommendation["min_signal_strength"] == 0.1
    assert current_config == original_config
    assert any("only one trading day" in item["message"] for item in suggestions)
    assert any("does not contain those fields" in item["message"] for item in suggestions)
    assert any(item.get("key") == "max_daily_trades" for item in suggestions)


def test_insufficient_history_does_not_change_config():
    current_config = {"dry_run_enabled": False, "min_signal_strength": 0.1}

    recommendation, suggestions = build_recommended_config(
        current_config,
        {"total_trades": 12, "expectancy": -1.0, "profit_factor": 0.5},
        history_days=1,
    )

    assert recommendation == current_config
    assert suggestions[0]["kind"] == "warning"
    assert "at least 30" in suggestions[0]["message"]
