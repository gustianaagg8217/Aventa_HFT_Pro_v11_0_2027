import numpy as np

import trend_engine


def make_rates(closes):
    rates = np.zeros(len(closes), dtype=[('close', np.float64)])
    rates['close'] = closes
    return rates


def make_engine(symbol):
    return trend_engine.TrendEngine({
        'symbol': symbol,
        'timeframe': 'M5',
        'htf_timeframe': 'H1',
        'htf_fast_ema_period': 5,
        'htf_slow_ema_period': 10,
    })


def test_trend_engine_reads_closed_htf_candles(monkeypatch):
    observed = {}

    def copy_rates(symbol, timeframe, start_pos, count):
        observed.update(symbol=symbol, timeframe=timeframe, start_pos=start_pos)
        return make_rates(np.linspace(100, 150, 100))

    monkeypatch.setattr(trend_engine.mt5, 'TIMEFRAME_H1', 16385, raising=False)
    monkeypatch.setattr(trend_engine.mt5, 'copy_rates_from_pos', copy_rates)

    result = make_engine('TEST_HTF_UP').analyze({'symbol': 'TEST_HTF_UP'})

    assert result['signal'] == 'BUY'
    assert result['relevant_features'][0] == 'H1'
    assert 'H1 uptrend' in result['reason']
    assert observed == {
        'symbol': 'TEST_HTF_UP',
        'timeframe': 16385,
        'start_pos': 1,
    }


def test_trend_engine_detects_htf_downtrend(monkeypatch):
    monkeypatch.setattr(trend_engine.mt5, 'TIMEFRAME_H1', 16385, raising=False)
    monkeypatch.setattr(
        trend_engine.mt5,
        'copy_rates_from_pos',
        lambda *args: make_rates(np.linspace(150, 100, 100)),
    )

    result = make_engine('TEST_HTF_DOWN').analyze({'symbol': 'TEST_HTF_DOWN'})

    assert result['signal'] == 'SELL'
    assert 'H1 downtrend' in result['reason']


def test_trend_engine_holds_when_htf_data_is_unavailable(monkeypatch):
    monkeypatch.setattr(trend_engine.mt5, 'TIMEFRAME_H1', 16385, raising=False)
    monkeypatch.setattr(
        trend_engine.mt5,
        'copy_rates_from_pos',
        lambda *args: None,
    )

    result = make_engine('TEST_HTF_MISSING').analyze({'symbol': 'TEST_HTF_MISSING'})

    assert result['signal'] == 'HOLD'
    assert result['status'] == 'DATA_INVALID'
