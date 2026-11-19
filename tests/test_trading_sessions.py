from datetime import datetime, timezone
from types import SimpleNamespace

import aventa_hft_core as core


class FixedDateTime(datetime):
    current = datetime(2026, 11, 18, 6, 12, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)


def make_engine():
    engine = object.__new__(core.UltraLowLatencyEngine)
    engine.config = {
        "trading_sessions_enabled": True,
        "london_session_enabled": True,
        "london_start": "15:00",
        "london_end": "20:00",
        "ny_session_enabled": True,
        "ny_start": "20:00",
        "ny_end": "04:00",
        "asia_session_enabled": True,
        "asia_start": "05:00",
        "asia_end": "15:00",
    }
    engine._last_session_log_time = float("inf")
    return engine


def test_session_gate_uses_wib_and_honors_enabled_sessions(monkeypatch):
    monkeypatch.setattr(core, "datetime", FixedDateTime)
    FixedDateTime.current = datetime(2026, 11, 18, 6, 12, tzinfo=timezone.utc)
    engine = make_engine()

    assert engine.get_current_trading_sessions() == ["ASIA"]
    assert engine.is_trading_session_allowed()

    engine.config["asia_session_enabled"] = False
    assert not engine.is_trading_session_allowed()
    assert not engine.execute_signal(SimpleNamespace(signal_type="BUY"))


def test_overnight_new_york_session_is_allowed(monkeypatch):
    monkeypatch.setattr(core, "datetime", FixedDateTime)
    FixedDateTime.current = datetime(2026, 11, 17, 19, 30, tzinfo=timezone.utc)
    engine = make_engine()
    engine.config["asia_session_enabled"] = False

    assert engine.get_current_trading_sessions() == ["NY"]
    assert engine.is_trading_session_allowed()
