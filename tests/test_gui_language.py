import json
from types import MethodType, SimpleNamespace
from unittest.mock import Mock

import Aventa_HFT_Pro_v11_0_2027 as app


class StringVariable:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


def _config_gui(language="ID"):
    gui = SimpleNamespace(
        active_bot_id="Bot 1",
        bots={
            "Bot 1": {
                "config": {
                    "symbol": "EURUSD",
                    "timeframe": "M5",
                    "magic_number": 12345,
                    "default_volume": 0.01,
                    "max_spread": 0.2,
                }
            }
        },
        current_language=StringVariable(language),
        save_gui_config_to_bot=Mock(),
        save_bot_config_to_file=Mock(return_value=True),
        save_session=Mock(return_value=True),
        log_message=Mock(),
        _is_bot_config_locked=Mock(return_value=False),
        apply_config=Mock(),
        _expected_magic_for_bot=Mock(return_value=12345),
        set_language=Mock(),
    )
    return gui


def test_save_configuration_exports_selected_ui_language(tmp_path, monkeypatch):
    gui = _config_gui()
    output_path = tmp_path / "bot-config.json"
    monkeypatch.setattr(
        app.filedialog,
        "asksaveasfilename",
        lambda **kwargs: str(output_path),
    )
    monkeypatch.setattr(app.messagebox, "showinfo", Mock())

    app.HFTProGUI.save_config(gui)

    saved_config = json.loads(output_path.read_text(encoding="utf-8"))
    assert saved_config["ui_language"] == "ID"


def test_load_configuration_restores_ui_language(tmp_path, monkeypatch):
    gui = _config_gui(language="EN")
    config_path = tmp_path / "bot-config.json"
    config_path.write_text(
        json.dumps(
            {
                "symbol": "EURUSD",
                "timeframe": "M5",
                "ui_language": "ID",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        app.filedialog,
        "askopenfilename",
        lambda **kwargs: str(config_path),
    )

    app.HFTProGUI.load_config_dialog(gui)

    gui.set_language.assert_called_once_with("ID")
    assert "ui_language" not in gui.bots["Bot 1"]["config"]


def test_language_selection_updates_translated_header_and_tabs():
    gui = SimpleNamespace(
        current_language=StringVariable("EN"),
        language_display_var=StringVariable("Bahasa"),
        language_label=Mock(),
        title_label=Mock(),
        save_config_button=Mock(),
        load_config_button=Mock(),
        manager_save_config_btn=Mock(),
        manager_load_config_btn=Mock(),
        about_build_series_label=Mock(),
        about_build_datetime_label=Mock(),
        log_message=Mock(),
    )
    gui.t = MethodType(app.HFTProGUI.t, gui)
    gui.on_language_changed = MethodType(app.HFTProGUI.on_language_changed, gui)
    gui.set_language = MethodType(app.HFTProGUI.set_language, gui)

    for notebook_name, tab_names in (
        ("notebook", ("dashboard_tab", "bot_manager_tab", "pc_performance_page", "hybrid_engine_tab", "log_tab", "about_tab")),
        ("manager_notebook", ("control_tab", "risk_tab", "ml_tab", "utility_tab")),
        ("utility_notebook", ("news_fetch_tab", "strategy_tab", "learn_by_history_tab", "telegram_tab")),
        ("pc_performance_notebook", ("pc_system_tab", "performance_tab")),
    ):
        setattr(gui, notebook_name, Mock())
        for tab_name in tab_names:
            setattr(gui, tab_name, tab_name)

    gui.set_language("ID")

    assert gui.current_language.get() == "ID"
    assert gui.language_display_var.get() == "Bahasa"
    gui.language_label.config.assert_called_once_with(text="Bahasa")
    gui.save_config_button.config.assert_called_once_with(text="Simpan Konfigurasi")
    gui.manager_save_config_btn.config.assert_called_once_with(text="Simpan Config")
    gui.manager_load_config_btn.config.assert_called_once_with(text="Muat Config")
    gui.about_build_series_label.config.assert_called_once_with(
        text=f"Seri build: {app.BUILD_SERIES:04d}"
    )
    gui.about_build_datetime_label.config.assert_called_once_with(
        text=f"Tanggal/jam build: {app.BUILD_TIMESTAMP}"
    )
    gui.notebook.tab.assert_any_call("dashboard_tab", text="Dasbor")
    gui.notebook.tab.assert_any_call("about_tab", text="ℹ️ Tentang")


def test_lazy_tab_builder_lookup_is_independent_of_translated_tab_text():
    builder = Mock()
    gui = SimpleNamespace(
        _built_tabs=set(),
        _lazy_tab_builders={"tab-id": ("risk", builder)},
    )
    gui._build_tab_once = MethodType(app.HFTProGUI._build_tab_once, gui)

    app.HFTProGUI._build_lazy_tab(gui, "tab-id")

    builder.assert_called_once_with()
    assert gui._built_tabs == {"risk"}
