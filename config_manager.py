"""
Configuration Manager for Aventa HFT Pro 2026
Handles deep copying and config isolation between bots
"""

import copy
import json
import os
from typing import Dict, Any
from datetime import datetime
import logging

logger = logging.getLogger(__name__)

AUTO_MIN_SIGNAL_STRENGTH = 0.45
AUTO_MAX_VOLATILITY = 0.005
SUPPORTED_TIMEFRAMES = (
    'M1', 'M2', 'M3', 'M4', 'M5', 'M6', 'M10', 'M12', 'M15', 'M20',
    'M30', 'H1', 'H2', 'H3', 'H4', 'H6', 'H8', 'H12', 'D1', 'W1', 'MN1',
)


def timeframe_to_minutes(timeframe):
    """Convert a supported MT5 timeframe name to its nominal duration."""
    timeframe = str(timeframe or '').strip().upper()
    if timeframe not in SUPPORTED_TIMEFRAMES:
        raise ValueError(f"Unsupported timeframe: {timeframe}")
    if timeframe == 'MN1':
        return 30 * 24 * 60
    unit, amount = timeframe[0], int(timeframe[1:])
    return amount * {'M': 1, 'H': 60, 'D': 1440, 'W': 10080}[unit]


class ConfigManager:
    """Manages bot configurations with deep copy isolation"""
    
    DEFAULT_CONFIG = {
        # Trading Configuration
        'symbol': 'GOLD.ls',
        'timeframe': 'M5',
        'htf_filter_enabled': True,
        'htf_timeframe': 'H1',
        'htf_fast_ema_period': 20,
        'htf_slow_ema_period': 50,
        'default_volume': 0.01,
        'fibonacci_lot_enabled': False,
        'magic_number': 2026002,
        'use_risk_management': True,
        'capital_usage_percent': 50.0,
        'daily_loss_percent': 2.0,
        'risk_management_rr_ratio': 3.0,
        'risk_notification_cooldown_seconds': 300.0,
        'news_filter_enabled': True,
        'pre_news_minutes': 30,
        'post_news_minutes': 15,
        'affected_currencies': ['USD', 'EUR', 'GBP', 'JPY', 'XAU'],
        'news_calendar_max_age_hours': 72.0,
        'use_risk_per_trade': True,
        'risk_per_trade_percent': 0.5,
        'use_consecutive_loss_protection': True,
        'max_consecutive_loss': 3,
        'use_floating_loss_protection': True,
        'use_total_open_risk_protection': True,
        'max_total_open_risk_percent': 1.0,
        'min_signal_strength': AUTO_MIN_SIGNAL_STRENGTH,
        'min_velocity_threshold': 0.00001,
        'max_spread': 0.12,
        'max_volatility': AUTO_MAX_VOLATILITY,
        'filling_mode': 'FOK',
        'sl_multiplier': 50.0,
        'tp_mode': 'FixedDollar',
        'tp_dollar_amount': 0.8,
        'max_floating_loss': 5.0,
        'max_floating_profit': 0.5,
        'mt5_path': 'C:\\Program Files\\XM Global MT5\\terminal64.exe',
        'enable_ml': False,
        'ml_veto_enabled': True,
        'min_ml_confidence': 0.60,
        'reward_threshold_atr': 1.5,
        'risk_threshold_atr': 1.0,
        'include_spread_in_labeling': True,
        'max_spread_multiplier': 2.0,
        'volatility_high_percentile': 85,
        'volatility_low_percentile': 20,
        'ml_evaluation_csv_export': False,
        'ml_evaluation_csv_path': 'ml_evaluation.csv',
        'ml_evaluation_log_interval': 25,
        'commission_per_trade': 0.9,
        'usd_idr_rate': 0.0,
        
        # AI Features Configuration - NEW
        'enable_ensemble_decision': True,
        'ensemble_voting_threshold': 0.6,
        'enable_exit_ml': True,
        'exit_ml_confidence_threshold': 0.7,
        'exit_ml_check_interval': 30,
        'enable_ppo_agent': True,
        'ppo_model_path': 'models/ppo_agent.pth',
        'ppo_action_interval': 60,
        'ppo_max_position_age': 3600,
        # Real PPO (ppo_agent.py). Trained on market bars; see ppo_env.py for the rules.
        'ppo_shadow_mode': True,        # True: decisions are logged only, never executed
        'ppo_require_validation': True, # refuse models that did not beat the baselines held-out
        'ppo_train_timeframe': 'M1',    # should match ppo_action_interval (60 s -> M1)
        'ppo_train_bars': 60000,        # bars downloaded from MT5 for training
        'ppo_train_timesteps': 200000,  # environment steps of PPO training
        'ppo_train_sl_atr': 1.75,       # typical SL distance in ATR, for simulated entries

        # PPO Configuration (Legacy - kept for compatibility)
        'enable_ppo': False,
        'ppo_enabled': False,  # Alternative name
        'ppo_model_path_legacy': 'ppo_model.zip',
        'ppo_action_interval_legacy': 5,  # Check PPO every N ticks/candles
        'ppo_max_time_in_trade': 300,  # Max seconds in trade before forced close
        'ppo_stagnation_penalty': -0.001,  # Small penalty for long stagnation
        'ppo_early_close_penalty': -0.01,  # Penalty for closing too early
        'ppo_sl_hit_penalty': -0.05,  # Penalty for SL hit
        'ppo_profit_reward_multiplier': 1.0,  # Reward multiplier for profits
        'ppo_breakeven_threshold': 0.0005,  # Minimum profit to consider breakeven
        'ppo_trailing_distance': 0.001,  # Distance for trailing SL
        'ppo_state_normalization': True,  # Normalize state observations
        
        # Exit ML Configuration (Legacy - kept for compatibility)
        'exit_ml_enabled': False,
        'exit_ml_model_path': 'exit_ml_model.pkl',
        'exit_confidence_threshold': 0.65,  # Minimum confidence to exit
        'exit_ml_check_interval_legacy': 1,  # Check exit ML every N seconds
        'exit_ml_look_ahead': 10,  # Candles to look ahead for labeling
        'exit_ml_min_holding': 3,  # Minimum candles to hold position
        
        # Ensemble Decision Engine Configuration (Legacy - kept for compatibility)
        'ensemble_decision_enabled': False,
        'ensemble_rule_weight': 1.0,  # Weight for rule-based signals
        'ensemble_ml_weight': 1.2,  # Weight for ML predictions
        'ensemble_min_decision_score': 0.6,  # Minimum score to execute
        'ensemble_ml_confidence_threshold': 0.6,  # Minimum ML confidence to include

        # Hybrid 6-Engine Decision Layer
        'hybrid_engine_enabled': True,
        'hybrid_execution_mode': 'LEGACY',
        'hybrid_min_active_engines': 3,
        'hybrid_min_valid_engines': 2,
        'hybrid_min_decision_score': 0.55,
        'hybrid_min_directional_margin': 0.1,
        'hybrid_conflict_threshold': 0.25,
        'hybrid_max_signal_age_seconds': 60.0,
        'hybrid_analysis_timeout_ms': 500.0,
        'hybrid_require_valid_market_data': True,
        'hybrid_simulation_only': False,
        'trend_engine_enabled': True,
        'trend_weight': 1.0,
        'momentum_engine_enabled': True,
        'momentum_weight': 1.0,
        'scalping_engine_enabled': True,
        'scalping_weight': 1.0,
        'breakout_engine_enabled': True,
        'breakout_weight': 1.0,
        'mean_reversion_engine_enabled': True,
        'mean_reversion_weight': 1.0,
        'ai_adaptive_engine_enabled': True,
        'ai_adaptive_weight': 1.0,
        
        # Trading Sessions (WIB Times - UTC+7)
        'trading_sessions_enabled': True,
        'london_session_enabled': True,
        'london_start': '15:00',  # WIB (08:00 GMT)
        'london_end': '23:30',    # WIB (16:30 GMT)
        'ny_session_enabled': True,
        'ny_start': '20:00',      # WIB (13:00 GMT)
        'ny_end': '04:00',        # WIB (21:00 GMT, next day)
        'asia_session_enabled': False,
        'asia_start': '05:00',    # WIB (22:00 GMT, next day)
        'asia_end': '15:00',      # WIB (08:00 GMT)
        'session_timezone': 'WIB',
        
        # Indicators
        'ema_fast_period': 7,
        'ema_slow_period': 21,
        'rsi_period': 7,
        'rsi_overbought': 68,
        'rsi_oversold': 32,
        'atr_period': 14,
        'momentum_period': 5,
        
        # Risk Limits
        'max_daily_loss': 40.0,
        'max_daily_trades': 1000,
        'max_daily_volume': 10.0,
        'max_position_size': 2.0,
        'max_positions':  20,
        'max_drawdown_pct': 10.0,
        
        # Performance
        'tick_buffer_size': 1000,
        'analysis_interval': 0.1,
    }
    
    def __init__(self, config_dir='configs'):
        self.config_dir = config_dir
        os.makedirs(config_dir, exist_ok=True)
    
    def create_isolated_config(self, base_config: Dict = None, bot_id: str = None) -> Dict:
        """
        Create an isolated deep copy of configuration
        
        Args:
            base_config: Config to copy (default: DEFAULT_CONFIG)
            bot_id: Bot identifier for isolation tracking
        
        Returns:
            Deep copied configuration
        """
        if base_config is None:
            base_config = self.DEFAULT_CONFIG
        
        # CRITICAL: Deep copy for complete isolation
        isolated = copy.deepcopy(base_config)
        
        # Add isolation metadata
        if bot_id:
            isolated['bot_id'] = bot_id
        
        logger.info(f"Created isolated config for {bot_id or 'new bot'}: {isolated.get('symbol', 'UNKNOWN')}")
        return isolated
    
    def validate_config(self, config: Dict) -> bool:
        """
        Validate configuration
        
        Returns:
            True if valid, False otherwise
        """
        required_keys = [
            'symbol', 'default_volume', 'magic_number',
            'max_daily_loss', 'max_daily_trades'
        ]
        
        for key in required_keys:
            if key not in config:
                logger.error(f"Missing required config key: {key}")
                return False
        
        # Validate ranges
        if config['default_volume'] <= 0:
            logger.error("Volume must be positive")
            return False
        
        if config['max_daily_loss'] <= 0:
            logger.error("Max daily loss must be positive")
            return False

        timeframe = str(config.get('timeframe', 'M5')).strip().upper()
        if timeframe not in SUPPORTED_TIMEFRAMES:
            logger.error("Unsupported indicator timeframe: %s", timeframe)
            return False
        
        return True
    
    def save_config(self, config: Dict, filename: str = None, bot_id: str = None):
        """
        Save configuration to file
        
        Args: 
            config: Configuration to save
            filename: Target filename (optional)
            bot_id: Bot identifier (used for default filename)
        """
        if filename is None:
            if bot_id:
                filename = f"{bot_id.replace(' ', '_')}_config.json"
            else:
                filename = f"config_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        
        filepath = os.path.join(self.config_dir, filename)
        
        # Deep copy before saving (prevent mutation)
        save_data = copy.deepcopy(config)
        save_data.pop('risk_per_trade', None)
        
        with open(filepath, 'w') as f:
            json.dump(save_data, f, indent=4)
        
        logger.info(f"Config saved to {filepath}")
        return filepath
    
    def load_config(self, filename: str) -> Dict:
        """
        Load configuration from file
        
        Returns:
            Deep copied configuration
        """
        filepath = os.path.join(self.config_dir, filename)
        
        if not os.path.exists(filepath):
            logger.error(f"Config file not found: {filepath}")
            return None
        
        with open(filepath, 'r') as f:
            config = json.load(f)
        
        # CRITICAL: Deep copy after loading
        config = copy.deepcopy(config)
        config.pop('risk_per_trade', None)
        
        logger.info(f"Config loaded from {filepath}")
        return config
    
    def merge_configs(self, base:  Dict, override: Dict) -> Dict:
        """
        Merge two configs (override takes precedence)
        
        Returns:
            Deep copied merged config
        """
        merged = copy.deepcopy(base)
        
        for key, value in override.items():
            if isinstance(value, dict) and key in merged and isinstance(merged[key], dict):
                # Recursive merge for nested dicts
                merged[key] = self.merge_configs(merged[key], value)
            else:
                merged[key] = copy.deepcopy(value)
        
        return merged
    
    def diff_configs(self, config1: Dict, config2: Dict) -> Dict:
        """
        Find differences between two configs
        
        Returns:
            Dict with changed keys
        """
        diff = {}
        
        all_keys = set(config1.keys()) | set(config2.keys())
        
        for key in all_keys:
            val1 = config1.get(key)
            val2 = config2.get(key)
            
            if val1 != val2:
                diff[key] = {
                    'old': val1,
                    'new': val2
                }
        
        return diff


if __name__ == "__main__":
    # Test config isolation
    manager = ConfigManager()
    
    # Create two isolated configs
    config1 = copy.deepcopy(ConfigManager.DEFAULT_CONFIG)
    config1['bot_id'] = "Bot_1"
    config2 = copy.deepcopy(ConfigManager.DEFAULT_CONFIG)
    config2['bot_id'] = "Bot_2"
    
    # Modify config1
    config1['symbol'] = 'EURUSD'
    
    # Verify config2 is unchanged
    assert config2['symbol'] == 'GOLD.ls', "Config isolation failed!"
    
    print("✅ Config isolation test passed")
    print(f"Bot 1 magic: {config1['magic_number']}")
    print(f"Bot 2 magic: {config2['magic_number']}")
