"""
Ensemble Voting Decision Engine for Aventa HFT Pro 2026
Combines rule-based logic, ML predictions, microstructure filters and
full hybrid 6-engine aggregation.
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
import importlib
import logging
import math
import time

logger = logging.getLogger(__name__)


DEFAULT_HYBRID_ENGINE_CLASSES = (
    ('TrendEngine', 'trend_engine'),
    ('MomentumEngine', 'momentum_engine'),
    ('ScalpingEngine', 'scalping_engine'),
    ('BreakoutEngine', 'breakout_engine'),
    ('MeanReversionEngine', 'mean_reversion_engine'),
    ('AIDaptiveEngine', 'ai_adaptive_engine'),
)


def build_hybrid_engine_registry(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Instantiate the six hybrid engines as a registry of ready-to-use analyzers."""
    engines: Dict[str, Any] = {}
    config = config or {}
    for class_name, module_name in DEFAULT_HYBRID_ENGINE_CLASSES:
        try:
            module = importlib.import_module(module_name)
            engine_cls = getattr(module, class_name)
            engines[class_name] = engine_cls(config)
        except Exception as exc:  # pragma: no cover - compatibility fallback
            logger.warning("Hybrid engine %s unavailable: %s", class_name, exc)
    return engines


def build_hybrid_signals(market_data: Optional[Dict[str, Any]] = None,
                        config: Optional[Dict[str, Any]] = None) -> List['EngineSignal']:
    """Evaluate the default six-engine set and return structured signals."""
    signals: List['EngineSignal'] = []
    registry = build_hybrid_engine_registry(config)
    for class_name, _ in DEFAULT_HYBRID_ENGINE_CLASSES:
        try:
            engine = registry.get(class_name)
            if engine is None:
                continue
            result = engine.analyze(market_data)
            signals.append(EngineSignal(
                engine_name=result.get('engine_name', class_name),
                enabled=bool(result.get('enabled', True)),
                status=str(result.get('status', 'ACTIVE')),
                signal=str(result.get('signal', 'HOLD')).upper(),
                confidence=float(result.get('confidence', 0.0) or 0.0),
                weight=float(result.get('weight', 1.0) or 1.0),
                timestamp=float(result.get('timestamp', time.time())),
                reason=str(result.get('reason', '')),
                market_regime=str(result.get('market_regime', 'UNCERTAIN')),
                relevant_features=result.get('relevant_features') or [],
                error_message=str(result.get('error_message', '')),
            ))
        except Exception as exc:  # pragma: no cover - compatibility fallback
            logger.warning("Could not build hybrid signal for %s: %s", class_name, exc)
    return signals


@dataclass
class VotingResult:
    """Result of ensemble voting decision"""
    final_decision: str  # 'BUY', 'SELL', 'HOLD'
    decision_score: float  # 0.0 to 1.0
    rule_vote: str  # 'BUY', 'SELL', 'HOLD'
    rule_weight: float
    ml_vote: Optional[str]  # 'BUY', 'SELL', None if not used
    ml_weight: float
    ml_confidence: float
    microstructure_state: str  # 'NORMAL', 'ANOMALY'
    reason: str
    timestamp: float


@dataclass
class EngineSignal:
    """Structured result from one trading engine."""
    engine_name: str
    enabled: bool = True
    status: str = 'ACTIVE'
    signal: str = 'HOLD'
    confidence: float = 0.0
    weight: float = 1.0
    timestamp: float = field(default_factory=time.time)
    reason: str = ''
    market_regime: str = 'UNCERTAIN'
    relevant_features: Optional[List[str]] = None
    error_message: str = ''


class HybridDecisionEngine:
    """Central hybrid voting engine for 6 trading engines."""

    def __init__(self, config: Optional[Dict] = None):
        self.config = config or {}
        self.enabled = bool(self.config.get('hybrid_engine_enabled', False))
        self.execution_mode = str(self.config.get('hybrid_execution_mode', 'LEGACY')).upper()
        self.min_active_engines = int(self.config.get('hybrid_min_active_engines', 3))
        self.min_valid_engines = int(self.config.get('hybrid_min_valid_engines', 2))
        self.min_decision_score = float(self.config.get('hybrid_min_decision_score', 0.55))
        self.min_directional_margin = float(self.config.get('hybrid_min_directional_margin', 0.1))
        self.conflict_threshold = float(self.config.get('hybrid_conflict_threshold', 0.25))
        self.max_signal_age_seconds = float(self.config.get('hybrid_max_signal_age_seconds', 60.0))
        self.analysis_timeout_ms = float(self.config.get('hybrid_analysis_timeout_ms', 500.0))
        self.require_valid_market_data = bool(self.config.get('hybrid_require_valid_market_data', True))
        self.simulation_only = bool(self.config.get('hybrid_simulation_only', False))
        self.last_decision = None

    @staticmethod
    def _normalise_signal(value: Any) -> str:
        if value is None:
            return 'HOLD'
        direction = str(value).upper().strip()
        if direction in {'BUY', 'LONG'}:
            return 'BUY'
        if direction in {'SELL', 'SHORT'}:
            return 'SELL'
        return 'HOLD'

    @staticmethod
    def _finite(value: float, default: float = 0.0) -> float:
        try:
            result = float(value)
        except (TypeError, ValueError):
            return default
        if not math.isfinite(result):
            return default
        return result

    def available_engines(self) -> Dict[str, Any]:
        """Return configurable hybrid engine instances for the current project."""
        return build_hybrid_engine_registry(self.config)

    def analyze_market(self, market_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Convenience wrapper to evaluate the default six-engine hybrid stack."""
        signals = build_hybrid_signals(market_data=market_data, config=self.config)
        if not signals:
            return {
                'final_decision': 'HOLD',
                'decision_score': 0.0,
                'direction': 'HOLD',
                'valid_engines': 0,
                'active_engines': 0,
                'buy_score': 0.0,
                'sell_score': 0.0,
                'conflict_score': 1.0,
                'status': 'BLOCKED',
                'reason': 'No hybrid engine data available.',
                'timestamp': time.time(),
                'error_messages': ['Hybrid engine registry empty'],
                'engine_breakdown': [],
            }
        return self.evaluate(signals)

    def evaluate(self, engine_signals: List[EngineSignal]) -> Dict[str, Any]:
        """Weighted vote across all engine outputs."""
        now = time.time()
        active = []
        valid = []
        errors = []

        for signal in engine_signals or []:
            if not isinstance(signal, EngineSignal):
                continue
            if signal.enabled is False:
                active.append({"name": signal.engine_name, "status": "DISABLED"})
                continue
            if signal.status in {'ERROR', 'MODEL_UNAVAILABLE', 'DATA_INVALID'}:
                errors.append(f"{signal.engine_name}: {signal.error_message or signal.status}")
                continue
            if signal.status not in {'ACTIVE', 'HOLD', 'WARMING_UP'}:
                errors.append(f"{signal.engine_name}: {signal.status}")
                continue
            age = now - float(signal.timestamp)
            if age > self.max_signal_age_seconds:
                errors.append(f"{signal.engine_name}: signal expired ({age:.1f}s)")
                continue
            if signal.confidence < 0 or signal.confidence > 1:
                errors.append(f"{signal.engine_name}: invalid confidence {signal.confidence}")
                continue
            valid.append(signal)
            active.append({"name": signal.engine_name, "status": signal.status})

        active_count = len(active)
        valid_count = len(valid)
        if active_count < self.min_active_engines or valid_count < self.min_valid_engines:
            result = {
                'final_decision': 'HOLD',
                'decision_score': 0.0,
                'direction': 'HOLD',
                'valid_engines': valid_count,
                'active_engines': active_count,
                'buy_score': 0.0,
                'sell_score': 0.0,
                'conflict_score': 1.0,
                'status': 'BLOCKED',
                'reason': 'Insufficient valid engine signals for hybrid decision',
                'timestamp': now,
                'error_messages': errors,
                'engine_breakdown': [],
            }
            self.last_decision = result
            return result

        buy_score = 0.0
        sell_score = 0.0
        hold_score = 0.0
        breakdown = []
        buy_votes = 0
        sell_votes = 0
        hold_votes = 0
        conflicting = 0

        for signal in valid:
            direction = self._normalise_signal(signal.signal)
            weight = self._finite(signal.weight, 1.0)
            confidence = self._finite(signal.confidence, 0.0)
            if direction == 'BUY':
                contribution = weight * confidence
                buy_score += contribution
                buy_votes += 1
                breakdown.append({'engine': signal.engine_name, 'direction': 'BUY', 'score': contribution})
            elif direction == 'SELL':
                contribution = weight * confidence
                sell_score += contribution
                sell_votes += 1
                breakdown.append({'engine': signal.engine_name, 'direction': 'SELL', 'score': contribution})
            else:
                hold_score += weight * max(0.0, confidence)
                hold_votes += 1
                breakdown.append({'engine': signal.engine_name, 'direction': 'HOLD', 'score': weight * confidence})

            if direction in {'BUY', 'SELL'} and signal.market_regime in {'TRENDING', 'RANGING', 'HIGH VOLATILITY', 'LOW VOLATILITY'}:
                continue

        total_signal_score = buy_score + sell_score + hold_score
        if total_signal_score <= 0:
            direction = 'HOLD'
            decision_score = 0.0
            conflict_score = 1.0
            reason = 'No valid directional engine score available.'
            status = 'BLOCKED'
        else:
            directional_margin = abs(buy_score - sell_score) / total_signal_score
            conflict_score = 1.0 - directional_margin
            decision_score = max(buy_score, sell_score) / total_signal_score
            if buy_score > sell_score and buy_score >= sell_score + self.min_directional_margin:
                direction = 'BUY'
                reason = 'Hybrid voting favored BUY direction.'
                status = 'ACTIVE'
            elif sell_score > buy_score and sell_score >= buy_score + self.min_directional_margin:
                direction = 'SELL'
                reason = 'Hybrid voting favored SELL direction.'
                status = 'ACTIVE'
            else:
                direction = 'HOLD'
                reason = 'Directional margin does not satisfy hybrid threshold.'
                status = 'BLOCKED'

            if conflict_score > self.conflict_threshold:
                direction = 'HOLD'
                status = 'BLOCKED'
                reason = 'Signal conflict exceeds hybrid conflict threshold.'

            if decision_score < self.min_decision_score:
                direction = 'HOLD'
                status = 'BLOCKED'
                reason = 'Decision score below minimum hybrid threshold.'

            if self.require_valid_market_data and not any(
                signal.market_regime in {'TRENDING', 'RANGING', 'HIGH VOLATILITY', 'LOW VOLATILITY'}
                for signal in valid
            ):
                direction = 'HOLD'
                status = 'BLOCKED'
                reason = 'Market regime data invalid or missing.'

        result = {
            'final_decision': direction,
            'decision_score': round(float(decision_score if direction != 'HOLD' else 0.0), 4),
            'direction': direction,
            'valid_engines': valid_count,
            'active_engines': active_count,
            'buy_score': round(buy_score, 4),
            'sell_score': round(sell_score, 4),
            'conflict_score': round(float(conflict_score if 'conflict_score' in locals() else 1.0), 4),
            'status': status,
            'reason': reason,
            'timestamp': now,
            'error_messages': errors,
            'engine_breakdown': breakdown,
        }
        self.last_decision = result
        return result


class EnsembleDecisionEngine:
    """Ensemble voting system combining multiple decision sources"""

    def __init__(self, config: Dict):
        self.config = config
        self.enabled = config.get('ensemble_decision_enabled', False)

        # Voting weights
        self.rule_weight = config.get('ensemble_rule_weight', 1.0)
        self.ml_weight = config.get('ensemble_ml_weight', 1.2)

        # Thresholds
        self.min_decision_score = config.get('ensemble_min_decision_score', 0.6)
        self.ml_confidence_threshold = config.get('ensemble_ml_confidence_threshold', 0.6)

        logger.info(f"🎯 Ensemble Decision Engine initialized: enabled={self.enabled}")
        if self.enabled:
            logger.info(f"   Weights: rule={self.rule_weight}, ml={self.ml_weight}")
            logger.info(f"   Thresholds: min_score={self.min_decision_score}, ml_conf={self.ml_confidence_threshold}")

    def make_decision(self,
                     rule_signal: str,
                     ml_signal: Optional[str] = None,
                     ml_confidence: float = 0.0,
                     microstructure_state: str = 'NORMAL'
                     ) -> VotingResult:
        """Backward-compatible ensemble vote used by the legacy app."""
        if microstructure_state == 'ANOMALY':
            return VotingResult(
                final_decision='HOLD',
                decision_score=0.0,
                rule_vote=rule_signal,
                rule_weight=self.rule_weight,
                ml_vote=ml_signal,
                ml_weight=self.ml_weight,
                ml_confidence=ml_confidence,
                microstructure_state=microstructure_state,
                reason="Microstructure anomaly detected - forced HOLD",
                timestamp=time.time()
            )

        buy_score = 0.0
        sell_score = 0.0
        hold_score = 0.0
        reasons = []

        rule_vote_score = self.rule_weight
        if rule_signal == 'BUY':
            buy_score += rule_vote_score
            reasons.append(f"Rule: BUY (+{rule_vote_score:.1f})")
        elif rule_signal == 'SELL':
            sell_score += rule_vote_score
            reasons.append(f"Rule: SELL (+{rule_vote_score:.1f})")
        else:
            hold_score += rule_vote_score * 0.5
            reasons.append(f"Rule: HOLD (+{rule_vote_score * 0.5:.1f})")

        ml_vote = None
        if ml_signal and ml_confidence >= self.ml_confidence_threshold:
            ml_vote_score = self.ml_weight * ml_confidence
            ml_vote = ml_signal

            if ml_signal == 'BUY':
                buy_score += ml_vote_score
                reasons.append(f"ML: BUY (+{ml_vote_score:.2f}, conf={ml_confidence:.2f})")
            elif ml_signal == 'SELL':
                sell_score += ml_vote_score
                reasons.append(f"ML: SELL (+{ml_vote_score:.2f}, conf={ml_confidence:.2f})")
        elif ml_signal:
            reasons.append(f"ML: {ml_signal} rejected (conf={ml_confidence:.2f} < {self.ml_confidence_threshold})")
        else:
            reasons.append("ML: Not available")

        max_score = max(buy_score, sell_score, hold_score)
        total_score = buy_score + sell_score + hold_score

        if total_score == 0:
            final_decision = 'HOLD'
            decision_score = 0.0
        else:
            decision_score = max_score / total_score

            if decision_score >= self.min_decision_score:
                if max_score == buy_score:
                    final_decision = 'BUY'
                elif max_score == sell_score:
                    final_decision = 'SELL'
                else:
                    final_decision = 'HOLD'
            else:
                final_decision = 'HOLD'
                reasons.append(f"Decision score {decision_score:.2f} < threshold {self.min_decision_score}")

        reason = f"Final: {final_decision} (score: {decision_score:.2f}) | " + " | ".join(reasons)

        return VotingResult(
            final_decision=final_decision,
            decision_score=decision_score,
            rule_vote=rule_signal,
            rule_weight=self.rule_weight,
            ml_vote=ml_vote,
            ml_weight=self.ml_weight,
            ml_confidence=ml_confidence,
            microstructure_state=microstructure_state,
            reason=reason,
            timestamp=time.time()
        )

    def get_voting_breakdown(self, result: VotingResult) -> Dict:
        """Get detailed voting breakdown for logging/analysis"""
        return {
            'timestamp': result.timestamp,
            'final_decision': result.final_decision,
            'decision_score': result.decision_score,
            'rule_vote': result.rule_vote,
            'rule_weight': result.rule_weight,
            'ml_vote': result.ml_vote,
            'ml_weight': result.ml_weight,
            'ml_confidence': result.ml_confidence,
            'microstructure_state': result.microstructure_state,
            'reason': result.reason,
            'ensemble_enabled': self.enabled
        }
