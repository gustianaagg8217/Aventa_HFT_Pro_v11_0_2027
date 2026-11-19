import time
from typing import Any, Dict, Optional


class MomentumEngine:
    """Momentum engine for hybrid decision workflow."""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self.enabled = bool(self.config.get('momentum_engine_enabled', True))
        self.weight = float(self.config.get('momentum_weight', 1.0))
        self.rsi_period = int(self.config.get('momentum_rsi_period', 14))
        self.roc_period = int(self.config.get('momentum_roc_period', 12))
        self.min_strength = float(self.config.get('momentum_min_strength', 0.12))
        self.min_confidence = float(self.config.get('momentum_min_confidence', 0.5))
        self.timeframe = str(self.config.get('momentum_timeframe', 'M5'))

    def analyze(self, market_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        now = time.time()
        if not market_data:
            return {
                'engine_name': 'Momentum Engine',
                'enabled': self.enabled,
                'status': 'DATA_INVALID',
                'signal': 'HOLD',
                'confidence': 0.0,
                'weight': self.weight,
                'timestamp': now,
                'reason': 'Momentum engine received no market data.',
                'market_regime': 'INVALID DATA',
                'relevant_features': ['rsi', 'roc'],
                'error_message': 'No market data',
            }

        rsi = float(market_data.get('rsi', 50.0) or 50.0)
        roc = float(market_data.get('roc', 0.0) or 0.0)
        strength = abs(roc) + abs(rsi - 50.0) / 100.0
        if roc > self.min_strength and rsi > 50:
            signal = 'BUY'
            confidence = min(0.99, 0.5 + strength)
            reason = 'Momentum accelerating with bullish RSI and positive ROC.'
            regime = 'TRENDING'
        elif roc < -self.min_strength and rsi < 50:
            signal = 'SELL'
            confidence = min(0.99, 0.5 + strength)
            reason = 'Momentum accelerating with bearish RSI and negative ROC.'
            regime = 'TRENDING'
        else:
            signal = 'HOLD'
            confidence = 0.0
            reason = 'Momentum too weak for directional entry.'
            regime = 'RANGING'

        status = 'ACTIVE' if self.enabled else 'DISABLED'
        return {
            'engine_name': 'Momentum Engine',
            'enabled': self.enabled,
            'status': status,
            'signal': signal,
            'confidence': round(max(0.0, min(1.0, confidence)), 4),
            'weight': self.weight,
            'timestamp': now,
            'reason': reason,
            'market_regime': regime,
            'relevant_features': [self.timeframe, 'rsi', 'roc'],
            'error_message': '',
        }
