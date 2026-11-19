import numpy as np

import aventa_hft_core as core


def make_engine():
    engine = object.__new__(core.UltraLowLatencyEngine)
    engine.symbol = 'XAUUSD'
    engine.config = {
        'timeframe': 'M5',
        'htf_timeframe': 'H1',
        'htf_fast_ema_period': 5,
        'htf_slow_ema_period': 10,
    }
    engine._htf_trend_cache = None
    engine._htf_trend_cache_key = None
    engine._htf_trend_refresh_at = 0.0
    engine._indicator_rates_warning_at = 0.0
    return engine


def make_rates(closes):
    rates = np.zeros(len(closes), dtype=[('close', np.float64)])
    rates['close'] = closes
    return rates


def test_htf_trend_uses_closed_higher_timeframe_candles(monkeypatch):
    engine = make_engine()
    observed = {}

    def copy_rates(symbol, timeframe, start_pos, count):
        observed.update(symbol=symbol, timeframe=timeframe, start_pos=start_pos)
        return make_rates(np.linspace(100, 150, 100))

    monkeypatch.setattr(core.mt5, 'TIMEFRAME_H1', 16385, raising=False)
    monkeypatch.setattr(core.mt5, 'copy_rates_from_pos', copy_rates)

    assert engine._get_higher_timeframe_trend() == 'UP'
    assert observed == {
        'symbol': 'XAUUSD',
        'timeframe': 16385,
        'start_pos': 1,
    }


def test_htf_trend_detects_downtrend_and_sideways(monkeypatch):
    engine = make_engine()
    monkeypatch.setattr(core.mt5, 'TIMEFRAME_H1', 16385, raising=False)
    monkeypatch.setattr(
        core.mt5,
        'copy_rates_from_pos',
        lambda *args: make_rates(np.linspace(150, 100, 100)),
    )
    assert engine._get_higher_timeframe_trend() == 'DOWN'

    engine._htf_trend_refresh_at = 0.0
    monkeypatch.setattr(
        core.mt5,
        'copy_rates_from_pos',
        lambda *args: make_rates(np.full(100, 125.0)),
    )
    assert engine._get_higher_timeframe_trend() == 'SIDEWAYS'


def test_htf_veto_is_directional_and_fails_closed():
    blocks = core.UltraLowLatencyEngine._htf_blocks_signal

    assert blocks('BUY', 'DOWN')
    assert not blocks('BUY', 'UP')
    assert blocks('SELL', 'UP')
    assert not blocks('SELL', 'DOWN')
    assert not blocks('BUY', 'SIDEWAYS')
    assert not blocks('SELL', 'SIDEWAYS')
    assert blocks('BUY', None)
    assert blocks('SELL', None)


def test_htf_signal_gate_applies_reciprocal_direction(monkeypatch):
    engine = make_engine()
    monkeypatch.setattr(engine, '_get_higher_timeframe_trend', lambda: 'DOWN')
    assert not engine._htf_allows_signal('BUY')
    assert engine._htf_allows_signal('SELL')

    monkeypatch.setattr(engine, '_get_higher_timeframe_trend', lambda: 'UP')
    assert engine._htf_allows_signal('BUY')
    assert not engine._htf_allows_signal('SELL')


def test_htf_filter_fails_closed_when_timeframe_is_not_higher(monkeypatch):
    engine = make_engine()
    engine.config['htf_timeframe'] = 'M5'
    monkeypatch.setattr(
        core,
        'logger',
        type('Logger', (), {'warning': staticmethod(lambda *args: None)})(),
    )

    assert engine._get_higher_timeframe_trend() is None
