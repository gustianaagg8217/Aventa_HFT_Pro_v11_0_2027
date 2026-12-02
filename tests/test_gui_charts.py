from unittest.mock import Mock

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

import Aventa_HFT_Pro_v11_0_2027 as app


def test_ppo_evaluation_chart_shows_training_and_held_out_results():
    figure = Figure()
    axes = figure.subplots(1, 3)
    canvas = FigureCanvasAgg(figure)
    gui = type(
        "ChartGUI",
        (),
        {
            "ppo_eval_axes": axes,
            "ppo_eval_figure": figure,
            "ppo_eval_canvas": canvas,
            "ppo_eval_chart_status_var": Mock(),
            "log_message": Mock(),
        },
    )()
    report = {
        "passed": False,
        "reason": "policy underperformed",
        "training_history": [
            {"timesteps": 100, "mean_episode_r": -0.2},
            {"timesteps": 200, "mean_episode_r": 0.1},
        ],
        "evaluation": {
            "n_episodes": 120,
            "mean_policy_r": -0.1,
            "best_baseline": "HOLD",
            "mean_diff_r": -0.2,
            "ci_low": -0.4,
            "ci_high": 0.1,
            "baselines": {"HOLD": 0.1, "CLOSE_AFTER_5": 0.0},
        },
    }

    app.HFTProGUI.update_ppo_evaluation_chart(gui, report)

    assert len(axes[0].lines) == 1
    assert len(axes[1].patches) == 3
    assert gui.ppo_eval_chart_status_var.set.call_args.args[0].startswith(
        "NOT VALIDATED"
    )
    canvas.draw()


def test_dashboard_candlestick_chart_draws_bars_for_active_symbol():
    figure = Figure()
    axes = figure.add_subplot(111)
    canvas = FigureCanvasAgg(figure)
    gui = type(
        "ChartGUI",
        (),
        {
            "active_bot_id": "Bot_1",
            "bots": {"Bot_1": {"config": {"symbol": "XAUUSD", "timeframe": "M5"}}},
            "dashboard_candle_ax": axes,
            "dashboard_candle_canvas": canvas,
            "dashboard_candle_status_var": Mock(),
        },
    )()
    candles = [
        (1_798_000_000, 2000.0, 2002.0, 1999.0, 2001.0),
        (1_798_000_300, 2001.0, 2003.0, 1998.0, 1999.0),
    ]

    app.HFTProGUI._render_dashboard_candles(
        gui,
        "XAUUSD",
        "M5",
        candles,
    )

    assert len(axes.patches) == 2
    assert len(axes.collections) == 2
    gui.dashboard_candle_status_var.set.assert_called_once()
    canvas.draw()
