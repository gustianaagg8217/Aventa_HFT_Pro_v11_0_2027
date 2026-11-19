import time
from typing import Any, Dict, Optional


class ScalpingEngine:
    """Scalping engine using tick and microstructure data."""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self.enabled = bool(self.config.get('scalping_engine_enabled', True))
        self.weight = float(self.config.get('scalping_weight', 1.0))
        self.timeframe = str(self.config.get('scalping_timeframe', 'M1'))
        self.lookback = int(self.config.get('scalping_lookback', 8))
        self.min_momentum = float(self.config.get('scalping_min_momentum', 0.08))
        self.max_spread = float(self.config.get('scalping_max_spread', 0.15))
        self.min_confidence = float(self.config.get('scalping_min_confidence', 0.55))

    def analyze(self, market_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        now = time.time()
        if not market_data:
            return {
                'engine_name': 'Scalping Engine',
                'enabled': self.enabled,
                'status': 'DATA_INVALID',
                'signal': 'HOLD',
                'confidence': 0.0,
                'weight': self.weight,
                'timestamp': now,
                'reason': 'Scalping engine received no tick data.',
                'market_regime': 'INVALID DATA',
                'relevant_features': ['spread', 'momentum'],
                'error_message': 'No tick data',
            }

        spread = float(market_data.get('spread', 0.0) or 0.0)
        tick_momentum = float(market_data.get('tick_momentum', 0.0) or 0.0)
        if spread > self.max_spread:
            signal = 'HOLD'
            confidence = 0.0
            reason = 'Spread exceeds broker-safe scalping threshold.'
            regime = 'HIGH VOLATILITY'
        elif tick_momentum > self.min_momentum:
            signal = 'BUY'
            confidence = min(0.99, 0.55 + abs(tick_momentum) / 2.0)
            reason = 'Tick momentum confirms short-term bullish pressure.'
            regime = 'TRENDING'
        elif tick_momentum < -self.min_momentum:
            signal = 'SELL'
            confidence = min(0.99, 0.55 + abs(tick_momentum) / 2.0)
            reason = 'Tick momentum confirms short-term bearish pressure.'
            regime = 'TRENDING'
        else:
            signal = 'HOLD'
            confidence = 0.0
            reason = 'Microstructure momentum is insufficient.'
            regime = 'RANGING'

        status = 'ACTIVE' if self.enabled else 'DISABLED'
        return {
            'engine_name': 'Scalping Engine',
            'enabled': self.enabled,
            'status': status,
            'signal': signal,
            'confidence': round(max(0.0, min(1.0, confidence)), 4),
            'weight': self.weight,
            'timestamp': now,
            'reason': reason,
            'market_regime': regime,
            'relevant_features': [self.timeframe, 'spread', 'tick_momentum'],
            'error_message': '',
        }
