"""Candle-based EMA/RSI/momentum simulator, not a tick-level live-engine replay."""

import MetaTrader5 as mt5
import numpy as np
import pandas as pd
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import logging

# Setup logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


class StrategyBacktester:

    def __init__(self, config, initial_balance=10000, ml_predictor=None):
        """Initialize backtester with ISOLATED config and balance"""
        import copy

        # ✅ CRITICAL: Deep copy config untuk isolasi penuh
        self.config = copy.deepcopy(config)

        # ✅ ML PREDICTOR INTEGRATION
        self.ml_predictor = ml_predictor
        self.use_ml = (
            self.config.get('enable_ml', False)
            and ml_predictor is not None
            and hasattr(ml_predictor, 'is_trained')
            and ml_predictor.is_trained
        )

        # ✅ CRITICAL: Use GUI initial_balance (NEVER use account balance!)
        self.initial_balance = float(initial_balance)
        if not np.isfinite(self.initial_balance) or self.initial_balance <= 0:
            raise ValueError("Initial balance must be finite and positive")
        self.balance = float(initial_balance)
        self.equity = float(initial_balance)

        # ✅ VALIDATE CONFIG
        self._validate_config()

        self.trades = []
        self.open_position = None

        # Performance tracking
        self.equity_curve = []
        self.peak_equity = float(initial_balance)
        self.max_drawdown = 0

        # ✅ ADD COMMISSION AND SLIPPAGE
        self.commission_per_trade = float(self.config.get('commission_per_trade', 0.0))
        self.slippage_pips = float(self.config.get('slippage_pips', 0.0))
        if not np.isfinite(self.commission_per_trade) or self.commission_per_trade < 0:
            raise ValueError("Commission per round-trip trade must be finite and non-negative")
        if not np.isfinite(self.slippage_pips) or self.slippage_pips < 0:
            raise ValueError("Slippage must be finite and non-negative")

        self.symbol_info = None
        self.point = 0.0
        self.pip_size = 0.0
        self.tick_size = 0.0
        self.tick_value = 0.0
        self.tick_value_loss = 0.0
        self.pip_value = 0.0

        logger.info(f"Backtester initialized for {self.config.get('symbol', 'UNKNOWN')} with ${self.initial_balance:,.2f}")

    def _validate_config(self):
        """Validate configuration parameters"""
        required_params = ['symbol', 'default_volume', 'magic_number']
        for param in required_params:
            if param not in self.config:
                raise ValueError(f"Missing required config parameter: {param}")

        # Validate volume
        volume = self.config.get('default_volume', 0.01)
        if volume <= 0:
            raise ValueError("Volume must be positive")

        # Validate symbol
        symbol = self.config.get('symbol', '')
        if not symbol:
            raise ValueError("Symbol cannot be empty")

    def _get_symbol_info(self, symbol):
        """Load broker-provided contract values; do not guess across asset classes."""
        info = mt5.symbol_info(symbol)
        if info is None:
            raise ValueError(f"Symbol information unavailable for {symbol}")

        point = float(getattr(info, 'point', 0.0) or 0.0)
        digits = int(getattr(info, 'digits', 0) or 0)
        tick_size = float(getattr(info, 'trade_tick_size', 0.0) or point)
        default_tick_value = float(getattr(info, 'trade_tick_value', 0.0) or 0.0)
        tick_value = float(
            getattr(info, 'trade_tick_value_profit', 0.0) or default_tick_value
        )
        tick_value_loss = float(
            getattr(info, 'trade_tick_value_loss', 0.0) or default_tick_value
        )
        if not all(
            np.isfinite(value) and value > 0
            for value in (point, tick_size, tick_value, tick_value_loss)
        ):
            raise ValueError(
                f"Invalid MT5 point/tick specifications for {symbol}: "
                f"point={point}, tick_size={tick_size}, "
                f"profit_tick_value={tick_value}, loss_tick_value={tick_value_loss}"
            )

        self.symbol_info = info
        self.point = point
        self.pip_size = point * 10 if digits in (3, 5) else point
        self.tick_size = tick_size
        self.tick_value = tick_value
        self.tick_value_loss = tick_value_loss
        volume = float(self.config['default_volume'])
        self.pip_value = (self.pip_size / self.tick_size) * self.tick_value * volume
        logger.info(
            f"Symbol {symbol}: point={self.point}, tick_size={self.tick_size}, "
            f"tick_value={self.tick_value}, pip_value={self.pip_value:.6f}"
        )

    def _bar_spread_price(self, bar):
        """Convert MT5's historical spread points into a price difference."""
        spread_points = float(bar.get('spread', 0.0))
        if not np.isfinite(spread_points) or spread_points < 0:
            raise ValueError(f"Invalid historical spread: {spread_points}")
        return spread_points * self.point

    def _slippage_price(self):
        return self.slippage_pips * self.pip_size

    def get_available_symbols(self):
        """Get list of available trading symbols from MT5"""
        symbols = mt5.symbols_get()
        return [s.name for s in symbols] if symbols else []
    
    def find_symbol_in_mt5(self, requested_symbol):
        """
        Find symbol in MT5 with case-insensitive and partial matching
        Returns the actual symbol name in MT5 if found, otherwise None
        """
        available_symbols = self.get_available_symbols()

        if not available_symbols:
            logger.warning("No symbols found in MT5")
            return None

        for symbol in available_symbols:
            if symbol.upper() == requested_symbol.upper():
                logger.info(f"Found exact match: {requested_symbol} -> {symbol}")
                return symbol

        requested_base = requested_symbol.upper().split('.')[0]
        for symbol in available_symbols:
            if symbol.upper().split('.')[0] == requested_base:
                logger.info(f"Found partial match: {requested_symbol} -> {symbol}")
                return symbol

        logger.warning(f"Symbol {requested_symbol} not found in MT5")
        logger.info(f"Available symbols (first 30): {', '.join(available_symbols[:30])}")
        return None
        
    def run_backtest(self, start_date, end_date, progress_callback=None, cancel_check=None):
        """Run a candle-based simulation without closing a caller-owned MT5 session."""
        owns_mt5_connection = False
        try:
            if self.config.get('enable_ml', False) and not self.use_ml:
                raise ValueError(
                    "ML is enabled but no trained predictor was provided. "
                    "Train a model first or disable ML for this backtest."
                )
            if self.use_ml:
                expected_features = int(
                    getattr(self.ml_predictor, 'expected_feature_count', 0)
                )
                if expected_features != len(self.ml_predictor.FEATURE_NAMES):
                    raise ValueError(
                        "The trained ML model uses an incompatible feature schema. "
                        "Train it again with the current predictor."
                    )

            start_date = start_date.astimezone(timezone.utc)
            end_date = end_date.astimezone(timezone.utc)
            if start_date >= end_date:
                raise ValueError("Start date must be before end date")

            if (end_date - start_date).days > 365:
                raise ValueError("Date range cannot exceed 1 year for performance")

            timeframe = str(self.config.get('timeframe', 'M5')).strip().upper()
            timeframe_code = getattr(mt5, f'TIMEFRAME_{timeframe}', None)
            if timeframe_code is None:
                raise ValueError(f"Unsupported MT5 timeframe: {timeframe}")

            if mt5.terminal_info() is None:
                if not mt5.initialize():
                    raise Exception("MT5 initialization failed - Check Terminal connection")
                owns_mt5_connection = True
                logger.info("MT5 initialized for Strategy Tester")
            else:
                logger.info("Using existing MT5 connection for Strategy Tester")

            requested_symbol = self.config['symbol']
            symbol = self.find_symbol_in_mt5(requested_symbol)
            if not symbol:
                available = self.get_available_symbols()
                available_sample = ', '.join(available[:20]) if available else "None"
                raise Exception(
                    f"Symbol '{requested_symbol}' not found in MT5. "
                    f"Available (first 20): {available_sample}"
                )

            self.config['symbol'] = symbol
            self._get_symbol_info(symbol)
            logger.info(f"Using symbol from MT5: {symbol} ({timeframe})")

            if progress_callback:
                progress_callback(5, "Validating data availability...")

            rates = mt5.copy_rates_range(symbol, timeframe_code, start_date, end_date)

            if rates is None or len(rates) == 0:
                raise Exception(f"No historical data for {symbol} in date range")

            if len(rates) < 100:  # Minimum data requirement
                raise Exception(f"Insufficient data: {len(rates)} bars (minimum 100 required)")

            df = pd.DataFrame(rates)
            df['time'] = pd.to_datetime(df['time'], unit='s')

            if 'tick_volume' in df.columns and 'volume' not in df.columns:
                df['volume'] = df['tick_volume']
            elif 'real_volume' in df.columns and 'volume' not in df.columns:
                df['volume'] = df['real_volume']
            elif 'volume' not in df.columns:
                raise ValueError("Historical data has neither tick_volume nor real_volume")

            if 'spread' not in df.columns:
                raise ValueError("Historical data has no spread column; execution costs cannot be modeled")

            if df.isnull().any().any():
                raise Exception("Historical data contains null values")

            time_diffs = df['time'].diff().dt.total_seconds() / 3600
            max_gap = time_diffs.max()
            if max_gap > 2:  # More than 2 hours gap
                logger.warning(f"Data gap detected: {max_gap:.1f} hours")

            if progress_callback:
                progress_callback(15, f"Loaded {len(df)} bars, calculating indicators...")

            # Calculate indicators
            df = self.calculate_indicators(df)

            # ✅ VALIDATE INDICATORS
            required_indicators = ['ema_fast', 'ema_slow', 'rsi', 'atr']
            for indicator in required_indicators:
                if indicator not in df.columns:
                    raise Exception(f"Indicator {indicator} not calculated")

            if progress_callback:
                progress_callback(30, "Running simulation...")

            warmup = max(
                50,
                int(self.config.get('ema_slow_period', 21)),
                int(self.config.get('rsi_period', 7)),
                int(self.config.get('atr_period', 14)),
                int(self.config.get('momentum_period', 5)),
            )
            if self.use_ml:
                warmup = max(warmup, 99)

            total_bars = len(df)
            progress_interval = max(1, total_bars // 100)  # Update every 1% progress
            pending_entry = None

            for i in range(warmup, total_bars):
                if cancel_check and cancel_check():
                    logger.info("Backtest cancelled by user")
                    return None

                if i % progress_interval == 0:
                    progress_pct = 30 + (i / total_bars * 65)
                    if progress_callback:
                        progress_callback(progress_pct, f"Processing bar {i}/{total_bars}")

                current_bar = df.iloc[i]

                if pd.isnull(current_bar[['open', 'high', 'low', 'close', 'volume']]).any():
                    continue

                had_position_at_bar_open = self.open_position is not None
                if had_position_at_bar_open:
                    self.check_exit(current_bar, i, df)
                elif pending_entry is not None:
                    signal_bar, signal_index = pending_entry
                    self.check_entry(
                        signal_bar,
                        signal_index,
                        df,
                        execution_bar=current_bar,
                    )
                    pending_entry = None
                    if self.open_position:
                        self.check_exit(current_bar, i, df)

                if self.open_position is None:
                    pending_entry = (current_bar, i)
                elif had_position_at_bar_open:
                    pending_entry = None

                self.update_equity(current_bar)

            if self.open_position:
                final_bar = df.iloc[-1]
                self.close_position(final_bar, "End of backtest")
                self.update_equity(final_bar)

            if progress_callback:
                progress_callback(95, "Calculating results...")

            results = self.calculate_results()
            results['timeframe'] = timeframe
            results['strategy_model'] = (
                "Candle-based EMA/RSI/momentum; not a replay of live tick/order-flow/Hybrid logic"
            )
            results['start_date'] = start_date.isoformat()
            results['end_date'] = end_date.isoformat()

            if progress_callback:
                progress_callback(100, "Complete!")

            logger.info(f"Backtest completed: {len(self.trades)} trades, P&L: ${results.get('total_pnl', 0):.2f}")

            return results

        except Exception as e:
            logger.error(f"Backtest error: {e}")
            raise Exception(f"Backtest failed: {e}")
        finally:
            if owns_mt5_connection:
                mt5.shutdown()
    
    def calculate_indicators(self, df):
        """Calculate technical indicators with validation"""
        try:
            # ✅ VALIDATE INPUT DATA
            required_columns = ['open', 'high', 'low', 'close', 'volume']
            for col in required_columns:
                if col not in df.columns:
                    raise ValueError(f"Missing required column: {col}")

            # EMA
            ema_fast = self.config.get('ema_fast_period', 7)
            ema_slow = self.config.get('ema_slow_period', 21)

            if ema_fast <= 0 or ema_slow <= 0:
                raise ValueError("EMA periods must be positive")
            if ema_fast >= ema_slow:
                raise ValueError("Fast EMA period must be less than slow EMA period")

            df['ema_fast'] = df['close'].ewm(span=ema_fast, adjust=False).mean()
            df['ema_slow'] = df['close'].ewm(span=ema_slow, adjust=False).mean()

            # RSI
            rsi_period = self.config.get('rsi_period', 7)
            if rsi_period <= 0:
                raise ValueError("RSI period must be positive")

            delta = df['close'].diff()
            gain = (delta.where(delta > 0, 0)).rolling(window=rsi_period).mean()
            loss = (-delta.where(delta < 0, 0)).rolling(window=rsi_period).mean()
            rs = gain / loss
            df['rsi'] = 100 - (100 / (1 + rs))

            # Handle RSI NaN values
            df['rsi'] = df['rsi'].fillna(50)  # Neutral RSI for initial values

            # ATR
            atr_period = self.config.get('atr_period', 14)
            if atr_period <= 0:
                raise ValueError("ATR period must be positive")

            high_low = df['high'] - df['low']
            high_close = np.abs(df['high'] - df['close'].shift())
            low_close = np.abs(df['low'] - df['close'].shift())
            ranges = pd.concat([high_low, high_close, low_close], axis=1)
            true_range = np.max(ranges, axis=1)
            df['atr'] = true_range.rolling(atr_period).mean()

            # Handle ATR NaN values
            df['atr'] = df['atr'].fillna(df['atr'].mean())

            # Momentum
            momentum_period = self.config.get('momentum_period', 5)
            if momentum_period <= 0:
                raise ValueError("Momentum period must be positive")

            df['momentum'] = df['close'].diff(momentum_period)
            df['returns'] = df['close'].pct_change().fillna(0)
            df['momentum_5'] = df['close'].diff(5).fillna(0)
            df['momentum_10'] = df['close'].diff(10).fillna(0)

            # Volatility (20-period standard deviation)
            df['volatility'] = df['close'].rolling(20).std() / df['close'].rolling(20).mean()
            df['volatility'] = df['volatility'].fillna(0)

            spread_price = df['spread'].astype(float) * self.point
            df['ml_ask'] = df['close']
            df['ml_bid'] = df['ml_ask'] - spread_price
            df['ml_mid_price'] = (df['ml_bid'] + df['ml_ask']) / 2.0
            df['ml_price_velocity'] = df['close'].diff(99) / 100.0
            df['ml_volatility'] = df['close'].diff().rolling(99).std(ddof=0)
            signed_volume = np.sign(df['close'] - df['open']) * df['volume'].astype(float)
            df['ml_avg_delta'] = signed_volume.rolling(50).mean()
            df['ml_trend_score'] = (
                (df['ema_fast'] - df['ema_slow'])
                / df['ema_slow'].abs().clip(lower=1e-6)
            )

            # ✅ VALIDATE INDICATORS
            if df[['ema_fast', 'ema_slow', 'rsi', 'atr']].isnull().any().any():
                raise ValueError("Indicator calculation produced NaN values")

            logger.info(f"Indicators calculated: EMA({ema_fast},{ema_slow}), RSI({rsi_period}), ATR({atr_period})")

            return df

        except Exception as e:
            logger.error(f"Indicator calculation error: {e}")
            raise
    
    def check_entry(self, bar, index, df, execution_bar=None, execution_index=None):
        """Create a position from a closed signal bar at the next bar's open."""
        signal_strength, signal_type = self.calculate_signal(bar, index, df)
        min_signal = float(self.config.get('min_signal_strength', 0.45))
        if not signal_type or abs(signal_strength) < min_signal:
            return

        ml_prediction = ''
        ml_confidence = 0.0
        if self.use_ml:
            tick = SimpleNamespace(
                bid=float(bar['ml_bid']),
                ask=float(bar['ml_ask']),
                last=float(bar['close']),
                mid_price=float(bar['ml_mid_price']),
            )
            microstructure = {
                'ema_fast': float(bar['ema_fast']),
                'ema_slow': float(bar['ema_slow']),
                'rsi': float(bar['rsi']),
                'atr': float(bar['atr']),
                'momentum': float(bar['momentum']),
                'avg_delta': float(bar['ml_avg_delta']),
                'price_velocity': float(bar['ml_price_velocity']),
                'volatility': float(bar['ml_volatility']),
                'trend_score': float(bar['ml_trend_score']),
            }
            try:
                features = self.ml_predictor.prepare_realtime_features(tick, microstructure)
                direction, confidence = self.ml_predictor.predict(features)
                if direction is not None:
                    ml_prediction = 'BUY' if direction == 1 else 'SELL'
                    ml_confidence = float(confidence) * 100
                    if (
                        ml_prediction != signal_type
                        and ml_confidence < self.config.get('ml_confidence_threshold', 60)
                    ):
                        return
            except Exception as error:
                raise RuntimeError(f"ML prediction failed: {error}") from error

        spread_price = self._bar_spread_price(bar)
        max_spread_price = float(bar['close']) * float(
            self.config.get('max_spread_pct', 0.001)
        )
        if spread_price > max_spread_price:
            return

        if bar['volatility'] > self.config.get('max_volatility', 0.005):
            return
        if bar['volume'] < self.config.get('min_volume', 0):
            return
        if self.config.get('avoid_session_edges', False):
            if bar['time'].hour < 2 or bar['time'].hour > 21:
                return

        execution_bar = execution_bar if execution_bar is not None else bar
        entry_bid = float(
            execution_bar['open'] if execution_bar is not bar else execution_bar['close']
        )
        execution_spread = self._bar_spread_price(execution_bar)
        if execution_spread > entry_bid * float(self.config.get('max_spread_pct', 0.001)):
            return
        slippage = self._slippage_price()
        if signal_type == 'BUY':
            entry_price = entry_bid + execution_spread + slippage
        else:
            entry_price = entry_bid - slippage

        self.open_position = {
            'type': signal_type,
            'entry_price': entry_price,
            'entry_time': execution_bar['time'],
            'entry_bar': execution_index if execution_index is not None else index,
            'sl': self.calculate_sl(bar, signal_type, entry_price),
            'tp': self.calculate_tp(bar, signal_type, entry_price),
            'volume': self.config.get('default_volume', 0.01),
            'commission': self.commission_per_trade,
            'ml_prediction': ml_prediction,
            'ml_confidence': ml_confidence
        }

        logger.debug(
            f"Opened {signal_type} position at {entry_price:.5f} "
            f"(ML: {ml_prediction} {ml_confidence:.1f}%)"
        )

    def check_exit(self, bar, index, df):
        """Resolve exits against candle extremes, using the stop on ambiguous bars."""
        if not self.open_position:
            return

        pos = self.open_position
        spread_price = self._bar_spread_price(bar)
        is_buy = pos['type'] == 'BUY'

        if is_buy:
            open_price = float(bar['open'])
            high_price = float(bar['high'])
            low_price = float(bar['low'])
            stop_hit = low_price <= pos['sl']
            target_hit = high_price >= pos['tp']
        else:
            open_price = float(bar['open']) + spread_price
            high_price = float(bar['high']) + spread_price
            low_price = float(bar['low']) + spread_price
            stop_hit = high_price >= pos['sl']
            target_hit = low_price <= pos['tp']

        if stop_hit:
            stop_fill = min(open_price, pos['sl']) if is_buy else max(open_price, pos['sl'])
            self.close_position(bar, "Stop Loss", exit_price=stop_fill)
            return
        if target_hit:
            self.close_position(bar, "Take Profit", exit_price=pos['tp'])
            return

        mark_price = float(bar['close']) + (0.0 if is_buy else spread_price)
        profit = self.calculate_profit(mark_price)

        if profit < -self.config.get('max_floating_loss', 5.0):
            self.close_position(bar, "Max Floating Loss", exit_price=mark_price)
            return
        if profit >= self.config.get('max_floating_profit', 0.5):
            self.close_position(bar, "TP Target Reached", exit_price=mark_price)
            return

        max_duration_hours = self.config.get('max_trade_duration_hours', 24)
        if max_duration_hours > 0:
            duration_hours = (bar['time'] - pos['entry_time']).total_seconds() / 3600
            if duration_hours >= max_duration_hours:
                self.close_position(bar, "Max Duration", exit_price=mark_price)
    
    def calculate_signal(self, bar, index, df):
        """Calculate signal strength with validation"""
        try:
            strength = 0
            signal_type = None

            # ✅ VALIDATE REQUIRED INDICATORS
            required = ['ema_fast', 'ema_slow', 'rsi', 'momentum']
            for indicator in required:
                if pd.isnull(bar[indicator]):
                    return 0, None  # Invalid bar, skip

            # EMA crossover (strongest signal)
            if bar['ema_fast'] > bar['ema_slow']:
                strength += 0.3
                signal_type = 'BUY'
            elif bar['ema_fast'] < bar['ema_slow']:
                strength += 0.3
                signal_type = 'SELL'

            # RSI confirmation
            rsi_ob = self.config.get('rsi_overbought', 68)
            rsi_os = self.config.get('rsi_oversold', 32)

            if bar['rsi'] < rsi_os and signal_type != 'SELL':
                strength += 0.2
                signal_type = 'BUY'
            elif bar['rsi'] > rsi_ob and signal_type != 'BUY':
                strength += 0.2
                signal_type = 'SELL'

            # Momentum confirmation
            if bar['momentum'] > 0 and signal_type != 'SELL':
                strength += 0.1
                signal_type = 'BUY'
            elif bar['momentum'] < 0 and signal_type != 'BUY':
                strength += 0.1
                signal_type = 'SELL'

            # Adjust strength for SELL signals (negative)
            if signal_type == 'SELL':
                strength = -strength

            return strength, signal_type

        except Exception as e:
            logger.error(f"Signal calculation error at bar {index}: {e}")
            return 0, None
    
    def calculate_sl(self, bar, signal_type, entry_price=None):
        """Calculate SL from ATR and the executable entry price."""
        entry_price = float(bar['close'] if entry_price is None else entry_price)
        atr = float(bar['atr'])
        sl_mult = float(self.config.get('sl_multiplier', 50.0))
        if sl_mult <= 0:
            raise ValueError("SL multiplier must be positive")

        sl_distance = max(
            atr * sl_mult,
            float(self.config.get('min_sl_pips', 5)) * self.pip_size,
        )
        return entry_price - sl_distance if signal_type == 'BUY' else entry_price + sl_distance

    def calculate_tp(self, bar, signal_type, entry_price=None):
        """Calculate TP from broker tick value or the configured risk/reward ratio."""
        entry_price = float(bar['close'] if entry_price is None else entry_price)
        tp_mode = self.config.get('tp_mode', 'FixedDollar')

        if tp_mode == 'FixedDollar':
            tp_dollar = float(self.config.get('tp_dollar_amount', 0.8))
            volume = float(self.config.get('default_volume', 0.01))
            if tp_dollar <= 0 or volume <= 0 or self.tick_value <= 0 or self.tick_size <= 0:
                raise ValueError("Fixed-dollar TP requires positive target and broker tick values")
            tp_distance = tp_dollar * self.tick_size / (self.tick_value * volume)
        elif tp_mode == 'RiskReward':
            sl_distance = abs(entry_price - self.calculate_sl(bar, signal_type, entry_price))
            rr_ratio = float(self.config.get('risk_reward_ratio', 2.0))
            if rr_ratio <= 0:
                raise ValueError("Risk-reward ratio must be positive")
            tp_distance = sl_distance * rr_ratio
        else:
            raise ValueError(f"Unknown TP mode: {tp_mode}")

        return entry_price + tp_distance if signal_type == 'BUY' else entry_price - tp_distance
    
    def calculate_profit(self, current_price):
        """Calculate current profit for open position"""
        if not self.open_position:
            return 0
        if self.tick_size <= 0 or self.tick_value <= 0:
            raise ValueError("Broker tick size and tick value must be loaded before calculating P&L")

        pos = self.open_position
        volume = float(pos.get('volume', self.config.get('default_volume', 0.01)))
        price_change = (
            float(current_price) - pos['entry_price']
            if pos['type'] == 'BUY'
            else pos['entry_price'] - float(current_price)
        )
        tick_value = self.tick_value if price_change >= 0 else self.tick_value_loss
        gross_profit = (price_change / self.tick_size) * tick_value * volume
        return gross_profit - float(pos.get('commission', 0.0))

    def close_position(self, bar, reason, exit_price=None):
        """Close at the modeled executable price and charge round-trip commission once."""
        if not self.open_position:
            return

        pos = self.open_position
        spread_price = self._bar_spread_price(bar)
        if exit_price is None:
            exit_price = float(bar['close']) + (spread_price if pos['type'] == 'SELL' else 0.0)

        slippage = self._slippage_price()
        exit_price = float(exit_price) + (slippage if pos['type'] == 'SELL' else -slippage)
        profit = self.calculate_profit(exit_price)
        commission = float(pos.get('commission', 0.0))
        duration = bar['time'] - pos['entry_time']
        duration_min = int(duration.total_seconds() / 60)

        self.balance += profit
        self.trades.append({
            'entry_time': pos['entry_time'],
            'exit_time': bar['time'],
            'type': pos['type'],
            'entry_price': pos['entry_price'],
            'exit_price': exit_price,
            'profit': profit,
            'gross_profit': profit + commission,
            'duration': f"{duration_min} min",
            'reason': reason,
            'volume': pos.get('volume', self.config.get('default_volume', 0.01)),
            'commission': commission,
            'symbol': self.config.get('symbol', 'UNKNOWN'),
            'ml_prediction': pos.get('ml_prediction', ''),
            'ml_confidence': pos.get('ml_confidence', 0)
        })
        self.open_position = None
        logger.debug(f"Closed {pos['type']} position: P&L ${profit:.2f}, reason: {reason}")
    
    def update_equity(self, bar):
        """Update equity curve with validation"""
        try:
            current_equity = self.balance

            if self.open_position:
                mark_price = float(bar['close'])
                if self.open_position['type'] == 'SELL':
                    mark_price += self._bar_spread_price(bar)
                floating_profit = self.calculate_profit(mark_price)
                if not pd.isnull(floating_profit) and not np.isinf(floating_profit):
                    current_equity += floating_profit

            # Ensure equity is valid
            if pd.isnull(current_equity) or np.isinf(current_equity):
                current_equity = self.balance  # Fallback to closed balance

            self.equity = current_equity

            # Add to equity curve with validation
            if not pd.isnull(bar['time']):
                self.equity_curve.append({'time': bar['time'], 'equity': current_equity})

            # Update drawdown with safe division
            if current_equity > self.peak_equity:
                self.peak_equity = current_equity

            if self.peak_equity > 0:
                drawdown = ((self.peak_equity - current_equity) / self.peak_equity) * 100
                if drawdown > 0 and drawdown < 100 and not np.isinf(drawdown):
                    if drawdown > self.max_drawdown:
                        self.max_drawdown = drawdown

        except Exception as e:
            logger.error(f"Equity update error: {e}")
            # Continue with last known equity
    
    def calculate_results(self):
        """Calculate comprehensive backtest results"""
        total_trades = len(self.trades)

        logger.info(f"Calculating results for {total_trades} trades")

        if total_trades == 0:
            return {
                'total_trades': 0,
                'wins': 0,
                'losses': 0,
                'win_rate': 0,
                'total_pnl': 0,
                'net_pnl': 0,
                'gross_profit': 0,
                'gross_loss': 0,
                'profit_factor': 0,
                'max_drawdown': 0,
                'max_drawdown_pct': 0,
                'sharpe_ratio': 0,
                'sortino_ratio': 0,
                'calmar_ratio': 0,
                'best_trade': 0,
                'worst_trade': 0,
                'avg_trade': 0,
                'avg_win': 0,
                'avg_loss': 0,
                'avg_duration': "0 min",
                'total_commission': 0,
                'return_pct': 0,
                'annualized_return': 0,
                'initial_balance': self.initial_balance,
                'final_balance': self.balance,
                'symbol': self.config.get('symbol', 'UNKNOWN'),
                'trades': []
            }

        # Calculate basic metrics
        wins = sum(1 for t in self.trades if t['profit'] > 0)
        losses = total_trades - wins
        win_rate = (wins / total_trades) * 100 if total_trades > 0 else 0

        # P&L calculations
        total_pnl = self.balance - self.initial_balance
        gross_trade_results = [
            float(t.get('gross_profit', t['profit'] + t.get('commission', 0)))
            for t in self.trades
        ]
        gross_profit = sum(value for value in gross_trade_results if value > 0)
        gross_loss = abs(sum(value for value in gross_trade_results if value < 0))
        net_wins = sum(t['profit'] for t in self.trades if t['profit'] > 0)
        net_losses = abs(sum(t['profit'] for t in self.trades if t['profit'] < 0))
        profit_factor = net_wins / net_losses if net_losses > 0 else float('inf')

        # Trade statistics
        profits = [t['profit'] for t in self.trades]
        best_trade = max(profits) if profits else 0
        worst_trade = min(profits) if profits else 0
        avg_trade = np.mean(profits) if profits else 0

        winning_trades = [t['profit'] for t in self.trades if t['profit'] > 0]
        losing_trades = [t['profit'] for t in self.trades if t['profit'] < 0]

        avg_win = np.mean(winning_trades) if winning_trades else 0
        avg_loss = np.mean(losing_trades) if losing_trades else 0

        # Commission
        total_commission = sum(t.get('commission', 0) for t in self.trades)

        # Return percentage
        return_pct = (total_pnl / self.initial_balance) * 100 if self.initial_balance > 0 else 0

        # Duration statistics
        durations = []
        for t in self.trades:
            try:
                if isinstance(t['duration'], str) and 'min' in t['duration']:
                    durations.append(int(t['duration'].split()[0]))
                else:
                    durations.append(0)
            except:
                durations.append(0)

        avg_duration = f"{int(np.mean(durations))} min" if durations else "0 min"

        # Risk metrics
        max_drawdown_pct = self.max_drawdown if not np.isinf(self.max_drawdown) else 0

        # Sharpe ratio (annualized) with safe division
        sharpe_ratio = 0
        if len(self.equity_curve) > 1:
            try:
                equity_returns = np.diff([e['equity'] for e in self.equity_curve])
                equity_returns = equity_returns[~np.isnan(equity_returns)]  # Remove NaN
                equity_returns = equity_returns[~np.isinf(equity_returns)]  # Remove inf

                if len(equity_returns) > 1:
                    mean_ret = np.mean(equity_returns)
                    std_ret = np.std(equity_returns)
                    if std_ret > 0:
                        sharpe_ratio = (mean_ret / std_ret) * np.sqrt(252)
                        if np.isinf(sharpe_ratio) or np.isnan(sharpe_ratio):
                            sharpe_ratio = 0
            except Exception as e:
                logger.debug(f"Sharpe calculation error: {e}")
                sharpe_ratio = 0

        # Sortino ratio (downside deviation) with safe division
        sortino_ratio = 0
        if len(self.equity_curve) > 1:
            try:
                equity_returns = np.diff([e['equity'] for e in self.equity_curve])
                equity_returns = equity_returns[~np.isnan(equity_returns)]
                equity_returns = equity_returns[~np.isinf(equity_returns)]

                if len(equity_returns) > 1:
                    mean_ret = np.mean(equity_returns)
                    downside_returns = equity_returns[equity_returns < 0]

                    if len(downside_returns) > 0:
                        downside_std = np.std(downside_returns)
                        if downside_std > 0:
                            sortino_ratio = (mean_ret / downside_std) * np.sqrt(252)
                            if np.isinf(sortino_ratio) or np.isnan(sortino_ratio):
                                sortino_ratio = 0
                    else:
                        sortino_ratio = float('inf') if mean_ret > 0 else 0
            except Exception as e:
                logger.debug(f"Sortino calculation error: {e}")
                sortino_ratio = 0

        # Calmar ratio (return / max drawdown)
        calmar_ratio = 0
        if max_drawdown_pct > 0 and not np.isinf(max_drawdown_pct):
            calmar_ratio = abs(return_pct / max_drawdown_pct) if return_pct != 0 else 0
            if np.isinf(calmar_ratio) or np.isnan(calmar_ratio):
                calmar_ratio = 0

        # Annualized return
        annualized_return = return_pct  # Simple return for now

        # Expected payoff
        expectancy = 0
        if total_trades > 0:
            if avg_win > 0 or avg_loss != 0:
                expectancy = (win_rate/100 * avg_win) + ((100-win_rate)/100 * avg_loss)

        # ✅ ML ANALYSIS METRICS
        ml_trades = sum(1 for t in self.trades if t.get('ml_prediction', ''))
        ml_accuracy = 0
        ml_predicted_wins = 0
        ml_predicted_losses = 0
        ml_avg_confidence = 0
        
        if ml_trades > 0:
            # Calculate ML prediction accuracy
            ml_correct = 0
            for t in self.trades:
                if t.get('ml_prediction', ''):
                    ml_pred = t.get('ml_prediction', '')
                    actual_type = t.get('type', '')
                    if ml_pred == actual_type and t['profit'] > 0:
                        ml_correct += 1
                    elif ml_pred != actual_type and t['profit'] < 0:
                        ml_correct += 1
            
            ml_accuracy = (ml_correct / ml_trades * 100) if ml_trades > 0 else 0
            
            # Count ML predicted wins/losses
            ml_predicted_wins = sum(1 for t in self.trades if t.get('ml_prediction', '') and t['profit'] > 0)
            ml_predicted_losses = sum(1 for t in self.trades if t.get('ml_prediction', '') and t['profit'] <= 0)
            
            # Average confidence
            confidences = [t.get('ml_confidence', 0) for t in self.trades if t.get('ml_confidence', 0) > 0]
            ml_avg_confidence = (sum(confidences) / len(confidences)) if confidences else 0

        results = {
            'total_trades': total_trades,
            'wins': wins,
            'losses': losses,
            'win_rate': win_rate,
            'total_pnl': total_pnl,
            'net_pnl': total_pnl,
            'gross_profit': gross_profit,
            'gross_loss': gross_loss,
            'profit_factor': profit_factor,
            'max_drawdown': self.max_drawdown,
            'max_drawdown_pct': max_drawdown_pct,
            'sharpe_ratio': sharpe_ratio,
            'sortino_ratio': sortino_ratio,
            'calmar_ratio': calmar_ratio,
            'best_trade': best_trade,
            'worst_trade': worst_trade,
            'avg_trade': avg_trade,
            'avg_win': avg_win,
            'avg_loss': avg_loss,
            'expectancy': expectancy,
            'avg_duration': avg_duration,
            'total_commission': total_commission,
            'return_pct': return_pct,
            'annualized_return': annualized_return,
            'ml_trades': ml_trades,
            'ml_accuracy': ml_accuracy,
            'ml_predicted_wins': ml_predicted_wins,
            'ml_predicted_losses': ml_predicted_losses,
            'ml_avg_confidence': ml_avg_confidence,
            'trades': self.trades,
            'equity_curve': self.equity_curve,
            'symbol': self.config.get('symbol', 'UNKNOWN'),
            'initial_balance': self.initial_balance,
            'final_balance': self.balance
        }

        logger.info(f"Results calculated: P&L ${total_pnl:.2f}, Win Rate {win_rate:.1f}%, Sharpe {sharpe_ratio:.2f}")

        return results
