import time
from typing import Any, Dict, Optional


class MeanReversionEngine:
    """Mean reversion engine using z-score and band logic."""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self.enabled = bool(self.config.get('mean_reversion_engine_enabled', True))
        self.weight = float(self.config.get('mean_reversion_weight', 1.0))
        self.period = int(self.config.get('mean_reversion_period', 20))
        self.zscore = float(self.config.get('mean_reversion_zscore_threshold', 2.0))
        self.atr_filter = float(self.config.get('mean_reversion_atr_filter', 1.0))
        self.min_confidence = float(self.config.get('mean_reversion_min_confidence', 0.55))
        self.timeframe = str(self.config.get('mean_reversion_timeframe', 'M15'))

    def analyze(self, market_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        now = time.time()
        if not market_data:
            return {
                'engine_name': 'Mean Reversion Engine',
                'enabled': self.enabled,
                'status': 'DATA_INVALID',
                'signal': 'HOLD',
                'confidence': 0.0,
                'weight': self.weight,
                'timestamp': now,
                'reason': 'Mean reversion engine received no market data.',
                'market_regime': 'INVALID DATA',
                'relevant_features': ['zscore', 'bollinger'],
                'error_message': 'No market data',
            }

        price = float(market_data.get('price', 0.0) or 0.0)
        mean_price = float(market_data.get('mean_price', price) or price)
        upper_band = float(market_data.get('upper_band', price) or price)
        lower_band = float(market_data.get('lower_band', price) or price)
        atr = float(market_data.get('atr', 0.0) or 0.0)
        zscore = abs(price - mean_price) / max(1e-6, abs(upper_band - lower_band) / 2.0)

        if price < lower_band and zscore >= self.zscore and atr <= self.atr_filter:
            signal = 'BUY'
            confidence = min(0.99, 0.55 + zscore / 3.0)
            reason = 'Price is stretched below mean with a valid mean-reversion opportunity.'
            regime = 'RANGING'
        elif price > upper_band and zscore >= self.zscore and atr <= self.atr_filter:
            signal = 'SELL'
            confidence = min(0.99, 0.55 + zscore / 3.0)
            reason = 'Price is stretched above mean with a valid mean-reversion opportunity.'
            regime = 'RANGING'
        else:
            signal = 'HOLD'
            confidence = 0.0
            reason = 'Price remains near its mean; no reversion trigger.'
            regime = 'TRENDING'

        status = 'ACTIVE' if self.enabled else 'DISABLED'
        return {
            'engine_name': 'Mean Reversion Engine',
            'enabled': self.enabled,
            'status': status,
            'signal': signal,
            'confidence': round(max(0.0, min(1.0, confidence)), 4),
            'weight': self.weight,
            'timestamp': now,
            'reason': reason,
            'market_regime': regime,
            'relevant_features': [self.timeframe, 'zscore', 'upper_band', 'lower_band', 'atr'],
            'error_message': '',
        }
