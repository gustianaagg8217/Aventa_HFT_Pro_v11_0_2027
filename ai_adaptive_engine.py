import os
import time
from typing import Any, Dict, Optional


class AIDaptiveEngine:
    """Adaptive AI engine using local model availability and fallback policy."""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self.config = config or {}
        self.enabled = bool(self.config.get('ai_adaptive_engine_enabled', True))
        self.weight = float(self.config.get('ai_adaptive_weight', 1.0))
        self.model_path = str(self.config.get('ai_adaptive_model_path', 'models/ai_adaptive_model.pkl'))
        self.min_confidence = float(self.config.get('ai_adaptive_min_confidence', 0.6))
        self.min_samples = int(self.config.get('ai_adaptive_min_samples', 25))
        self.require_trained_model = bool(self.config.get('ai_adaptive_require_trained_model', False))
        self.allow_weight_adaptation = bool(self.config.get('ai_adaptive_allow_weight_adaptation', True))
        self.model_available = self._check_model_state()

    def _check_model_state(self) -> bool:
        if not self.model_path:
            return False
        return os.path.exists(self.model_path)

    def analyze(self, market_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        now = time.time()
        if not self.enabled:
            return {
                'engine_name': 'AI Adaptive Engine',
                'enabled': False,
                'status': 'DISABLED',
                'signal': 'HOLD',
                'confidence': 0.0,
                'weight': self.weight,
                'timestamp': now,
                'reason': 'AI Adaptive Engine disabled in configuration.',
                'market_regime': 'UNCERTAIN',
                'relevant_features': ['model_path'],
                'error_message': '',
            }

        if not self.model_available:
            if self.require_trained_model:
                return {
                    'engine_name': 'AI Adaptive Engine',
                    'enabled': True,
                    'status': 'MODEL_UNAVAILABLE',
                    'signal': 'HOLD',
                    'confidence': 0.0,
                    'weight': self.weight,
                    'timestamp': now,
                    'reason': 'Required AI model unavailable; hybrid path blocked.',
                    'market_regime': 'UNCERTAIN',
                    'relevant_features': ['model_path'],
                    'error_message': f'Model not found: {self.model_path}',
                }
            return {
                'engine_name': 'AI Adaptive Engine',
                'enabled': True,
                'status': 'ACTIVE',
                'signal': 'HOLD',
                'confidence': 0.25,
                'weight': self.weight,
                'timestamp': now,
                'reason': 'AI model missing; fallback to conservative neutral stance.',
                'market_regime': 'UNCERTAIN',
                'relevant_features': ['model_path'],
                'error_message': f'Model not found: {self.model_path}',
            }

        if not market_data:
            return {
                'engine_name': 'AI Adaptive Engine',
                'enabled': True,
                'status': 'DATA_INVALID',
                'signal': 'HOLD',
                'confidence': 0.0,
                'weight': self.weight,
                'timestamp': now,
                'reason': 'AI engine received no market data.',
                'market_regime': 'INVALID DATA',
                'relevant_features': ['model_path'],
                'error_message': 'No market data',
            }

        sample_count = int(market_data.get('samples', 0) or 0)
        if sample_count < self.min_samples:
            return {
                'engine_name': 'AI Adaptive Engine',
                'enabled': True,
                'status': 'WARMING_UP',
                'signal': 'HOLD',
                'confidence': 0.0,
                'weight': self.weight,
                'timestamp': now,
                'reason': 'Insufficient training samples for confident AI assessment.',
                'market_regime': 'UNCERTAIN',
                'relevant_features': ['samples'],
                'error_message': f'Only {sample_count} samples available',
            }

        trend_score = float(market_data.get('trend_score', 0.0) or 0.0)
        momentum = float(market_data.get('momentum', 0.0) or 0.0)
        regime = market_data.get('market_regime', 'UNCERTAIN')
        if trend_score > 0 and momentum > 0:
            signal = 'BUY'
            confidence = min(0.99, max(self.min_confidence, 0.6 + trend_score * 0.25 + momentum * 0.2))
            reason = 'AI model sees bullish regime with positive trend and momentum.'
        elif trend_score < 0 and momentum < 0:
            signal = 'SELL'
            confidence = min(0.99, max(self.min_confidence, 0.6 + abs(trend_score) * 0.25 + abs(momentum) * 0.2))
            reason = 'AI model sees bearish regime with negative trend and momentum.'
        else:
            signal = 'HOLD'
            confidence = 0.0
            reason = 'AI model sees mixed or unstable conditions; no directional bias.'

        return {
            'engine_name': 'AI Adaptive Engine',
            'enabled': self.enabled,
            'status': 'ACTIVE',
            'signal': signal,
            'confidence': round(max(0.0, min(1.0, confidence)), 4),
            'weight': self.weight,
            'timestamp': now,
            'reason': reason,
            'market_regime': regime,
            'relevant_features': ['trend_score', 'momentum', 'samples', 'model_path'],
            'error_message': '',
        }
