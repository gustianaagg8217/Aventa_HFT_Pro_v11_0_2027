"""
Aventa HFT Pro 2026 - Advanced Risk Management System
Sophisticated risk controls and portfolio management
"""

import numpy as np
import pandas as pd
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass
import logging
import threading  # ✅ FIX #7: Thread safety for daily stats
import time
from collections import deque  # ✅ FIX: Import deque
# Add these imports
from trade_database import TradeDatabase

logger = logging.getLogger(__name__)


@dataclass
class RiskMetrics:
    """Real-time risk metrics"""
    current_exposure: float
    position_count: int
    daily_pnl: float
    daily_trades: int
    daily_volume: float
    win_rate: float
    avg_profit: float
    avg_loss: float
    profit_factor: float
    max_drawdown: float
    sharpe_ratio: float
    risk_level: str  # 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL'
    max_drawdown_today: float = 0.0  # ✅ NEW: Highest drawdown today


@dataclass
class TradeRecord:
    """Individual trade record"""
    timestamp: datetime
    symbol: str
    trade_type: str
    volume: float
    open_price: float
    close_price: float
    profit: float
    duration: float
    reason: str


class RiskManager:
    """Advanced risk management for HFT"""
    
    def __init__(self, config: Dict):
        self.config = config
        
        # Risk limits
        self.max_daily_loss = config.get('max_daily_loss', 1000)
        self.max_daily_trades = config.get('max_daily_trades', 500)
        self.max_daily_volume = config.get('max_daily_volume', 10.0)
        self.max_position_size = config.get('max_position_size', 1.0)
        self.max_positions = config.get('max_positions', 3)
        self.max_drawdown_pct = config.get('max_drawdown_pct', 10)
        
        # Position sizing
        self.risk_per_trade = config.get('risk_per_trade', 0.01)  # 1% of account
        self.use_kelly_criterion = False  # DISABLED for HFT stability
        
        # Predictive drawdown breaker. Alerts scale position size through
        # `size_multiplier` (never by overwriting `max_position_size`, which is the
        # user's configured limit). All thresholds are time based so the result does
        # not depend on how often the GUI refreshes.
        self.size_multiplier = 1.0
        self.dd_velocity_window_sec = float(config.get('dd_velocity_window_sec', 60))
        self.dd_velocity_level1_pct = float(config.get('dd_velocity_level1_pct', 1.5))
        self.dd_velocity_level2_pct = float(config.get('dd_velocity_level2_pct', 3.0))
        self.size_multiplier_level1 = float(config.get('size_multiplier_level1', 0.70))
        self.size_multiplier_level2 = float(config.get('size_multiplier_level2', 0.40))
        self.size_restore_after_sec = float(config.get('size_restore_after_sec', 1800))
        self._dd_samples = deque()  # (timestamp, drawdown %) inside the rolling window
        self._last_alert_ts = None

        # Trading state
        self.trade_history: deque = deque(maxlen=10000)  # Keep last 10k trades only
        self.daily_pnl = 0.0
        self.daily_trades = 0
        self.daily_volume = 0.0
        # ✅ FIX #3: Use None instead of -1 for uninitialized state
        self.peak_balance = None  # None means "not initialized yet"
        self.current_drawdown = 0.0
        self.max_drawdown_today = 0.0  # Track highest drawdown today
        
        # Circuit breakers
        self.trading_enabled = True
        self.circuit_breaker_triggered = False  # ✅ CRITICAL: Start with False
        self.last_reset_date = datetime.now().date()  # Today's date
        
        # ✅ NEW: Daily Target Profit
        self.daily_target_profit = config.get('daily_target_profit', 0.0)  # $
        self.target_profit_reached = False
        self.target_profit_pause_time = None  # When target was reached
        
        # ✅ NEW: Daily Profit Tracking for Accurate Drawdown
        # These are initialized on first call with account balance
        self.daily_opening_balance = -1.0  # Sentinel: -1.0 means "not initialized yet"
        self.daily_highest_balance = -1.0  # Highest balance reached today
        self.daily_current_balance = -1.0  # Current balance right now
        self.daily_peak_profit = 0.0  # Peak profit $ amount today
        
        # Statistics
        self.wins = 0
        self.losses = 0
        self.total_profit = 0.0
        self.total_loss = 0.0

        # Last circuit breaker reason
        self.last_circuit_reason = None

        # ✅ FIX #7: Thread-safe daily stats reset
        self._daily_stats_lock = threading.Lock()
        self.drawdown_history = []
        self.drawdown_velocity = 0.0
        self.warning_level_1_triggered = False
        self.warning_level_2_triggered = False

        # ✅ NEW: Add database persistence
        db_path = config.get('db_path', 'trades.db')
        self.db = TradeDatabase(db_path)
        self.bot_id = config.get('_bot_id', config.get('bot_id', 'default_bot'))
    
    def reset_daily_stats(self, current_account_balance: float = 0.0):
        """Reset daily statistics - MUST be called with valid account_balance"""
        # ✅ FIX #7: Use lock to prevent race condition from multiple threads
        with self._daily_stats_lock:
            today = datetime.now().date()

            new_day = today > self.last_reset_date
            if new_day:
                logger.info(f"🔄 NEW DAY - Previous day stats: PnL=${self.daily_pnl:.2f}, Max DD={self.max_drawdown_today:.2f}%")

                self.daily_pnl = 0.0
                self.daily_trades = 0
                self.daily_volume = 0.0
                self.current_drawdown = 0.0
                self.max_drawdown_today = 0.0
                self.daily_opening_balance = -1.0
                self.daily_highest_balance = -1.0
                self.daily_current_balance = -1.0
                self.daily_peak_profit = 0.0
                self.target_profit_reached = False
                self.target_profit_pause_time = None
                self.last_reset_date = today

                self.drawdown_history.clear()
                self.drawdown_velocity = 0.0
                self.warning_level_1_triggered = False
                self.warning_level_2_triggered = False
                self.size_multiplier = 1.0
                self._dd_samples.clear()
                self._last_alert_ts = None

                if self.circuit_breaker_triggered:
                    logger.warning(f"✓ Circuit breaker RESET for new day")
                    self.circuit_breaker_triggered = False
                    self.trading_enabled = True

            if self.daily_opening_balance < 0 and current_account_balance > 0:
                self.daily_opening_balance = current_account_balance
                self.daily_highest_balance = current_account_balance
                self.daily_current_balance = current_account_balance
                self.daily_peak_profit = 0.0
                message = "New day balance" if new_day else "Daily values initialized"
                logger.info(f"✓ {message}: opening=${self.daily_opening_balance:.2f}")
            elif new_day:
                logger.warning(
                    f"⚠️ Cannot initialize daily values (balance={current_account_balance})"
                )
    
    @property
    def effective_max_position_size(self) -> float:
        """Configured limit scaled by the predictive breaker.

        Never drops below the minimum lot (or the configured limit, if that is
        already smaller), so an alert can reduce size but never silently lock the
        bot out of trading.
        """
        base = float(self.max_position_size)
        return max(base * self.size_multiplier, min(base, 0.01))

    def check_predictive_circuit_breaker(self, current_drawdown: float,
                                         now: Optional[float] = None) -> Tuple[bool, Optional[str]]:
        """
        ✅ PREDICTIVE: Detect if drawdown is accelerating (BEFORE hitting limit)

        Velocity = how many drawdown percentage points were added inside the rolling
        window (`dd_velocity_window_sec`, default 60 s), measured from the lowest
        drawdown seen in that window. It depends on elapsed time, not on how often
        this method is called.

        Level 1 / Level 2 set `size_multiplier` (0.70 / 0.40 by default). The multiplier
        is only ever lowered to the new level (never multiplied again), is restored after
        `size_restore_after_sec` without a new alert, and is reset on a new trading day.
        `max_position_size` itself is never modified.

        Args:
            current_drawdown: current daily drawdown in percent
            now: epoch seconds, injectable for tests (defaults to time.time())

        Returns:
            Tuple[ok, warning_message]
            - ok: False when an alert fired on this call, True otherwise
            - warning_message: Description of the alert, or None
        """
        now = time.time() if now is None else float(now)

        # Keep the last 20 observations for display/diagnostics
        self.drawdown_history.append(current_drawdown)
        if len(self.drawdown_history) > 20:
            self.drawdown_history.pop(0)

        # Rolling time window
        self._dd_samples.append((now, current_drawdown))
        while self._dd_samples and now - self._dd_samples[0][0] > self.dd_velocity_window_sec:
            self._dd_samples.popleft()
        lowest_in_window = min(drawdown for _, drawdown in self._dd_samples)
        self.drawdown_velocity = max(0.0, current_drawdown - lowest_in_window)
        velocity = self.drawdown_velocity
        window = self.dd_velocity_window_sec

        # Restore size once things have been calm for long enough
        if (self.size_multiplier < 1.0
                and self._last_alert_ts is not None
                and now - self._last_alert_ts >= self.size_restore_after_sec):
            self.size_multiplier = 1.0
            self._last_alert_ts = None
            logger.info("✅ Predictive breaker cooldown elapsed - position size restored")

        # Level 2 (critical) is checked first so it is reachable on a single big jump
        if velocity > self.dd_velocity_level2_pct and not self.warning_level_2_triggered:
            logger.critical(f"🚨 DRAWDOWN ALERT LEVEL 2 (CRITICAL): +{velocity:.2f}% in {window:.0f}s")
            logger.critical(f"   Current DD: {current_drawdown:.2f}%")

            self.warning_level_1_triggered = True
            self.warning_level_2_triggered = True
            self.size_multiplier = min(self.size_multiplier, self.size_multiplier_level2)
            self._last_alert_ts = now
            logger.info(
                f"📉 EMERGENCY: size multiplier {self.size_multiplier:.2f} "
                f"(max {self.effective_max_position_size:.2f} lots)"
            )
            return False, f"CRITICAL drawdown velocity: +{velocity:.2f}% in {window:.0f}s (Level 2)"

        if (velocity > self.dd_velocity_level1_pct
                and not self.warning_level_1_triggered
                and not self.warning_level_2_triggered):
            logger.warning(f"⚠️ DRAWDOWN ALERT LEVEL 1: +{velocity:.2f}% in {window:.0f}s")
            logger.warning(f"   Current DD: {current_drawdown:.2f}%")

            self.warning_level_1_triggered = True
            self.size_multiplier = min(self.size_multiplier, self.size_multiplier_level1)
            self._last_alert_ts = now
            logger.info(
                f"📉 Size multiplier {self.size_multiplier:.2f} "
                f"(max {self.effective_max_position_size:.2f} lots)"
            )
            return False, f"Drawdown accelerating: +{velocity:.2f}% in {window:.0f}s (Level 1)"

        # Re-arm the alerts once the drawdown stops rising
        if velocity < 0.5:
            self.warning_level_1_triggered = False
            self.warning_level_2_triggered = False

        return True, None
    
    def check_risk_limits(self, account_balance: float = 0.0) -> Tuple[bool, str]:
        """
        Check if trading is allowed
        ✅ MUST be called with valid account_balance > 0
        """
        # ✅ CRITICAL: Always reset daily stats first
        # This ensures circuit breaker is reset on new day
        self.reset_daily_stats(account_balance)
        
        # ✅ If circuit breaker already triggered, return False
        if self.circuit_breaker_triggered:
            return False, "Circuit breaker triggered - trading halted"
        
        # Check target profit
        if self.daily_target_profit > 0:
            self._check_target_profit_pause()
        
        if self.target_profit_reached:
            return False, f"Target profit reached (${self.daily_target_profit:.2f})"
        
        # Check daily loss limit
        if self.daily_pnl <= -self.max_daily_loss:
            self.trigger_circuit_breaker(f"Daily loss: {self.daily_pnl:.2f} < -{self.max_daily_loss}")
            return False, f"Daily loss limit reached: {self.daily_pnl:.2f}"
        
        # Check daily trade limit
        if self.daily_trades >= self.max_daily_trades:
            return False, f"Daily trade limit: {self.daily_trades}/{self.max_daily_trades}"
        
        # Check daily volume limit
        if self.daily_volume >= self.max_daily_volume:
            return False, f"Daily volume limit: {self.daily_volume:.2f}/{self.max_daily_volume:.2f}"
        
        # ✅ CRITICAL: Check drawdown (DAILY-BASED, NOT from previous day's peak)
        # Daily drawdown = (Peak Profit Today - Current Profit Today) / Opening Balance * 100
        # Only trigger if current_drawdown >= max_drawdown_pct
        if self.current_drawdown >= self.max_drawdown_pct:
            logger.critical(f"🔴 DRAWDOWN CIRCUIT BREAKER: {self.current_drawdown:.2f}% >= {self.max_drawdown_pct}%")
            logger.critical(f"   Opening Balance: ${self.daily_opening_balance:.2f}")
            logger.critical(f"   Peak Profit Today: ${self.daily_peak_profit:.2f}")
            logger.critical(f"   Current Balance: ${account_balance:.2f}")
            self.trigger_circuit_breaker(f"Daily Drawdown {self.current_drawdown:.2f}% >= {self.max_drawdown_pct}%")
            return False, f"Drawdown limit: {self.current_drawdown:.2f}%/{self.max_drawdown_pct}%"
        
        return True, "OK"
    
    def trigger_circuit_breaker(self, reason: str):
        """Trigger emergency circuit breaker (no UI)"""
        logger.critical(f"🚨 CIRCUIT BREAKER TRIGGERED: {reason}")
        self.circuit_breaker_triggered = True
        self.trading_enabled = False
        self.last_circuit_reason = reason
    
    # ✅ NEW: Target Profit Methods
    def check_daily_target_profit(self) -> Tuple[bool, str]:
        """
        Check if daily target profit has been reached
        Returns: (target_reached, message)
        """
        if self.daily_target_profit <= 0:
            return False, "No target profit set"
        
        if self.daily_pnl >= self.daily_target_profit:
            if not self.target_profit_reached:
                self.target_profit_reached = True
                self.target_profit_pause_time = datetime.now()
                logger.info(f"🎯 DAILY TARGET PROFIT REACHED: ${self.daily_pnl:.2f} >= ${self.daily_target_profit:.2f}")
                logger.info(f"   Trading PAUSED until 06:00 WIB tomorrow (only closing positions via TP)")
                return True, f"Target profit reached: ${self.daily_pnl:.2f}"
            return True, f"Target profit maintained: ${self.daily_pnl:.2f}"
        
        return False, f"Target profit not reached: ${self.daily_pnl:.2f} < ${self.daily_target_profit:.2f}"
    
    def _check_target_profit_pause(self):
        """
        Check if target profit pause should be lifted (06:00 WIB)
        Automatically resumes trading at 06:00 WIB
        """
        if not self.target_profit_reached or not self.target_profit_pause_time:
            return
        
        now = datetime.now()
        # Check if we've crossed into 06:00 WIB or later
        resume_time = now.replace(hour=6, minute=0, second=0, microsecond=0)
        
        if now.hour >= 6 and now.date() > self.target_profit_pause_time.date():
            # New day has arrived and it's past 06:00
            logger.info("✅ Resuming trading - 06:00 WIB reached on new day")
            self.target_profit_reached = False
            self.target_profit_pause_time = None
        elif now >= resume_time and now.date() == self.target_profit_pause_time.date():
            # Same day but time is past 06:00
            logger.info("✅ Resuming trading - 06:00 WIB threshold passed")
            self.target_profit_reached = False
            self.target_profit_pause_time = None
    
    def set_daily_target_profit(self, target_amount: float):
        """Set daily target profit in USD"""
        self.daily_target_profit = max(0, target_amount)
        logger.info(f"📊 Daily target profit set to: ${self.daily_target_profit:.2f}")
    
    def update_pnl(self, trade_pnl: float):
        """Update daily PnL and check target profit"""
        self.daily_pnl += trade_pnl
        
        # Check if target profit reached
        if self.daily_target_profit > 0:
            self.check_daily_target_profit()
        
        # Update statistics
        # total_loss is stored as a positive magnitude (same convention as record_trade)
        if trade_pnl > 0:
            self.wins += 1
            self.total_profit += trade_pnl
        elif trade_pnl < 0:
            self.losses += 1
            self.total_loss += abs(trade_pnl)

    def calculate_position_size(self, 
                                account_balance: float,
                                entry_price: float,
                                stop_loss: float,
                                signal_confidence: float = 1.0) -> float:
        """
        Calculate optimal position size based on risk parameters
        """
        # Risk amount per trade
        risk_amount = account_balance * self.risk_per_trade
        
        # Calculate position size based on stop loss distance
        price_risk = abs(entry_price - stop_loss)
        if price_risk == 0:
            return 0.01  # Minimum size
        
        # Basic position size
        position_size = risk_amount / price_risk
        
        # Apply Kelly Criterion if enabled
        if self.use_kelly_criterion and len(self.trade_history) > 30:
            kelly_factor = self.calculate_kelly_criterion()
            position_size *= kelly_factor
        
        # Adjust by signal confidence
        position_size *= signal_confidence
        
        # Apply limits (configured limit scaled by the predictive breaker)
        position_size = max(0.01, min(position_size, self.effective_max_position_size))
        
        # Round to valid lot size
        position_size = round(max(0.01, position_size), 2)
        return position_size
    
    def calculate_kelly_criterion(self) -> float:
        """
        Calculate Kelly Criterion for position sizing
        Kelly % = (Win% * Avg Win / Avg Loss) - Loss% / (Avg Win / Avg Loss)
        """
        if self.wins + self.losses == 0:
            return 1.0
        
        win_rate = self.wins / (self.wins + self.losses)
        loss_rate = 1 - win_rate
        
        if self.losses == 0 or self.total_loss == 0:
            return 1.0
        
        avg_win = self.total_profit / max(self.wins, 1)
        avg_loss = abs(self.total_loss) / max(self.losses, 1)
        
        if avg_loss == 0:
            return 1.0
        
        win_loss_ratio = avg_win / avg_loss
        
        kelly_pct = (win_rate * win_loss_ratio - loss_rate) / win_loss_ratio
        
        # Use fractional Kelly (25% of full Kelly for safety)
        kelly_pct = max(0.1, min(kelly_pct * 0.25, 1.0))
        
        return kelly_pct
    
    def get_consecutive_losses(self) -> int:
        """Return the number of consecutive losing trades at the end of the history."""
        consecutive_losses = 0
        for trade in reversed(self.trade_history):
            if trade.profit < 0:
                consecutive_losses += 1
            elif trade.profit > 0:
                break
        return consecutive_losses

    def validate_trade(self, 
                      trade_type: str,
                      volume: float,
                      current_positions: int,
                      account_balance: float = 0.0) -> Tuple[bool, str]:
        """
        Validate if trade should be executed
        Returns: (allowed, reason)
        """
        # ✅ FIX: Pass account_balance for drawdown reset
        # Check risk limits
        allowed, reason = self.check_risk_limits(account_balance)
        if not allowed:
            return False, reason
        
        # Check position limit
        if current_positions >= self.max_positions:
            logger.warning(
                f"MAX POSITION LIMIT HIT: {current_positions}/{self.max_positions}"
            )
            return False, f"Max positions reached: {current_positions}/{self.max_positions}"
        
        # Enforce LBH recommended lot range if available
        recommended_min_lot = self.config.get('recommended_min_lot', 0.0)
        recommended_max_lot = self.config.get('recommended_max_lot', 0.0)
        if recommended_min_lot > 0 and volume < recommended_min_lot:
            return False, f"Volume below LBH recommended minimum: {volume:.2f} < {recommended_min_lot:.2f}"
        if recommended_max_lot > 0 and volume > recommended_max_lot:
            return False, f"Volume above LBH recommended maximum: {volume:.2f} > {recommended_max_lot:.2f}"

        # Enforce LBH session trade limits
        max_trades_per_session = self.config.get('max_trades_per_session', 0)
        if max_trades_per_session > 0 and self.daily_trades >= max_trades_per_session:
            return False, f"LBH max trades per session reached: {self.daily_trades}/{max_trades_per_session}"

        # Enforce LBH consecutive loss limit
        max_consecutive_losses = self.config.get('max_consecutive_losses', 0)
        current_consec_losses = self.get_consecutive_losses()
        if max_consecutive_losses > 0 and current_consec_losses >= max_consecutive_losses:
            return False, f"Consecutive loss limit reached: {current_consec_losses}/{max_consecutive_losses}"

        # Check volume
        effective_limit = self.effective_max_position_size
        if volume > effective_limit + 1e-9:
            return False, f"Volume exceeds limit: {volume} > {effective_limit:.2f}"
        
        if volume < 0.01:
            return False, "Volume too small"
        
        return True, "OK"
    
    def record_trade(self, trade: TradeRecord):
        """Record completed trade for statistics"""
        self.trade_history.append(trade)
        
        # Update daily stats
        self.daily_pnl += trade.profit
        self.daily_trades += 1
        self.daily_volume += trade.volume
        
        # Update win/loss stats
        if trade.profit > 0:
            self.wins += 1
            self.total_profit += trade.profit
        elif trade.profit < 0:
            self.losses += 1
            self.total_loss += abs(trade.profit)  # positive magnitude, same as update_pnl
        
        # Note: Drawdown is now calculated in get_risk_metrics based on actual account balance
        
        # Log trade
        status = "WIN" if trade.profit > 0 else "LOSS"
        logger.info(f"Trade recorded: {status} | "
                   f"Profit: {trade.profit:.2f} | "
                   f"Daily PnL: {self.daily_pnl:.2f} | "
                   f"Trades today: {self.daily_trades} | "
                   f"Volume today: {self.daily_volume:.2f}")
        
        # ✅ NEW:  Persist to database
        try:
            self.db.record_trade(self.bot_id, {
                'timestamp': trade.timestamp.timestamp(),
                'symbol': trade.symbol,
                'trade_type': trade.trade_type,
                'volume': trade.volume,
                'open_price': trade.open_price,
                'close_price':  trade.close_price,
                'profit': trade.profit,
                'duration': trade.duration,
                'reason': trade.reason,
                'magic_number':  self.config.get('magic_number')
            })
        except Exception as e:
            logger.error(f"Failed to persist trade: {e}")
    
    def get_daily_volume_from_db(self) -> float:
        """Get total volume for today from database (fallback if record_trade not called)"""
        try:
            # ✅ NEW: Calculate daily volume from database trades
            stats = self.db.get_daily_stats(self.bot_id)
            if stats and 'total_volume' in stats:
                return stats['total_volume']
            return self.daily_volume  # Fallback to tracked value
        except Exception as e:
            logger.debug(f"Could not get daily volume from DB: {e}")
            return self.daily_volume
    
    def calculate_dynamic_stop_loss(self,
                                   entry_price: float,
                                   direction: str,
                                   volatility: float,
                                   spread: float) -> float:
        """Calculate dynamic stop loss based on market conditions"""
        
        # Base SL distance (2x ATR or volatility)
        sl_distance = max(volatility * 2, spread * 3)
        
        # Adjust based on configuration
        sl_multiplier = self.config.get('sl_multiplier', 1.0)
        sl_distance *= sl_multiplier
        
        # Calculate SL price
        if direction == 'BUY':
            stop_loss = entry_price - sl_distance
        else:
            stop_loss = entry_price + sl_distance
        
        return stop_loss
    
    def calculate_dynamic_take_profit(self,
                                     entry_price: float,
                                     stop_loss: float,
                                     direction: str,
                                     signal_strength: float) -> float:
        """Calculate dynamic take profit based on risk-reward"""
        
        # Base risk-reward ratio
        base_rr = self.config.get('risk_management_rr_ratio', 3.0)
        
        # Adjust RR based on signal strength
        rr_ratio = base_rr * signal_strength
        
        # Calculate TP distance
        sl_distance = abs(entry_price - stop_loss)
        tp_distance = sl_distance * rr_ratio
        
        # Calculate TP price
        if direction == 'BUY':
            take_profit = entry_price + tp_distance
        else:
            take_profit = entry_price - tp_distance
        
        return take_profit
    
    def should_trail_stop(self, 
                         entry_price: float,
                         current_price: float,
                         stop_loss: float,
                         direction: str) -> Optional[float]:
        """
        Determine if stop loss should be trailed
        Returns new SL price if trailing is needed, None otherwise
        """
        if not self.config.get('use_trailing_stop', True):
            return None
        
        trail_start_pct = self.config.get('trail_start_pct', 0.5)  # Start trailing at 50% of TP
        trail_distance_pct = self.config.get('trail_distance_pct', 0.3)  # Trail at 30% of profit
        
        if direction == 'BUY':
            profit_pct = (current_price - entry_price) / entry_price
            
            if profit_pct > trail_start_pct * 0.01:
                new_sl = current_price * (1 - trail_distance_pct * 0.01)
                
                if new_sl > stop_loss:
                    return new_sl
        
        else:  # SELL
            profit_pct = (entry_price - current_price) / entry_price
            
            if profit_pct > trail_start_pct * 0.01:
                new_sl = current_price * (1 + trail_distance_pct * 0.01)
                
                if new_sl < stop_loss:
                    return new_sl
        
        return None
    
    def calculate_daily_drawdown(self, current_account_balance: float) -> float:
        """
        ✅ CORRECT: Calculate drawdown based on DAILY profit/loss
        
        Formula:
        Daily Drawdown % = (Peak Profit - Current Profit) / Opening Balance * 100
        
        Where:
        - Opening Balance = Account balance at start of today
        - Peak Profit = Highest profit reached today (in $)
        - Current Profit = Current profit today (in $)
        
        Example:
        - Opening: $1000, Peak Profit: $50, Current Profit: -$10
        - Daily DD = (50 - (-10)) / 1000 * 100 = 6.0%
        
        This is the CORRECT way to calculate daily drawdown!
        """
        # ✅ Validate input
        if current_account_balance <= 0 or self.daily_opening_balance <= 0:
            return 0.0
        
        # ✅ Calculate current profit/loss from TODAY's opening balance
        current_profit = current_account_balance - self.daily_opening_balance
        
        # ✅ Update daily highest balance if current is higher
        if current_account_balance > self.daily_highest_balance:
            self.daily_highest_balance = current_account_balance
            peak_profit_new = self.daily_highest_balance - self.daily_opening_balance
            if peak_profit_new > self.daily_peak_profit:
                self.daily_peak_profit = peak_profit_new
        
        # ✅ Calculate daily drawdown from peak profit
        # Drawdown = distance from peak profit to current profit
        drawdown_amount = self.daily_peak_profit - current_profit
        daily_drawdown = (drawdown_amount / self.daily_opening_balance) * 100
        
        # ✅ Ensure never negative
        daily_drawdown = max(0.0, daily_drawdown)
        
        return daily_drawdown
    
    def get_risk_metrics(self, account_balance: float, mt5_positions=None) -> RiskMetrics:
        """
        Calculate comprehensive risk metrics
        
        ✅ PROPER DRAWDOWN CALCULATION:
        Uses daily_opening_balance to calculate TRUE daily drawdown
        NOT from previous day's peak_balance
        """
        # ✅ CRITICAL: Reset daily stats with valid balance
        # This initializes daily values on startup and resets on new day
        self.reset_daily_stats(account_balance)
        
        # ✅ SAFEGUARD: Validate input
        if account_balance <= 0:
            logger.warning(f"⚠️ Invalid balance: {account_balance}, returning safe metrics")
            self.current_drawdown = 0.0
            return RiskMetrics(0.0, 0, self.daily_pnl, self.daily_trades, self.daily_volume,
                             0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 'LOW', 0.0)
        
        # ✅ CRITICAL: Update daily values
        self.daily_current_balance = account_balance
        
        # ✅ CRITICAL: Calculate drawdown using DAILY opening balance
        # This is the CORRECT way - NOT from previous day's peak
        self.current_drawdown = self.calculate_daily_drawdown(account_balance)
        
        # ✅ NEW: Check predictive circuit breaker (BEFORE hitting limit)
        # This detects acceleration and prevents catastrophic losses
        predictive_ok, predictive_msg = self.check_predictive_circuit_breaker(self.current_drawdown)
        if not predictive_ok and predictive_msg:
            logger.warning(f"Predictive Circuit Breaker: {predictive_msg}")
        
        # Track max drawdown today
        if self.current_drawdown > self.max_drawdown_today:
            self.max_drawdown_today = self.current_drawdown
            logger.debug(f"New max daily drawdown: {self.max_drawdown_today:.2f}%")
        
        # Calculate position exposure and count from MT5
        current_exposure = 0.0
        position_count = 0
        
        if mt5_positions:
            magic = self.config.get('magic_number', 2026002)
            for pos in mt5_positions:
                if pos.magic == magic:
                    # Exposure = volume * current_price
                    current_exposure += pos.volume * pos.price_current
                    position_count += 1
        
        # Calculate metrics
        if len(self.trade_history) == 0:
            win_rate = 0
            avg_profit = 0
            avg_loss = 0
            profit_factor = 0
        else:
            win_rate = self.wins / (self.wins + self.losses) if (self.wins + self.losses) > 0 else 0
            avg_profit = self.total_profit / max(self.wins, 1)
            avg_loss = abs(self.total_loss) / max(self.losses, 1)
            
            if abs(self.total_loss) > 0:
                profit_factor = self.total_profit / abs(self.total_loss)
            else:
                profit_factor = float('inf') if self.total_profit > 0 else 0
        
        # Calculate Sharpe ratio (simplified)
        if len(self.trade_history) > 10:
            # trade_history is a deque and cannot be sliced directly
            returns = [t.profit / account_balance for t in list(self.trade_history)[-100:] if account_balance > 0]
            if returns:
                sharpe_ratio = np.mean(returns) / (np.std(returns) + 1e-10) * np.sqrt(252)
            else:
                sharpe_ratio = 0
        else:
            sharpe_ratio = 0
        
        # Determine risk level
        if self.circuit_breaker_triggered:
            risk_level = 'CRITICAL'
        elif self.current_drawdown > self.max_drawdown_pct * 0.8:
            risk_level = 'HIGH'
        elif abs(self.daily_pnl) > self.max_daily_loss * 0.7:
            risk_level = 'HIGH'
        elif abs(self.daily_pnl) > self.max_daily_loss * 0.5:
            risk_level = 'MEDIUM'
        else:
            risk_level = 'LOW'
        
        return RiskMetrics(
            current_exposure=current_exposure,  # Now calculated from MT5 positions
            position_count=position_count,  # Now calculated from MT5 positions
            daily_pnl=self.daily_pnl,
            daily_trades=self.daily_trades,
            daily_volume=self.daily_volume,
            win_rate=win_rate,
            avg_profit=avg_profit,
            avg_loss=avg_loss,
            profit_factor=profit_factor,
            max_drawdown=self.current_drawdown,
            sharpe_ratio=sharpe_ratio,
            risk_level=risk_level,
            max_drawdown_today=self.max_drawdown_today  # ✅ NEW: Include max drawdown today
        )
    
    def get_trading_summary(self) -> Dict:
        """Get comprehensive trading summary"""
        total_trades = self.wins + self.losses

        # total_loss is a positive magnitude, so net = profit - loss
        summary = {
            'total_trades': total_trades,
            'wins': self.wins,
            'losses': self.losses,
            'win_rate': self.wins / max(total_trades, 1),
            'total_profit': self.total_profit,
            'total_loss': self.total_loss,
            'net_profit': self.total_profit - self.total_loss,
            'profit_factor': self.total_profit / self.total_loss if self.total_loss > 0 else 0,
            'daily_pnl': self.daily_pnl,
            'daily_trades': self.daily_trades,
            'current_drawdown': self.current_drawdown,
            'circuit_breaker_triggered': self.circuit_breaker_triggered,
            'trading_enabled': self.trading_enabled,
            'size_multiplier': self.size_multiplier,
            'effective_max_position_size': self.effective_max_position_size,
        }

        # ✅ NEW: Add database stats
        try:
            db_stats = self.db.get_daily_stats(self.bot_id) or {}
            summary.update({
                'db_total_trades': db_stats.get('total_trades', 0),
                'db_win_rate': db_stats.get('win_rate', 0),
                'db_total_pnl': db_stats.get('total_pnl', 0)
            })
        except Exception as e:
            logger.error(f"Failed to get DB stats:  {e}")

        return summary


    def export_trade_history(self, filename: str = "trade_history.csv"):
        """Export trade history to CSV"""
        if len(self.trade_history) == 0:
            logger.warning("No trades to export")
            return False
        
        try:
            df = pd.DataFrame([
                {
                    'timestamp': t.timestamp,
                    'symbol': t.symbol,
                    'type': t.trade_type,
                    'volume': t.volume,
                    'open_price': t.open_price,
                    'close_price': t.close_price,
                    'profit': t.profit,
                    'duration': t.duration,
                    'reason': t.reason
                }
                for t in self.trade_history
            ])
            
            df.to_csv(filename, index=False)
            logger.info(f"✓ Trade history exported to {filename}")
            return True
            
        except Exception as e:
            logger.error(f"Error exporting trade history: {e}")
            return False


if __name__ == "__main__":
    # Example usage
    config = {
        'max_daily_loss': 1000,
        'max_daily_trades': 500,
        'max_position_size': 1.0,
        'max_positions': 3,
        'max_drawdown_pct': 10,
        'risk_per_trade': 0.01,
        'use_kelly_criterion': True,
        'risk_management_rr_ratio': 3.0,
        'sl_multiplier': 1.0,
        'use_trailing_stop': True,
    }
    
    risk_manager = RiskManager(config)
    
    # Simulate some trades
    for i in range(10):
        trade = TradeRecord(
            timestamp=datetime.now(),
            symbol="EURUSD",
            trade_type="BUY" if i % 2 == 0 else "SELL",
            volume=0.01,
            open_price=1.1000,
            close_price=1.1010 if i % 3 != 0 else 1.0990,
            profit=10 if i % 3 != 0 else -10,
            duration=60,
            reason="Test trade"
        )
        risk_manager.record_trade(trade)
    
    # Get summary
    summary = risk_manager.get_trading_summary()
    print("\n=== Trading Summary ===")
    for key, value in summary.items():
        print(f"{key}: {value}")

