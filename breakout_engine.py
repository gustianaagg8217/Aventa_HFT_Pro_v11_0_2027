import time
from typing import Any, Dict, Optional


class BreakoutEngine:
    """Breakout engine for support and resistance expansion."""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self.enabled = bool(self.config.get('breakout_engine_enabled', True))
        self.weight = float(self.config.get('breakout_weight', 1.0))
        self.lookback = int(self.config.get('breakout_lookback', 20))
        self.buffer_atr = float(self.config.get('breakout_buffer_atr', 0.5))
        self.min_strength = float(self.config.get('breakout_min_strength', 0.15))
        self.min_confidence = float(self.config.get('breakout_min_confidence', 0.55))
        self.timeframe = str(self.config.get('breakout_timeframe', 'M5'))

    def analyze(self, market_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        now = time.time()
        if not market_data:
            return {
                'engine_name': 'Breakout Engine',
                'enabled': self.enabled,
                'status': 'DATA_INVALID',
                'signal': 'HOLD',
                'confidence': 0.0,
                'weight': self.weight,
                'timestamp': now,
                'reason': 'Breakout engine received no market data.',
                'market_regime': 'INVALID DATA',
                'relevant_features': ['support', 'resistance', 'atr'],
                'error_message': 'No market data',
            }

        price = float(market_data.get('price', 0.0) or 0.0)
        support = float(market_data.get('support', price) or price)
        resistance = float(market_data.get('resistance', price) or price)
        atr = float(market_data.get('atr', 0.0) or 0.0)
        breakout_strength = abs(price - (support + resistance) / 2.0) / max(1e-6, atr or 1.0)

        if price > resistance + self.buffer_atr * atr and breakout_strength >= self.min_strength:
            signal = 'BUY'
            confidence = min(0.99, 0.55 + breakout_strength / 2.0)
            reason = 'Price breaks above resistance with confirmed directional strength.'
            regime = 'TRENDING'
        elif price < support - self.buffer_atr * atr and breakout_strength >= self.min_strength:
            signal = 'SELL'
            confidence = min(0.99, 0.55 + breakout_strength / 2.0)
            reason = 'Price breaks below support with confirmed directional strength.'
            regime = 'TRENDING'
        else:
            signal = 'HOLD'
            confidence = 0.0
            reason = 'No valid breakout beyond normalized support/resistance band.'
            regime = 'RANGING'

        status = 'ACTIVE' if self.enabled else 'DISABLED'
        return {
            'engine_name': 'Breakout Engine',
            'enabled': self.enabled,
            'status': status,
            'signal': signal,
            'confidence': round(max(0.0, min(1.0, confidence)), 4),
            'weight': self.weight,
            'timestamp': now,
            'reason': reason,
            'market_regime': regime,
            'relevant_features': [self.timeframe, 'support', 'resistance', 'atr'],
            'error_message': '',
        }
