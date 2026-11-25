from types import SimpleNamespace

import aventa_hft_core as core


def make_engine():
    return object.__new__(core.UltraLowLatencyEngine)


def test_floating_loss_offsets_losing_positions_with_winning_positions(monkeypatch):
    positions = [
        SimpleNamespace(profit=-1000.0, swap=-2.0),
        SimpleNamespace(profit=600.0, swap=1.0),
        SimpleNamespace(profit=-100.0, swap=0.0),
    ]
    monkeypatch.setattr(core.mt5, "positions_get", lambda: positions)

    assert make_engine().get_total_floating_loss() == 501.0


def test_floating_loss_is_zero_when_total_floating_pnl_is_positive(monkeypatch):
    positions = [
        SimpleNamespace(profit=100.0, swap=-1.0),
        SimpleNamespace(profit=-50.0, swap=0.0),
    ]
    monkeypatch.setattr(core.mt5, "positions_get", lambda: positions)

    assert make_engine().get_total_floating_loss() == 0.0


def test_floating_loss_is_zero_when_there_are_no_open_positions(monkeypatch):
    monkeypatch.setattr(core.mt5, "positions_get", lambda: ())

    assert make_engine().get_total_floating_loss() == 0.0
