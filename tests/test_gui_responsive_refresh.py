import threading
from types import MethodType, SimpleNamespace
from unittest.mock import Mock

import Aventa_HFT_Pro_v11_0_2027 as app


class SlowEngine:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()

    def get_performance_snapshot(self):
        self.started.set()
        self.release.wait(timeout=5)
        return {}

    def get_today_total_volume(self):
        return 0

    def get_today_closed_pnl(self):
        self.finished.set()
        return 0

    def get_session_profit_snapshot(self):
        return None


def _performance_gui(engine):
    gui = SimpleNamespace(
        active_bot_id="bot",
        bots={"bot": {"is_running": True, "engine": engine}},
        _performance_refresh_lock=threading.Lock(),
        _performance_refresh_pending=set(),
        _performance_metrics_cache={},
        notebook=SimpleNamespace(select=lambda: "log-tab"),
        dashboard_tab="dashboard-tab",
        root=Mock(),
        log_message=Mock(),
    )
    gui._request_performance_metrics = MethodType(
        app.HFTProGUI._request_performance_metrics, gui
    )
    gui._collect_performance_metrics = MethodType(
        app.HFTProGUI._collect_performance_metrics, gui
    )
    gui.update_performance_display = MethodType(
        app.HFTProGUI.update_performance_display, gui
    )
    return gui


def test_performance_display_does_not_wait_for_slow_engine():
    engine = SlowEngine()
    gui = _performance_gui(engine)
    callback_finished = threading.Event()

    callback = threading.Thread(
        target=lambda: (
            app.HFTProGUI.update_performance_display(gui),
            callback_finished.set(),
        )
    )
    callback.start()
    try:
        assert engine.started.wait(timeout=1)
        assert callback_finished.wait(timeout=1)
        gui.root.after.assert_called_once()
    finally:
        engine.release.set()
        callback.join(timeout=2)

    assert engine.finished.wait(timeout=2)


def test_risk_metrics_skip_mt5_queries_when_manager_window_is_hidden():
    gui = SimpleNamespace(
        manager_window=SimpleNamespace(winfo_viewable=lambda: False),
        manager_notebook=Mock(),
        risk_tab=object(),
        root=Mock(),
    )
    gui.update_risk_metrics = MethodType(app.HFTProGUI.update_risk_metrics, gui)

    app.HFTProGUI.update_risk_metrics(gui)

    gui.manager_notebook.select.assert_not_called()
    gui.root.after.assert_called_once_with(1000, gui.update_risk_metrics)


def _tab_change_gui(tab_was_built):
    notebook = SimpleNamespace(
        select=lambda: "control-tab",
        tab=lambda *_args: "Control",
    )
    gui = SimpleNamespace(
        manager_notebook=notebook,
        utility_notebook=object(),
        utility_tab="utility-tab",
        active_bot_id=None,
        bots={},
        _build_lazy_tab=Mock(return_value=tab_was_built),
        _update_parameter_edit_lock=Mock(),
        _apply_trading_parameters_theme=Mock(),
        refresh_bot_manager_list=Mock(),
        log_message=Mock(),
    )
    app.HFTProGUI.on_tab_changed(gui, SimpleNamespace(widget=notebook))
    return gui


def test_tab_switch_skips_full_widget_walk_when_tab_is_already_built():
    gui = _tab_change_gui(tab_was_built=False)

    gui._update_parameter_edit_lock.assert_not_called()
    gui._apply_trading_parameters_theme.assert_not_called()


def test_new_lazy_tab_is_locked_and_themed_after_build():
    gui = _tab_change_gui(tab_was_built=True)

    gui._update_parameter_edit_lock.assert_called_once_with()
    gui._apply_trading_parameters_theme.assert_called_once_with()


def test_lazy_tab_builder_reports_whether_it_created_widgets():
    gui = SimpleNamespace(
        _built_tabs=set(),
        _lazy_tab_builders={"control-tab": ("control", Mock())},
    )
    gui._build_tab_once = MethodType(app.HFTProGUI._build_tab_once, gui)
    gui._build_lazy_tab = MethodType(app.HFTProGUI._build_lazy_tab, gui)

    assert gui._build_lazy_tab("control-tab") is True
    assert gui._build_lazy_tab("control-tab") is False
    gui._lazy_tab_builders["control-tab"][1].assert_called_once_with()
