import json
from types import SimpleNamespace

import pytest

import aventa_hft_core as core
from config_manager import ConfigManager


def test_fibonacci_lot_is_disabled_by_default():
    assert ConfigManager.DEFAULT_CONFIG["fibonacci_lot_enabled"] is False


@pytest.mark.parametrize(
    ("entry_index", "multiplier"),
    [(0, 1), (1, 2), (2, 3), (3, 5), (4, 8), (5, 13)],
)
def test_fibonacci_lot_multiplier_uses_requested_sequence(entry_index, multiplier):
    assert core.UltraLowLatencyEngine._fibonacci_lot_multiplier(entry_index) == multiplier


def test_fibonacci_adjusted_volume_is_limited_to_broker_maximum():
    adjusted = core.UltraLowLatencyEngine._fibonacci_adjusted_volume(
        base_volume=0.1,
        entry_index=5,
        maximum_volume=0.5,
    )

    assert adjusted == 0.5


def test_fibonacci_adjusted_volume_rejects_non_finite_base_lot():
    with pytest.raises(ValueError, match="volumes must be finite and positive"):
        core.UltraLowLatencyEngine._fibonacci_adjusted_volume(
            base_volume=float("nan"),
            entry_index=0,
            maximum_volume=1.0,
        )


def test_fibonacci_entry_sequence_resets_after_all_owned_positions_close(tmp_path):
    engine = object.__new__(core.UltraLowLatencyEngine)
    engine.config = {"fibonacci_lot_enabled": True, "magic_number": 123}
    engine._fibonacci_lot_entry_count = 4
    engine._fibonacci_lot_state_path = str(tmp_path / "sequence.json")
    engine.position_type = "BUY"
    engine.position_volume = 0.1
    engine.position_price = 100.0
    open_position = SimpleNamespace(
        magic=123,
        type=core.mt5.ORDER_TYPE_BUY,
        volume=0.1,
        price_open=100.0,
    )

    engine._sync_owned_position_state([open_position])
    assert engine._fibonacci_lot_entry_count == 4

    engine._sync_owned_position_state([])

    assert engine._fibonacci_lot_entry_count == 0
    assert json.loads((tmp_path / "sequence.json").read_text(encoding="utf-8")) == {
        "entry_count": 0
    }


def test_dry_run_close_resets_fibonacci_position_state(tmp_path):
    engine = object.__new__(core.UltraLowLatencyEngine)
    engine.config = {"fibonacci_lot_enabled": True, "dry_run_enabled": True}
    engine._fibonacci_lot_entry_count = 3
    engine._fibonacci_lot_state_path = str(tmp_path / "sequence.json")
    engine.position_type = "BUY"
    engine.position_volume = 0.03
    engine.position_price = 100.0

    engine._reset_fibonacci_lot_state()

    assert engine._fibonacci_lot_entry_count == 0
    assert engine.position_type is None
    assert engine.position_volume == 0.0
    assert engine.position_price == 0.0
