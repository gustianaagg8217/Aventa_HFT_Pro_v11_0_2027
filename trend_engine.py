import logging
import threading
import time
from typing import Any, Dict, Optional, Tuple

import MetaTrader5 as mt5
import numpy as np

from config_manager import SUPPORTED_TIMEFRAMES, timeframe_to_minutes


logger = logging.getLogger(__name__)
_HTF_CACHE: Dict[Tuple[str, str, int, int], Tuple[float, Optional[Tuple[float, float, float]]]] = {}
_HTF_CACHE_LOCK = threading.Lock()
_HTF_CACHE_TTL_SECONDS = 1.0


class TrendEngine:
    """Trend engine using closed candles from its configured higher timeframe."""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self.enabled = bool(self.config.get('trend_engine_enabled', True))
        self.weight = float(self.config.get('trend_weight', 1.0))
        self.fast_ema = self.config.get('htf_fast_ema_period', 20)
        self.slow_ema = self.config.get('htf_slow_ema_period', 50)
        self.min_confidence = float(self.config.get('trend_min_confidence', 0.5))
        self.timeframe = str(
            self.config.get('htf_timeframe', self.config.get('trend_timeframe', 'H1'))
        ).strip().upper()

    @staticmethod
    def _calculate_ema(values: np.ndarray, period: int) -> float:
        alpha = 2.0 / (period + 1.0)
        ema = float(values[0])
        for value in values[1:]:
            ema += alpha * (float(value) - ema)
        return ema

    def _get_closed_htf_data(self, symbol: str) -> Optional[Tuple[float, float, float]]:
        try:
            fast_period = int(self.fast_ema)
            slow_period = int(self.slow_ema)
        except (TypeError, ValueError):
            logger.warning("Trend Engine has invalid HTF EMA periods.")
            return None

        base_timeframe = str(self.config.get('timeframe', 'M5')).strip().upper()
        if (
            not symbol
            or self.timeframe not in SUPPORTED_TIMEFRAMES
            or base_timeframe not in SUPPORTED_TIMEFRAMES
            or timeframe_to_minutes(self.timeframe) <= timeframe_to_minutes(base_timeframe)
            or fast_period < 1
            or slow_period <= fast_period
        ):
            logger.warning(
                "Trend Engine HTF configuration is invalid "
                "(symbol=%s, timeframe=%s, strategy_timeframe=%s, EMA=%s/%s).",
                symbol,
                self.timeframe,
                base_timeframe,
                fast_period,
                slow_period,
            )
            return None

        cache_key = (symbol, self.timeframe, fast_period, slow_period)
        now = time.monotonic()
        with _HTF_CACHE_LOCK:
            cached = _HTF_CACHE.get(cache_key)
            if cached is not None and now < cached[0]:
                return cached[1]

            timeframe_code = getattr(mt5, f'TIMEFRAME_{self.timeframe}', None)
            if timeframe_code is None:
                logger.warning("Trend Engine MT5 timeframe %s is unavailable.", self.timeframe)
                _HTF_CACHE[cache_key] = (now + _HTF_CACHE_TTL_SECONDS, None)
                return None

            count = min(5000, max(100, slow_period * 3))
            if count < slow_period:
                logger.warning("Trend Engine slow EMA exceeds the MT5 candle history limit.")
                _HTF_CACHE[cache_key] = (now + _HTF_CACHE_TTL_SECONDS, None)
                return None

            try:
                rates = mt5.copy_rates_from_pos(symbol, timeframe_code, 1, count)
                if rates is None or len(rates) < slow_period:
                    available = 0 if rates is None else len(rates)
                    logger.warning(
                        "Trend Engine lacks closed %s candles (%s/%s).",
                        self.timeframe,
                        available,
                        slow_period,
                    )
                    data = None
                else:
                    closes = np.asarray(rates['close'], dtype=np.float64)
                    if not np.isfinite(closes).all():
                        raise ValueError("HTF candle history contains non-finite prices")
                    close = float(closes[-1])
                    ema_fast = self._calculate_ema(closes, fast_period)
                    ema_slow = self._calculate_ema(closes, slow_period)
                    data = (close, ema_fast, ema_slow)
            except Exception as exc:
                logger.warning("Trend Engine could not read %s candles: %s", self.timeframe, exc)
                data = None

            _HTF_CACHE[cache_key] = (time.monotonic() + _HTF_CACHE_TTL_SECONDS, data)
            return data

    def analyze(self, market_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        now = time.time()
        if not market_data:
            return {
                'engine_name': 'Trend Engine',
                'enabled': self.enabled,
                'status': 'DATA_INVALID',
                'signal': 'HOLD',
                'confidence': 0.0,
                'weight': self.weight,
                'timestamp': now,
                'reason': 'Trend engine received no market data.',
                'market_regime': 'INVALID DATA',
                'relevant_features': [self.timeframe, 'ema_fast', 'ema_slow'],
                'error_message': 'No market data',
            }

        if not self.enabled:
            return {
                'engine_name': 'Trend Engine',
                'enabled': False,
                'status': 'DISABLED',
                'signal': 'HOLD',
                'confidence': 0.0,
                'weight': self.weight,
                'timestamp': now,
                'reason': 'Trend engine is disabled.',
                'market_regime': 'INVALID DATA',
                'relevant_features': [self.timeframe, 'ema_fast', 'ema_slow'],
                'error_message': '',
            }

        symbol = str(market_data.get('symbol', self.config.get('symbol', ''))).strip()
        htf_data = self._get_closed_htf_data(symbol)
        if htf_data is None:
            return {
                'engine_name': 'Trend Engine',
                'enabled': True,
                'status': 'DATA_INVALID',
                'signal': 'HOLD',
                'confidence': 0.0,
                'weight': self.weight,
                'timestamp': now,
                'reason': f'Closed {self.timeframe} candle data is unavailable.',
                'market_regime': 'INVALID DATA',
                'relevant_features': [self.timeframe, 'ema_fast', 'ema_slow'],
                'error_message': f'Could not calculate trend from closed {self.timeframe} candles',
            }

        close, ema_fast, ema_slow = htf_data
        trend_strength = abs(ema_fast - ema_slow) / max(1e-6, abs(ema_slow))
        confidence = min(
            0.99,
            max(self.min_confidence, 0.5 + min(0.49, trend_strength * 100.0)),
        )

        if ema_fast > ema_slow and close > ema_slow:
            signal = 'BUY'
            reason = (
                f'{self.timeframe} uptrend: EMA{self.fast_ema} above '
                f'EMA{self.slow_ema} and close above slow EMA.'
            )
            regime = 'TRENDING'
        elif ema_fast < ema_slow and close < ema_slow:
            signal = 'SELL'
            reason = (
                f'{self.timeframe} downtrend: EMA{self.fast_ema} below '
                f'EMA{self.slow_ema} and close below slow EMA.'
            )
            regime = 'TRENDING'
        else:
            signal = 'HOLD'
            confidence = 0.0
            reason = f'{self.timeframe} trend is mixed or sideways.'
            regime = 'RANGING'

        return {
            'engine_name': 'Trend Engine',
            'enabled': True,
            'status': 'ACTIVE',
            'signal': signal,
            'confidence': round(max(0.0, min(1.0, confidence)), 4),
            'weight': self.weight,
            'timestamp': now,
            'reason': reason,
            'market_regime': regime,
            'relevant_features': [self.timeframe, 'ema_fast', 'ema_slow', 'close'],
            'error_message': '',
        }
