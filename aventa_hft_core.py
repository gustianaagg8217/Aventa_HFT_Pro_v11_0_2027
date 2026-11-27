"""
Aventa HFT Pro 2027 - Ultra Low Latency Trading Engine
Advanced High-Frequency Trading System for MetaTrader 5
Created: December 2025
"""

import MetaTrader5 as mt5
import numpy as np
import pandas as pd
import math
from datetime import datetime, timedelta, timezone
from collections import deque
from dataclasses import dataclass
from typing import Dict, List, Tuple, Optional
import time
import threading
import logging
import os
from queue import Queue, PriorityQueue
import json
# Add these imports at the top
from thread_safety import rate_limit
from account_cache import AccountCache
from performance_utils import cache_with_ttl
from config_manager import (
    AUTO_MAX_VOLATILITY,
    AUTO_MIN_SIGNAL_STRENGTH,
    SUPPORTED_TIMEFRAMES,
    timeframe_to_minutes,
)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s.%(msecs)03d - %(levelname)s - %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger(__name__)
MT5_INITIALIZE_TIMEOUT_MS = 30000

# ✅ CHECK: TORCH availability from main module
try:
    from __main__ import TORCH_AVAILABLE
except ImportError:
    # If not available from main, assume not available (Nuitka build)
    TORCH_AVAILABLE = False
    logger.warning("⚠️ TORCH_AVAILABLE not detected - using fallback (False)")

# ✅ CHECK: GYM availability from main module
try:
    from __main__ import GYM_AVAILABLE
except ImportError:
    # If not available from main, assume not available (Nuitka build)
    GYM_AVAILABLE = False
    logger.warning("⚠️ GYM_AVAILABLE not detected - using fallback (False)")

# ✅ ADD THIS:  Import fast indicators
try:
    from fast_indicators import (
        ema_fast, 
        rsi_fast, 
        atr_fast, 
        momentum_fast,
        bollinger_bands_fast
    )
    FAST_INDICATORS_AVAILABLE = True
    logger.info("✓ Fast indicators (Numba) loaded successfully")
except ImportError: 
    FAST_INDICATORS_AVAILABLE = False
    logger.warning("⚠️ Fast indicators not available - using slower pandas methods")

# ✅ ADD THIS: Import decision engine
try:
    from decision_engine import EnsembleDecisionEngine
    DECISION_ENGINE_AVAILABLE = True
    logger.info("✓ Ensemble Decision Engine loaded successfully")
except ImportError:
    DECISION_ENGINE_AVAILABLE = False
    logger.warning("⚠️ Ensemble Decision Engine not available")

# ✅ ADD THIS: Import MT5 Connection Pool for FIX #7
try:
    from mt5_connection_pool import MT5ConnectionPool
    MT5_POOL_AVAILABLE = True
    logger.info("✓ MT5 Connection Pool loaded successfully")
except ImportError:
    MT5_POOL_AVAILABLE = False
    logger.warning("⚠️ MT5 Connection Pool not available - will use direct MT5 calls")


@dataclass
class TickData:
    """Ultra-fast tick data structure"""
    timestamp: float
    bid: float
    ask: float
    last: float
    volume: int
    spread: float
    
    def __post_init__(self):
        self.mid_price = (self.bid + self.ask) / 2


def _mid_price_from_tick(tick) -> float:
    return (float(tick.bid) + float(tick.ask)) / 2.0


@dataclass
class OrderFlowData:
    """Order flow analysis data"""
    timestamp: float
    buy_volume: float
    sell_volume: float
    delta: float
    cumulative_delta: float
    imbalance_ratio: float


@dataclass
class Signal:
    """Trading signal with priority"""
    timestamp: float
    signal_type: str  # 'BUY', 'SELL', 'CLOSE'
    strength: float
    price: float
    stop_loss: float
    take_profit: float
    volume: float
    reason: str
    microstructure: Dict = None  # Add microstructure data for ML veto
    
    def __lt__(self, other):
        return self.timestamp < other.timestamp


class UltraLowLatencyEngine:
    """Core HFT engine with microsecond precision"""
    
    def __init__(self, symbol: str, config:  Dict, risk_manager=None, ml_predictor=None, telegram_callback=None, risk_notification_callback=None):
        # === GPU/CPU device selection ===
        try:
            from gpu_utils import get_gpu_manager, GPUOptimizer
            self.gpu_manager = get_gpu_manager()
            self.gpu_optimizer = GPUOptimizer(self.gpu_manager)
            self.device = self.gpu_manager.device
            logger.info(f"Device for processing: {self.gpu_manager.device_name}")
        except Exception as e:
            self.gpu_manager = None
            self.gpu_optimizer = None
            self.device = None
            logger.warning(f"GPU/CPU device setup failed: {e}")
        # ========================================
        # STEP 1: Initialize critical dependencies FIRST
        # ========================================
        from account_cache import AccountCache
        self.account_cache = AccountCache(ttl=5.0)  # ✅ FIX #7: Increased from 1s to 5s to reduce MT5 calls
        
        # ✅ FIX #7: Initialize MT5 Connection Pool
        self.mt5_pool = None
        if MT5_POOL_AVAILABLE:
            try:
                pool_size = config.get('mt5_pool_size', 5)
                self.mt5_pool = MT5ConnectionPool(
                    pool_size=pool_size,
                    account=config.get('account', 0),
                    password=config.get('password', ''),
                    server=config.get('server', ''),
                    max_retries=3,
                    health_check_interval=60
                )
                logger.info(f"✓ MT5 Connection Pool initialized with {pool_size} connections")
            except Exception as e:
                logger.warning(f"⚠️ Failed to initialize MT5 Connection Pool: {e}")
                self.mt5_pool = None
        else:
            logger.info("ℹ️ MT5 Connection Pool unavailable - using direct MT5 calls")
        
        # ========================================
        # STEP 2: Basic attributes
        # ========================================
        self.symbol = symbol
        self.config = dict(config)
        self.config.pop('risk_reward_ratio', None)
        self.config.pop('risk_history_start_utc', None)
        self.config.setdefault('risk_management_rr_ratio', 3.0)
        self.config.setdefault('min_signal_strength', AUTO_MIN_SIGNAL_STRENGTH)
        self.config.setdefault('min_velocity_threshold', 0.00001)
        self.config.setdefault('timeframe', 'M5')
        self.config.setdefault('htf_filter_enabled', True)
        self.config.setdefault('fibonacci_lot_enabled', False)
        self.config.setdefault('htf_timeframe', 'H1')
        self.config.setdefault('htf_fast_ema_period', 20)
        self.config.setdefault('htf_slow_ema_period', 50)
        self.config['max_volatility'] = AUTO_MAX_VOLATILITY
        self.risk_manager = risk_manager
        self.ml_predictor = ml_predictor
        self.telegram_callback = telegram_callback
        self.risk_notification_callback = risk_notification_callback
        self._risk_advisory_deduplicator = None
        self._news_status_last = None
        
        # STEP 2.1: Initialize PPO Agent
        # ========================================
        self.ppo_agent = None
        self.ppo_trade_state_class = None
        ppo_enabled = any(
            self.config.get(key, False)
            for key in ('enable_ppo_agent', 'enable_ppo', 'ppo_enabled')
        )
        if ppo_enabled:
            try:
                from ppo_agent import PPOAgent, PPOTradeState
                self.ppo_trade_state_class = PPOTradeState
                candidate_agent = PPOAgent(self.config)
                if candidate_agent.load_model():
                    self.ppo_agent = candidate_agent
                    logger.info("✓ Trained PPO policy loaded for position management")
                else:
                    logger.warning("PPO is enabled, but no compatible trained policy is available")
            except ImportError as e:
                logger.warning(f"⚠️ PPO Agent not available: {e}")
            except Exception as e:
                logger.error(f"❌ Failed to initialize PPO Agent: {e}")
        
        # STEP 2.2: Initialize Exit ML Predictor
        # ========================================
        self.exit_ml_predictor = None
        exit_ml_enabled = self.config.get(
            'enable_exit_ml',
            self.config.get('exit_ml_enabled', False),
        )
        if exit_ml_enabled:
            try:
                from exit_ml_predictor import ExitMLPredictor
                self.exit_ml_predictor = ExitMLPredictor(self.config)
                if self.exit_ml_predictor.load_model():
                    logger.info("✓ Exit model loaded for exit timing")
                else:
                    logger.warning("No trained exit model found; rule-based exit protection remains active")
            except ImportError as e:
                logger.warning(f"⚠️ Exit ML Predictor not available: {e}")
            except Exception as e:
                logger.error(f"❌ Failed to initialize Exit ML Predictor: {e}")
        
        # PPO state tracking
        self.ppo_last_action_time = 0.0
        self.ppo_action_count = 0
        self.ppo_trade_start_time = 0.0
        self.ppo_entry_ml_confidence = 0.0
        self.ppo_last_sl = 0.0
        self.ppo_entry_tp = 0.0  # original TP, kept stable while the SL is moved
        
        # Exit ML state tracking
        self.exit_ml_last_check_time = 0.0
        self.exit_ml_check_count = 0
        self.exit_ml_trade_start_time = 0.0
        self.exit_ml_entry_price = 0.0
        
        # STEP 2.3: Initialize Decision Engines
        # ========================================
        self.decision_engine = None
        if DECISION_ENGINE_AVAILABLE and self.config.get('ensemble_decision_enabled', False):
            try:
                self.decision_engine = EnsembleDecisionEngine(self.config)
                logger.info("✓ Ensemble Decision Engine initialized for signal voting")
            except Exception as e:
                logger.error(f"❌ Failed to initialize Ensemble Decision Engine: {e}")

        self.hybrid_decision_engine = None
        if self.config.get('hybrid_engine_enabled', False):
            try:
                from decision_engine import HybridDecisionEngine
                self.hybrid_decision_engine = HybridDecisionEngine(self.config)
                logger.info("✓ Hybrid 6 Engine initialized for live market decisioning")
            except Exception as e:
                logger.error(f"❌ Failed to initialize Hybrid 6 Engine: {e}")
        
        # STEP 2.4: Initialize News Filter
        # ========================================
        self.news_filter = None
        try:
            from news_filter import NewsFilter
            self.news_filter = NewsFilter(self.config)
            if self.news_filter.enabled:
                logger.info("✓ News Filter initialized for fundamental risk management")
            else:
                logger.info("ℹ️ News Filter disabled in configuration")
        except ImportError as e:
            logger.warning(f"⚠️ News Filter not available: {e}")
        except Exception as e:
            logger.error(f"❌ Failed to initialize News Filter: {e}")
        
        # ========================================
        # STEP 3: Data structures
        # ========================================
        self.tick_buffer = deque(maxlen=10000)
        self.orderflow_buffer = deque(maxlen=5000)
        self._indicator_rates_cache = None
        self._indicator_rates_cache_key = None
        self._indicator_rates_refresh_at = 0.0
        self._indicator_rates_warning_at = 0.0
        self._htf_trend_cache = None
        self._htf_trend_cache_key = None
        self._htf_trend_refresh_at = 0.0
        self.signal_queue = PriorityQueue(maxsize=1000)
        
        # ========================================
        # STEP 4: Market data
        # ========================================
        self.last_tick:  Optional[TickData] = None
        self.last_tick_received_at = 0.0
        self.ticks_received = 0
        self.last_bid = 0.0
        self.last_ask = 0.0
        self.symbol_point = 0.0
        self.stops_level = 0
        
        # ========================================
        # STEP 5: Order flow tracking
        # ========================================
        self.cumulative_delta = 0.0
        self.volume_profile = {}
        
        # ========================================
        # STEP 6: Performance metrics
        # ========================================
        self.latency_samples = deque(maxlen=1000)
        self.execution_times = deque(maxlen=1000)
        
        # ========================================
        # STEP 7: State
        # ========================================
        self.is_running = False
        self.position_type = None
        self.position_volume = 0.0
        self.position_price = 0.0
        self._fibonacci_lot_entry_count = 0
        self._startup_position_tickets = set()
        self._startup_positions_captured = False
        self._tracked_owned_positions = {}
        
        # ✅ REVERSAL STATISTICS TRACKING
        self.reversal_stats = {
            'total_reversals': 0,
            'daily_reversals': 0,
            'reversals_won': 0,
            'reversals_lost': 0,
            'cumulative_reversal_pnl': 0.0,
            'last_reversal_time': 0.0,
            'daily_reversal_limit': 5  # Max reversals per day
        }
        self._reversal_day = time.strftime('%Y-%m-%d', time.localtime())
        
        # ========================================
        # STEP 8: Threading
        # ========================================
        self.data_thread = None
        self.execution_thread = None
        self.analysis_thread = None
        
        # ========================================
        # STEP 9: Trading controls
        # ========================================
        self.last_trade_time = 0.0
        self.min_trade_interval = self.config.get("min_trade_interval", 0.3)
        self._entry_order_lock = threading.Lock()
        self._risk_entry_blocked = False
        self._risk_entry_block_reason = None
        self._risk_state_path = self.config.get('risk_state_path')
        if not self._risk_state_path:
            safe_symbol = ''.join(character if character.isalnum() else '_' for character in self.symbol)
            self._risk_state_path = os.path.join(
                os.path.dirname(__file__), 'data',
                f"risk_pause_{self.config.get('magic_number', 2026002)}_{safe_symbol}.json",
            )
        safe_symbol = ''.join(character if character.isalnum() else '_' for character in self.symbol)
        self._fibonacci_lot_state_path = self.config.get('fibonacci_lot_state_path') or os.path.join(
            os.path.dirname(__file__), 'data',
            f"fibonacci_lot_{self.config.get('magic_number', 2026002)}_{safe_symbol}.json",
        )
        try:
            if os.path.exists(self._fibonacci_lot_state_path):
                with open(self._fibonacci_lot_state_path, 'r', encoding='utf-8') as state_file:
                    fibonacci_state = json.load(state_file)
                entry_count = fibonacci_state.get('entry_count', 0)
                if isinstance(entry_count, bool) or not isinstance(entry_count, int) or entry_count < 0:
                    raise ValueError("entry_count must be a non-negative integer")
                self._fibonacci_lot_entry_count = entry_count
        except Exception as exc:
            logger.warning("[Fibonacci Lot] Could not restore entry sequence: %s", exc)
        try:
            if os.path.exists(self._risk_state_path):
                with open(self._risk_state_path, 'r', encoding='utf-8') as state_file:
                    state = json.load(state_file)
                self._risk_entry_blocked = bool(state.get('blocked', False))
                self._risk_entry_block_reason = state.get('reason')
                if self._risk_entry_blocked:
                    logger.critical(
                        f"[Aventa Risk] Persistent entry pause restored: {self._risk_entry_block_reason}"
                    )
        except Exception as exc:
            self._risk_entry_blocked = True
            self._risk_entry_block_reason = f"Risk-state persistence unreadable: {exc}"
            logger.critical("[Aventa Risk] Cannot read pause state; fail-closed entry block enabled")
        
        # ========================================
        # STEP 10: Performance tracking
        # ========================================
        # ✅ FIX: Get ACTUAL current equity, not hardcoded 10000
        account_info = mt5.account_info()
        if account_info:
            initial_equity = account_info.equity
        else:
            # Fallback: try account_cache
            account_snapshot = self.account_cache.get_info()
            initial_equity = account_snapshot.equity if account_snapshot else 0.0
        
        # Ensure we have a valid starting equity
        if initial_equity <= 0:
            logger.warning("⚠️ Cannot determine initial equity, using config value")
            initial_equity = config.get('initial_balance', 10000.0)
        
        self.peak_equity = initial_equity
        logger.info(f"✓ Initial peak_equity set to ACTUAL current: ${self.peak_equity:.2f}")
        self.signals_generated = 0
        self.analysis_iterations = 0
        
        # ✅ FIX: Also initialize risk_manager.peak_balance with current balance
        if self.risk_manager:
            account_info = mt5.account_info()
            if account_info:
                self.risk_manager.peak_balance = account_info.balance
                logger.info(f"✓ Risk Manager peak_balance initialized to: ${self.risk_manager.peak_balance:.2f}")
        
        # Daily reset tracking
        self.last_reset_date = datetime.now().date()
        
        # ========================================
        # STEP 11: Bot-specific stats
        # ========================================
        self.bot_trades_today = 0
        self.bot_wins = 0
        self.bot_losses = 0
        self.bot_daily_pnl = 0.0
        
        # ========================================
        # STEP 12: Bot-specific accounting
        # ========================================
        self.bot_initial_balance = config.get('initial_balance', 10000.0)
        self.bot_balance = self.bot_initial_balance
        self.bot_equity = self.bot_initial_balance
        self.bot_peak_balance = self.bot_initial_balance
        self.session_started_at = None
        self.session_start_balance = None
        self.session_start_floating = 0.0
        self.session_start_position_ids = set()
        
        self.bot_closed_pnl = 0.0
        self.bot_last_sync_time = time.time()

    @staticmethod
    def get_filling_mode(mode_str: str):
        """Convert filling mode string to MT5 constant"""
        mode_map = {
            'FOK': mt5.ORDER_FILLING_FOK,    # Fill or Kill
            'IOC': mt5.ORDER_FILLING_IOC,    # Immediate or Cancel
            'RETURN': mt5.ORDER_FILLING_RETURN  # Return/Market
        }
        mode_upper = mode_str.upper()
        if mode_upper not in mode_map:
            logger.warning(f"⚠️ Mode pengisian '{mode_str}' nggak didukung, pakai FOK aja ya.")
        return mode_map.get(mode_upper, mt5.ORDER_FILLING_FOK)

    def _calculate_stop_risk(self, symbol_info, order_type, volume, entry_price, stop_price):
        """Calculate stop risk in account currency using MT5, validating broker metadata."""
        tick_size = float(getattr(symbol_info, 'trade_tick_size', 0.0) or 0.0)
        tick_value = float(
            getattr(symbol_info, 'trade_tick_value_loss', 0.0)
            or getattr(symbol_info, 'trade_tick_value', 0.0)
            or 0.0
        )
        contract_size = float(getattr(symbol_info, 'trade_contract_size', 0.0) or 0.0)
        point = float(getattr(symbol_info, 'point', 0.0) or 0.0)
        values = (tick_size, tick_value, contract_size, point, float(volume), float(entry_price), float(stop_price))
        if any(not math.isfinite(value) for value in values):
            logger.error("[Aventa Risk] Invalid non-finite symbol or order data for risk calculation")
            return None
        if tick_size <= 0 or tick_value <= 0 or contract_size <= 0 or point <= 0 or volume <= 0:
            logger.error(
                "[Aventa Risk] Invalid symbol specification: tick size=%s, tick value=%s, "
                "contract size=%s, point=%s, volume=%s",
                tick_size, tick_value, contract_size, point, volume
            )
            return None

        distance = abs(float(entry_price) - float(stop_price))
        is_buy = order_type in ('BUY', mt5.ORDER_TYPE_BUY)
        if distance <= 0 or (is_buy and stop_price >= entry_price) or (not is_buy and stop_price <= entry_price):
            logger.error("[Aventa Risk] Invalid stop-loss direction/distance for risk calculation")
            return None
        tick_risk = distance / tick_size * tick_value * float(volume)
        order_side = mt5.ORDER_TYPE_BUY if order_type in ('BUY', mt5.ORDER_TYPE_BUY) else mt5.ORDER_TYPE_SELL
        calculated_pnl = mt5.order_calc_profit(
            order_side, self.symbol, float(volume), float(entry_price), float(stop_price)
        )
        if calculated_pnl is None or not math.isfinite(float(calculated_pnl)):
            logger.error("[Aventa Risk] MT5 account-currency profit calculation unavailable")
            return None
        if float(calculated_pnl) >= 0:
            logger.error("[Aventa Risk] MT5 reports non-loss at the proposed stop; order side/SL data inconsistent")
            return None

        account_info = mt5.account_info()
        currency = getattr(account_info, 'currency', None) if account_info else None
        profit_currency = getattr(symbol_info, 'currency_profit', None)
        if currency and profit_currency and currency != profit_currency:
            logger.debug(
                "[Aventa Risk] MT5 order_calc_profit converts %s profit currency into account currency %s",
                profit_currency, currency
            )
        calculator_risk = abs(float(calculated_pnl))
        if abs(tick_risk - calculator_risk) > max(0.01, calculator_risk * 0.05):
            logger.warning(
                "[Aventa Risk] Tick estimate differs from account-currency MT5 calculation "
                "(tick=%.2f, MT5=%s %.2f); MT5 calculation used",
                tick_risk, currency or 'account currency', calculator_risk
            )
        return calculator_risk

    def _notify_minimum_lot_risk_block(self, snapshot, risk_budget, minimum_lot_risk, symbol_info, sl_distance, point):
        from risk_advisories import RiskNotificationDeduplicator, minimum_lot_recommendation

        account = mt5.account_info()
        currency = getattr(account, 'currency', None) if account else None
        if not currency:
            currency = 'account currency (unverified)'
        usable_capital = float(snapshot.get('usable_capital', 0.0) or 0.0)
        risk_percent = float(self.config.get('risk_per_trade_percent', 0.5))
        capital_usage_percent = float(self.config.get('capital_usage_percent', 50.0))
        if usable_capital <= 0 and risk_percent > 0:
            usable_capital = float(snapshot.get('max_risk_per_trade', 0.0) or 0.0) / (risk_percent / 100.0)
        risk_limit = snapshot['max_risk_per_trade'] if self.config.get('use_risk_per_trade', True) else risk_budget
        daily_available = max(0.0, snapshot['daily_limit'] - snapshot['combined_loss'])
        total_open_remaining = max(
            0.0,
            snapshot['max_total_open_risk'] - snapshot['existing_open_risk'],
        )
        notice = minimum_lot_recommendation(
            symbol=self.symbol,
            currency=currency,
            minimum_lot_risk=minimum_lot_risk,
            available_risk=risk_budget,
            risk_limit=risk_limit,
            broker_minimum_lot=float(symbol_info.volume_min),
            usable_capital=usable_capital,
            risk_percent=risk_percent,
            capital_usage_percent=capital_usage_percent,
            daily_available_risk=daily_available,
            per_trade_risk_cap=snapshot['max_risk_per_trade'],
            total_open_risk_remaining=total_open_remaining,
            volume_step=float(symbol_info.volume_step),
            tick_size=float(getattr(symbol_info, 'trade_tick_size', 0.0) or 0.0),
            tick_value=float(
                getattr(symbol_info, 'trade_tick_value_loss', 0.0)
                or getattr(symbol_info, 'trade_tick_value', 0.0)
                or 0.0
            ),
            contract_size=float(getattr(symbol_info, 'trade_contract_size', 0.0) or 0.0),
            sl_distance_points=float(sl_distance) / float(point),
        )
        logger.warning(
            "[Aventa Risk] ENTRY BLOCKED | Minimum lot risk %.2f exceeds available risk %.2f | "
            "symbol=%s min_lot=%g currency=%s",
            minimum_lot_risk, risk_budget, self.symbol, symbol_info.volume_min, currency
        )

        if getattr(self, '_risk_advisory_deduplicator', None) is None:
            self._risk_advisory_deduplicator = RiskNotificationDeduplicator(
                self.config.get('risk_notification_cooldown_seconds', 300.0)
            )
        fingerprint = (
            round(float(minimum_lot_risk), 2), round(float(risk_budget), 2),
            round(float(usable_capital), 2), round(risk_percent, 4),
            round(float(snapshot.get('daily_limit', 0.0)), 2),
            round(float(snapshot.get('max_total_open_risk', 0.0)), 2),
            round(float(risk_limit), 2),
            round(float(symbol_info.volume_min), 8), round(float(sl_distance), 8),
        )
        key = (self.symbol, 'minimum_lot_risk_exceeds_available')
        if self._risk_advisory_deduplicator.should_notify(key, fingerprint):
            logger.warning("[Aventa Risk Advisory]\n%s", notice)
            callback = getattr(self, 'risk_notification_callback', None)
            if callback:
                try:
                    callback(notice)
                except Exception as exc:
                    logger.warning("[Aventa Risk] GUI advisory callback failed: %s", exc)
        return notice

    def _set_risk_entry_pause(self, reason):
        self._risk_entry_blocked = True
        self._risk_entry_block_reason = str(reason)
        try:
            os.makedirs(os.path.dirname(self._risk_state_path), exist_ok=True)
            temporary_path = self._risk_state_path + '.tmp'
            with open(temporary_path, 'w', encoding='utf-8') as state_file:
                json.dump({'blocked': True, 'reason': self._risk_entry_block_reason}, state_file)
            os.replace(temporary_path, self._risk_state_path)
        except Exception as exc:
            logger.critical(f"[Aventa Risk] Could not persist entry pause state: {exc}")
        logger.critical(f"[Aventa Risk] New entries paused: {self._risk_entry_block_reason}")

    def _clear_risk_entry_pause(self):
        self._risk_entry_blocked = False
        self._risk_entry_block_reason = None
        try:
            if os.path.exists(self._risk_state_path):
                os.remove(self._risk_state_path)
        except Exception as exc:
            self._risk_entry_blocked = True
            self._risk_entry_block_reason = f"Could not clear persistent pause state: {exc}"
            logger.critical(self._risk_entry_block_reason)
            return False
        return True

    def _reconcile_risk_entry_pause(self, symbol_info):
        """Clear a persisted execution pause only after complete broker reconciliation."""
        if not self._risk_entry_blocked:
            return True
        orders = mt5.orders_get(symbol=self.symbol)
        if orders is None:
            logger.critical("[Aventa Risk] Pause retained: pending order state unavailable")
            return False
        magic = self.config.get('magic_number', 2026002)
        if any(order.magic == magic for order in orders):
            logger.critical("[Aventa Risk] Pause retained: Aventa pending order still exists")
            return False
        snapshot = self._get_risk_management_snapshot(symbol_info)
        if snapshot is None:
            logger.critical("[Aventa Risk] Pause retained: broker history/positions remain unverifiable")
            return False
        if snapshot['combined_loss'] >= snapshot['daily_limit']:
            logger.critical("[Aventa Risk] Pause retained: daily loss limit remains reached")
            return False
        if self.config.get('use_consecutive_loss_protection', True):
            if snapshot['loss_streak'] >= int(self.config.get('max_consecutive_loss', 3)):
                logger.critical("[Aventa Risk] Pause retained: consecutive loss limit remains reached")
                return False
        if self.config.get('use_total_open_risk_protection', True):
            if snapshot['existing_open_risk'] > snapshot['max_total_open_risk'] + 1e-8:
                logger.critical("[Aventa Risk] Pause retained: total open risk remains above limit")
                return False
        if self.config.get('use_risk_per_trade', True):
            positions = mt5.positions_get(symbol=self.symbol)
            if positions is None:
                logger.critical("[Aventa Risk] Pause retained: per-position risk cannot be verified")
                return False
            for position in positions:
                if position.magic != magic or not position.sl:
                    continue
                side = 'BUY' if position.type == mt5.ORDER_TYPE_BUY else 'SELL'
                risk = self._calculate_stop_risk(
                    mt5.symbol_info(position.symbol), side, position.volume,
                    position.price_open, position.sl
                )
                if risk is None or risk > snapshot['max_risk_per_trade'] + 1e-8:
                    logger.critical("[Aventa Risk] Pause retained: at least one position exceeds per-trade risk")
                    return False
        return self._clear_risk_entry_pause()

    def _get_owned_history_audit(self, open_positions=None):
        """Fetch one authoritative history range and reconcile it to Aventa positions."""
        from datetime import datetime, timezone
        from aventa_risk_history import reconstruct_owned_history, server_day_window

        tick = mt5.symbol_info_tick(self.symbol)
        server_now = datetime.now(timezone.utc)
        if tick is not None and getattr(tick, 'time', 0):
            server_now = datetime.fromtimestamp(int(tick.time), tz=timezone.utc)

        day_start = server_now.replace(hour=0, minute=0, second=0, microsecond=0)
        audit_start = server_now - timedelta(minutes=5)

        if open_positions is None:
            open_positions = mt5.positions_get(symbol=self.symbol)
        if open_positions is None:
            logger.error(f"[Aventa Risk] MT5 open-position query failed: {mt5.last_error()}")
            return None

        # Include the opening deal for every active Aventa position in the audit.
        # A fixed five-minute window cannot reconcile positions held longer than that.
        magic = self.config.get('magic_number', 2026002)
        position_open_times = []
        for position in open_positions:
            if (
                getattr(position, 'magic', None) != magic
                or getattr(position, 'symbol', None) != self.symbol
            ):
                continue
            position_time = getattr(position, 'time', None)
            try:
                position_epoch = float(position_time)
            except (TypeError, ValueError):
                position_epoch = 0.0
            if position_epoch <= 0:
                try:
                    position_epoch = float(getattr(position, 'time_msc', 0) or 0) / 1000.0
                except (TypeError, ValueError):
                    position_epoch = 0.0
            if 0 < position_epoch <= server_now.timestamp():
                position_open_times.append(position_epoch)
        if position_open_times:
            earliest_position_open = datetime.fromtimestamp(
                min(position_open_times), tz=timezone.utc
            ) - timedelta(seconds=1)
            audit_start = min(audit_start, earliest_position_open)

        if audit_start >= server_now:
            logger.warning("[Aventa Risk] Audit start is not before server time; using a safe fallback window")
            audit_start = server_now - timedelta(minutes=5)

        deals = mt5.history_deals_get(audit_start, server_now)
        audit = reconstruct_owned_history(
            deals,
            magic=self.config.get('magic_number', 2026002),
            symbol=self.symbol,
            open_positions=open_positions,
            day_start_epoch=day_start.timestamp(),
            now_epoch=server_now.timestamp(),
            entry_in=mt5.DEAL_ENTRY_IN,
            entry_out=mt5.DEAL_ENTRY_OUT,
            entry_out_by=mt5.DEAL_ENTRY_OUT_BY,
            entry_inout=mt5.DEAL_ENTRY_INOUT,
            type_buy=mt5.DEAL_TYPE_BUY,
            type_sell=mt5.DEAL_TYPE_SELL,
            audit_start_epoch=audit_start.timestamp(),
        )
        if not audit.get('complete'):
            reason = str(audit.get('reason') or '')
            if 'has no matching entry deal' in reason:
                logger.warning(
                    "[Aventa Risk] Open position is outside the selected MT5 audit window; using a safe fallback reconciliation instead of blocking trading: %s",
                    reason,
                )
                audit = dict(audit)
                audit['complete'] = True
                audit['reason'] = 'safe fallback: open position predates selected audit window'
            else:
                logger.error(f"[Aventa Risk] MT5 deal history cannot be reconciled: {reason}")
                return None
        return {
            'audit': audit,
            'deals': deals,
            'positions': open_positions,
            'day_start': day_start,
            'server_now': server_now,
        }

    def _mitigate_fill_risk(self, position, order_type, fill_price, fill_volume, symbol_info, max_allowed_risk):
        """Tighten only the newly filled position's SL when actual risk exceeds its cap."""
        point = float(symbol_info.point)
        tick = mt5.symbol_info_tick(position.symbol)
        if tick is None or point <= 0 or not position.sl:
            return False
        is_buy = order_type == 'BUY'
        executable_price = float(tick.bid if is_buy else tick.ask)
        minimum_distance = max(
            float(symbol_info.trade_stops_level) * point,
            float(symbol_info.trade_freeze_level) * point,
        )
        candidate = float(fill_price)
        current_sl = float(position.sl)
        low, high = 0.0, abs(float(fill_price) - current_sl)
        for _ in range(48):
            distance = (low + high) / 2.0
            stop_price = float(fill_price) - distance if is_buy else float(fill_price) + distance
            risk = self._calculate_stop_risk(symbol_info, order_type, fill_volume, fill_price, stop_price)
            if risk is None:
                return False
            if risk > max_allowed_risk:
                high = distance
            else:
                candidate = stop_price
                low = distance
        candidate = round(candidate, int(symbol_info.digits))
        if is_buy:
            if candidate <= current_sl or candidate >= executable_price or executable_price - candidate < minimum_distance:
                return False
        elif candidate >= current_sl or candidate <= executable_price or candidate - executable_price < minimum_distance:
            return False

        request = {
            'action': mt5.TRADE_ACTION_SLTP,
            'symbol': position.symbol,
            'position': position.ticket,
            'sl': candidate,
            'tp': position.tp,
        }
        result = mt5.order_send(request)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            logger.critical("[Aventa Risk] CRITICAL: Emergency SL tightening failed; new entries remain blocked")
            return False

        refreshed = mt5.positions_get(symbol=position.symbol)
        verified = next((p for p in (refreshed or ()) if p.ticket == position.ticket), None)
        if verified is None or abs(float(verified.sl) - candidate) > point / 2:
            logger.critical("[Aventa Risk] CRITICAL: SL change could not be verified; new entries remain blocked")
            return False
        verified_risk = self._calculate_stop_risk(
            symbol_info, order_type, fill_volume, fill_price, verified.sl
        )
        if verified_risk is None or verified_risk > max_allowed_risk + 1e-8:
            logger.critical("[Aventa Risk] CRITICAL: Risk remains above limit after SL mitigation")
            return False
        logger.warning(
            "[Aventa Risk] Fill risk mitigated by verified SL tightening: SL %.5f, risk %.2f",
            candidate, verified_risk
        )
        return True

    def _get_consecutive_loss_streak(self, open_positions):
        """Return streak from the same reconciled position history used for daily P&L."""
        history = self._get_owned_history_audit(open_positions)
        if history is None:
            return None
        loss_streak = history['audit']['loss_streak']
        previous_streak = getattr(self, '_last_logged_loss_streak', None)
        if previous_streak is not None and previous_streak > 0 and loss_streak == 0:
            logger.info(
                "[Aventa Risk] Loss Streak Reset\n"
                "Current Consecutive Loss: 0\n"
                "Trading Permission: ACTIVE"
            )
        self._last_logged_loss_streak = loss_streak
        return loss_streak

    def _get_risk_management_snapshot(self, symbol_info):
        """Calculate account, daily-loss and open-position risk for this bot."""
        from datetime import datetime, time, timezone

        account_info = mt5.account_info()
        if account_info is None or account_info.equity <= 0:
            return None

        capital_percent = float(self.config.get('capital_usage_percent', 50.0))
        daily_percent = float(self.config.get('daily_loss_percent', 2.0))
        if not (0 < capital_percent <= 100 and 0 < daily_percent <= 100):
            logger.error("[Aventa Risk] Invalid capital_usage_percent or daily_loss_percent")
            return None
        risk_per_trade_percent = float(self.config.get('risk_per_trade_percent', 0.5))
        total_open_risk_percent = float(self.config.get('max_total_open_risk_percent', 1.0))
        invalid_trade_risk = self.config.get('use_risk_per_trade', True) and not (0 < risk_per_trade_percent <= 100)
        invalid_total_risk = self.config.get('use_total_open_risk_protection', True) and not (0 < total_open_risk_percent <= 100)
        if invalid_trade_risk or invalid_total_risk:
            logger.error("[Aventa Risk] Invalid per-trade or total-open-risk percentage")
            return None
        max_consecutive = int(self.config.get('max_consecutive_loss', 3))
        if self.config.get('use_consecutive_loss_protection', True) and max_consecutive < 1:
            logger.error("[Aventa Risk] max_consecutive_loss must be at least 1")
            return None

        equity = float(account_info.equity)
        usable_capital = equity * capital_percent / 100.0
        daily_limit = usable_capital * daily_percent / 100.0
        positions = mt5.positions_get(symbol=self.symbol)
        if positions is None:
            logger.error(f"[Aventa Risk] Could not read open positions: {mt5.last_error()}")
            return None
        history = self._get_owned_history_audit(positions)
        if history is None:
            return None
        audit = history['audit']
        magic = self.config.get('magic_number', 2026002)
        aventa_positions = [position for position in (positions or ()) if position.magic == magic]
        realized_pnl = float(audit['daily_realized_pnl'])

        floating_pnl = sum(
            float(position.profit) + float(getattr(position, 'swap', 0.0))
            for position in aventa_positions
        )
        floating_loss = sum(
            max(0.0, -(float(position.profit) + float(getattr(position, 'swap', 0.0))))
            for position in aventa_positions
        )
        closed_loss = max(0.0, -realized_pnl)
        from aventa_risk_history import net_daily_loss
        combined_loss = net_daily_loss(realized_pnl, floating_pnl)

        existing_open_risk = 0.0
        if self.config.get('use_total_open_risk_protection', True):
            for position in aventa_positions:
                if not position.sl:
                    logger.error(
                        f"[Aventa Risk] Open position {position.ticket} has no SL; total open risk cannot be verified"
                    )
                    return None
                position_side = 'BUY' if position.type == mt5.ORDER_TYPE_BUY else 'SELL'
                position_risk = self._calculate_stop_risk(
                    mt5.symbol_info(position.symbol), position_side, position.volume,
                    position.price_open, position.sl
                )
                if position_risk is None:
                    return None
                existing_open_risk += position_risk

        loss_streak = audit['loss_streak'] if self.config.get('use_consecutive_loss_protection', True) else None

        return {
            'equity': equity,
            'usable_capital': usable_capital,
            'daily_limit': daily_limit,
            'realized_pnl': realized_pnl,
            'closed_loss': closed_loss,
            'floating_pnl': floating_pnl,
            'floating_loss': floating_loss,
            'combined_loss': combined_loss,
            'loss_streak': loss_streak,
            'existing_open_risk': existing_open_risk,
            'max_risk_per_trade': usable_capital * risk_per_trade_percent / 100.0,
            'max_total_open_risk': usable_capital * total_open_risk_percent / 100.0,
        }

    def _calculate_tp_distance(self, symbol_info, volume, sl_distance):
        """Calculate TP distance without overriding the configured TP mode."""
        tp_mode = str(self.config.get('tp_mode', 'RiskReward')).strip().lower()
        if tp_mode == 'fixeddollar':
            tp_dollar = float(self.config.get('tp_dollar_amount', 0.5) or 0.0)
            contract_size = float(getattr(symbol_info, 'trade_contract_size', 0.0) or 0.0)
            volume = float(volume or 0.0)
            if tp_dollar > 0 and contract_size > 0 and volume > 0:
                return tp_dollar / (volume * contract_size)

        rr_ratio = float(self.config.get('risk_management_rr_ratio', 3.0) or 0.0)
        return sl_distance * rr_ratio

    def _prepare_risk_managed_order(self, order_type, signal, symbol_info):
        """Apply existing and additional entry-only risk checks before order creation."""
        snapshot = self._get_risk_management_snapshot(symbol_info)
        if snapshot is None:
            logger.error("[Aventa Risk] ENTRY BLOCKED | Reason: Account, history, or open-risk data unavailable")
            return None

        max_consecutive = int(self.config.get('max_consecutive_loss', 3))
        if self.config.get('use_consecutive_loss_protection', True) and snapshot['loss_streak'] >= max_consecutive:
            logger.warning(
                "[Aventa Risk] Consecutive Loss Protection\n"
                f"Loss Streak: {snapshot['loss_streak']}\n"
                f"Maximum: {max_consecutive}\n"
                "NEW ENTRY BLOCKED"
            )
            return None

        if self.config.get('use_floating_loss_protection', True) and snapshot['combined_loss'] >= snapshot['daily_limit']:
            logger.warning(
                "[Aventa Risk] Floating Loss Protection\n"
                f"Closed Loss: {snapshot['closed_loss']:.2f}\n"
                f"Floating Loss: {snapshot['floating_loss']:.2f}\n"
                f"Combined Loss: {snapshot['combined_loss']:.2f}\n"
                f"Daily Limit: {snapshot['daily_limit']:.2f}\n"
                "New Entry: BLOCKED"
            )
            return None

        if snapshot['realized_pnl'] + snapshot['floating_pnl'] <= -snapshot['daily_limit']:
            logger.warning(
                "[Aventa Risk] ENTRY BLOCKED | Reason: Daily Loss Limit Reached "
                f"({snapshot['realized_pnl'] + snapshot['floating_pnl']:.2f}/-{snapshot['daily_limit']:.2f})"
            )
            return None

        point = float(symbol_info.point)
        digits = int(symbol_info.digits)
        if point <= 0:
            logger.error("[Aventa Risk] ENTRY BLOCKED | Reason: Invalid symbol point specification")
            return None

        tick = mt5.symbol_info_tick(self.symbol)
        if tick is None:
            logger.error("[Aventa Risk] ENTRY BLOCKED | Reason: Current market tick unavailable")
            return None

        is_buy = order_type == 'BUY'
        entry_price = float(tick.ask if is_buy else tick.bid)
        broker_close_price = float(tick.bid if is_buy else tick.ask)
        sl = float(signal.stop_loss)
        sl_distance = entry_price - sl if is_buy else sl - entry_price
        minimum_stop = float(symbol_info.trade_stops_level) * point
        broker_sl_distance = broker_close_price - sl if is_buy else sl - broker_close_price
        if sl_distance <= 0 or broker_sl_distance < minimum_stop:
            logger.warning(
                f"[Aventa Risk] ENTRY BLOCKED | Reason: Invalid/too-close SL "
                f"({broker_sl_distance / point:.2f} points from executable quote, "
                f"broker minimum {minimum_stop / point:.2f})"
            )
            return None

        sl = round(sl, digits)

        volume_step = float(symbol_info.volume_step)
        volume_min = float(symbol_info.volume_min)
        volume_max = float(symbol_info.volume_max)
        if volume_step <= 0 or volume_min <= 0 or volume_max < volume_min:
            logger.error("[Aventa Risk] ENTRY BLOCKED | Reason: Invalid broker volume specification")
            return None
        if self.config.get('fibonacci_lot_enabled', False):
            requested_volume = float(signal.volume)
            volume_max = min(volume_max, max(volume_min, requested_volume))

        remaining_daily = snapshot['daily_limit'] - snapshot['combined_loss']
        max_trade_risk = snapshot['max_risk_per_trade'] if self.config.get('use_risk_per_trade', True) else float('inf')
        max_total_risk = snapshot['max_total_open_risk'] - snapshot['existing_open_risk']
        if not self.config.get('use_total_open_risk_protection', True):
            max_total_risk = float('inf')
        risk_budget = min(remaining_daily, max_trade_risk, max_total_risk)
        if risk_budget <= 0:
            logger.warning(
                "[Aventa Risk] Total Open Risk Protection\n"
                f"Existing Open Risk: {snapshot['existing_open_risk']:.2f}\n"
                "New Trade Risk: 0.00\n"
                f"Projected Total Risk: {snapshot['existing_open_risk']:.2f}\n"
                f"Maximum Allowed Risk: {snapshot['max_total_open_risk']:.2f}\n"
                "NEW ENTRY BLOCKED"
            )
            return None

        risk_at_minimum = self._calculate_stop_risk(
            symbol_info, order_type, volume_min, entry_price, sl
        )
        if risk_at_minimum is None:
            logger.error("[Aventa Risk] ENTRY BLOCKED | Reason: Could not calculate SL risk from broker specifications")
            return None
        if risk_at_minimum > risk_budget:
            self._notify_minimum_lot_risk_block(
                snapshot, risk_budget, risk_at_minimum, symbol_info, sl_distance, point
            )
            return None

        from risk_advisories import fit_volume_to_risk_budget
        sized = fit_volume_to_risk_budget(
            minimum_volume=volume_min,
            maximum_volume=volume_max,
            volume_step=volume_step,
            risk_budget=risk_budget,
            risk_for_volume=lambda candidate: self._calculate_stop_risk(
                symbol_info, order_type, candidate, entry_price, sl
            ),
        )
        if sized is None:
            logger.warning("[Aventa Risk] ENTRY BLOCKED | Reason: No broker-valid lot fits risk limits")
            return None
        volume, new_trade_risk = sized

        news_volume_multiplier = float(getattr(signal, 'news_volume_multiplier', 1.0) or 0.0)
        if news_volume_multiplier < 1.0:
            requested_news_volume = volume * max(0.0, news_volume_multiplier)
            volume_precision = len(f"{volume_step:.10f}".rstrip('0').rstrip('.').partition('.')[2])
            reduced_volume = math.floor((requested_news_volume + 1e-12) / volume_step) * volume_step
            volume = round(reduced_volume, volume_precision)
            if volume < volume_min:
                logger.warning(
                    "[Aventa Risk] ENTRY BLOCKED | Reason: News volume modifier %.2fx falls below broker minimum lot %g",
                    news_volume_multiplier, volume_min
                )
                return None
            new_trade_risk = self._calculate_stop_risk(symbol_info, order_type, volume, entry_price, sl)
            if new_trade_risk is None or new_trade_risk > risk_budget + 1e-8:
                logger.warning("[Aventa Risk] ENTRY BLOCKED | Reason: News-adjusted volume risk exceeds available budget")
                return None
            logger.info(
                "[Aventa Risk] News volume modifier applied: %.2fx; risk-sized lot reduced to %.4f, risk %.2f",
                news_volume_multiplier, volume, new_trade_risk
            )

        signal.news_volume_applied = news_volume_multiplier

        projected_open_risk = snapshot['existing_open_risk'] + new_trade_risk
        if self.config.get('use_total_open_risk_protection', True) and projected_open_risk > snapshot['max_total_open_risk'] + 1e-8:
            logger.warning(
                "[Aventa Risk] Total Open Risk Protection\n"
                f"Existing Open Risk: {snapshot['existing_open_risk']:.2f}\n"
                f"New Trade Risk: {new_trade_risk:.2f}\n"
                f"Projected Total Risk: {projected_open_risk:.2f}\n"
                f"Maximum Allowed Risk: {snapshot['max_total_open_risk']:.2f}\n"
                "NEW ENTRY BLOCKED"
            )
            return None

        if self.config.get('use_risk_per_trade', True) and new_trade_risk > snapshot['max_risk_per_trade'] + 1e-8:
            logger.warning("[Aventa Risk] ENTRY BLOCKED | Reason: Final per-trade risk exceeds configured maximum")
            return None

        tp_distance = self._calculate_tp_distance(symbol_info, volume, sl_distance)
        if tp_distance <= 0:
            logger.error("[Aventa Risk] ENTRY BLOCKED | Reason: Invalid TP distance")
            return None
        tp = round(entry_price + tp_distance if is_buy else entry_price - tp_distance, digits)
        broker_tp_distance = tp - broker_close_price if is_buy else broker_close_price - tp
        if broker_tp_distance < minimum_stop:
            logger.warning("[Aventa Risk] ENTRY BLOCKED | Reason: TP is inside broker minimum stop distance")
            return None

        news_volume_multiplier = float(getattr(signal, 'news_volume_multiplier', 1.0) or 0.0)
        news_volume_applied = float(getattr(signal, 'news_volume_applied', 1.0) or 0.0)
        if news_volume_applied + 1e-9 < news_volume_multiplier:
            logger.warning("[Aventa Risk] ENTRY BLOCKED | Final volume exceeds news risk modifier cap")
            return None

        signal.price = entry_price
        signal.stop_loss = sl
        signal.take_profit = tp
        signal.volume = volume
        logger.info(
            "[Aventa Risk] Risk Per Trade: %.2f | Usable Capital: %.2f | Max Risk: %.2f | "
            "SL Distance: %.2f points | Calculated Lot: %.4f | Estimated Risk: %.2f",
            new_trade_risk, snapshot['usable_capital'], snapshot['max_risk_per_trade'],
            sl_distance / point, volume, new_trade_risk
        )
        if self.config.get('use_total_open_risk_protection', True):
            logger.info(
                "[Aventa Risk] Total Open Risk Protection | Existing Open Risk: %.2f | "
                "New Trade Risk: %.2f | Projected Total Risk: %.2f | Maximum Allowed Risk: %.2f",
                snapshot['existing_open_risk'], new_trade_risk,
                projected_open_risk, snapshot['max_total_open_risk']
            )

        final_daily_loss = snapshot['combined_loss'] + new_trade_risk
        if final_daily_loss > snapshot['daily_limit'] + 1e-8:
            logger.warning("[Aventa Risk] ENTRY BLOCKED | Reason: Final daily risk validation failed")
            return None
        expected_tp_distance = self._calculate_tp_distance(symbol_info, volume, sl_distance)
        if abs(abs(tp - entry_price) - expected_tp_distance) > point:
            logger.warning("[Aventa Risk] ENTRY BLOCKED | Reason: Final TP mode validation failed")
            return None
        return volume

    def _validate_final_risk_state(self, order_type, signal, volume, symbol_info):
        """Recheck all risk limits immediately before dry-run or live order execution."""
        if not self._reconcile_risk_entry_pause(symbol_info):
            return False
        snapshot = self._get_risk_management_snapshot(symbol_info)
        if snapshot is None:
            logger.error("[Aventa Risk] FINAL VALIDATION FAILED | Risk snapshot unavailable")
            return False

        positions = mt5.positions_get(symbol=self.symbol)
        if positions is None:
            logger.error("[Aventa Risk] FINAL VALIDATION FAILED | Open positions unavailable")
            return False
        magic = self.config.get('magic_number', 2026002)
        our_positions = [position for position in positions if position.magic == magic]
        max_positions = int(self.config.get('max_positions', 0) or 0)
        if max_positions > 0 and len(our_positions) >= max_positions:
            logger.warning("[Aventa Risk] FINAL VALIDATION FAILED | Max open positions reached")
            return False
        current_volume = sum(float(position.volume) for position in our_positions)
        max_position_size = float(self.config.get('max_position_size', 0) or 0)
        if max_position_size > 0 and current_volume + float(volume) > max_position_size + 1e-8:
            logger.warning("[Aventa Risk] FINAL VALIDATION FAILED | Max total position volume reached")
            return False

        if self.config.get('use_consecutive_loss_protection', True):
            if snapshot['loss_streak'] >= int(self.config.get('max_consecutive_loss', 3)):
                logger.warning("[Aventa Risk] FINAL VALIDATION FAILED | Consecutive loss limit reached")
                return False

        if snapshot['combined_loss'] >= snapshot['daily_limit']:
            logger.warning("[Aventa Risk] FINAL VALIDATION FAILED | Daily loss limit reached")
            return False

        risk = self._calculate_stop_risk(
            symbol_info, order_type, volume, signal.price, signal.stop_loss
        )
        if risk is None:
            logger.warning("[Aventa Risk] FINAL VALIDATION FAILED | Trade risk unavailable")
            return False
        if self.config.get('use_risk_per_trade', True) and risk > snapshot['max_risk_per_trade'] + 1e-8:
            logger.warning("[Aventa Risk] FINAL VALIDATION FAILED | Per-trade risk exceeded")
            return False
        if snapshot['combined_loss'] + risk > snapshot['daily_limit'] + 1e-8:
            logger.warning("[Aventa Risk] FINAL VALIDATION FAILED | Daily loss plus new risk exceeded")
            return False
        if self.config.get('use_total_open_risk_protection', True):
            projected_risk = snapshot['existing_open_risk'] + risk
            if projected_risk > snapshot['max_total_open_risk'] + 1e-8:
                logger.warning(
                    "[Aventa Risk] FINAL VALIDATION FAILED | Total open risk %.2f > %.2f",
                    projected_risk, snapshot['max_total_open_risk']
                )
                return False

        current_tick = mt5.symbol_info_tick(self.symbol)
        if current_tick is None:
            logger.warning("[Aventa Risk] FINAL VALIDATION FAILED | Current spread quote unavailable")
            return False
        max_spread = float(self.config.get('max_spread', 0.0) or 0.0)
        if max_spread > 0 and float(current_tick.ask) - float(current_tick.bid) > max_spread:
            logger.warning("[Aventa Risk] FINAL VALIDATION FAILED | Current spread exceeds configured maximum")
            return False

        point = float(symbol_info.point)
        sl_distance = abs(float(signal.price) - float(signal.stop_loss))
        expected_tp_distance = self._calculate_tp_distance(symbol_info, volume, sl_distance)
        if point <= 0 or abs(abs(signal.take_profit - signal.price) - expected_tp_distance) > point:
            logger.warning("[Aventa Risk] FINAL VALIDATION FAILED | SL/TP mode invalid")
            return False
        self._last_final_risk_snapshot = snapshot
        self._last_final_trade_risk = risk
        return True

    def _verify_fill_and_manage_risk(self, order_type, result, requested_volume, signal, symbol_info):
        """Verify actual fill and attached protection; pause new entries on uncertainty."""
        from datetime import datetime, timedelta, timezone

        try:
            fill_price = float(getattr(result, 'price', 0.0) or 0.0)
            fill_volume = float(getattr(result, 'volume', 0.0) or 0.0)
            if fill_price <= 0 or fill_volume <= 0 or fill_volume > requested_volume + 1e-8:
                raise ValueError("broker result has missing or invalid fill price/volume")

            history = mt5.history_deals_get(
                datetime.now(timezone.utc) - timedelta(minutes=5), datetime.now(timezone.utc)
            )
            if history is None:
                raise ValueError("cannot verify filled deal in MT5 history")
            deal_id = int(getattr(result, 'deal', 0) or 0)
            order_id = int(getattr(result, 'order', 0) or 0)
            fill_deal = next((
                deal for deal in history
                if deal.symbol == self.symbol
                and ((deal_id and int(getattr(deal, 'ticket', 0) or 0) == deal_id)
                     or (not deal_id and order_id and int(getattr(deal, 'order', 0) or 0) == order_id))
            ), None)
            if fill_deal is None:
                raise ValueError("executed deal cannot be linked to a position identifier")

            positions = mt5.positions_get(symbol=self.symbol)
            if positions is None:
                raise ValueError("cannot query positions after fill")
            position_id = int(fill_deal.position_id)
            position = next((
                item for item in positions
                if int(item.identifier) == position_id
                and item.magic == self.config.get('magic_number', 2026002)
            ), None)
            if position is None:
                raise ValueError("filled Aventa position is not visible after execution")

            if not position.sl or not position.tp:
                stops_request = {
                    'action': mt5.TRADE_ACTION_SLTP,
                    'symbol': self.symbol,
                    'position': position.ticket,
                    'sl': float(signal.stop_loss),
                    'tp': float(signal.take_profit),
                }
                stops_result = mt5.order_send(stops_request)
                if stops_result is None or stops_result.retcode != mt5.TRADE_RETCODE_DONE:
                    raise ValueError("broker did not confirm required SL/TP attachment")
                positions = mt5.positions_get(symbol=self.symbol)
                position = next((
                    item for item in (positions or ())
                    if int(item.identifier) == position_id
                    and item.magic == self.config.get('magic_number', 2026002)
                ), None)
                if position is None or not position.sl or not position.tp:
                    raise ValueError("SL/TP attachment could not be verified after modification")

            actual_sl_distance = abs(fill_price - float(position.sl))
            tp_distance = self._calculate_tp_distance(symbol_info, fill_volume, actual_sl_distance)
            if tp_distance <= 0:
                raise ValueError("configured TP distance is invalid")
            desired_tp = round(
                fill_price + tp_distance
                if order_type == 'BUY'
                else fill_price - tp_distance,
                int(symbol_info.digits),
            )
            point = float(symbol_info.point)
            if abs(float(position.tp) - desired_tp) > point:
                tick = mt5.symbol_info_tick(self.symbol)
                if tick is None:
                    raise ValueError("cannot verify quote while aligning TP to actual fill")
                executable = float(tick.bid if order_type == 'BUY' else tick.ask)
                min_distance = max(
                    float(symbol_info.trade_stops_level) * point,
                    float(symbol_info.trade_freeze_level) * point,
                )
                tp_distance = desired_tp - executable if order_type == 'BUY' else executable - desired_tp
                if tp_distance < min_distance:
                    raise ValueError("actual-fill TP would violate broker stop/freeze level")
                tp_result = mt5.order_send({
                    'action': mt5.TRADE_ACTION_SLTP,
                    'symbol': self.symbol,
                    'position': position.ticket,
                    'sl': float(position.sl),
                    'tp': desired_tp,
                })
                if tp_result is None or tp_result.retcode != mt5.TRADE_RETCODE_DONE:
                    raise ValueError("broker rejected TP alignment to actual fill")
                positions = mt5.positions_get(symbol=self.symbol)
                position = next((
                    item for item in (positions or ())
                    if int(item.identifier) == position_id
                    and item.magic == self.config.get('magic_number', 2026002)
                ), None)
                if position is None or abs(float(position.tp) - desired_tp) > point:
                    raise ValueError("TP alignment could not be verified")

            fill_risk = self._calculate_stop_risk(
                symbol_info, order_type, fill_volume, fill_price, float(position.sl)
            )
            if fill_risk is None:
                raise ValueError("actual fill risk cannot be calculated")

            after = self._get_risk_management_snapshot(symbol_info)
            if after is None:
                raise ValueError("post-fill portfolio risk snapshot cannot be verified")

            before = getattr(self, '_last_final_risk_snapshot', None)
            if before is None:
                raise ValueError("pre-trade risk snapshot is missing")
            max_daily_remaining = before['daily_limit'] - before['combined_loss']
            max_total_remaining = before['max_total_open_risk'] - before['existing_open_risk']
            max_trade = before['max_risk_per_trade'] if self.config.get('use_risk_per_trade', True) else float('inf')
            if not self.config.get('use_total_open_risk_protection', True):
                max_total_remaining = float('inf')
            allowed = min(max_daily_remaining, max_total_remaining, max_trade)
            estimated = float(getattr(self, '_last_final_trade_risk', 0.0))
            volume_precision = max(
                0,
                len(f"{float(symbol_info.volume_step):.10f}".rstrip('0').rstrip('.').partition('.')[2]),
            )
            logger.info(
                "[Aventa Risk] Fill audit | Estimated risk: %.2f | Actual risk: %.2f | "
                "Fill price: %.*f | Fill volume: %.*f",
                estimated, fill_risk, int(symbol_info.digits), fill_price,
                volume_precision, fill_volume
            )

            total_risk_violation = (
                self.config.get('use_total_open_risk_protection', True)
                and after['existing_open_risk'] > after['max_total_open_risk'] + 1e-8
            )
            daily_loss_violation = after['combined_loss'] >= after['daily_limit']
            if fill_risk > allowed + 1e-8 or total_risk_violation or daily_loss_violation:
                self._set_risk_entry_pause("Post-fill risk exceeded validated limits")
                logger.critical(
                    "[Aventa Risk] CRITICAL: post-fill limits exceeded | fill risk %.2f / allowed %.2f | "
                    "open risk %.2f / max %.2f | daily loss %.2f / limit %.2f; pausing new entries",
                    fill_risk, allowed, after['existing_open_risk'], after['max_total_open_risk'],
                    after['combined_loss'], after['daily_limit']
                )
                volume_matches_position = abs(float(position.volume) - fill_volume) <= max(
                    float(symbol_info.volume_step), float(position.volume) * 1e-6
                )
                if not volume_matches_position:
                    logger.critical(
                        "[Aventa Risk] Position is netted/aggregated; cannot safely isolate this fill for SL mitigation"
                    )
                    return False
                mitigated = self._mitigate_fill_risk(
                    position, order_type, fill_price, fill_volume, symbol_info,
                    min(allowed, max(0.0, after['max_total_open_risk'] - (after['existing_open_risk'] - fill_risk)))
                )
                if mitigated and not daily_loss_violation:
                    if not self._reconcile_risk_entry_pause(symbol_info):
                        return False
                    return True
                return False

            return True
        except Exception as exc:
            self._set_risk_entry_pause(f"Post-fill state unverified: {exc}")
            logger.critical(
                f"[Aventa Risk] CRITICAL: post-fill state is unverified ({exc}); "
                "new entries remain blocked"
            )
            return False

    def _refresh_entry_request_prices(self, order_type, signal, request, symbol_info):
        """Refresh quote under the submit lock while preserving the original SL distance."""
        tick = mt5.symbol_info_tick(self.symbol)
        if tick is None or not getattr(tick, 'time', 0):
            logger.error("[Aventa Risk] Current quote unavailable before submission")
            return False
        max_age = float(self.config.get('max_entry_tick_age_seconds', 5.0))
        if max_age > 0 and time.time() - float(tick.time) > max_age:
            logger.warning("[Aventa Risk] Entry quote is stale; order blocked")
            return False
        is_buy = order_type == 'BUY'
        entry = float(tick.ask if is_buy else tick.bid)
        old_entry = float(signal.price)
        sl_distance = abs(old_entry - float(signal.stop_loss))
        tp_distance = self._calculate_tp_distance(symbol_info, signal.volume, sl_distance)
        if tp_distance <= 0:
            logger.warning("[Aventa Risk] Refreshed TP distance is invalid")
            return False
        digits = int(symbol_info.digits)
        stop = round(entry - sl_distance if is_buy else entry + sl_distance, digits)
        target = round(entry + tp_distance if is_buy else entry - tp_distance, digits)
        executable = float(tick.bid if is_buy else tick.ask)
        minimum = max(
            float(symbol_info.trade_stops_level) * float(symbol_info.point),
            float(symbol_info.trade_freeze_level) * float(symbol_info.point),
        )
        stop_distance = executable - stop if is_buy else stop - executable
        target_distance = target - executable if is_buy else executable - target
        if stop_distance < minimum or target_distance < minimum:
            logger.warning("[Aventa Risk] Refreshed SL/TP violate broker stop/freeze limits")
            return False
        signal.price = entry
        signal.stop_loss = stop
        signal.take_profit = target
        request['price'] = entry
        request['sl'] = stop
        request['tp'] = target
        return True

    def get_current_trading_sessions(self) -> List[str]:
        """Detect active trading sessions using the WIB times configured in the UI."""
        now_wib = datetime.now(timezone(timedelta(hours=7)))
        current_minutes = now_wib.hour * 60 + now_wib.minute
        active_sessions = []

        london_start = self._time_to_minutes(self.config.get('london_start', '08:00'))
        london_end = self._time_to_minutes(self.config.get('london_end', '16:30'))
        if self._is_minute_in_session(current_minutes, london_start, london_end):
            active_sessions.append('LONDON')

        ny_start = self._time_to_minutes(self.config.get('ny_start', '13:00'))
        ny_end = self._time_to_minutes(self.config.get('ny_end', '21:00'))
        if self._is_minute_in_session(current_minutes, ny_start, ny_end):
            active_sessions.append('NY')

        asia_start = self._time_to_minutes(self.config.get('asia_start', '22:00'))
        asia_end = self._time_to_minutes(self.config.get('asia_end', '08:00'))
        if self._is_minute_in_session(current_minutes, asia_start, asia_end):
            active_sessions.append('ASIA')

        return active_sessions

    @staticmethod
    def _is_minute_in_session(current_minutes: int, start_minutes: int, end_minutes: int) -> bool:
        if start_minutes <= end_minutes:
            return start_minutes <= current_minutes <= end_minutes
        return current_minutes >= start_minutes or current_minutes <= end_minutes

    def is_trading_session_allowed(self) -> bool:
        """Check whether current WIB time is within an enabled trading session."""
        if not self.config.get('trading_sessions_enabled', True):
            return True  # No restrictions if disabled
        
        now_wib = datetime.now(timezone(timedelta(hours=7)))
        current_time_minutes = now_wib.hour * 60 + now_wib.minute
        
        sessions_allowed = []
        
        # Session times are entered and shown as WIB in the UI.
        if self.config.get('london_session_enabled', True):
            london_start = self._time_to_minutes(self.config.get('london_start', '08:00'))
            london_end = self._time_to_minutes(self.config.get('london_end', '16:30'))
            if self._is_minute_in_session(current_time_minutes, london_start, london_end):
                sessions_allowed.append('LONDON')
        
        if self.config.get('ny_session_enabled', True):
            ny_start = self._time_to_minutes(self.config.get('ny_start', '13:00'))
            ny_end = self._time_to_minutes(self.config.get('ny_end', '21:00'))
            if self._is_minute_in_session(current_time_minutes, ny_start, ny_end):
                sessions_allowed.append('NY')
        
        if self.config.get('asia_session_enabled', False):
            asia_start = self._time_to_minutes(self.config.get('asia_start', '22:00'))
            asia_end = self._time_to_minutes(self.config.get('asia_end', '08:00'))
            if self._is_minute_in_session(current_time_minutes, asia_start, asia_end):
                sessions_allowed.append('ASIA')
        
        is_allowed = len(sessions_allowed) > 0
        
        if not is_allowed:
            # Only log once per hour to avoid spam
            if not hasattr(self, '_last_session_log_time'):
                self._last_session_log_time = 0
            
            current_time = time.time()
            if current_time - self._last_session_log_time > 3600:  # Log every hour
                logger.info(
                    "⏰ Trade blocked: %s WIB is outside enabled trading sessions",
                    now_wib.strftime('%H:%M'),
                )
                self._last_session_log_time = current_time
        
        return is_allowed
    
    @staticmethod
    def _time_to_minutes(time_str: str) -> int:
        """Convert HH:MM string to minutes since midnight"""
        try:
            parts = time_str.split(':')
            hours = int(parts[0])
            minutes = int(parts[1])
            return hours * 60 + minutes
        except:
            return 0
        
    def _report_startup_progress(self, progress_callback, message: str):
        logger.info(message)
        if progress_callback is not None:
            try:
                progress_callback(message)
            except Exception:
                logger.exception("Startup progress callback failed")

    def initialize(self, progress_callback=None) -> bool:
        """Initialize MT5 connection"""
        try:
            # Get MT5 path from config, use default if not provided
            mt5_path = self.config.get('mt5_path', 'C:\\Program Files\\XM Global MT5 - Copy\\terminal64.exe')
            self._report_startup_progress(
                progress_callback,
                f"Connecting to MT5 (timeout {MT5_INITIALIZE_TIMEOUT_MS // 1000}s): {mt5_path}",
            )
            connection_finished = threading.Event()
            connection_started_at = time.monotonic()

            def report_connection_wait():
                while not connection_finished.wait(5):
                    elapsed = int(time.monotonic() - connection_started_at)
                    self._report_startup_progress(
                        progress_callback,
                        f"Still waiting for MT5 connection ({elapsed}s elapsed).",
                    )

            if progress_callback is not None:
                threading.Thread(
                    target=report_connection_wait,
                    daemon=True,
                    name="MT5StartupProgress",
                ).start()
            try:
                connected = mt5.initialize(
                    mt5_path,
                    timeout=MT5_INITIALIZE_TIMEOUT_MS,
                )
            finally:
                connection_finished.set()

            if not connected:
                logger.error(f"MT5 initialization failed: {mt5.last_error()}")
                logger.error(f"MT5 path: {mt5_path}")
                logger.error(f"  -> Check if MT5 is installed at this location")
                logger.error(f"  -> Update MT5 path in GUI settings if needed")
                return False

            self._report_startup_progress(
                progress_callback,
                "MT5 connected; validating symbol and checking existing positions.",
            )

            # Capture initial balance only after MT5 has been initialized.
            account = mt5.account_info()
            if account:
                self.bot_initial_balance = account.balance
                self.bot_peak_balance = account.balance
                logger.info(f"✓ Bot initial balance:  ${self.bot_initial_balance:.2f}")
            
            # Check symbol
            symbol_info = mt5.symbol_info(self.symbol)
            if symbol_info is None:
                logger.error(f"Symbol {self.symbol} not found")
                return False
            
            if not symbol_info.visible:
                if not mt5.symbol_select(self.symbol, True):
                    logger.error(f"Failed to select {self.symbol}")
                    return False

            if not self._startup_positions_captured:
                positions = mt5.positions_get(symbol=self.symbol)
                if positions is None:
                    logger.warning(
                        "[Aventa Risk] Existing positions could not be checked during startup: %s",
                        mt5.last_error(),
                    )
                else:
                    magic = self.config.get('magic_number', 2026002)
                    owned_positions = [
                        position for position in positions
                        if getattr(position, 'magic', None) == magic
                    ]
                    self._startup_position_tickets = {
                        int(position.ticket)
                        for position in owned_positions
                        if getattr(position, 'ticket', None) is not None
                    }
                    self._startup_positions_captured = True
                    self._sync_owned_position_state(owned_positions)
                    self._remember_owned_positions(owned_positions)
                    if owned_positions:
                        logger.info(
                            "[Aventa Risk] Adopted %d existing position(s); automated exits will not close them while net floating P&L is negative",
                            len(owned_positions),
                        )
            
            logger.info(f"✓ MT5 berhasil nyambung ke {self.symbol}")
            logger.info(f"  Lokasi MT5: {mt5_path}")
            logger.info(f"  Spread: {symbol_info.spread} poin")
            logger.info(f"  Ukuran tick: {symbol_info.trade_tick_size}")
            logger.info(f"  Nilai tick: {symbol_info.trade_tick_value}")
            logger.info(f"  Point: {symbol_info.point}")
            logger.info(f"  Batas stop: {symbol_info.trade_stops_level} poin")
            logger.info(f"  Mode pengisian: {self.config.get('filling_mode', 'FOK')}")
            logger.info(f"  SL Multiplier: {self.config.get('sl_multiplier', 50.0)}x ATR")
            
            # TP Mode logging
            tp_mode = self.config.get('tp_mode', 'RiskReward')
            if tp_mode == 'FixedDollar':
                tp_amount = self.config.get('tp_dollar_amount', 0.5)
                logger.info(f"  Mode TP: Dollar Tetap (${tp_amount:.2f} per posisi)")
            else:
                logger.info(f"  Mode TP: Risk:Reward (1:{self.config.get('risk_management_rr_ratio', 3.0)})")
            
            # Store symbol info
            self.symbol_point = symbol_info.point
            self.stops_level = symbol_info.trade_stops_level

            # ✅ FIX #7: Start health check for MT5 Connection Pool
            if self.mt5_pool:
                try:
                    self.mt5_pool.start_health_check()
                    logger.info("✓ MT5 Connection Pool health check started")
                except Exception as e:
                    logger.warning(f"⚠️ Failed to start health check: {e}")

            # ✅ ADD THIS: Warmup fast indicators (JIT compilation)
            if FAST_INDICATORS_AVAILABLE: 
                self._report_startup_progress(
                    progress_callback,
                    "Warming up fast indicators; first startup may take a little longer.",
                )
                logger.info("🔥 Warming up fast indicators (JIT compilation)...")
                try:
                    # Create dummy data for warmup
                    dummy_data = np.random.random(100) * 2600.0  # Gold-like prices
                    
                    # Warmup all fast indicators (triggers JIT compilation)
                    from fast_indicators import ema_fast, rsi_fast, atr_fast, momentum_fast
                    _ = ema_fast(dummy_data, 7)
                    _ = ema_fast(dummy_data, 21)
                    _ = rsi_fast(dummy_data, 7)
                    _ = atr_fast(dummy_data, dummy_data * 1.001, dummy_data * 0.999, 14)
                    _ = momentum_fast(dummy_data, 5)
                    
                    logger.info("✓ Fast indicators warmed up - JIT compilation complete")
                except Exception as e: 
                    logger.warning(f"⚠️ Warmup failed: {e} - will compile on first use")
            
            # Calculate actual spread in price terms
            spread_price = symbol_info.spread * symbol_info.point
            logger.info(f"  Spread (harga): {spread_price:.5f}")
            
            # Show configured max spread
            max_spread = self.config.get('max_spread', 2.0)
            logger.info(f"  Setting Spread Maksimal: {max_spread:.5f}")
            
            # Calculate minimum SL/TP distance based on stops level
            min_distance = self.stops_level * self.symbol_point
            logger.info(f"  Jarak minimal SL/TP: {min_distance:.5f} ({self.stops_level} poin)")
            
            if spread_price > max_spread:
                logger.warning(f"  ⚠️ Spread sekarang ({spread_price:.5f}) lebih gede dari batas ({max_spread:.5f})")
                logger.warning(f"     Bot nggak bakal entry dulu sampai spread-nya turun!")
                logger.warning(f"     Coba naikin setting 'Max Spread' kalau mau lebih longgar")
            else:
                logger.info(f"  ✓ Spread aman buat trading")

            self._report_startup_progress(
                progress_callback,
                "MT5 startup checks complete.",
            )
            
            return True
        
            
        except Exception as e:
            logger.error(f"Initialization error: {e}")
            return False

    def _sync_owned_position_state(self, positions=None):
        """Synchronize the engine's single-direction state from its open positions."""
        if not self.config.get('fibonacci_lot_enabled', False):
            if self._fibonacci_lot_entry_count:
                self._fibonacci_lot_entry_count = 0
                self._persist_fibonacci_lot_state()

        if self.config.get('dry_run_enabled', False):
            if self.position_type is None and self._fibonacci_lot_entry_count:
                self._fibonacci_lot_entry_count = 0
                self._persist_fibonacci_lot_state()
            return

        if positions is None:
            positions = mt5.positions_get(symbol=self.symbol)
        if positions is None:
            return

        magic = self.config.get('magic_number', 2026002)
        owned_positions = [
            position for position in positions
            if getattr(position, 'magic', None) == magic
        ]
        if not owned_positions:
            if self._fibonacci_lot_entry_count:
                self._fibonacci_lot_entry_count = 0
                self._persist_fibonacci_lot_state()
            self.position_type = None
            self.position_volume = 0.0
            self.position_price = 0.0
            return

        if self._fibonacci_lot_entry_count < len(owned_positions):
            self._fibonacci_lot_entry_count = len(owned_positions)
            self._persist_fibonacci_lot_state()

        position_types = {position.type for position in owned_positions}
        if len(position_types) == 1:
            position_type = next(iter(position_types))
            self.position_type = (
                'BUY' if position_type == mt5.ORDER_TYPE_BUY else 'SELL'
            )
        else:
            self.position_type = None

        self.position_volume = sum(float(position.volume) for position in owned_positions)
        total_volume = self.position_volume
        self.position_price = (
            sum(float(position.price_open) * float(position.volume) for position in owned_positions)
            / total_volume
            if total_volume > 0 else 0.0
        )

    @staticmethod
    def _fibonacci_lot_multiplier(entry_index):
        """Return the 1, 2, 3, 5... multiplier for a zero-based entry index."""
        if entry_index <= 0:
            return 1
        if entry_index == 1:
            return 2
        previous, current = 1, 2
        for _ in range(2, entry_index + 1):
            previous, current = current, previous + current
        return current

    @staticmethod
    def _fibonacci_adjusted_volume(base_volume, entry_index, maximum_volume):
        multiplier = UltraLowLatencyEngine._fibonacci_lot_multiplier(entry_index)
        base_volume = float(base_volume)
        maximum_volume = float(maximum_volume)
        if (
            not math.isfinite(base_volume)
            or not math.isfinite(maximum_volume)
            or base_volume <= 0
            or maximum_volume <= 0
        ):
            raise ValueError("Base and maximum lot volumes must be finite and positive")
        if multiplier > maximum_volume / base_volume:
            return maximum_volume
        return min(base_volume * multiplier, maximum_volume)

    def _persist_fibonacci_lot_state(self):
        try:
            os.makedirs(os.path.dirname(self._fibonacci_lot_state_path), exist_ok=True)
            temporary_path = self._fibonacci_lot_state_path + '.tmp'
            with open(temporary_path, 'w', encoding='utf-8') as state_file:
                json.dump({'entry_count': self._fibonacci_lot_entry_count}, state_file)
            os.replace(temporary_path, self._fibonacci_lot_state_path)
        except Exception as exc:
            logger.warning("[Fibonacci Lot] Could not persist entry sequence: %s", exc)

    def _record_fibonacci_lot_entry(self):
        if not self.config.get('fibonacci_lot_enabled', False):
            return
        self._fibonacci_lot_entry_count += 1
        self._persist_fibonacci_lot_state()

    def _reset_fibonacci_lot_state(self):
        """Reset the Fibonacci entry sequence and simulated position state."""
        changed = bool(self._fibonacci_lot_entry_count)
        self._fibonacci_lot_entry_count = 0
        self.position_type = None
        self.position_volume = 0.0
        self.position_price = 0.0
        if changed:
            self._persist_fibonacci_lot_state()

    def _remember_owned_positions(self, positions):
        if positions is None:
            return

        magic = self.config.get('magic_number', 2026002)
        for position in positions:
            if getattr(position, 'magic', None) != magic:
                continue
            identifier = getattr(position, 'identifier', None)
            if identifier is None:
                identifier = getattr(position, 'ticket', None)
            if identifier is None:
                continue
            try:
                identifier = int(identifier)
            except (TypeError, ValueError):
                continue
            self._tracked_owned_positions[identifier] = {
                'identifier': identifier,
                'ticket': getattr(position, 'ticket', identifier),
                'symbol': getattr(position, 'symbol', self.symbol),
                'volume': float(getattr(position, 'volume', 0.0) or 0.0),
            }

    def _forget_tracked_position(self, position):
        ticket = getattr(position, 'ticket', None)
        identifier = getattr(position, 'identifier', ticket)
        for key, tracked in list(self._tracked_owned_positions.items()):
            if key == identifier or tracked.get('ticket') == ticket:
                self._tracked_owned_positions.pop(key, None)

    @staticmethod
    def _close_reason_from_deal(reason):
        reason_names = {
            getattr(mt5, 'DEAL_REASON_SL', object()): 'Stop Loss',
            getattr(mt5, 'DEAL_REASON_TP', object()): 'Take Profit',
            getattr(mt5, 'DEAL_REASON_CLIENT', object()): 'Manual',
            getattr(mt5, 'DEAL_REASON_MOBILE', object()): 'Mobile',
            getattr(mt5, 'DEAL_REASON_WEB', object()): 'Web',
            getattr(mt5, 'DEAL_REASON_EXPERT', object()): 'Expert Advisor',
        }
        return reason_names.get(reason, str(reason) if reason is not None else 'MT5 close')

    def _report_closed_owned_positions(self, positions):
        if positions is None:
            return

        magic = self.config.get('magic_number', 2026002)
        open_identifiers = set()
        for position in positions:
            if getattr(position, 'magic', None) != magic:
                continue
            identifier = getattr(position, 'identifier', None)
            if identifier is None:
                identifier = getattr(position, 'ticket', None)
            try:
                identifier = int(identifier)
            except (TypeError, ValueError):
                continue
            open_identifiers.add(identifier)

        self._remember_owned_positions(positions)
        close_entries = {
            getattr(mt5, 'DEAL_ENTRY_OUT', object()),
            getattr(mt5, 'DEAL_ENTRY_OUT_BY', object()),
            getattr(mt5, 'DEAL_ENTRY_INOUT', object()),
        }

        for identifier, tracked in list(self._tracked_owned_positions.items()):
            if identifier in open_identifiers:
                continue
            try:
                deals = mt5.history_deals_get(position=identifier)
            except Exception:
                logger.exception(
                    "[Aventa Telegram] Failed to query close history for position %s",
                    identifier,
                )
                continue
            if deals is None:
                logger.warning(
                    "[Aventa Telegram] Close history unavailable for position %s: %s",
                    identifier,
                    mt5.last_error(),
                )
                continue

            close_deals = [
                deal for deal in deals
                if getattr(deal, 'entry', None) in close_entries
                and getattr(deal, 'symbol', self.symbol) == self.symbol
            ]
            if not close_deals:
                continue

            realized_profit = sum(
                float(getattr(deal, 'profit', 0.0) or 0.0)
                + float(getattr(deal, 'commission', 0.0) or 0.0)
                + float(getattr(deal, 'swap', 0.0) or 0.0)
                for deal in close_deals
            )
            closed_volume = sum(
                float(getattr(deal, 'volume', 0.0) or 0.0)
                for deal in close_deals
            )
            latest_deal = max(
                close_deals,
                key=lambda deal: (
                    getattr(deal, 'time_msc', 0)
                    or getattr(deal, 'time', 0)
                    or getattr(deal, 'ticket', 0)
                ),
            )

            if self.telegram_callback:
                try:
                    account = mt5.account_info()
                    if account:
                        balance = account.balance
                        equity = account.equity
                        free_margin = account.margin_free
                        margin = account.margin
                        margin_level = (
                            (equity / margin) * 100 if margin and margin > 0 else 0
                        )
                    else:
                        balance = equity = free_margin = margin_level = None
                except Exception:
                    logger.exception(
                        "[Aventa Telegram] Failed to read account summary for closed position %s",
                        identifier,
                    )
                    balance = equity = free_margin = margin_level = None

                try:
                    total_volume_today = self.get_today_total_volume()
                except Exception:
                    logger.exception(
                        "[Aventa Telegram] Failed to read today's volume for closed position %s",
                        identifier,
                    )
                    total_volume_today = None

                try:
                    self.telegram_callback(
                        signal_type='close_position',
                        symbol=tracked['symbol'],
                        ticket=tracked['ticket'],
                        profit=realized_profit,
                        volume=closed_volume or tracked['volume'],
                        balance=balance,
                        equity=equity,
                        free_margin=free_margin,
                        margin_level=margin_level,
                        total_volume_today=total_volume_today,
                        close_reason=self._close_reason_from_deal(
                            getattr(latest_deal, 'reason', None)
                        ),
                    )
                    logger.info(
                        "[Aventa Telegram] Reported external close for position %s",
                        identifier,
                    )
                except Exception:
                    logger.exception(
                        "[Aventa Telegram] Failed to report external close for position %s",
                        identifier,
                    )
                    continue

            self._tracked_owned_positions.pop(identifier, None)

    def _is_startup_position_loss_protected(self, position):
        """Keep positions already open at startup from automatic loss-taking exits."""
        ticket = getattr(position, 'ticket', None)
        if ticket is None or int(ticket) not in self._startup_position_tickets:
            return False
        commission = max(0.0, float(self.config.get('commission_per_trade', 0.0) or 0.0))
        net_floating = (
            float(getattr(position, 'profit', 0.0) or 0.0)
            + float(getattr(position, 'swap', 0.0) or 0.0)
            - commission
        )
        return net_floating < 0
    
    def _execute_with_pool(self, operation, *args, **kwargs):
        """Execute MT5 operation with connection pool tracking (FIX #7)
        
        Args:
            operation: Callable MT5 operation (e.g., mt5.order_send)
            *args, **kwargs: Arguments to pass to operation
            
        Returns:
            Result of operation
        """
        if not self.mt5_pool:
            # No pool - execute directly
            return operation(*args, **kwargs)
        
        conn = None
        try:
            # Acquire connection from pool
            conn = self.mt5_pool.acquire(timeout=2.0)
            if conn is None:
                logger.warning(f"⚠️ No MT5 pool connection available, executing direct")
                return operation(*args, **kwargs)
            
            # Mark connection as being used
            conn.mark_used()
            
            # Execute operation
            result = operation(*args, **kwargs)
            
            # Log success
            if result:
                conn.reset_errors()
                logger.debug(f"✓ MT5 operation succeeded (pool: {conn.connection_id})")
            else:
                conn.record_error()
                logger.debug(f"⚠️ MT5 operation failed (pool: {conn.connection_id})")
            
            return result
            
        except Exception as e:
            if conn:
                conn.record_error()
            logger.warning(f"❌ MT5 operation error: {e}")
            # Still try to execute without pool
            try:
                return operation(*args, **kwargs)
            except Exception as fallback_error:
                logger.error(f"❌ Fallback also failed: {fallback_error}")
                return None
        finally:
            if conn:
                self.mt5_pool.release(conn)
    
    def reset_daily_stats(self):
        """Reset daily statistics for this bot"""
        from datetime import datetime
        
        today = datetime.now().date()
        if today > self.last_reset_date:
            logger.info(f"Resetting daily stats for bot - Previous day: {self.last_reset_date}")
            
            # Get current account equity for daily peak reset
            current_equity = self.get_account_equity()
            account_balance = 0.0
            
            # Get actual account balance from MT5
            try:
                account_info = mt5.account_info()
                if account_info:
                    account_balance = account_info.balance
            except:
                account_balance = 0.0
            
            if current_equity > 0:
                self.peak_equity = current_equity
                logger.info(f"✓ Daily peak equity reset to current: ${self.peak_equity:.2f}")
                
                # ✅ FIX: Also reset risk_manager's peak_balance with current account balance
                if self.risk_manager and account_balance > 0:
                    self.risk_manager.reset_daily_stats(account_balance)
                    logger.info(f"✓ Risk Manager peak_balance reset to: ${account_balance:.2f}")
            else:
                # Fallback to initial balance if can't get current equity
                self.peak_equity = self.bot_initial_balance
                logger.info(f"✓ Daily peak equity reset to initial: ${self.peak_equity:.2f}")
                # Also reset risk manager with bot initial balance
                if self.risk_manager and self.bot_initial_balance > 0:
                    self.risk_manager.reset_daily_stats(self.bot_initial_balance)
                    logger.info(f"✓ Risk Manager peak_balance reset to initial: ${self.bot_initial_balance:.2f}")
            
            # Reset bot-specific daily stats
            self.bot_trades_today = 0
            self.bot_daily_pnl = 0.0
            
            self.last_reset_date = today
            logger.info("✓ Daily stats reset complete for bot")
        else:
            logger.debug("Daily stats already reset for today")
    
    def get_tick_ultra_fast(self) -> Optional[TickData]:
        """Ultra-fast tick retrieval with microsecond timestamps"""
        start_time = time.perf_counter()
        
        try:
            tick = mt5.symbol_info_tick(self.symbol)
            if tick is None:
                return None
            
            tick_data = TickData(
                timestamp=tick.time + tick.time_msc / 1000.0,
                bid=tick.bid,
                ask=tick.ask,
                last=tick.last,
                volume=tick.volume,
                spread=(tick.ask - tick.bid)
            )
            
            # Track latency
            latency = (time.perf_counter() - start_time) * 1000000  # microseconds
            self.latency_samples.append(latency)
            
            return tick_data
            
        except Exception as e:
            logger.error(f"Tick retrieval error: {e}")
            return None
    
    def calculate_order_flow(self, tick: TickData) -> OrderFlowData:
        """Advanced order flow analysis"""
        if self.last_tick is None:
            self.last_tick = tick
            return None
        
        # Determine aggressor
        price_change = tick.last - self.last_tick.last
        volume_delta = 0.0
        
        if price_change > 0:
            # Buy aggressor
            buy_volume = tick.volume
            sell_volume = 0
            volume_delta = tick.volume
        elif price_change < 0:
            # Sell aggressor
            buy_volume = 0
            sell_volume = tick.volume
            volume_delta = -tick.volume
        else:
            # Use bid/ask to determine
            if tick.last >= tick.mid_price:
                buy_volume = tick.volume
                sell_volume = 0
                volume_delta = tick.volume
            else:
                buy_volume = 0
                sell_volume = tick.volume
                volume_delta = -tick.volume
        
        self.cumulative_delta += volume_delta
        
        # Calculate imbalance
        total_volume = buy_volume + sell_volume
        if total_volume > 0:
            imbalance_ratio = (buy_volume - sell_volume) / total_volume
        else:
            imbalance_ratio = 0.0
        
        orderflow = OrderFlowData(
            timestamp=tick.timestamp,
            buy_volume=buy_volume,
            sell_volume=sell_volume,
            delta=volume_delta,
            cumulative_delta=self.cumulative_delta,
            imbalance_ratio=imbalance_ratio
        )
        
        self.last_tick = tick
        return orderflow
    
    def calculate_tick_range_avg(self, prices, period: int):
        """
        Tick Range Average (TRA)
        Pengganti ATR untuk HFT (lebih cepat & relevan)
        """
        if len(prices) < period + 1:
            return None
        diffs = [abs(prices[i] - prices[i-1]) for i in range(-period, 0)]
        return sum(diffs) / len(diffs)

    def analyze_microstructure(self) -> Dict:
        """Analyze market microstructure for HFT opportunities (OPTIMIZED)"""
        if len(self.tick_buffer) < 100:
            return {}

        recent_ticks = list(self.tick_buffer)[-100:]

        # Get config parameters
        ema_fast_period = int(self.config.get('ema_fast_period', 7))
        ema_slow_period = int(self.config.get('ema_slow_period', 21))
        rsi_period = int(self.config.get('rsi_period', 7))
        rsi_overbought = self.config.get('rsi_overbought', 68)
        rsi_oversold = self.config.get('rsi_oversold', 32)
        atr_period = int(self.config.get('atr_period', 14))
        momentum_period = int(self.config.get('momentum_period', 5))

        if min(ema_fast_period, ema_slow_period, rsi_period, atr_period, momentum_period) <= 0:
            self._log_indicator_data_warning(
                "Indicator periods must be positive; market analysis is paused."
            )
            return {}

        # Spread analysis
        spreads = [t.spread for t in recent_ticks]
        avg_spread = np.mean(spreads)
        spread_volatility = np.std(spreads)

        # Price momentum (ultra-short term)
        prices = np.array([t.mid_price for t in recent_ticks])
        price_change = prices[-1] - prices[0]
        price_velocity = price_change / len(prices)

        # Order flow imbalance
        if len(self.orderflow_buffer) > 0:
            recent_flow = list(self.orderflow_buffer)[-50:]
            avg_delta = np.mean([f.delta for f in recent_flow])
            cumul_delta = recent_flow[-1].cumulative_delta if recent_flow else 0
        else:
            avg_delta = 0
            cumul_delta = 0

        # Volatility estimation
        returns = np.diff(prices)
        volatility = np.std(returns) if len(returns) > 0 else 0

        required_indicator_bars = max(
            ema_fast_period,
            ema_slow_period,
            rsi_period + 1,
            atr_period + 1,
            momentum_period + 1,
        )
        indicator_data = self._get_timeframe_indicator_data(
            self.config.get('timeframe', 'M5'),
            required_indicator_bars,
        )
        if indicator_data is None:
            return {}
        indicator_prices, high_prices, low_prices = indicator_data

        # === OPTIMIZED INDICATOR CALCULATIONS ===
        use_fast = (
            FAST_INDICATORS_AVAILABLE
            and len(indicator_prices) >= required_indicator_bars
        )
        
        if use_fast:
            # Use Numba-optimized calculations (ULTRA-FAST)
            try:
                # Import inside try block to catch any issues
                from fast_indicators import ema_fast, rsi_fast, atr_fast, momentum_fast
                
                # EMA
                ema_fast_values = ema_fast(indicator_prices, ema_fast_period)
                ema_slow_values = ema_fast(indicator_prices, ema_slow_period)
                ema_fast_current = float(ema_fast_values[-1])
                ema_slow_current = float(ema_slow_values[-1])
                
                # RSI
                rsi_values = rsi_fast(indicator_prices, rsi_period)
                rsi = float(rsi_values[-1])
                
                atr_values = atr_fast(high_prices, low_prices, indicator_prices, atr_period)
                atr = float(atr_values[-1])
                
                # Momentum
                momentum_values = momentum_fast(indicator_prices, momentum_period)
                momentum = float(momentum_values[-1])
                
                # Track that we used fast method (for debugging)
                if not hasattr(self, '_fast_indicator_count'):
                    self._fast_indicator_count = 0
                self._fast_indicator_count += 1
                
            except Exception as e:
                # Only log first few errors to avoid spam
                if not hasattr(self, '_fallback_error_logged'):
                    logger.warning(f"⚠️ Fast indicator failed, using pandas fallback: {e}")
                    self._fallback_error_logged = True
                
                # Fallback to pandas
                ema_fast_current, ema_slow_current, rsi, atr, momentum = self._calculate_indicators_pandas(
                    indicator_prices,
                    high_prices,
                    low_prices,
                    ema_fast_period,
                    ema_slow_period,
                    rsi_period,
                    atr_period,
                    momentum_period,
                )
        else:
            # Use pandas from the start if conditions not met
            ema_fast_current, ema_slow_current, rsi, atr, momentum = self._calculate_indicators_pandas(
                indicator_prices,
                high_prices,
                low_prices,
                ema_fast_period,
                ema_slow_period,
                rsi_period,
                atr_period,
                momentum_period,
            )

        return {
            'avg_spread': avg_spread,
            'spread_volatility': spread_volatility,
            'price_velocity': price_velocity,
            'price_change': price_change,
            'avg_delta': avg_delta,
            'cumulative_delta': cumul_delta,
            'volatility': volatility,
            'tick_count': len(recent_ticks),
            'ema_fast':  ema_fast_current,
            'ema_slow': ema_slow_current,
            'rsi': rsi,
            'atr': atr,
            'momentum': momentum,
        }

    def _get_timeframe_indicator_data(self, timeframe, required_bars):
        """Return cached OHLC series from the configured MT5 timeframe."""
        timeframe = str(timeframe or 'M5').strip().upper()
        timeframe_code = (
            getattr(mt5, f'TIMEFRAME_{timeframe}', None)
            if timeframe in SUPPORTED_TIMEFRAMES
            else None
        )
        if timeframe_code is None:
            self._log_indicator_data_warning(
                f"Unsupported indicator timeframe '{timeframe}'; market analysis is paused."
            )
            return None

        cache_key = (timeframe, required_bars)
        if cache_key != self._indicator_rates_cache_key:
            self._indicator_rates_cache = None
            self._indicator_rates_cache_key = cache_key
            self._indicator_rates_refresh_at = 0.0

        now = time.monotonic()
        if now < self._indicator_rates_refresh_at:
            return self._indicator_rates_cache

        self._indicator_rates_refresh_at = now + 1.0
        count = min(5000, max(100, required_bars * 3))
        if count < required_bars:
            self._log_indicator_data_warning(
                f"Indicator periods require {required_bars} bars, exceeding the 5000-bar limit."
            )
            return None

        try:
            rates = mt5.copy_rates_from_pos(self.symbol, timeframe_code, 0, count)
            if rates is None or len(rates) < required_bars:
                available = 0 if rates is None else len(rates)
                self._log_indicator_data_warning(
                    f"Insufficient {timeframe} candle history for indicators: "
                    f"{available}/{required_bars} bars."
                )
                return self._indicator_rates_cache

            closes = np.asarray(rates['close'], dtype=np.float64)
            highs = np.asarray(rates['high'], dtype=np.float64)
            lows = np.asarray(rates['low'], dtype=np.float64)
            if not (
                np.isfinite(closes).all()
                and np.isfinite(highs).all()
                and np.isfinite(lows).all()
            ):
                raise ValueError(f"{timeframe} candle history contains non-finite prices")

            self._indicator_rates_cache = (closes, highs, lows)
            return self._indicator_rates_cache
        except Exception as exc:
            self._log_indicator_data_warning(
                f"Could not load {timeframe} candles for indicators: {exc}"
            )
            return self._indicator_rates_cache

    def _log_indicator_data_warning(self, message):
        now = time.monotonic()
        if (
            self._indicator_rates_warning_at == 0.0
            or now - self._indicator_rates_warning_at >= 60.0
        ):
            logger.warning(message)
            self._indicator_rates_warning_at = now

    def _get_higher_timeframe_trend(self):
        """Return UP, DOWN, SIDEWAYS, or None using closed HTF candles only."""
        timeframe = str(self.config.get('htf_timeframe', 'H1')).strip().upper()
        fast_period = self.config.get('htf_fast_ema_period', 20)
        slow_period = self.config.get('htf_slow_ema_period', 50)

        try:
            fast_period = int(fast_period)
            slow_period = int(slow_period)
        except (TypeError, ValueError):
            self._log_indicator_data_warning(
                "HTF filter periods must be positive integers; directional entries are blocked."
            )
            return None

        if (
            timeframe not in SUPPORTED_TIMEFRAMES
            or fast_period < 1
            or slow_period <= fast_period
        ):
            self._log_indicator_data_warning(
                "Invalid HTF filter configuration; directional entries are blocked."
            )
            return None

        base_timeframe = str(self.config.get('timeframe', 'M5')).strip().upper()
        try:
            if (
                base_timeframe not in SUPPORTED_TIMEFRAMES
                or timeframe_to_minutes(timeframe) <= timeframe_to_minutes(base_timeframe)
            ):
                self._log_indicator_data_warning(
                    f"HTF filter timeframe {timeframe} must be higher than "
                    f"the strategy timeframe {base_timeframe}; directional entries are blocked."
                )
                return None
        except (TypeError, ValueError):
            self._log_indicator_data_warning(
                "Invalid strategy timeframe for HTF filtering; directional entries are blocked."
            )
            return None

        cache_key = (timeframe, fast_period, slow_period)
        if cache_key != getattr(self, '_htf_trend_cache_key', None):
            self._htf_trend_cache_key = cache_key
            self._htf_trend_cache = None
            self._htf_trend_refresh_at = 0.0

        now = time.monotonic()
        if now < getattr(self, '_htf_trend_refresh_at', 0.0):
            return getattr(self, '_htf_trend_cache', None)
        self._htf_trend_refresh_at = now + 1.0

        timeframe_code = getattr(mt5, f'TIMEFRAME_{timeframe}', None)
        if timeframe_code is None:
            self._log_indicator_data_warning(
                f"MT5 does not provide timeframe {timeframe}; directional entries are blocked."
            )
            self._htf_trend_cache = None
            return None

        count = min(5000, max(100, slow_period * 3))
        if count < slow_period:
            self._log_indicator_data_warning(
                "HTF slow EMA period exceeds the available candle limit; directional entries are blocked."
            )
            self._htf_trend_cache = None
            return None

        try:
            rates = mt5.copy_rates_from_pos(self.symbol, timeframe_code, 1, count)
            if rates is None or len(rates) < slow_period:
                available = 0 if rates is None else len(rates)
                self._log_indicator_data_warning(
                    f"Insufficient closed {timeframe} candles for HTF filtering "
                    f"({available}/{slow_period}); directional entries are blocked."
                )
                self._htf_trend_cache = None
                return None

            closes = np.asarray(rates['close'], dtype=np.float64)
            if not np.isfinite(closes).all():
                raise ValueError(f"{timeframe} candle history contains non-finite prices")

            close = float(closes[-1])
            ema_fast_value = float(
                pd.Series(closes).ewm(span=fast_period, adjust=False).mean().iloc[-1]
            )
            ema_slow_value = float(
                pd.Series(closes).ewm(span=slow_period, adjust=False).mean().iloc[-1]
            )

            if ema_fast_value > ema_slow_value and close > ema_slow_value:
                trend = 'UP'
            elif ema_fast_value < ema_slow_value and close < ema_slow_value:
                trend = 'DOWN'
            else:
                trend = 'SIDEWAYS'

            self._htf_trend_cache = trend
            return trend
        except Exception as exc:
            self._log_indicator_data_warning(
                f"Could not load closed {timeframe} candles for HTF filtering: {exc}; "
                "directional entries are blocked."
            )
            self._htf_trend_cache = None
            return None

    @staticmethod
    def _htf_blocks_signal(signal_type, trend):
        if trend is None:
            return True
        return (
            (signal_type == 'BUY' and trend == 'DOWN')
            or (signal_type == 'SELL' and trend == 'UP')
        )

    def _htf_allows_signal(self, signal_type):
        if (
            not self.config.get('htf_filter_enabled', True)
            or signal_type not in {'BUY', 'SELL'}
        ):
            return True

        htf_trend = self._get_higher_timeframe_trend()
        if self._htf_blocks_signal(signal_type, htf_trend):
            logger.info(
                "HTF filter blocked %s entry: HTF trend is %s",
                signal_type,
                htf_trend or 'unavailable',
            )
            return False
        return True


    def _calculate_indicators_pandas(self, prices, high_prices, low_prices,
                                    ema_fast_period, ema_slow_period,
                                    rsi_period, atr_period, momentum_period):
        """Fallback pandas-based indicator calculation"""
        try:
            prices_series = pd.Series(prices)
            
            # EMA
            ema_fast_val = prices_series.ewm(span=ema_fast_period, adjust=False).mean().iloc[-1]
            ema_slow_val = prices_series.ewm(span=ema_slow_period, adjust=False).mean().iloc[-1]
            
            # RSI
            delta = prices_series.diff()
            up = delta.clip(lower=0)
            down = -1 * delta.clip(upper=0)
            roll_up = up.rolling(rsi_period).mean()
            roll_down = down.rolling(rsi_period).mean()
            rs = roll_up / (roll_down + 1e-9)
            rsi_val = 100.0 - (100.0 / (1.0 + rs.iloc[-1]))
            
            # Wilder ATR, matching the fast-indicator implementation and trainer.
            close_values = np.asarray(prices, dtype=np.float64)
            high_values = np.asarray(high_prices, dtype=np.float64)
            low_values = np.asarray(low_prices, dtype=np.float64)
            previous_close = np.roll(close_values, 1)
            previous_close[0] = close_values[0]
            true_range = np.maximum.reduce((
                high_values - low_values,
                np.abs(high_values - previous_close),
                np.abs(low_values - previous_close),
            ))
            atr_values = np.zeros(len(close_values), dtype=np.float64)
            atr_values[atr_period] = np.mean(true_range[1:atr_period + 1])
            for index in range(atr_period + 1, len(close_values)):
                atr_values[index] = (
                    atr_values[index - 1] * (atr_period - 1) + true_range[index]
                ) / atr_period
            atr_val = atr_values[-1]
            
            # Momentum
            momentum_val = prices_series.iloc[-1] - prices_series.iloc[-momentum_period]
            
            return ema_fast_val, ema_slow_val, rsi_val, atr_val, momentum_val
            
        except Exception as e:
            logger.error(f"Pandas indicator calculation failed: {e}")
            return np.nan, np.nan, np.nan, np.nan, np.nan
    
    def detect_market_regime(self, microstructure: Dict) -> str:
        """
        Lightweight market regime detection based on volatility and spread

        Regimes:
        - LOW_VOLATILITY: ATR below 20th percentile (cautious trading)
        - NORMAL: ATR between 20th-85th percentile (full trading)
        - HIGH_VOLATILITY: ATR above 85th percentile (reduced position size)
        - ANOMALY: Spread exceeds max_spread_multiplier (trading blocked)

        Returns:
            'LOW_VOLATILITY', 'NORMAL', 'HIGH_VOLATILITY', or 'ANOMALY'
        """
        if not microstructure or len(self.tick_buffer) < 200:
            return 'NORMAL'  # Default to normal if insufficient data

        # Get recent ticks for percentile calculation
        recent_ticks = list(self.tick_buffer)[-200:]  # Last 200 ticks

        # Calculate ATR values for percentile analysis
        atr_values = []
        for i in range(len(recent_ticks) - 20):  # Need at least 20 ticks for ATR
            window_ticks = recent_ticks[i:i+20]
            if len(window_ticks) >= 20:
                prices = [t.mid_price for t in window_ticks]
                if len(prices) >= 20:
                    returns = np.diff(prices)
                    atr = np.std(returns) if len(returns) > 0 else 0
                    atr_values.append(atr)

        if len(atr_values) < 10:
            return 'NORMAL'  # Insufficient data for regime detection

        # Current ATR from microstructure
        current_atr = microstructure.get('atr', np.std(atr_values))

        # Calculate percentiles
        volatility_high_percentile = self.config.get('volatility_high_percentile', 85)
        volatility_low_percentile = self.config.get('volatility_low_percentile', 20)

        high_threshold = np.percentile(atr_values, volatility_high_percentile)
        low_threshold = np.percentile(atr_values, volatility_low_percentile)

        # Spread analysis for anomaly detection
        spreads = [t.spread for t in recent_ticks[-50:]]  # Last 50 ticks
        if len(spreads) > 0:
            avg_spread = np.mean(spreads)
            current_spread = microstructure.get('avg_spread', avg_spread)
            max_spread_multiplier = self.config.get('max_spread_multiplier', 2.0)

            # Check for spread anomaly (broker issues, news events, etc.)
            if current_spread > avg_spread * max_spread_multiplier:
                return 'ANOMALY'

        # Determine regime based on ATR percentiles
        if current_atr >= high_threshold:
            return 'HIGH_VOLATILITY'
        elif current_atr <= low_threshold:
            return 'LOW_VOLATILITY'
        else:
            return 'NORMAL'
    
    def generate_signal(self, microstructure: Dict) -> Optional[Signal]:
        """Generate trading signal based on microstructure analysis
        
        IMPORTANT: If ML Prediction is ENABLED, ALL signals MUST be assisted by ML results!
        ML is mandatory when enable_ml=True, not optional.
        """
        if not microstructure:
            return None
        
        current_tick = self.last_tick
        if current_tick is None:
            return None
        
        # ============================================
        # MARKET REGIME DETECTION
        # ============================================
        current_regime = self.detect_market_regime(microstructure)

        # Log regime changes only when regime actually changes
        if not hasattr(self, '_last_regime') or self._last_regime != current_regime:
            logger.info(f"📊 Market regime changed to: {current_regime}")
            self._last_regime = current_regime

        # Block trading in ANOMALY regime (spread spikes, broker issues, etc.)
        if current_regime == 'ANOMALY':
            logger.debug(f"🚫 Trading blocked: Market in ANOMALY regime")
            return None
        
        # ✅ FIX #5: Block signals when circuit breaker is triggered
        if self.risk_manager.circuit_breaker_triggered:
            logger.debug(f"🚫 Trading blocked: Circuit breaker TRIGGERED")
            return None
        
        # ============================================
        # CHECK IF ML IS ENABLED AND WARN IF NOT READY
        # ============================================
        enable_ml = self.config.get('enable_ml', False)
        ml_ready = self.ml_predictor is not None and self.ml_predictor.is_trained
        
        if enable_ml and not ml_ready:
            # ML is enabled but not ready - log warning once
            if not hasattr(self, '_ml_not_ready_logged'):
                logger.warning(f"⚠️  ML Prediction ENABLED but model NOT YET TRAINED!")
                logger.warning(f"    Training is required before signals use ML assistance.")
                logger.warning(f"    Please train the model first using the ML Training tab.")
                self._ml_not_ready_logged = True
        
        # Signal generation parameters
        min_delta_threshold = self.config.get('min_delta_threshold', 100)
        min_velocity_threshold = float(self.config.get('min_velocity_threshold', 0.00001))
        spread_threshold = self.config.get('max_spread', 0.0001)
        
        # Check spread condition with rate-limited logging
        if microstructure['avg_spread'] > spread_threshold:
            self.log_spread_reject(microstructure['avg_spread'], spread_threshold)
            return None
        
        signal_strength = 0.0
        signal_type = None
        reason = []
        
        # --- Ambil indikator dari microstructure ---
        ema_fast = microstructure.get('ema_fast', np.nan)
        ema_slow = microstructure.get('ema_slow', np.nan)
        rsi = microstructure.get('rsi', np.nan)
        atr_val = microstructure.get('atr', np.nan)
        momentum_val = microstructure.get('momentum', np.nan)
        price = current_tick.mid_price if current_tick else np.nan
        rsi_overbought = self.config.get('rsi_overbought', 70)
        rsi_oversold = self.config.get('rsi_oversold', 30)

        # --- Order flow signal ---
        if microstructure['cumulative_delta'] > min_delta_threshold:
            # Tambah filter EMA, RSI, Momentum untuk BUY
            if (
                not np.isnan(ema_fast) and not np.isnan(ema_slow) and not np.isnan(rsi) and not np.isnan(momentum_val)
                and price > ema_fast > ema_slow
                and rsi < rsi_overbought
                and momentum_val > 0
            ):
                signal_strength += 0.4
                signal_type = 'BUY'
                reason.append(f"Delta+ & EMA/RSI/Mom OK: Δ={microstructure['cumulative_delta']:.0f}, EMAf={ema_fast:.2f}, EMAs={ema_slow:.2f}, RSI={rsi:.1f}, Mom={momentum_val:.5f}")
            else:
                reason.append(f"Delta+ but filter fail: EMA/RSI/Mom")
        elif microstructure['cumulative_delta'] < -min_delta_threshold:
            # Tambah filter EMA, RSI, Momentum untuk SELL
            if (
                not np.isnan(ema_fast) and not np.isnan(ema_slow) and not np.isnan(rsi) and not np.isnan(momentum_val)
                and price < ema_fast < ema_slow
                and rsi > rsi_oversold
                and momentum_val < 0
            ):
                signal_strength += 0.4
                signal_type = 'SELL'
                reason.append(f"Delta- & EMA/RSI/Mom OK: Δ={microstructure['cumulative_delta']:.0f}, EMAf={ema_fast:.2f}, EMAs={ema_slow:.2f}, RSI={rsi:.1f}, Mom={momentum_val:.5f}")
            else:
                reason.append(f"Delta- but filter fail: EMA/RSI/Mom")

        # --- Momentum signal (tambahan, tetap pakai price_velocity untuk penguat) ---
        if microstructure['price_velocity'] > min_velocity_threshold:
            signal_strength += 0.3
            if signal_type is None:
                signal_type = 'BUY'
            elif signal_type == 'BUY':
                signal_strength += 0.1
            reason.append(f"Positive momentum: {microstructure['price_velocity']:.6f}")
        elif microstructure['price_velocity'] < -min_velocity_threshold:
            signal_strength += 0.3
            if signal_type is None:
                signal_type = 'SELL'
            elif signal_type == 'SELL':
                signal_strength += 0.1
            reason.append(f"Negative momentum: {microstructure['price_velocity']:.6f}")
        
        # Volatility check
        if microstructure['volatility'] > AUTO_MAX_VOLATILITY:
            signal_strength *= 0.5
            reason.append("High volatility - reduced confidence")

        # ============================================
        # HYBRID 6 ENGINE LIVE MARKET GATE
        # ============================================
        if self.hybrid_decision_engine and self.hybrid_decision_engine.enabled:
            try:
                market_snapshot = {
                    'symbol': self.symbol,
                    'price': float(current_tick.mid_price if current_tick else price or 0.0),
                    'ema_fast': float(ema_fast) if not np.isnan(ema_fast) else float(current_tick.ask if current_tick else price or 0.0),
                    'ema_slow': float(ema_slow) if not np.isnan(ema_slow) else float(current_tick.bid if current_tick else price or 0.0),
                    'adx': float(microstructure.get('adx', 25.0) or 25.0),
                    'rsi': float(rsi) if not np.isnan(rsi) else 50.0,
                    'roc': float(momentum_val) if not np.isnan(momentum_val) else 0.0,
                    'spread': float(microstructure.get('avg_spread', 0.0) or 0.0),
                    'tick_momentum': float(microstructure.get('price_velocity', 0.0) or 0.0),
                    'support': float(price or 0.0) * 0.999,
                    'resistance': float(price or 0.0) * 1.001,
                    'atr': float(atr_val) if not np.isnan(atr_val) else 0.0001,
                    'mean_price': float(price or 0.0),
                    'upper_band': float(price or 0.0) * 1.001,
                    'lower_band': float(price or 0.0) * 0.999,
                    'samples': 60,
                    'trend_score': float(microstructure.get('trend_score', 0.0) or 0.0),
                    'momentum': float(momentum_val) if not np.isnan(momentum_val) else 0.0,
                    'market_regime': current_regime,
                }
                hybrid_result = self.hybrid_decision_engine.analyze_market(market_snapshot)
                if hybrid_result.get('final_decision') in {'BUY', 'SELL'}:
                    hybrid_direction = str(hybrid_result.get('final_decision')).upper()
                    if signal_type is None:
                        signal_type = hybrid_direction
                        signal_strength = max(signal_strength, float(hybrid_result.get('decision_score', 0.0) or 0.0))
                        reason.append(f"Hybrid 6 Engine live veto: {hybrid_direction} [{hybrid_result.get('decision_score', 0.0):.2f}]")
                    elif signal_type != hybrid_direction and float(hybrid_result.get('decision_score', 0.0) or 0.0) >= 0.55:
                        signal_type = hybrid_direction
                        signal_strength = max(signal_strength, float(hybrid_result.get('decision_score', 0.0) or 0.0))
                        reason.append(f"Hybrid 6 Engine overrode signal: {hybrid_direction} [{hybrid_result.get('decision_score', 0.0):.2f}]")
                    else:
                        reason.append(f"Hybrid 6 Engine aligned: {hybrid_direction} [{hybrid_result.get('decision_score', 0.0):.2f}]")
                else:
                    reason.append(f"Hybrid 6 Engine HOLD: {hybrid_result.get('reason', 'neutral')}")
            except Exception as e:
                logger.warning(f"Hybrid engine evaluation failed: {e}")
        
        # ============================================
        # ML PREDICTION (MANDATORY IF enable_ml=True)
        # ============================================
        if enable_ml:
            # ML is ENABLED - MUST use ML to assist decision
            if ml_ready:
                # Model is trained and ready
                try:
                    # Prepare features for ML prediction
                    features = self.ml_predictor.prepare_realtime_features(current_tick, microstructure)
                    ml_direction_num, ml_confidence = self.ml_predictor.predict(features)
                    
                    # Convert ML direction: 1 = BUY, 0/-1 = SELL
                    ml_direction = 'BUY' if ml_direction_num == 1 else 'SELL'
                    
                    # Enhance signal strength based on ML prediction
                    if signal_type and ml_direction == signal_type:
                        # ML agrees with technical signal - boost confidence significantly
                        signal_strength = min(1.0, signal_strength + (ml_confidence * 0.4))
                        reason.append(f"✅ ML AGREED: {ml_direction} confidence {ml_confidence:.2f}")
                    elif signal_type and ml_direction != signal_type:
                        # ML disagrees - reduce confidence significantly
                        signal_strength *= (1.0 - ml_confidence * 0.4)
                        reason.append(f"⚠️  ML DISAGREED: Technical {signal_type} vs ML {ml_direction} ({ml_confidence:.2f})")
                    elif not signal_type and ml_confidence > 0.6:
                        # No technical signal but strong ML signal - ACCEPT ML signal
                        signal_type = ml_direction
                        signal_strength = ml_confidence * 0.8  # ML-driven signal, use higher confidence
                        reason.append(f"📊 ML SIGNAL ONLY: {ml_direction} confidence {ml_confidence:.2f}")
                    else:
                        # Weak technical signal or weak ML confidence
                        reason.append(f"📊 ML analyzed: {ml_direction} ({ml_confidence:.2f}) - no override")
                        
                except Exception as e:
                    logger.error(f"❌ ML prediction ERROR: {e}")
                    reason.append(f"ML ERROR: {str(e)}")
            else:
                # ML enabled but model not trained - reject signal with warning
                reason.append("⚠️  ML ENABLED but MODEL NOT TRAINED - signal rejected")
                # Return None to reject all signals until ML is trained
                if not hasattr(self, '_ml_training_required_logged'):
                    logger.error(f"🚨 SIGNAL REJECTION: ML enabled but model not trained!")
                    logger.error(f"   Please train ML model first via ML Training tab!")
                    self._ml_training_required_logged = True
                return None
        else:
            # ML is not enabled - use technical signals only
            reason.append("ML Prediction DISABLED")
        
        # Close opposing positions, or pass the opposite signal to the reversal handler.
        if self.position_type is not None and signal_strength > 0.6:
            is_opposite_signal = (
                (self.position_type == 'BUY' and signal_type == 'SELL')
                or (self.position_type == 'SELL' and signal_type == 'BUY')
            )
            if is_opposite_signal:
                if self.config.get('enable_reversal', False):
                    reason.append(f"Reversal: {self.position_type} to {signal_type}")
                else:
                    return Signal(
                        timestamp=time.time(),
                        signal_type='CLOSE',
                        strength=signal_strength,
                        price=current_tick.bid if signal_type == 'SELL' else current_tick.ask,
                        stop_loss=0,
                        take_profit=0,
                        volume=self.position_volume,
                        reason="Opposite signal detected; reversal disabled"
                    )
        
        # Generate new signal
        min_strength = float(self.config.get('min_signal_strength', AUTO_MIN_SIGNAL_STRENGTH))
        
        if signal_type and signal_strength >= min_strength:
            # Calculate SL/TP with minimum distance based on stops level
            atr = microstructure['volatility'] * 10
            
            # Get SL multiplier from config (default 2.0)
            sl_multiplier = self.config.get('sl_multiplier', 50.0)
            
            # Calculate minimum distance based on stops level
            min_distance = self.stops_level * self.symbol_point if self.stops_level > 0 else 0.5
            
            # Ensure SL distance is at least min_distance + some buffer
            sl_distance = max(
                atr * sl_multiplier,  # Use configurable multiplier
                microstructure['avg_spread'] * 5,
                min_distance * 1.2  # 20% buffer above minimum
            )
            
            # Calculate TP based on mode
            tp_mode = self.config.get('tp_mode', 'RiskReward')
            
            if tp_mode == 'FixedDollar':
                # TP based on dollar amount
                tp_dollar = self.config.get('tp_dollar_amount', 0.5)
                volume = self.config.get('default_volume', 0.01)
                
                # Get symbol info for calculation
                symbol_info = mt5.symbol_info(self.symbol)
                if symbol_info and symbol_info.trade_contract_size > 0:
                    # For commodities/metals: Profit = price_diff × volume × contract_size
                    # Therefore: price_diff = profit / (volume × contract_size)
                    contract_size = symbol_info.trade_contract_size
                    tp_distance_raw = tp_dollar / (volume * contract_size)
                    
                    # Ensure TP distance meets minimum required distance
                    if tp_distance_raw < min_distance:
                        tp_distance = min_distance * 1.2  # Use min distance with buffer
                        actual_profit = tp_distance * volume * contract_size
                        logger.warning(f"TP target ${tp_dollar:.2f} too small (needs {tp_distance_raw:.5f}).Using min distance {tp_distance:.5f} (≈${actual_profit:.2f})")
                    else:
                        tp_distance = tp_distance_raw
                        logger.debug(f"TP Mode: FixedDollar (${tp_dollar:.2f}) = {tp_distance:.5f} price distance")
                else:
                    # Fallback to risk:reward if symbol info unavailable
                    tp_distance = sl_distance * self.config.get('risk_management_rr_ratio', 3.0)
                    logger.warning(f"Failed to get symbol info, using Risk:Reward")
            else:
                # TP based on Risk:Reward ratio (default)
                tp_distance = sl_distance * self.config.get('risk_management_rr_ratio', 3.0)
            
            if signal_type == 'BUY':
                price = current_tick.ask
                sl = price - sl_distance
                tp = price + tp_distance
            else:
                price = current_tick.bid
                sl = price + sl_distance
                tp = price - tp_distance
            
            logger.debug(f"SL/TP: distance={sl_distance:.5f} (min={min_distance:.5f}), TP distance={tp_distance:.5f}")
            
            # Increment signals generated counter
            self.signals_generated += 1
            
            # Apply regime-based volume adjustment
            base_volume = self.config.get('default_volume', 0.01)
            adjusted_volume = base_volume
            
            # Reduce volume in HIGH_VOLATILITY regime (adaptive risk management)
            if current_regime == 'HIGH_VOLATILITY':
                adjusted_volume = base_volume * 0.5  # 50% reduction
                reason.append(f"High volatility regime: volume {base_volume:.3f} → {adjusted_volume:.3f}")
            
            # ============================================
            # ENSEMBLE DECISION ENGINE: Apply voting logic
            # ============================================
            if self.decision_engine and self.decision_engine.enabled:
                # Get ML prediction for ensemble voting
                ml_signal = None
                ml_confidence = 0.0
                
                if enable_ml and ml_ready:
                    try:
                        features = self.ml_predictor.prepare_realtime_features(current_tick, microstructure)
                        ml_direction_num, ml_conf = self.ml_predictor.predict(features)
                        ml_signal = 'BUY' if ml_direction_num == 1 else 'SELL'
                        ml_confidence = ml_conf
                    except Exception as e:
                        logger.debug(f"ML prediction failed for ensemble: {e}")
                
                # Determine microstructure state for ensemble
                microstructure_state = 'NORMAL'
                if current_regime == 'ANOMALY':
                    microstructure_state = 'ANOMALY'
                
                # Make ensemble decision
                voting_result = self.decision_engine.make_decision(
                    rule_signal=signal_type,
                    ml_signal=ml_signal,
                    ml_confidence=ml_confidence,
                    microstructure_state=microstructure_state
                )
                
                # Log voting breakdown
                breakdown = self.decision_engine.get_voting_breakdown(voting_result)
                logger.info(f"🎯 Ensemble Decision: {breakdown['final_decision']} | "
                          f"Score: {breakdown['decision_score']:.2f} | "
                          f"Rule: {breakdown['rule_vote']} | "
                          f"ML: {breakdown['ml_vote'] or 'N/A'} ({breakdown['ml_confidence']:.2f}) | "
                          f"Micro: {breakdown['microstructure_state']}")
                
                # Only proceed if ensemble decision is BUY or SELL
                if voting_result.final_decision not in ['BUY', 'SELL']:
                    logger.debug(f"🚫 Ensemble veto: {voting_result.reason}")
                    return None
                
                # Update signal type and reason with ensemble result
                signal_type = voting_result.final_decision
                reason.append(f"Ensemble: {voting_result.reason}")

            if not self._htf_allows_signal(signal_type):
                return None
            if self.config.get('htf_filter_enabled', True):
                reason.append("HTF filter: direction allowed")
            
            return Signal(
                timestamp=time.time(),
                signal_type=signal_type,
                strength=signal_strength,
                price=price,
                stop_loss=sl,
                take_profit=tp,
                volume=adjusted_volume,
                reason=" | ".join(reason),
                microstructure=microstructure
            )
        elif signal_type:
            now = time.monotonic()
            last_warning = getattr(self, '_last_weak_signal_warning_at', 0.0)
            if now - last_warning >= 10.0:
                logger.warning(f"⚠️ WEAK SIGNAL: {signal_type} | Strength: {signal_strength:.2f} < {min_strength:.2f}")
                logger.warning(f"   Thresholds: Delta={min_delta_threshold} | Velocity={min_velocity_threshold:.6f}")
                logger.warning(f"   Actuals: Delta={microstructure['cumulative_delta']:.0f} | Velocity={microstructure['price_velocity']:.6f}")
                self._last_weak_signal_warning_at = now
        else:
            # No signal type at all - log very occasionally to show thresholds
            if np.random.random() < 0.01:  # 1% of the time
                logger.info(f"🔍 No signal criteria met.Need: Delta>{min_delta_threshold} OR Velocity>{min_velocity_threshold:.6f}")
                logger.info(f"   Current: Delta={microstructure['cumulative_delta']:.0f} | Velocity={microstructure['price_velocity']:.6f}")
        
        return None
    
    def verify_position_exists(self) -> bool:
        """Check if position actually exists in MT5"""
        try:
            positions = mt5.positions_get(symbol=self.symbol)
            if positions is None:
                return False
            
            # Check if any position matches our magic number
            magic = self.config.get('magic_number', 2026002)
            for pos in positions:
                if pos.magic == magic:
                    return True
            
            return False
            
        except Exception as e:
            logger.error(f"Error checking position: {e}")
            return False
    
    @staticmethod
    def _prepare_reversal_signal(signal: Signal) -> Signal:
        """Preserve correct BUY/SELL SL and TP placement during a reversal."""
        if signal is None:
            return None

        price = float(signal.price)
        stop_loss = float(signal.stop_loss)
        take_profit = float(signal.take_profit)

        if signal.signal_type == 'BUY':
            if stop_loss >= price or take_profit <= price:
                logger.warning(
                    "Reversal BUY signal had invalid SL/TP placement; keeping original signal values "
                    "was safer than swapping them"
                )
                return None
        elif signal.signal_type == 'SELL':
            if stop_loss <= price or take_profit >= price:
                logger.warning(
                    "Reversal SELL signal had invalid SL/TP placement; keeping original signal values "
                    "was safer than swapping them"
                )
                return None

        return signal

    def handle_reversal_signal(self, new_signal: Signal) -> Optional[bool]:
        """Close this bot's positions and open the opposite signal when enabled."""
        if not self.config.get('enable_reversal', False):
            return None

        if not self.position_type or self.position_type == new_signal.signal_type:
            return None

        now = time.time()
        today = time.strftime('%Y-%m-%d', time.localtime(now))
        if getattr(self, '_reversal_day', None) != today:
            self._reversal_day = today
            self.reversal_stats['daily_reversals'] = 0

        max_daily_reversals = int(self.config.get('max_daily_reversals', 5) or 0)
        if max_daily_reversals > 0:
            if self.reversal_stats['daily_reversals'] >= max_daily_reversals:
                logger.warning(
                    "✗ Reversal aborted: daily reversal limit reached "
                    f"({self.reversal_stats['daily_reversals']}/{max_daily_reversals})"
                )
                return False

        cooldown_seconds = float(self.config.get('reversal_cooldown_seconds', 30.0) or 0.0)
        elapsed = now - float(self.reversal_stats.get('last_reversal_time', 0.0) or 0.0)
        if cooldown_seconds > 0 and elapsed < cooldown_seconds:
            remaining = cooldown_seconds - elapsed
            logger.warning(
                f"✗ Reversal aborted: cooldown active ({remaining:.1f}s remaining)"
            )
            return False

        try:
            logger.info(f"🔄 Reversal triggered: {self.position_type} → {new_signal.signal_type}")

            reversal_signal = self._prepare_reversal_signal(new_signal)
            if reversal_signal is not None:
                logger.info(
                    "🔁 Reversal order corrected: SL/TP swapped to keep opposite-side risk aligned "
                    f"(SL={reversal_signal.stop_loss:.5f}, TP={reversal_signal.take_profit:.5f})"
                )

            magic = self.config.get('magic_number', 2026002)
            positions = mt5.positions_get(symbol=self.symbol) or []
            positions_to_close = [position for position in positions if position.magic == magic]
            if not positions_to_close:
                self.position_type = None
                self.position_volume = 0.0
                self.position_price = 0.0
                return None

            closed_count = self.close_all_positions(
                reason=f"Reversal_{self.position_type}_to_{new_signal.signal_type}",
                bypass_startup_protection=True,
            )
            if closed_count != len(positions_to_close):
                logger.warning(
                    f"✗ Reversal aborted: closed {closed_count}/{len(positions_to_close)} positions"
                )
                remaining = [
                    position for position in (mt5.positions_get(symbol=self.symbol) or [])
                    if position.magic == magic
                ]
                if remaining:
                    self.position_type = (
                        'BUY' if remaining[0].type == mt5.ORDER_TYPE_BUY else 'SELL'
                    )
                    self.position_volume = sum(position.volume for position in remaining)
                    self.position_price = remaining[0].price_open
                return False

            time.sleep(0.05)
            remaining = [
                position for position in (mt5.positions_get(symbol=self.symbol) or [])
                if position.magic == magic
            ]
            if remaining:
                logger.warning(
                    f"✗ Reversal aborted: {len(remaining)} position(s) remain open after close"
                )
                self.position_type = (
                    'BUY' if remaining[0].type == mt5.ORDER_TYPE_BUY else 'SELL'
                )
                self.position_volume = sum(position.volume for position in remaining)
                self.position_price = remaining[0].price_open
                return False

            if not self.open_position(new_signal.signal_type, reversal_signal or new_signal):
                logger.warning("✗ Reversal failed: could not open reversed position")
                return False

            self.reversal_stats['total_reversals'] += 1
            self.reversal_stats['daily_reversals'] += 1
            self.reversal_stats['last_reversal_time'] = time.time()

            logger.info(f"✓ Reversal performed: opened {new_signal.signal_type} at {new_signal.price:.5f}")
            return True
        except Exception as e:
            logger.error(f"Reversal handler error: {e}")
            return False
    
    def get_reversal_stats(self) -> Dict[str, any]:
        """Get current reversal statistics"""
        return {
            'total_reversals': self.reversal_stats.get('total_reversals', 0),
            'daily_reversals': self.reversal_stats.get('daily_reversals', 0),
            'reversals_won': self.reversal_stats.get('reversals_won', 0),
            'reversals_lost': self.reversal_stats.get('reversals_lost', 0),
            'cumulative_reversal_pnl': self.reversal_stats.get('cumulative_reversal_pnl', 0.0),
            'win_rate': (self.reversal_stats.get('reversals_won', 0) / 
                        max(1, self.reversal_stats.get('total_reversals', 1))) * 100
        }
    
    def print_reversal_summary(self):
        """Print summary of reversal statistics"""
        stats = self.get_reversal_stats()
        if stats['total_reversals'] > 0:
            logger.info(f"📊 REVERSAL SUMMARY:")
            logger.info(f"   Total Reversals: {stats['total_reversals']}")
            logger.info(f"   Daily Reversals: {stats['daily_reversals']}/{self.config.get('max_daily_reversals', 5)}")
            logger.info(f"   Win Rate: {stats['win_rate']:.1f}% ({stats['reversals_won']}/{stats['total_reversals']})")
            logger.info(f"   Cumulative P&L: ${stats['cumulative_reversal_pnl']:.2f}")
        
    
    def execute_signal(self, signal: Signal) -> bool:
        """Execute trading signal with ultra-low latency"""
        start_time = time.perf_counter()
        
        try:
            if not self._htf_allows_signal(signal.signal_type):
                return False

            # ✅ CHECK: Only execute signals within allowed trading sessions
            if not self.is_trading_session_allowed():
                logger.debug(f"⏰ Signal blocked: Outside trading sessions - {signal.signal_type}")
                return False

            # ✅ CHECK: Enforce LBH recommended session if configured
            recommended_session = self.config.get('recommended_session')
            if recommended_session:
                current_sessions = self.get_current_trading_sessions()
                current_sessions_upper = [s.upper() for s in current_sessions]
                if recommended_session.strip().upper() not in current_sessions_upper:
                    logger.warning(
                        f"⚠️ Signal blocked: current session {current_sessions or ['NONE']} does not match LBH recommended session '{recommended_session}'"
                    )
                    return False
            
            # ============================================
            # ML VETO SYSTEM: Check approval for BUY/SELL signals
            # ============================================
            # ✅ FIX: Check if ML Veto is enabled before applying veto
            if self.config.get('enable_ml_veto', True) and signal.signal_type in ['BUY', 'SELL'] and self.ml_predictor is not None:
                try:
                    # Prepare features for ML veto using microstructure from signal
                    microstructure_data = signal.microstructure or {}
                    features = self.ml_predictor.prepare_realtime_features(self.last_tick, microstructure_data)
                    
                    # Get ML approval
                    approved, ml_confidence = self.ml_predictor.approve_signal(
                        signal.signal_type, features, signal.price
                    )
                    
                    if not approved:
                        logger.info(f"🚫 ML VETO: {signal.signal_type} signal rejected | "
                                  f"Confidence: {ml_confidence:.3f} | "
                                  f"Reason: {signal.reason}")
                        return False
                    
                    logger.debug(f"✅ ML VETO: {signal.signal_type} signal approved | "
                               f"Confidence: {ml_confidence:.3f}")
                    
                except Exception as e:
                    logger.error(f"ML veto check failed: {e} - proceeding with signal")
                    # Continue execution if ML veto fails (fail-safe)
            
            # For multi-position support, only verify positions exist (don't block new signals)
            if self.position_type and signal.signal_type != 'CLOSE':
                # Verify positions still exist in MT5
                if not self.config.get('dry_run_enabled', False) and not self.verify_position_exists():
                    logger.info(f"🔄 All positions closed (SL/TP hit) - Resetting internal state")
                    self.position_type = None
                    self.position_volume = 0.0
                    self.position_price = 0.0
            
            # ============================================
            # REVERSAL SYSTEM: Check if reversal is enabled and signal is opposite to current position
            # ============================================
            if signal.signal_type in ['BUY', 'SELL']:
                reversal_result = self.handle_reversal_signal(signal)
                if reversal_result is not None:
                    if not reversal_result:
                        return False
                    # Reversal was processed successfully
                    exec_time = (time.perf_counter() - start_time) * 1000
                    self.execution_times.append(exec_time)
                    logger.info(f"✓ Reversal completed | Time: {exec_time:.2f}ms | Reason: {signal.reason}")
                    return True
            
            if signal.signal_type == 'CLOSE':
                result = self.close_position()
            elif signal.signal_type == 'BUY':
                result = self.open_position('BUY', signal)
            elif signal.signal_type == 'SELL':
                result = self.open_position('SELL', signal)
            else:
                return False
            
            # Track execution time
            exec_time = (time.perf_counter() - start_time) * 1000  # milliseconds
            self.execution_times.append(exec_time)
            
            if result:
                logger.info(f"✓ Executed {signal.signal_type} | "
                          f"Price: {signal.price:.5f} | "
                          f"Strength: {signal.strength:.2f} | "
                          f"Time: {exec_time:.2f}ms | "
                          f"Reason: {signal.reason}")
            
            return result
            
        except Exception as e:
            logger.error(f"Execution error: {e}")
            return False
    
    def get_total_floating_loss(self) -> float:
        """Return the net floating loss across every open account position."""
        try:
            positions = mt5.positions_get()
            if positions is None:
                last_error = mt5.last_error() if hasattr(mt5, "last_error") else "unknown MT5 error"
                raise RuntimeError(f"MT5 positions_get() failed: {last_error}")

            if not positions:
                return 0.0

            total_floating_pnl = 0.0
            for position in positions:
                total_floating_pnl += (
                    float(position.profit)
                    + float(getattr(position, "swap", 0.0))
                )

            return max(0.0, -total_floating_pnl)

        except Exception as exc:
            logger.error(f"Error calculating floating loss: {exc}")
            raise
    
    def get_total_floating_profit(self) -> float:
            """
            Calculate total floating profit (all positions, profit+loss) MINUS commission
            
            Returns:
                float: Net floating profit after deducting commission
            """
            try:
                positions = mt5.positions_get(symbol=self.symbol)
                if positions is None or len(positions) == 0:
                    return 0.0
                
                magic = self.config.get('magic_number', 2026002)
                total_profit = 0.0
                position_count = 0
                
                # Sum up all position profits
                for pos in positions:
                    if pos.magic == magic:
                        total_profit += pos.profit
                        position_count += 1
                
                # Deduct commission
                commission_per_trade = float(self.config.get('commission_per_trade', 0.0))
                total_commission = commission_per_trade * position_count
                
                # Net profit = gross profit - commission
                net_profit = total_profit - total_commission
                
                # Log occasionally for debugging (every 100th check)
                if hasattr(self, '_profit_check_counter'):
                    self._profit_check_counter += 1
                else:
                    self._profit_check_counter = 0
                
                if self._profit_check_counter % 100 == 0:
                    logger.debug(f"💰 Floating Profit:  Gross=${total_profit:.2f}, "
                                f"Commission=${total_commission:.2f} ({position_count} pos × ${commission_per_trade:.2f}), "
                                f"Net=${net_profit:.2f}")
                
                return net_profit
                
            except Exception as e: 
                logger.error(f"Error calculating floating profit: {e}")
                return 0.0
    
    def close_all_positions(self, reason: str = "Target reached", bypass_startup_protection: bool = False) -> int:
        """Close all positions with our magic number"""
        try:
            magic = self.config.get('magic_number', 2026002)
            positions = mt5.positions_get(symbol=self.symbol)
            
            if positions is None or len(positions) == 0:
                return 0
            
            closed_count = 0
            total_profit = 0.0
            total_commission = 0.0  # ✅ Tambahkan tracker komisi
            
            # ✅ Check dry run mode
            dry_run_enabled = self.config.get('dry_run_enabled', False)
            
            for position in positions:
                if position.magic != magic:
                    continue
                if not bypass_startup_protection and self._is_startup_position_loss_protected(position):
                    logger.warning(
                        "[Aventa Risk] Automatic close skipped for startup position %s: net floating P&L is negative (reason: %s)",
                        position.ticket,
                        reason,
                    )
                    continue
                
                # Send close order for this position
                close_type = mt5.ORDER_TYPE_SELL if position.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY
                price = mt5.symbol_info_tick(self.symbol).bid if position.type == mt5.ORDER_TYPE_BUY else mt5.symbol_info_tick(self.symbol).ask

                filling_mode_str = self.config.get('filling_mode', 'FOK')
                filling_mode = self.get_filling_mode(filling_mode_str)

                request = {
                    "action": mt5.TRADE_ACTION_DEAL,
                    "symbol": self.symbol,
                    "volume": position.volume,
                    "type": close_type,
                    "position": position.ticket,
                    "price": price,
                    "deviation": self.config.get('slippage', 10),
                    "magic": self.config.get('magic_number', 2026002),
                    "comment": "AvHFTPro2027_CLOSE",
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": filling_mode,
                }

                # ✅ Dry run check
                if dry_run_enabled:
                    logger.warning(f"🔴 [DRY RUN] Position #{position.ticket} close simulated: CLOSE {position.volume}")
                    class DryRunResult:
                        retcode = 10009  # TRADE_RETCODE_DONE
                    result = DryRunResult()
                else:
                    result = mt5.order_send(request)
                
                if result.retcode == mt5.TRADE_RETCODE_DONE:
                    closed_count += 1
                    total_profit += position.profit
                    self._startup_position_tickets.discard(int(position.ticket))
                    self._forget_tracked_position(position)
                    
                    # ✅ Hitung komisi per posisi
                    commission_per_trade = self.config.get('commission_per_trade', 0.0)
                    total_commission += commission_per_trade
                    
                    logger.info(f"✓ Posisi #{position.ticket} berhasil ditutup: "
                            f"Profit=${position.profit:.2f} | "
                            f"Commission=${commission_per_trade:.2f}")
                    
                    if self.telegram_callback:
                        # Get account info right after position close
                        try:
                            account_info = mt5.account_info()
                            if account_info:
                                balance = account_info.balance
                                equity = account_info.equity
                                free_margin = account_info.margin_free
                                margin = account_info.margin
                                margin_level = (equity / margin) * 100 if margin and margin > 0 else 0
                                logger.info(f"Account info fetched for close: Balance={balance:.2f}, Equity={equity:.2f}, Free Margin={free_margin:.2f}, Margin Level={margin_level:.2f}%")
                            else:
                                logger.warning("MT5 account_info() returned None during position close")
                                balance = equity = free_margin = margin_level = None
                        except Exception as e:
                            logger.error(f"Failed to get account info during position close: {e}")
                            balance = equity = free_margin = margin_level = None

                        # Get total volume traded today
                        try:
                            total_volume_today = self.get_today_total_volume()
                            if total_volume_today is None:
                                logger.warning("Total volume today is unavailable")
                            else:
                                logger.info(f"Total volume today: {total_volume_today:.2f}")
                        except Exception as e:
                            logger.error(f"Failed to get total volume today: {e}")
                            total_volume_today = None

                        self.telegram_callback(
                            signal_type="close_position",
                            symbol=self.symbol,
                            ticket=position.ticket,
                            profit=position.profit,
                            volume=position.volume,
                            balance=balance,
                            equity=equity,
                            free_margin=free_margin,
                            margin_level=margin_level,
                            total_volume_today=total_volume_today,
                            dry_run=dry_run_enabled
                        )
            
            if closed_count > 0:
                # ✅ Hitung net profit (setelah komisi)
                net_profit = total_profit - total_commission
                
                logger.info(f"🎯 SEMUA POSISI DITUTUP: {closed_count} posisi berhasil ditutup")
                logger.info(f"   Gross Profit: ${total_profit:.2f}")
                logger.info(f"   Total Commission: ${total_commission:.2f}")
                logger.info(f"   NET PROFIT: ${net_profit:.2f} 💰")
                logger.info(f"   Alasan: {reason}")

                if dry_run_enabled:
                    self._reset_fibonacci_lot_state()
                else:
                    self._sync_owned_position_state()
            
            return closed_count
            
        except Exception as e:
            logger.error(f"Close all positions error: {e}")
            return 0
    
    def validate_and_adjust_volume(self, symbol: str, requested_volume: float) -> Optional[float]:
        """
        ✅ VALIDATE AND ADJUST VOLUME SESUAI BROKER REQUIREMENTS
        
        Perbaikan untuk error: Order gagal 10014 - Invalid volume
        """
        try:
            # Get symbol info dari MT5
            symbol_info = mt5.symbol_info(symbol)
            
            if symbol_info is None:
                logger.error(f"❌ Symbol info tidak tersedia: {symbol}")
                return None
            
            # Extract requirements dari MT5
            min_volume = symbol_info.volume_min
            max_volume = symbol_info.volume_max
            volume_step = symbol_info.volume_step
            
            logger.debug(f"""
        📊 Volume Requirements untuk {symbol}:
        • Min: {min_volume}
        • Max: {max_volume}
        • Step: {volume_step}
        • Requested: {requested_volume}
        """)
            
            # 1️⃣ CHECK MINIMUM VOLUME
            if requested_volume < min_volume:
                logger.warning(f"⚠️ Volume {requested_volume} < minimum {min_volume}")
                # Gunakan minimum volume
                adjusted_volume = min_volume
                logger.warning(f"✅ Adjusted ke minimum: {adjusted_volume}")
                return adjusted_volume
            
            # 2️⃣ CHECK MAXIMUM VOLUME
            if requested_volume > max_volume:
                logger.warning(f"⚠️ Volume {requested_volume} > maximum {max_volume}")
                # Gunakan maximum volume
                adjusted_volume = max_volume
                logger.warning(f"✅ Capped ke maximum: {adjusted_volume}")
                return adjusted_volume
            
            # 3️⃣ ADJUST KE VOLUME STEP (ROUND DOWN untuk safety)
            # Contoh: jika step=0.01, volume 0.125 → round ke 0.12
            if volume_step > 0:
                # Round DOWN to nearest step
                adjusted_volume = (requested_volume // volume_step) * volume_step
                
                if abs(adjusted_volume - requested_volume) > 0.0001:  # Jika ada perbedaan
                    logger.warning(f"⚠️ Volume {requested_volume} bukan kelipatan {volume_step}")
                    logger.warning(f"✅ Adjusted ke: {adjusted_volume}")
                else:
                    adjusted_volume = requested_volume
            else:
                adjusted_volume = requested_volume
            
            # 3.5️⃣ APPLY LBH LOT RANGE RECOMMENDATIONS
            recommended_min_lot = self.config.get('recommended_min_lot', 0.0)
            recommended_max_lot = self.config.get('recommended_max_lot', 0.0)
            if recommended_min_lot and adjusted_volume < recommended_min_lot:
                logger.warning(f"⚠️ Volume {adjusted_volume} below LBH recommended min lot {recommended_min_lot}")
                adjusted_volume = recommended_min_lot
                logger.warning(f"✅ Adjusted to LBH min lot: {adjusted_volume}")
            if recommended_max_lot and adjusted_volume > recommended_max_lot:
                logger.warning(f"⚠️ Volume {adjusted_volume} above LBH recommended max lot {recommended_max_lot}")
                adjusted_volume = recommended_max_lot
                logger.warning(f"✅ Capped to LBH max lot: {adjusted_volume}")
            
            # 4️⃣ FINAL CHECK - pastikan dalam range
            if min_volume <= adjusted_volume <= max_volume:
                logger.info(f"✅ Final volume VALID: {adjusted_volume}")
                return adjusted_volume
            else:
                logger.error(f"❌ Final volume {adjusted_volume} still invalid!")
                return None
                
        except Exception as e:
            logger.error(f"❌ Volume validation error: {e}")
            return None
    
    def open_position(self, order_type: str, signal: Signal) -> bool:
        """Open new position"""
        if not self._htf_allows_signal(order_type):
            return False

        # Check floating loss limit
        max_floating_loss = self.config.get('max_floating_loss', 500)
        try:
            current_floating_loss = self.get_total_floating_loss()
        except Exception as exc:
            logger.error(
                f"[Aventa Risk] Open positions could not be verified; entry blocked: {exc}"
            )
            return False
        
        if current_floating_loss >= max_floating_loss:
            logger.warning(f"⚠️ Floating loss udah mentok: -${current_floating_loss:.2f} >= -${max_floating_loss:.2f}")
            logger.warning(f"   Gak buka posisi baru, biar modal aman!")
            return False
        
        # Count only this bot's positions so another bot's limit stays independent.
        max_positions = self.config.get('max_positions', 3)
        magic = self.config.get('magic_number', 2026002)
        try:
            our_positions_count = self.get_current_positions_count()
        except Exception as exc:
            logger.error(
                f"[Aventa Risk] Could not verify open positions for {self.symbol} "
                f"(Magic: {magic}); entry blocked: {exc}"
            )
            return False
        
        if our_positions_count >= max_positions:
            logger.warning(
                f"⚠️ Jumlah posisi udah maksimal: {our_positions_count}/{max_positions} "
                f"(Symbol: {self.symbol}, Magic: {magic})"
            )
            return False

        # Enforcement: floating loss hard block
        floating_pnl = self.get_floating_pnl()
        max_floating_loss = self.config.get("max_floating_loss", 0)

        max_floating_profit = self.config.get("max_floating_profit", 0)
        if max_floating_profit > 0 and floating_pnl >= max_floating_profit:
            logger.warning(
                f"🎯 TAKE PROFIT TARGET HIT - CLOSING ALL POSITIONS"
            )
            self.close_all_positions()
            return

        logger.info(
            f"📈 Coba buka posisi {signal.signal_type}..."
            f"(Floating Loss: ${floating_pnl:.2f}/${max_floating_loss:.2f})"
        )

        # Enforcement: daily loss hard block
        daily_pnl = self.get_today_closed_pnl()
        max_daily_loss = self.config.get("max_daily_loss", 0)

        if daily_pnl is None:
            logger.error("[Aventa Risk] Existing daily P&L could not be verified; entry blocked")
            return False

        logger.info(
            f"📅 PnL hari ini: ${daily_pnl:.2f} / -${max_daily_loss:.2f}"
        )

        if max_daily_loss > 0 and daily_pnl <= -max_daily_loss:
            logger.warning(
                f"🚨 MAX DAILY LOSS HIT: {daily_pnl:.2f}/{max_daily_loss:.2f}"
            )
            if self.risk_manager:
                self.risk_manager.trigger_circuit_breaker(
                    f"Daily loss exceeded: {daily_pnl:.2f}"
                )
            return False

        # ✅ Enforcement: Daily target profit check (NEW)
        daily_target_profit = self.config.get("daily_target_profit", 0)
        if daily_target_profit > 0 and daily_pnl >= daily_target_profit:
            logger.warning(
                f"🎯 DAILY TARGET PROFIT HIT: ${daily_pnl:.2f} >= ${daily_target_profit:.2f}"
            )
            logger.warning(
                f"   Trading PAUSED until tomorrow - Target reached!"
            )
            if self.risk_manager:
                self.risk_manager.trigger_circuit_breaker(
                    f"Daily target profit reached: ${daily_pnl:.2f}"
                )
            return False

        # Enforcement: daily trade count hard block
        daily_trades = self.get_today_trade_count()
        max_daily_trades = self.config.get("max_daily_trades", 0)
        max_trades_per_session = self.config.get("max_trades_per_session", 0)

        if daily_trades is None:
            logger.error("[Aventa Risk] Daily trade history cannot be verified; entry blocked")
            return False

        logger.info(
            f"📊 Trading hari ini: {daily_trades}/{max_daily_trades}"
        )

        if max_daily_trades > 0 and daily_trades >= max_daily_trades:
            logger.warning(
                f"🚨 MAX DAILY TRADES HIT: {daily_trades}/{max_daily_trades}"
            )
            # Hanya warning, tidak close all dan tidak trigger circuit breaker
            return False

        if max_trades_per_session > 0 and daily_trades >= max_trades_per_session:
            logger.warning(
                f"🚨 LBH max trades per session reached: {daily_trades}/{max_trades_per_session}"
            )
            return False

        # Check daily volume limit
        daily_volume = self.get_today_total_volume()
        max_daily_volume = self.config.get("max_daily_volume", 0)

        if daily_volume is None:
            logger.error("[Aventa Risk] Daily volume history cannot be verified; entry blocked")
            return False

        if max_daily_volume > 0 and daily_volume >= max_daily_volume:
            logger.warning(
                f"🚨 MAX DAILY VOLUME HIT: {daily_volume:.2f}/{max_daily_volume:.2f}"
            )
            return False

        # Enforcement: max total position volume will be checked after volume validation
        # because LBH may adjust or clamp the requested lot size.

        # Calculate real drawdown before entry
        # ✅ Reset daily stats if it's a new day
        self.reset_daily_stats()
        
        current_equity = self.get_account_equity()

        # ✅ CRITICAL FIX: Use risk_manager's proper daily drawdown calculation
        # This ensures drawdown is from TODAY's opening, not previous day's peak
        drawdown_pct = 0.0
        if self.risk_manager:
            drawdown_pct = self.risk_manager.calculate_daily_drawdown(current_equity)
        else:
            # Fallback if risk_manager not available
            if self.peak_equity > 0:
                drawdown_pct = ((self.peak_equity - current_equity) / self.peak_equity) * 100

        logger.info(
            f"📉 Daily Drawdown: {drawdown_pct:.2f}% (Today's Opening: ${self.risk_manager.daily_opening_balance:.2f})"
        )

        # Enforcement: max daily drawdown
        max_dd = self.config.get("max_drawdown_pct", 0)

        if max_dd > 0 and drawdown_pct >= max_dd:
            logger.warning(
                f"🚨 MAX DAILY DRAWDOWN HIT: {drawdown_pct:.2f}% / {max_dd:.2f}%"
            )
            if self.risk_manager:
                self.risk_manager.trigger_circuit_breaker(
                    f"Daily Drawdown exceeded {drawdown_pct:.2f}%"
                )
            return False

        # Prepare request
        try:
            symbol_info = mt5.symbol_info(self.symbol)
            if symbol_info is None:
                return False

            if self.config.get('fibonacci_lot_enabled', False):
                if self.config.get('dry_run_enabled', False):
                    if self.position_type is None and self._fibonacci_lot_entry_count:
                        self._fibonacci_lot_entry_count = 0
                        self._persist_fibonacci_lot_state()
                else:
                    positions = mt5.positions_get(symbol=self.symbol)
                    if positions is None:
                        logger.error(
                            "[Fibonacci Lot] Could not verify open positions; entry sequence was not advanced"
                        )
                        return False
                    self._sync_owned_position_state(positions)

                entry_index = self._fibonacci_lot_entry_count
                multiplier = self._fibonacci_lot_multiplier(entry_index)
                signal.volume = self._fibonacci_adjusted_volume(
                    signal.volume,
                    entry_index,
                    float(symbol_info.volume_max),
                )
                logger.info(
                    "[Fibonacci Lot] Entry %d uses %dx lot multiplier; requested volume %.4f",
                    entry_index + 1,
                    multiplier,
                    signal.volume,
                )

            risk_managed_volume = None
            if self.config.get('use_risk_management', True):
                risk_managed_volume = self._prepare_risk_managed_order(order_type, signal, symbol_info)
                if risk_managed_volume is None:
                    return False
            
            # Validate TP distance before sending order
            min_required = self.stops_level * self.symbol_point if self.stops_level > 0 else 0.5
            tp_distance = abs(signal.price - signal.take_profit)
            sl_distance = abs(signal.price - signal.stop_loss)
            
            if tp_distance < min_required:
                logger.error(f"❌ TP distance too small: {tp_distance:.5f} < {min_required:.5f}")
                logger.error(f"   This should not happen! Check generate_signal() TP calculation")
                logger.error(f"   TP Mode: {self.config.get('tp_mode', 'RiskReward')}, Target: ${self.config.get('tp_dollar_amount', 0.5):.2f}")
                return False
            
            if sl_distance < min_required:
                logger.error(f"❌ SL distance too small: {sl_distance:.5f} < {min_required:.5f}")
                return False
            
            # Get filling mode from config
            filling_mode_str = self.config.get('filling_mode', 'FOK')
            filling_mode = self.get_filling_mode(filling_mode_str)
            
            # ✅ VALIDATE AND ADJUST VOLUME BEFORE SENDING ORDER
            requested_volume = risk_managed_volume if risk_managed_volume is not None else signal.volume
            validated_volume = self.validate_and_adjust_volume(self.symbol, requested_volume)
            
            if validated_volume is None or validated_volume <= 0:
                logger.error(f"❌ Volume validation failed untuk {self.symbol}")
                logger.error(f"   Requested: {signal.volume}, Could not validate")
                return False

            if risk_managed_volume is not None and abs(validated_volume - risk_managed_volume) > 1e-8:
                logger.error("[Aventa Risk] ENTRY BLOCKED | Reason: Volume validation changed risk-calculated lot")
                return False
            
            logger.info(f"📊 Using validated volume: {validated_volume} (requested: {signal.volume})")

            # Enforcement: max total position volume using actual validated volume
            current_volume = self.get_total_position_volume()
            max_position_size = self.config.get("max_position_size", 0)
            if max_position_size > 0 and (current_volume + validated_volume) > max_position_size:
                logger.warning(
                    f"🚫 MAX POSITION SIZE HIT: {current_volume + validated_volume:.2f}/{max_position_size:.2f} lots"
                )
                return False
            
            # Prepare request dengan validated volume
            request = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": self.symbol,
                "volume": float(validated_volume),  # ✅ USE VALIDATED VOLUME
                "type": mt5.ORDER_TYPE_BUY if order_type == 'BUY' else mt5.ORDER_TYPE_SELL,
                "price": float(signal.price),  # ✅ ENSURE FLOAT
                "sl": float(signal.stop_loss),  # ✅ ENSURE FLOAT
                "tp": float(signal.take_profit),  # ✅ ENSURE FLOAT
                "deviation": self.config.get('slippage', 10),
                "magic": self.config.get('magic_number', 2026002),
                "comment": f"AvHFTPro2027_{order_type}",
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": filling_mode,
            }

            # =============================
            # HARD SAFETY CHECK (FINAL FIX)
            # =============================

            # Cooldown anti spam HFT
            now = time.time()
            if now - self.last_trade_time < self.min_trade_interval:
                return False

            current_positions = self.get_current_positions_count()

            # ✅ FIX: Get current account balance for proper drawdown calculation
            account_info = mt5.account_info()
            account_balance = account_info.balance if account_info else 0.0

            allowed, reason = True, ""
            if self.risk_manager:
                allowed, reason = self.risk_manager.validate_trade(
                    trade_type=signal.signal_type,
                    volume=validated_volume,
                    current_positions=current_positions,
                    account_balance=account_balance
                )

            if not allowed:
                logger.warning(f"🚫 TRADE BLOCKED | {reason}")
                return False

            if self.config.get('use_risk_management', True) and not self._validate_final_risk_state(
                order_type, signal, validated_volume, symbol_info
            ):
                return False

            if getattr(self, "_magic_reindex_paused", False):
                logger.info(
                    "[Aventa Risk] New entry blocked while Magic Number waits for old positions to close"
                )
                return False

            # =============================
            # CHECK DRY RUN MODE
            # =============================
            dry_run_enabled = self.config.get('dry_run_enabled', False)
            
            if dry_run_enabled:
                # ✅ DRY RUN MODE: Simulate order without executing
                logger.warning(f"🔴 [DRY RUN] Position open simulated: {order_type} @ {signal.price:.5f} Vol={signal.volume}")
                logger.warning(f"   SL={signal.stop_loss:.5f} | TP={signal.take_profit:.5f}")
                
                # Simulate successful execution
                class DryRunResult:
                    def __init__(self, price):
                        self.retcode = 10009  # TRADE_RETCODE_DONE
                        self.price = price
                
                result = DryRunResult(signal.price)
                
                # Increment trade counter
                self.bot_trades_today += 1
                self.last_trade_time = time.time()
                self.position_type = order_type
                self.position_volume = signal.volume
                self.position_price = result.price
                self._record_fibonacci_lot_entry()
                
                # PPO initialization
                if self.ppo_agent:
                    self.ppo_trade_start_time = time.time()
                    self.ppo_last_action_time = time.time()
                    self.ppo_action_count = 0
                    self.ppo_entry_ml_confidence = 0.0
                    if hasattr(signal, 'ml_confidence'):
                        self.ppo_entry_ml_confidence = signal.ml_confidence
                    elif self.ml_predictor and hasattr(self.ml_predictor, 'last_confidence'):
                        self.ppo_entry_ml_confidence = self.ml_predictor.last_confidence
                    self.ppo_last_sl = signal.stop_loss
                    self.ppo_entry_tp = signal.take_profit
                
                # Exit ML initialization
                if self.exit_ml_predictor:
                    self.exit_ml_trade_start_time = time.time()
                    self.exit_ml_last_check_time = time.time()
                    self.exit_ml_check_count = 0
                    self.exit_ml_entry_price = result.price
                
                # Send Telegram notification for dry run
                if self.telegram_callback:
                    try:
                        account_info = mt5.account_info()
                        if account_info:
                            balance = account_info.balance
                            equity = account_info.equity
                            free_margin = account_info.margin_free
                            margin = account_info.margin
                            margin_level = (equity / margin) * 100 if margin and margin > 0 else 0
                        else:
                            balance = equity = free_margin = margin_level = None
                    except Exception as e:
                        logger.error(f"Failed to get account info during dry run: {e}")
                        balance = equity = free_margin = margin_level = None
                    
                    try:
                        total_volume_today = self.get_today_total_volume()
                    except Exception as e:
                        logger.error(f"Failed to get total volume today: {e}")
                        total_volume_today = None
                    
                    self.telegram_callback(
                        signal_type="open_position",
                        symbol=self.symbol,
                        order_type=order_type,
                        volume=signal.volume,
                        price=signal.price,
                        sl=signal.stop_loss,
                        tp=signal.take_profit,
                        balance=balance,
                        equity=equity,
                        free_margin=free_margin,
                        margin_level=margin_level,
                        total_volume_today=total_volume_today,
                        dry_run=True
                    )
                
                return True
            
            # =============================
            # EXECUTE ORDER (Live Trading)
            # =============================
            if not self._entry_order_lock.acquire(blocking=False):
                logger.warning("[Aventa Risk] Another entry is being submitted; duplicate entry blocked")
                return False
            fill_verified = True
            submission_started = False
            try:
                if getattr(self, "_magic_reindex_paused", False):
                    logger.info(
                        "[Aventa Risk] New entry blocked while Magic Number waits for old positions to close"
                    )
                    return False
                if self.config.get('use_risk_management', True):
                    if not self._refresh_entry_request_prices(order_type, signal, request, symbol_info):
                        return False
                    if not self._validate_final_risk_state(order_type, signal, validated_volume, symbol_info):
                        return False
                submission_started = True
                result = mt5.order_send(request)
                if result is None:
                    self._set_risk_entry_pause("order_send returned no result; broker execution is ambiguous")
                    logger.critical("[Aventa Risk] order_send returned no result; new entries paused pending reconciliation")
                    return False
                accepted_retcodes = (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_DONE_PARTIAL)
                if result.retcode in accepted_retcodes and self.config.get('use_risk_management', True):
                    fill_verified = self._verify_fill_and_manage_risk(
                        order_type, result, validated_volume, signal, symbol_info
                    )
                elif result.retcode == getattr(mt5, 'TRADE_RETCODE_PLACED', -1):
                    self._set_risk_entry_pause("Broker reports placed order; execution is pending")
                    logger.critical("[Aventa Risk] Broker reports a placed order; entries paused until order state is reconciled")
            finally:
                self._entry_order_lock.release()

            if result.retcode in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_DONE_PARTIAL):
                # ✅ INCREMENT BOT'S TRADE COUNTER
                self.bot_trades_today += 1
                
                self.last_trade_time = now
                self.position_type = order_type
                self.position_volume = float(getattr(result, 'volume', 0.0) or validated_volume)
                self.position_price = result.price
                self._record_fibonacci_lot_entry()
                if not fill_verified:
                    logger.critical("[Aventa Risk] Entry was filled but risk reconciliation failed; automatic entries paused")
                
                # ========================================
                # PPO STATE INITIALIZATION
                # ========================================
                if self.ppo_agent:
                    self.ppo_trade_start_time = time.time()
                    self.ppo_last_action_time = time.time()
                    self.ppo_action_count = 0
                    
                    # Store ML confidence at entry (if available)
                    self.ppo_entry_ml_confidence = 0.0
                    if hasattr(signal, 'ml_confidence'):
                        self.ppo_entry_ml_confidence = signal.ml_confidence
                    elif self.ml_predictor and hasattr(self.ml_predictor, 'last_confidence'):
                        self.ppo_entry_ml_confidence = self.ml_predictor.last_confidence
                    
                    # Store initial SL
                    self.ppo_last_sl = signal.stop_loss
                    self.ppo_entry_tp = signal.take_profit
                    
                    logger.info(f"🤖 PPO initialized: Entry confidence={self.ppo_entry_ml_confidence:.3f}, SL={self.ppo_last_sl:.5f}")
                
                # ========================================
                # EXIT ML STATE INITIALIZATION
                # ========================================
                if self.exit_ml_predictor:
                    self.exit_ml_trade_start_time = time.time()
                    self.exit_ml_last_check_time = time.time()
                    self.exit_ml_check_count = 0
                    self.exit_ml_entry_price = result.price
                    
                    logger.info(f"🎯 Exit ML initialized: Entry price={self.exit_ml_entry_price:.5f}")
                
                if result.retcode == mt5.TRADE_RETCODE_DONE_PARTIAL:
                    logger.warning(
                        f"[Aventa Risk] Partial fill accepted: {self.position_volume} lots @ {result.price:.5f}"
                    )
                logger.info(f"✓ Bot trade #{self.bot_trades_today} opened:  {order_type} @ {result.price:.5f}")
                
                # Send Telegram signal for open position
                if self.telegram_callback:
                    # Get account info for telegram signal
                    try:
                        account_info = mt5.account_info()
                        if account_info:
                            balance = account_info.balance
                            equity = account_info.equity
                            free_margin = account_info.margin_free
                            margin = account_info.margin
                            margin_level = (equity / margin) * 100 if margin and margin > 0 else 0
                            logger.info(f"Account info fetched for open: Balance={balance:.2f}, Equity={equity:.2f}, Free Margin={free_margin:.2f}, Margin Level={margin_level:.2f}%")
                        else:
                            logger.warning("MT5 account_info() returned None during position open")
                            balance = equity = free_margin = margin_level = None
                    except Exception as e:
                        logger.error(f"Failed to get account info during position open: {e}")
                        balance = equity = free_margin = margin_level = None
                    
                    # ✅ NEW: Get total volume traded today
                    try:
                        total_volume_today = self.get_today_total_volume()
                        if total_volume_today is None:
                            logger.warning("Total volume today is unavailable")
                        else:
                            logger.info(f"Total volume today: {total_volume_today:.2f}")
                    except Exception as e:
                        logger.error(f"Failed to get total volume today: {e}")
                        total_volume_today = None
                    
                    self.telegram_callback(
                        signal_type="open_position",
                        symbol=self.symbol,
                        order_type=order_type,
                        volume=signal.volume,
                        price=signal.price,
                        sl=signal.stop_loss,
                        tp=signal.take_profit,
                        balance=balance,
                        equity=equity,
                        free_margin=free_margin,
                        margin_level=margin_level,
                        total_volume_today=total_volume_today
                    )
                
                return True
            else:
                logger.warning(f"Order gagal: {result.retcode} - {result.comment}")
                
                # Detailed error info for debugging
                if result.retcode == 10014:  # Invalid volume
                    symbol_info = mt5.symbol_info(self.symbol)
                    logger.error(f"❌ Invalid volume error details:")
                    logger.error(f"  Volume sent: {validated_volume}")
                    logger.error(f"  Min volume: {symbol_info.volume_min if symbol_info else 'N/A'}")
                    logger.error(f"  Max volume: {symbol_info.volume_max if symbol_info else 'N/A'}")
                    logger.error(f"  Volume step: {symbol_info.volume_step if symbol_info else 'N/A'}")
                    logger.error(f"  💡 Try adjusting volume in config or use different broker settings")
                elif result.retcode == 10016:  # Invalid stops
                    logger.error(f"Invalid stops error details:")
                    logger.error(f"  Price: {signal.price:.5f}")
                    logger.error(f"  SL: {signal.stop_loss:.5f} (distance: {abs(signal.price - signal.stop_loss):.5f})")
                    logger.error(f"  TP: {signal.take_profit:.5f} (distance: {abs(signal.price - signal.take_profit):.5f})")
                    logger.error(f"  Min required distance: {self.stops_level * self.symbol_point:.5f} ({self.stops_level} points)")
                return False

        except Exception as e:
            if locals().get('submission_started', False):
                self._set_risk_entry_pause(f"Order submission outcome ambiguous: {e}")
            logger.error(f"Open position error: {e}")
            return False
    
    def close_position(self) -> bool:
        """Close current position (only positions with our magic number)"""
        if self.position_type is None:
            return False
        
        try:
            magic = self.config.get('magic_number', 2026002)
            positions = mt5.positions_get(symbol=self.symbol)
            
            if positions is None or len(positions) == 0:
                if self.config.get('dry_run_enabled', False):
                    self._reset_fibonacci_lot_state()
                else:
                    self.position_type = None
                return False
            
            # Select an eligible owned position without taking a startup loss automatically.
            owned_positions = [pos for pos in positions if pos.magic == magic]
            position = next(
                (
                    pos for pos in owned_positions
                    if not self._is_startup_position_loss_protected(pos)
                ),
                None,
            )
            
            if position is None:
                if owned_positions:
                    logger.warning(
                        "[Aventa Risk] Automatic close skipped: all existing positions are protected while net floating P&L is negative"
                    )
                else:
                    logger.warning(f"Nggak nemu posisi dengan magic number {magic}")
                    self._sync_owned_position_state(positions)
                return False
            
            # Prepare close request
            close_type = mt5.ORDER_TYPE_SELL if position.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY
            price = mt5.symbol_info_tick(self.symbol).bid if position.type == mt5.ORDER_TYPE_BUY else mt5.symbol_info_tick(self.symbol).ask
            
            # Get filling mode from config
            filling_mode_str = self.config.get('filling_mode', 'FOK')
            filling_mode = self.get_filling_mode(filling_mode_str)
            
            request = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": self.symbol,
                "volume": position.volume,
                "type": close_type,
                "position": position.ticket,
                "price": price,
                "deviation": self.config.get('slippage', 10),
                "magic": self.config.get('magic_number', 2026002),
                "comment": "AvHFTPro2027_CLOSE",
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": filling_mode,
            }
            
            # =============================
            # CHECK DRY RUN MODE
            # =============================
            dry_run_enabled = self.config.get('dry_run_enabled', False)
            
            if dry_run_enabled:
                # ✅ DRY RUN MODE: Simulate close without executing
                logger.warning(f"🔴 [DRY RUN] Position close simulated: CLOSE {position.volume} @ {price:.5f}")
                logger.warning(f"   Simulated P&L: ${position.profit:.2f}")
                
                # Simulate successful execution
                class DryRunResult:
                    def __init__(self, retcode):
                        self.retcode = retcode
                
                result = DryRunResult(10009)  # TRADE_RETCODE_DONE
            else:
                # Live trading
                result = mt5.order_send(request)
            
            if result.retcode == mt5.TRADE_RETCODE_DONE:
                self._forget_tracked_position(position)
                profit = position.profit

                if dry_run_enabled:
                    self._reset_fibonacci_lot_state()
                
                # Record ML evaluation outcome
                if self.ml_predictor and hasattr(self.ml_predictor, 'evaluator'):
                    try:
                        self.ml_predictor.evaluator.record_trade_outcome(price, profit)
                    except Exception as e:
                        logger.error(f"Failed to record ML trade outcome: {e}")
                
                # ✅ UPDATE BOT-SPECIFIC WIN/LOSS
                if profit > 0:
                    self.bot_wins += 1
                elif profit < 0:
                    self.bot_losses += 1

                # ✅ UPDATE: Bot's own balance (isolated from other bots)
                self.bot_balance += profit
                self.bot_closed_pnl += profit
                # ✅ UPDATE BOT-SPECIFIC DAILY PNL
                self.bot_daily_pnl += profit
                
                logger.info(f"✓ Position closed:  Profit={profit:.2f} | Bot Balance:  ${self.bot_balance:.2f}")
                
                # Send Telegram signal for close position (include account info)
                if self.telegram_callback:
                    try:
                        account_info = mt5.account_info()
                        if account_info:
                            balance = account_info.balance
                            equity = account_info.equity
                            free_margin = account_info.margin_free
                            margin = account_info.margin
                            margin_level = (equity / margin) * 100 if margin and margin > 0 else 0
                            logger.info(f"Account info fetched for close: Balance={balance:.2f}, Equity={equity:.2f}, Free Margin={free_margin:.2f}, Margin Level={margin_level:.2f}%")
                        else:
                            logger.warning("MT5 account_info() returned None during position close")
                            balance = equity = free_margin = margin_level = None
                    except Exception as e:
                        logger.error(f"Failed to get account info during position close: {e}")
                        balance = equity = free_margin = margin_level = None

                    # Get total volume traded today
                    try:
                        total_volume_today = self.get_today_total_volume()
                        if total_volume_today is None:
                            logger.warning("Total volume today is unavailable")
                        else:
                            logger.info(f"Total volume today: {total_volume_today:.2f}")
                    except Exception as e:
                        logger.error(f"Failed to get total volume today: {e}")
                        total_volume_today = None

                    self.telegram_callback(
                        signal_type="close_position",
                        symbol=self.symbol,
                        ticket=position.ticket,
                        profit=position.profit,
                        volume=position.volume,
                        balance=balance,
                        equity=equity,
                        free_margin=free_margin,
                        margin_level=margin_level,
                        total_volume_today=total_volume_today,
                        dry_run=dry_run_enabled
                    )
                
                # Record trade to risk_manager
                if self.risk_manager:
                    from risk_manager import TradeRecord
                    trade_record = TradeRecord(
                        timestamp=datetime.now(),
                        symbol=self.symbol,
                        trade_type='CLOSE',
                        volume=position.volume,
                        open_price=position.price_open,
                        close_price=position.price_current,
                        profit=profit,
                        duration=0,
                        reason='Position closed from engine'
                    )
                    self.risk_manager.record_trade(trade_record)
                
                # Log ML evaluation metrics every N trades
                if self.ml_predictor and hasattr(self.ml_predictor, 'evaluator'):
                    try:
                        log_interval = self.config.get('ml_evaluation_log_interval', 25)
                        total_trades = self.bot_wins + self.bot_losses
                        if total_trades > 0 and total_trades % log_interval == 0:
                            metrics = self.ml_predictor.evaluator.calculate_metrics()
                            if metrics:
                                logger.info(f"🤖 ML EVALUATION (Trades: {total_trades}):")
                                logger.info(f"   Precision: {metrics.get('precision', 0):.3f}")
                                logger.info(f"   Expectancy: ${metrics.get('expectancy', 0):.3f}")
                                logger.info(f"   Profit Factor: {metrics.get('profit_factor', 0):.3f}")
                                logger.info(f"   Win Rate: {metrics.get('win_rate', 0):.1%}")
                                logger.info(f"   Total P&L: ${metrics.get('total_pnl', 0):.2f}")
                                
                                # Optional CSV export
                                if self.config.get('ml_evaluation_csv_export', False):
                                    try:
                                        csv_path = self.config.get('ml_evaluation_csv_path', 'ml_evaluation.csv')
                                        self.ml_predictor.evaluator.export_to_csv(csv_path)
                                        logger.info(f"📊 ML evaluation exported to {csv_path}")
                                    except Exception as e:
                                        logger.error(f"Failed to export ML evaluation to CSV: {e}")
                    except Exception as e:
                        logger.error(f"Failed to log ML evaluation metrics: {e}")
                
                self._startup_position_tickets.discard(int(position.ticket))
                self._sync_owned_position_state()
                return True
            else:
                logger.warning(f"Gagal nutup posisi: {result.retcode} - {result.comment}")
                return False
                
        except Exception as e:
            logger.error(f"Close position error: {e}")
            return False
    
    def data_collection_loop(self):
        """Ultra-fast data collection thread"""
        logger.info("Thread pengambilan data mulai jalan!")
        
        while self.is_running:
            try:
                # Get tick data
                tick = self.get_tick_ultra_fast()
                if tick:
                    self.last_tick_received_at = time.time()
                    self.ticks_received += 1
                    self.tick_buffer.append(tick)
                    
                    # Calculate order flow
                    orderflow = self.calculate_order_flow(tick)
                    if orderflow:
                        self.orderflow_buffer.append(orderflow)
                
                # Sleep for minimal time (adjust based on broker tick frequency)
                time.sleep(0.001)  # 1ms
                
            except Exception as e:
                logger.error(f"Data collection error: {e}")
                time.sleep(0.1)
    
    def analysis_loop(self):
        """Market analysis and signal generation thread"""
        logger.info("Thread analisa jalan, siap mantau market!")
        analysis_count = 0
        last_position_check = time.time()
        position_check_interval = max(
            0.25,
            float(self.config.get('position_check_interval', 0.25)),
        )
        
        while self.is_running:
            try:
                # Periodic position sync and TP check
                current_time = time.time()
                if current_time - last_position_check >= position_check_interval:
                    # Check position status and floating loss (only our magic number)
                    magic = self.config.get('magic_number', 2026002)
                    positions = mt5.positions_get(symbol=self.symbol)
                    self._report_closed_owned_positions(positions)
                    
                    # Count only our positions
                    pos_count = 0
                    if positions:
                        for pos in positions:
                            if pos.magic == magic:
                                pos_count += 1
                    
                    floating_loss = self.get_total_floating_loss()
                    max_floating = self.config.get('max_floating_loss', 500)
                    
                    # Check floating profit target (total floating profit - commission)
                    floating_profit = self.get_total_floating_profit()  # ✅ Sudah NET (profit - commission)
                    max_profit_target = self.config.get('max_floating_profit', 0.5)
                    
                    # ✅ NEW: Check Daily Target Profit
                    realized_today = self.get_today_closed_pnl()
                    daily_pnl = None if realized_today is None else realized_today + self.get_floating_pnl()
                    daily_target_profit = self.config.get('daily_target_profit', 0)

                    if pos_count > 0:
                        commission_per_trade = self.config.get('commission_per_trade', 0.0)
                        total_commission = commission_per_trade * pos_count
                        daily_pnl_label = f"${daily_pnl:.2f}" if daily_pnl is not None else "unavailable"
                        
                        # ✅ FIXED: Added .2f to max_floating
                        logger.info(f"📊 Status Posisi: {pos_count} posisi kebuka (Magic: {magic}) | "
                                    f"Profit (NET): ${floating_profit:.2f} | "
                                    f"Daily PnL: {daily_pnl_label} | "
                                    f"Commission: ${total_commission:.2f} | "
                                    f"Rugi (NET): ${floating_loss:.2f}/${max_floating:.2f}")
                        
                        # ✅ NEW: Check Daily Target Profit FIRST (higher priority)
                        if daily_target_profit > 0 and daily_pnl is not None and daily_pnl >= daily_target_profit:
                            logger.warning(f"🎯 DAILY TARGET PROFIT REACHED: ${daily_pnl:.2f} >= ${daily_target_profit:.2f}")
                            logger.warning(f"   Tutup semua posisi - Trading target tercapai!")
                            closed = self.close_all_positions(reason=f"Daily_Target_{daily_pnl:.2f}")
                            if closed > 0:
                                logger.info(f"✓ Berhasil nutup {closed} posisi - Daily target tercapai!")
                        # ✅ UNIFIED CHECK: Gunakan config max_profit_target (hapus hardcoded $1)
                        elif floating_profit >= max_profit_target:
                            logger.warning(f"🎯 Target profit tercapai: ${floating_profit:.2f} >= ${max_profit_target:.2f} (SETELAH KOMISI)")
                            logger.warning(f"   Total Commission Paid: ${total_commission:.2f}")
                            logger.warning(f"   Tutup semua posisi biar profitnya nggak ilang!")
                            closed = self.close_all_positions(reason=f"Profit_Target_{floating_profit:.2f}_net")
                            if closed > 0:
                                logger.info(f"✓ Berhasil nutup {closed} posisi")
                        # Reset state if no positions exist
                        if not self.verify_position_exists():
                            logger.info(f"🔄 Semua posisi udah ditutup - Reset ulang state")
                            self.position_type = None
                            self.position_volume = 0.0
                            self.position_price = 0.0
                    
                    last_position_check = current_time
                
                # ========================================
                # PPO POSITION MANAGEMENT (PRIMARY)
                # ========================================
                if self.ppo_agent and self.position_type is not None:
                    try:
                        current_time = time.time()
                        action_interval = self.config.get('ppo_action_interval', 5)
                        
                        # Check PPO every N ticks/candles
                        if current_time - self.ppo_last_action_time >= action_interval:
                            # Get current market state
                            current_tick = mt5.symbol_info_tick(self.symbol)
                            if current_tick is None:
                                logger.debug("PPO: No tick data available")
                            else:
                                current_price = _mid_price_from_tick(current_tick)

                                # Calculate current P&L
                                if self.position_type == 'BUY':
                                    floating_pnl = (current_tick.bid - self.position_price) * self.position_volume * 100000  # Approximate for 5-digit broker
                                else:
                                    floating_pnl = (self.position_price - current_tick.ask) * self.position_volume * 100000
                                
                                # Get ATR for normalization
                                microstructure = self.analyze_microstructure()
                                current_atr = microstructure.get('atr', 0.001) if microstructure else 0.001
                                
                                # Calculate price distance from entry (normalized by ATR)
                                price_distance = abs(current_price - self.position_price) / current_atr
                                
                                # Determine market regime
                                volatility = microstructure.get('volatility', 0.001) if microstructure else 0.001
                                vol_high_pct = self.config.get('volatility_high_percentile', 85) / 100.0
                                vol_low_pct = self.config.get('volatility_low_percentile', 20) / 100.0
                                
                                if volatility > vol_high_pct:
                                    market_regime = 2  # HIGH_VOL
                                elif volatility < vol_low_pct:
                                    market_regime = 0  # LOW_VOL
                                else:
                                    market_regime = 1  # NORMAL
                                
                                # Time in trade
                                time_in_trade = current_time - self.ppo_trade_start_time
                                
                                # Create PPO state
                                ppo_state = self.ppo_trade_state_class(
                                    floating_pnl=floating_pnl,
                                    price_distance_from_entry=price_distance,
                                    current_volatility=current_atr,
                                    time_in_trade=time_in_trade,
                                    ml_confidence=self.ppo_entry_ml_confidence,
                                    market_regime=market_regime,
                                    entry_price=self.position_price,
                                    current_price=current_price,
                                    stop_loss=self.ppo_last_sl,
                                    # Original TP: deriving it from the (moving) SL gives the
                                    # wrong target once the SL has been trailed.
                                    take_profit=self.ppo_entry_tp or (
                                        self.position_price + (self.position_price - self.ppo_last_sl)
                                        * self.config.get('risk_management_rr_ratio', 3.0)
                                    ),
                                    direction=self.position_type,
                                )
                                
                                # Get PPO action
                                action_result = self.ppo_agent.predict(ppo_state)
                                
                                # Execute action if valid
                                if action_result.action_taken != 0:  # Not HOLD
                                    executed = self._execute_ppo_action(action_result, current_tick)
                                    if executed:
                                        self.ppo_action_count += 1
                                        logger.info(f"🤖 PPO Action #{self.ppo_action_count}: {action_result.action_taken} - {action_result.reason}")
                                        # Skip Exit ML check this cycle since PPO took action
                                        self.ppo_last_action_time = current_time
                                        continue
                                
                                self.ppo_last_action_time = current_time
                                
                    except Exception as e:
                        logger.error(f"PPO position management error: {e}")
                
                # ========================================
                # EXIT ML TIMING DECISIONS (SECONDARY - only if PPO not enabled)
                # ========================================
                if self.exit_ml_predictor and self.position_type is not None and not self.ppo_agent:
                    try:
                        current_time = time.time()
                        check_interval = self.config.get('exit_ml_check_interval', 1)  # Check every N seconds
                        
                        # Check exit ML every N seconds during open position
                        if current_time - self.exit_ml_last_check_time >= check_interval:
                            # Get current market state
                            current_tick = mt5.symbol_info_tick(self.symbol)
                            if current_tick is None:
                                logger.debug("Exit ML: No tick data available")
                            else:
                                current_price = _mid_price_from_tick(current_tick)

                                # Calculate current position metrics
                                time_in_trade = (current_time - self.exit_ml_trade_start_time) / 60
                                timeframe_minutes = timeframe_to_minutes(
                                    self.config.get('timeframe', 'M5')
                                )
                                holding_bars = (
                                    current_time - self.exit_ml_trade_start_time
                                ) / (timeframe_minutes * 60)
                                min_holding_bars = int(
                                    self.config.get('exit_ml_min_holding', 3)
                                )
                                if min_holding_bars < 1:
                                    raise ValueError("Exit ML minimum holding must be at least one bar.")
                                
                                # Get ATR for normalization
                                microstructure = self.analyze_microstructure()
                                current_atr = microstructure.get('atr', 0.001) if microstructure else 0.001
                                
                                # Calculate floating P&L normalized by ATR
                                if self.position_type == 'BUY':
                                    floating_pnl_raw = (current_tick.bid - self.exit_ml_entry_price) * self.position_volume * 100000
                                else:
                                    floating_pnl_raw = (self.exit_ml_entry_price - current_tick.ask) * self.position_volume * 100000
                                
                                floating_pnl_norm = floating_pnl_raw / (current_atr * abs(self.position_volume) * 100000) if current_atr > 0 else floating_pnl_raw
                                
                                # Price distance from entry in ATR units
                                price_distance_atr = abs(current_price - self.exit_ml_entry_price) / current_atr if current_atr > 0 else 0
                                
                                # Momentum change (simplified)
                                momentum_change = microstructure.get('price_velocity', 0) if microstructure else 0
                                
                                # Market regime
                                volatility = microstructure.get('volatility', 0.001) if microstructure else 0.001
                                vol_high_pct = self.config.get('volatility_high_percentile', 85) / 100.0
                                vol_low_pct = self.config.get('volatility_low_percentile', 20) / 100.0
                                
                                market_regime = 1  # NORMAL
                                if volatility > vol_high_pct:
                                    market_regime = 2  # HIGH_VOL
                                elif volatility < vol_low_pct:
                                    market_regime = 0  # LOW_VOL
                                
                                # Create exit trade state
                                from exit_ml_predictor import ExitTradeState
                                exit_state = ExitTradeState(
                                    floating_pnl=floating_pnl_norm,
                                    price_distance_from_entry=price_distance_atr,
                                    time_in_trade=time_in_trade,
                                    current_volatility=current_atr,
                                    candle_momentum=(
                                        microstructure.get('momentum', 0) / current_atr
                                        if microstructure and current_atr > 0 else 0.0
                                    ),
                                    momentum_change=momentum_change,
                                    market_regime=market_regime,
                                    entry_price=self.exit_ml_entry_price,
                                    current_price=current_price
                                )
                                
                                # Get exit decision
                                if holding_bars < min_holding_bars:
                                    from exit_ml_predictor import ExitDecision
                                    exit_decision = ExitDecision(
                                        should_exit=False,
                                        confidence=0.0,
                                        reason=(
                                            f"minimum holding not reached "
                                            f"({int(holding_bars)}/{min_holding_bars} bars)"
                                        ),
                                    )
                                else:
                                    exit_decision = self.exit_ml_predictor.should_exit_position(exit_state)
                                
                                # Execute exit if decision is to exit
                                if exit_decision.should_exit:
                                    logger.info(f"🎯 Exit ML Decision: EXIT position | Confidence: {exit_decision.confidence:.3f} | Reason: {exit_decision.reason}")
                                    
                                    # Close the position
                                    success = self.close_position()
                                    if success:
                                        self.exit_ml_check_count += 1
                                        logger.info(f"✅ Exit ML successfully closed position #{self.exit_ml_check_count}")
                                    else:
                                        logger.warning("❌ Exit ML failed to close position")
                                else:
                                    logger.debug(f"Exit ML: HOLD | Confidence: {exit_decision.confidence:.3f}")
                                
                                self.exit_ml_last_check_time = current_time
                                
                    except Exception as e:
                        self.exit_ml_last_check_time = time.time()
                        logger.error(f"Exit ML timing decision error: {e}")
                
                # Analyze market microstructure
                microstructure = self.analyze_microstructure()
                
                if microstructure:
                    analysis_count += 1
                    self.analysis_iterations = analysis_count
                    
                    # ========================================
                    # NEWS FILTER CHECK - BEFORE SIGNAL GENERATION
                    # ========================================
                    news_trading_allowed = True
                    news_reason = "News filter disabled"
                    
                    if self.news_filter:
                        news_trading_allowed, news_reason = self.news_filter.should_allow_trading()
                        
                        news_status = self.news_filter.get_status_info()
                        status_key = (
                            news_status.get('state'),
                            news_status.get('events_loaded', 0),
                            news_status.get('reason'),
                        )
                        if status_key != self._news_status_last or analysis_count % 500 == 0:
                            logger.info(
                                "📰 News Status: %s | Enabled: %s | Events: %s | Calendar: %s%s",
                                news_status.get('state', 'UNKNOWN'),
                                news_status.get('enabled', False),
                                news_status.get('events_loaded', 0),
                                news_status.get('calendar_path') or 'unavailable',
                                f" | Reason: {news_status['reason']}" if news_status.get('reason') else '',
                            )
                            self._news_status_last = status_key
                    
                    if not news_trading_allowed:
                        logger.warning(f"🚫 Trading blocked by news filter: {news_reason}")
                        # Skip signal generation during high-impact news
                        continue
                    
                    # Generate signal
                    signal = self.generate_signal(microstructure)
                    
                    if signal:
                        # Apply news-based modifiers to signal
                        if self.news_filter:
                            modifiers = self.news_filter.get_trading_modifiers()
                            if modifiers:
                                if 'volume_multiplier' in modifiers:
                                    signal.news_volume_multiplier = min(
                                        1.0, max(0.0, float(modifiers['volume_multiplier']))
                                    )
                                    logger.info(
                                        "📊 News modifier queued: risk-sized volume cap %.2fx | %s",
                                        signal.news_volume_multiplier, modifiers.get('reason', '')
                                    )
                                
                                # Modify ML confidence threshold if applicable
                                if 'ml_confidence_threshold' in modifiers and hasattr(signal, 'ml_confidence'):
                                    # This would require modifying the Signal class to include ML confidence
                                    pass
                        
                        # Add to signal queue
                        if not self.signal_queue.full():
                            self.signal_queue.put(signal)
                            logger.info(f"📊 SINYAL DIBUAT: {signal.signal_type} | "
                                      f"Kekuatan: {signal.strength:.2f} | "
                                      f"Harga: {signal.price:.5f} | "
                                      f"Alasan: {signal.reason}")
                        else:
                            logger.warning("Antrian sinyal penuh, skip dulu ya")
                    else:
                        # Log every 10 analyses with diagnostics
                        if analysis_count % 10 == 0:
                            logger.info(f"⏳ [{analysis_count}] Spread: {microstructure['avg_spread']:.5f} | "
                                      f"Delta: {microstructure['cumulative_delta']:.0f} | "
                                      f"Velocity: {microstructure['price_velocity']:.6f} | "
                                      f"Volatility: {microstructure['volatility']:.5f}")
                        # Log every 50 for summary
                        if analysis_count % 50 == 0:
                            logger.info(f"⏳ Analyzing market...({analysis_count} analyses, no strong signal yet)")
                else:
                    logger.debug("Waiting for sufficient tick data...")
                
                # Analysis frequency
                time.sleep(self.config.get('analysis_interval', 0.1))  # 100ms
                
            except Exception as e:
                logger.error(f"Analysis error: {e}")
                time.sleep(0.2)
    
    def execution_loop(self):
        """Signal execution thread"""
        logger.info("Thread eksekusi sinyal udah nyala!")
        
        while self.is_running:
            try:
                # Get signal from queue
                if not self.signal_queue.empty():
                    signal = self.signal_queue.get(timeout=1)
                    
                    # Execute signal
                    self.execute_signal(signal)
                else:
                    time.sleep(0.01)  # 10ms
                    
            except Exception as e:
                logger.error(f"Execution loop error: {e}")
                time.sleep(0.1)
    
    def _capture_session_baseline(self):
        account = mt5.account_info()
        positions = mt5.positions_get(symbol=self.symbol)
        if account is None or positions is None:
            logger.error(
                "Could not capture session baseline for %s (account=%s, positions=%s): %s",
                self.symbol,
                account is not None,
                positions is not None,
                mt5.last_error(),
            )
            self.session_started_at = None
            self.session_start_balance = None
            self.session_start_floating = 0.0
            self.session_start_position_ids = set()
            return

        magic = int(self.config.get('magic_number', 2026002))
        owned_positions = [
            position for position in positions
            if getattr(position, 'magic', None) == magic
            and getattr(position, 'symbol', None) == self.symbol
        ]
        position_ids = set()
        for position in owned_positions:
            position_id = getattr(position, 'identifier', None)
            if position_id is None:
                position_id = getattr(position, 'ticket', None)
            if position_id is not None:
                position_ids.add(position_id)

        self.session_start_balance = float(account.balance)
        self.session_start_floating = sum(
            float(getattr(position, 'profit', 0.0) or 0.0)
            + float(getattr(position, 'swap', 0.0) or 0.0)
            for position in owned_positions
        )
        self.session_start_position_ids = position_ids
        self.session_started_at = datetime.now(timezone.utc)
        self.bot_initial_balance = self.session_start_balance
        logger.info(
            "Session baseline captured for %s (Magic %s): balance $%.2f, bot floating $%.2f",
            self.symbol,
            magic,
            self.session_start_balance,
            self.session_start_floating,
        )

    def start(self, progress_callback=None):
        """Start HFT engine"""
        logger.info("=" * 60)
        logger.info("Mesin Aventa HFT Pro 2027 siap tempur!")
        logger.info("=" * 60)
        
        if not self.initialize(progress_callback=progress_callback):
            logger.error("Failed to initialize")
            return False
        
        self._capture_session_baseline()
        self.is_running = True
        self._report_startup_progress(
            progress_callback,
            "Starting market-data, analysis, and execution threads.",
        )
        
        # Start threads
        self.data_thread = threading.Thread(target=self.data_collection_loop, daemon=True)
        self.analysis_thread = threading.Thread(target=self.analysis_loop, daemon=True)
        self.execution_thread = threading.Thread(target=self.execution_loop, daemon=True)
        
        self.data_thread.start()
        self.analysis_thread.start()
        self.execution_thread.start()
        
        logger.info("✓ Semua thread udah jalan semua!")
        logger.info(f"  Simbol: {self.symbol}")
        logger.info(f"  Interval analisa: {self.config.get('analysis_interval', 0.1)} detik")
        logger.info(f"  Volume default: {self.config.get('default_volume', 0.01)}")
        logger.info(
            "  Kekuatan sinyal minimal: %s",
            self.config.get('min_signal_strength', AUTO_MIN_SIGNAL_STRENGTH),
        )
        logger.info(
            "  Minimum price velocity: %s",
            self.config.get('min_velocity_threshold', 0.00001),
        )
        logger.info(f"  Risk/Reward: {self.config.get('risk_management_rr_ratio', 3.0)}")
        logger.info(f"  Floating Loss Maks: ${self.config.get('max_floating_loss', 500):.2f}")
        logger.info(f"  Target Take Profit: ${self.config.get('max_floating_profit', 0.5):.2f} (Close All)")
        logger.info("")
        logger.info("🔍 Nunggu sinyal trading...")
        logger.info("   Bot bakal entry kalau:")
        logger.info("   • Delta order flow lewat ambang")
        logger.info("   • Momentum harga kenceng")
        logger.info("   • Spread masih aman")
        logger.info("   • Kekuatan sinyal cukup")
        logger.info("")
        
        return True
    
    def stop(self):
        """Stop HFT engine (TIDAK MENUTUP POSISI!)"""
        logger.info("🛑 Stopping HFT engine...")
        self.is_running = False
        
        try:
            # Wait for threads to finish
            if self.data_thread:
                self.data_thread.join(timeout=5)
            if self.analysis_thread:
                self.analysis_thread.join(timeout=5)
            if self.execution_thread:
                self.execution_thread.join(timeout=5)
            
            # ✅ FIX:  JANGAN tutup posisi ketika stop!
            # Posisi tetap terbuka dan bisa dikelola manual atau bot lain
            if self.position_type:
                magic = self.config.get('magic_number', 2026002)
                logger.info(f"⚠️ Bot stopped - {self.position_type} position remains open (Magic: {magic})")
                logger.info(f"   Volume: {self.position_volume} | Entry: {self.position_price:.5f}")
                logger.info(f"   💡 Manage position manually or restart bot to continue")
            
            # ✅ FIX #7: Stop MT5 Connection Pool health check
            if self.mt5_pool:
                try:
                    self.mt5_pool.stop_health_check()
                    logger.info("✓ MT5 Connection Pool health check stopped")
                except Exception as e:
                    logger.warning(f"⚠️ Error stopping pool: {e}")
        finally:
            # ✅ FIX #3: ALWAYS shutdown MT5, even if error above
            try:
                mt5.shutdown()
                logger.info("✓ MT5 connection closed")
            except Exception as e:
                logger.error(f"Error during MT5 shutdown: {e}")
            finally:
                logger.info("✓ Engine stopped (positions remain active)")
    
    def train_ppo_model(self, trades_df=None):
        """Train PPO model from historical trades"""
        if not self.ppo_agent:
            logger.warning("PPO agent not initialized")
            return False
        
        try:
            from ppo_agent import PPOTrainer
            
            trainer = PPOTrainer(self.config)
            
            if trades_df is None:
                # Get trades from database or MT5 history
                logger.info("No trades data provided, attempting to collect from MT5 history...")
                # This would need implementation to collect historical trades
                logger.warning("PPO training requires historical trade data - implement trade collection")
                return False
            
            trainer.train_from_historical_trades(trades_df)
            logger.info("PPO model training completed")
            return True
            
        except Exception as e:
            logger.error(f"PPO training failed: {e}")
            return False
    
    def _execute_ppo_action(self, action_result, current_tick) -> bool:
        """Execute PPO action result"""
        try:
            if action_result.action_taken == 1:  # CLOSE POSITION
                # Close the position
                success = self.close_position()
                if success:
                    logger.info(f"🤖 PPO CLOSED position: P&L will be recorded on close")
                return success
                
            elif action_result.action_taken == 2:  # MOVE SL TO BREAKEVEN
                if action_result.new_sl is not None:
                    success = self._modify_stop_loss(action_result.new_sl)
                    if success:
                        self.ppo_last_sl = action_result.new_sl
                        logger.info(f"🤖 PPO moved SL to breakeven: {action_result.new_sl:.5f}")
                    return success
                    
            elif action_result.action_taken == 3:  # TRAIL SL
                if action_result.new_sl is not None:
                    success = self._modify_stop_loss(action_result.new_sl)
                    if success:
                        self.ppo_last_sl = action_result.new_sl
                        logger.info(f"🤖 PPO trailed SL: {action_result.new_sl:.5f}")
                    return success
                    
            return False
            
        except Exception as e:
            logger.error(f"PPO action execution error: {e}")
            return False
    
    def _modify_stop_loss(self, new_sl: float) -> bool:
        """Modify stop loss of current position"""
        try:
            magic = self.config.get('magic_number', 2026002)
            positions = mt5.positions_get(symbol=self.symbol)
            
            if positions is None or len(positions) == 0:
                return False
            
            # Find our position
            position = None
            for pos in positions:
                if pos.magic == magic:
                    position = pos
                    break
            
            if position is None:
                return False
            
            symbol_info = mt5.symbol_info(self.symbol)
            if symbol_info is not None:
                new_sl = round(float(new_sl), int(symbol_info.digits))

            # Prepare modify request
            request = {
                "action": mt5.TRADE_ACTION_SLTP,
                "symbol": self.symbol,
                "position": position.ticket,
                "sl": new_sl,
                "tp": position.tp,  # Keep existing TP
            }
            
            result = mt5.order_send(request)
            
            if result.retcode == mt5.TRADE_RETCODE_DONE:
                logger.debug(f"✓ SL modified to {new_sl:.5f}")
                return True
            else:
                logger.warning(f"Failed to modify SL: {result.retcode} - {result.comment}")
                return False
                
        except Exception as e:
            logger.error(f"Modify SL error: {e}")
            return False
    
    def get_performance_stats(self) -> Dict:
        """Get performance statistics"""
        trades, wins, losses, daily_pnl = self.get_today_trade_stats()
        win_rate = (wins / trades * 100) if trades > 0 else 0.0
        pos_type, pos_vol = self.get_current_position_info()

        return {
            "tick_latency_avg_us": np.mean(self.latency_samples) if self.latency_samples else 0,
            "tick_latency_max_us": max(self.latency_samples) if self.latency_samples else 0,
            "tick_latency_min_us": min(self.latency_samples) if self.latency_samples else 0,
            "execution_time_avg_ms": np.mean(self.execution_times) if self.execution_times else 0,
            "execution_time_max_ms": max(self.execution_times) if self.execution_times else 0,
            "ticks_processed": len(self.tick_buffer),
            "signals_generated": self.signals_generated,
            "trades_today": trades,
            "daily_pnl": daily_pnl,
            "win_rate": win_rate,
            "current_position": pos_type,
            "position_volume": pos_vol
        }
    
    def get_performance_snapshot(self):
        """Get bot-specific performance snapshot with ACTUAL MT5 floating P&L"""
        
        # ✅ GET TODAY'S STATS INCLUDING ACTUAL FLOATING P&L
        trades_today, bot_wins, bot_losses, daily_pnl_actual = self.get_today_trade_stats()
        total_trades = bot_wins + bot_losses
        win_rate = (bot_wins / total_trades * 100) if total_trades > 0 else 0.0
        
        # ✅ GET ONLY THIS BOT'S POSITIONS
        magic = self.config.get('magic_number', 2026002)
        positions = mt5.positions_get(symbol=self.symbol)
        
        bot_floating = 0.0
        bot_position_count = 0
        bot_position_type = "None"
        bot_position_volume = 0.0
        
        if positions:
            for pos in positions:
                if pos.magic == magic:  # ✅ ONLY THIS BOT! 
                    bot_floating += pos.profit
                    bot_position_count += 1
                    if bot_position_count == 1:  # First position
                        bot_position_type = "BUY" if pos.type == mt5.ORDER_TYPE_BUY else "SELL"
                        bot_position_volume = pos.volume
        
        # ✅ GET GLOBAL ACCOUNT BALANCE (shared)
        account = mt5.account_info()
        global_balance = account.balance if account else 0.0
        
        # ✅ CALCULATE BOT-SPECIFIC EQUITY
        # Equity = Global Balance + This Bot's Floating P&L
        bot_equity = global_balance + bot_floating
        
        # ✅ CALCULATE BOT-SPECIFIC DRAWDOWN
        if bot_equity > self.bot_peak_balance:
            self.bot_peak_balance = bot_equity
        
        bot_drawdown = 0.0
        if self.bot_peak_balance > 0:
            bot_drawdown = ((self.bot_peak_balance - bot_equity) / self.bot_peak_balance) * 100

        return {
            # ✅ BOT-SPECIFIC TRADING STATS WITH ACTUAL FLOATING P&L
            "trades_today": trades_today,
            "wins":  bot_wins,
            "losses": bot_losses,
            "win_rate": win_rate,
            "daily_pnl": daily_pnl_actual,  # ✅ NOW INCLUDES FLOATING FROM OPEN POSITIONS
            "current_position": bot_position_type,
            "position_volume": bot_position_volume,
            
            # Signals
            "signals_generated": self.signals_generated,
            
            # Performance
            "tick_latency_avg": np.mean(self.latency_samples) if self.latency_samples else 0,
            "tick_latency_max": max(self.latency_samples) if self.latency_samples else 0,
            "exec_time_avg": np.mean(self.execution_times) if self.execution_times else 0,
            "exec_time_max": max(self.execution_times) if self.execution_times else 0,
            "ticks_processed": len(self.tick_buffer),
            
            # ✅ BOT-SPECIFIC ACCOUNT METRICS
            "balance": global_balance,  # Global (shared across all bots)
            "equity": bot_equity,       # Bot-specific (balance + this bot's floating)
            "floating":  bot_floating,   # Only this bot's floating P&L
            "drawdown": bot_drawdown    # Bot-specific drawdown
        }

    def get_current_positions_count(self):
        positions = mt5.positions_get(symbol=self.symbol)
        if positions is None:
            last_error = mt5.last_error() if hasattr(mt5, "last_error") else "unknown MT5 error"
            raise RuntimeError(f"MT5 positions_get() failed: {last_error}")
        magic = self.config.get('magic_number', 2026002)
        return sum(1 for position in positions if position.magic == magic)

    def get_floating_pnl(self):
        positions = mt5.positions_get(symbol=self.symbol)
        if positions is None:
            return 0.0

        floating = 0.0
        magic = self.config.get('magic_number', 2026002)
        for p in positions:
            if p.magic == magic:
                floating += float(p.profit) + float(getattr(p, 'swap', 0.0))
        return floating

    @cache_with_ttl(ttl_seconds=2.0)
    def get_session_profit_snapshot(self):
        """Return realized and net P&L attributed to this bot since its last start."""
        if self.session_started_at is None or self.session_start_balance is None:
            return None

        now = datetime.now(timezone.utc)
        deals = mt5.history_deals_get(
            self.session_started_at,
            now,
            group=self.symbol,
        )
        if deals is None:
            raise RuntimeError(
                f"MT5 deal history unavailable: {mt5.last_error()}"
            )

        positions = mt5.positions_get(symbol=self.symbol)
        if positions is None:
            raise RuntimeError(
                f"MT5 positions unavailable: {mt5.last_error()}"
            )

        account = mt5.account_info()
        if account is None:
            raise RuntimeError(
                f"MT5 account information unavailable: {mt5.last_error()}"
            )

        magic = int(self.config.get('magic_number', 2026002))
        from aventa_risk_history import owned_deal_cashflow

        realized_pnl = owned_deal_cashflow(
            deals,
            magic,
            self.symbol,
            known_position_ids=self.session_start_position_ids,
        )
        current_floating = sum(
            float(getattr(position, 'profit', 0.0) or 0.0)
            + float(getattr(position, 'swap', 0.0) or 0.0)
            for position in positions
            if getattr(position, 'magic', None) == magic
            and getattr(position, 'symbol', None) == self.symbol
        )
        net_pnl = (
            realized_pnl
            + current_floating
            - self.session_start_floating
        )
        balance_change = float(account.balance) - self.session_start_balance
        equity_change = float(account.equity) - self.session_start_balance
        return {
            'start_balance': self.session_start_balance,
            'started_at': self.session_started_at,
            'balance_change': balance_change,
            'equity_change': equity_change,
            'realized_pnl': realized_pnl,
            'net_pnl': net_pnl,
        }

    @cache_with_ttl(ttl_seconds=0.5)  # Cache 500ms
    def get_today_closed_pnl(self):
        history = self._get_owned_history_audit()
        return None if history is None else float(history['audit']['daily_realized_pnl'])

    @cache_with_ttl(ttl_seconds=1.0)  # Cache 1 second
    def get_today_trade_count(self):
        history = self._get_owned_history_audit()
        if history is None:
            return None
        magic = self.config.get('magic_number', 2026002)
        return sum(
            1 for deal in history['deals']
            if deal.symbol == self.symbol
            and deal.magic == magic
            and deal.entry == mt5.DEAL_ENTRY_IN
            and history['day_start'].timestamp() <= float(getattr(deal, 'time', 0)) <= history['server_now'].timestamp()
        )

    @cache_with_ttl(ttl_seconds=1.0)
    def get_today_total_volume(self) -> Optional[float]:
        """Return today's broker-history volume closed for this bot and symbol."""
        from datetime import datetime, timezone
        from aventa_risk_history import closed_volume_today, reconstruct_owned_history

        tick = mt5.symbol_info_tick(self.symbol)
        server_now = datetime.now(timezone.utc)
        if tick is not None and getattr(tick, 'time', 0):
            server_now = datetime.fromtimestamp(float(tick.time), tz=timezone.utc)
        day_start = server_now.replace(hour=0, minute=0, second=0, microsecond=0)

        positions = mt5.positions_get(symbol=self.symbol)
        if positions is None:
            logger.error(
                "[Aventa Risk] Cannot calculate today's volume: MT5 positions query failed: %s",
                mt5.last_error(),
            )
            return None

        deals = mt5.history_deals_get(day_start, server_now)
        if deals is None:
            logger.error(
                "[Aventa Risk] Cannot calculate today's volume: MT5 deal history query failed: %s",
                mt5.last_error(),
            )
            return None

        magic = self.config.get('magic_number', 2026002)
        audit = reconstruct_owned_history(
            deals,
            magic=magic,
            symbol=self.symbol,
            open_positions=positions,
            day_start_epoch=day_start.timestamp(),
            now_epoch=server_now.timestamp(),
            entry_in=mt5.DEAL_ENTRY_IN,
            entry_out=mt5.DEAL_ENTRY_OUT,
            entry_out_by=mt5.DEAL_ENTRY_OUT_BY,
            entry_inout=mt5.DEAL_ENTRY_INOUT,
            type_buy=mt5.DEAL_TYPE_BUY,
            type_sell=mt5.DEAL_TYPE_SELL,
        )
        owner_position_ids = set(audit['owner_position_ids'])
        close_entries = (mt5.DEAL_ENTRY_OUT, mt5.DEAL_ENTRY_OUT_BY)
        open_entries = (mt5.DEAL_ENTRY_IN, mt5.DEAL_ENTRY_INOUT)

        for deal in deals:
            if (
                getattr(deal, 'symbol', None) != self.symbol
                or getattr(deal, 'entry', None) not in close_entries
            ):
                continue

            position_id = getattr(deal, 'position_id', None)
            if position_id is None:
                position_id = getattr(deal, 'identifier', None)
            if position_id is None:
                position_id = getattr(deal, 'ticket', None)
            if position_id is None:
                continue

            if getattr(deal, 'magic', None) == magic:
                owner_position_ids.add(position_id)
                continue
            if getattr(deal, 'magic', None) not in (None, 0):
                continue
            if position_id in owner_position_ids:
                continue

            position_deals = mt5.history_deals_get(position=position_id)
            if position_deals is None:
                logger.error(
                    "[Aventa Risk] Cannot verify ownership of today's close deal for position %s: %s",
                    position_id,
                    mt5.last_error(),
                )
                return None
            if any(
                getattr(position_deal, 'magic', None) == magic
                and getattr(position_deal, 'symbol', None) == self.symbol
                and getattr(position_deal, 'entry', None) in open_entries
                for position_deal in position_deals
            ):
                owner_position_ids.add(position_id)

        volume = closed_volume_today(
            deals,
            magic=magic,
            symbol=self.symbol,
            owner_position_ids=owner_position_ids,
            day_start_epoch=day_start.timestamp(),
            now_epoch=server_now.timestamp(),
            entry_out=mt5.DEAL_ENTRY_OUT,
            entry_out_by=mt5.DEAL_ENTRY_OUT_BY,
        )
        return float(volume)

    def get_today_trade_stats(self):
        """
        Calculate today's trading statistics including ACTUAL floating P&L
        
        Daily P&L = Realized P&L (closed trades) + Unrealized P&L (floating from open positions)
        This ensures Daily P&L reflects ACTUAL MT5 floating actual, not just accumulated trades
        """
        history = self._get_owned_history_audit()
        if history is None:
            return 0, 0, 0, None

        day_start_epoch = history['day_start'].timestamp()
        now_epoch = history['server_now'].timestamp()
        daily_cycles = [
            cycle for cycle in history['audit']['closed_cycles']
            if day_start_epoch <= cycle['close_time'] <= now_epoch
        ]
        magic = self.config.get('magic_number', 2026002)
        trades = sum(
            1 for deal in history['deals']
            if deal.symbol == self.symbol
            and deal.magic == magic
            and deal.entry == mt5.DEAL_ENTRY_IN
            and day_start_epoch <= float(getattr(deal, 'time', 0)) <= now_epoch
        )
        wins = sum(1 for cycle in daily_cycles if cycle['pnl'] > 0)
        losses = sum(1 for cycle in daily_cycles if cycle['pnl'] < 0)

        positions = history['positions']
        floating_pnl = sum(
            float(position.profit) + float(getattr(position, 'swap', 0.0))
            for position in positions
            if position.magic == magic and position.symbol == self.symbol
        )
        total_daily_pnl = float(history['audit']['daily_realized_pnl']) + floating_pnl
        return trades, wins, losses, total_daily_pnl

    def get_total_position_volume(self):
        positions = mt5.positions_get(symbol=self.symbol)
        if positions is None:
            last_error = mt5.last_error() if hasattr(mt5, "last_error") else "unknown MT5 error"
            raise RuntimeError(f"MT5 positions_get() failed: {last_error}")

        magic = self.config.get('magic_number', 2026002)
        total_volume = 0.0
        for position in positions:
            if position.magic == magic:
                total_volume += float(position.volume)

        return total_volume

    def get_account_equity(self):
        """Get account equity (cached)"""
        snapshot = self.account_cache.get_info()
        return snapshot.equity if snapshot else 0.0
    
    def get_account_balance(self):
        """Get account balance (cached)"""
        snapshot = self.account_cache.get_info()
        return snapshot.balance if snapshot else 0.0
    
    # ✅ ADD rate limiting to logging
    @rate_limit(seconds=5)
    def log_spread_reject(self, spread, threshold):
        """Rate-limited spread rejection logging"""
        logger.warning(f"⚠️ SPREAD REJECT: {spread:.5f} > {threshold:.5f}")

    def get_current_position_info(self):
        positions = mt5.positions_get(symbol=self.symbol)
        if not positions:
            return "None", 0.0

        p = positions[0]
        pos_type = "BUY" if p.type == mt5.ORDER_TYPE_BUY else "SELL"
        return pos_type, p.volume

    def get_performance_snapshot(self):
        """Get comprehensive performance snapshot for GUI display"""
        try:
            # Get account info
            account_info = self.account_cache.get_info()
            
            # Get today's trade statistics from MT5 history (more accurate)
            trades_today, wins, losses, daily_pnl = self.get_today_trade_stats()
            
            # Calculate win rate
            total_trades = wins + losses
            win_rate = (wins / total_trades * 100) if total_trades > 0 else 0.0
            
            # Get current position
            position_type, position_volume = self.get_current_position_info()
            
            # Calculate floating P&L
            floating_pnl = 0.0
            positions = mt5.positions_get(symbol=self.symbol)
            if positions:
                for pos in positions:
                    floating_pnl += pos.profit
            
            # Calculate latency metrics
            latency_avg = sum(self.latency_samples) / len(self.latency_samples) if self.latency_samples else 0
            latency_max = max(self.latency_samples) if self.latency_samples else 0
            
            # Calculate execution time metrics
            exec_avg = sum(self.execution_times) / len(self.execution_times) if self.execution_times else 0
            exec_max = max(self.execution_times) if self.execution_times else 0
            
            return {
                'trades_today': trades_today,
                'wins': wins,
                'losses': losses,
                'win_rate': win_rate,
                'daily_pnl': daily_pnl,
                'signals_generated': self.signals_generated,
                'current_position': position_type,
                'position_volume': position_volume,
                'balance': account_info.balance if account_info else 0.0,
                'equity': account_info.equity if account_info else 0.0,
                'floating': floating_pnl,
                'tick_latency_avg': latency_avg,
                'tick_latency_max': latency_max,
                'exec_time_avg': exec_avg,
                'exec_time_max': exec_max,
                'ticks_processed': len(self.tick_buffer)
            }
        except Exception as e:
            logger.error(f"Error getting performance snapshot: {e}")
            return {
                'trades_today': 0,
                'wins': 0,
                'losses': 0,
                'win_rate': 0.0,
                'daily_pnl': 0.0,
                'signals_generated': 0,
                'current_position': 'None',
                'position_volume': 0.0,
                'balance': 0.0,
                'equity': 0.0,
                'floating': 0.0,
                'tick_latency_avg': 0,
                'tick_latency_max': 0,
                'exec_time_avg': 0,
                'exec_time_max': 0,
                'ticks_processed': 0
            }


if __name__ == "__main__":
    # Example configuration
    config = {
        'magic_number': 2026002,
        'default_volume': 0.01,
        'min_delta_threshold': 50,
        'min_velocity_threshold': 0.00001,
        'max_spread': 0.0002,
        'max_volatility': AUTO_MAX_VOLATILITY,
        'min_signal_strength': AUTO_MIN_SIGNAL_STRENGTH,
        'risk_management_rr_ratio': 3.0,
        'analysis_interval': 0.1,
        'slippage': 20
    }
    
    # Create engine
    engine = UltraLowLatencyEngine(symbol="EURUSD", config=config)
    
    try:
        # Start engine
        if engine.start():
            # Run for demo
            logger.info("Engine running...Press Ctrl+C to stop")
            
            while True:
                time.sleep(10)
                
                # Print performance stats
                stats = engine.get_performance_stats()
                logger.info(f"Performance: "
                          f"Latency={stats['tick_latency_avg_us']:.1f}μs | "
                          f"ExecTime={stats['execution_time_avg_ms']:.2f}ms | "
                          f"Ticks={stats['ticks_processed']}")
                
    except KeyboardInterrupt:
        logger.info("\nShutdown requested by user")
    finally:
        engine.stop()
