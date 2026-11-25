from types import SimpleNamespace

import aventa_hft_core as core


def make_signal(signal_type, price, stop_loss, take_profit):
    return core.Signal(
        timestamp=1.0,
        signal_type=signal_type,
        strength=0.9,
        price=price,
        stop_loss=stop_loss,
        take_profit=take_profit,
        volume=0.01,
        reason='test',
        microstructure=None,
    )


def test_reversal_preserves_buy_sl_and_tp_direction():
    signal = make_signal('BUY', 100.0, 99.0, 103.0)

    result = core.UltraLowLatencyEngine._prepare_reversal_signal(signal)

    assert result is signal
    assert result.stop_loss == 99.0
    assert result.take_profit == 103.0


def test_reversal_preserves_sell_sl_and_tp_direction():
    signal = make_signal('SELL', 100.0, 101.0, 97.0)

    result = core.UltraLowLatencyEngine._prepare_reversal_signal(signal)

    assert result is signal
    assert result.stop_loss == 101.0
    assert result.take_profit == 97.0


def test_reversal_rejects_inverted_buy_sl_and_tp():
    signal = make_signal('BUY', 100.0, 101.0, 99.0)

    assert core.UltraLowLatencyEngine._prepare_reversal_signal(signal) is None


def test_reversal_rejects_inverted_sell_sl_and_tp():
    signal = make_signal('SELL', 100.0, 99.0, 101.0)

    assert core.UltraLowLatencyEngine._prepare_reversal_signal(signal) is None
