import json
import sys

import fetch_economic_calendar


def test_frozen_calendar_fetch_saves_data_next_to_executable(tmp_path, monkeypatch):
    executable_dir = tmp_path / "installed"
    executable_dir.mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(
        sys,
        "executable",
        str(executable_dir / "Aventa_HFT_Pro_v11_0_2027.exe"),
    )
    monkeypatch.setattr(sys, "argv", ["Aventa_HFT_Pro_v11_0_2027.exe"])
    events = [
        {
            "time": "2026-11-20T12:00:00Z",
            "currency": "USD",
            "impact": "HIGH",
            "event": "Test event",
            "forecast": "",
            "previous": "",
        }
    ]
    monkeypatch.setattr(fetch_economic_calendar, "fetch_live_events", lambda *_: events)

    assert fetch_economic_calendar.main() == 0

    calendar_files = list(
        (executable_dir / "data").glob("economic_calendar_*.json")
    )
    assert len(calendar_files) == 1
    with calendar_files[0].open(encoding="utf-8") as calendar_file:
        assert json.load(calendar_file)["events"] == events
