from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import Aventa_HFT_Pro_v11_0_2027 as app


@pytest.mark.parametrize(
    ("is_running", "is_starting", "expected_start", "expected_stop"),
    [
        (False, False, app.tk.NORMAL, app.tk.DISABLED),
        (True, False, app.tk.DISABLED, app.tk.NORMAL),
        (False, True, app.tk.DISABLED, app.tk.DISABLED),
    ],
)
def test_trading_parameters_bot_controls_follow_active_bot_state(
    is_running,
    is_starting,
    expected_start,
    expected_stop,
):
    gui = SimpleNamespace(
        active_bot_id="Bot_1",
        bots={
            "Bot_1": {
                "is_running": is_running,
                "starting": is_starting,
            }
        },
        dashboard_start_btn=Mock(),
        dashboard_stop_btn=Mock(),
        manager_start_btn=Mock(),
        manager_stop_btn=Mock(),
        _update_parameter_edit_lock=Mock(),
        refresh_dashboard_state=Mock(),
        refresh_bot_manager_list=Mock(),
        log_message=Mock(),
    )

    app.HFTProGUI.update_button_states(gui)

    gui.manager_start_btn.config.assert_called_once_with(state=expected_start)
    gui.manager_stop_btn.config.assert_called_once_with(state=expected_stop)
