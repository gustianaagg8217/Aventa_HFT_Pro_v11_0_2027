"""
GUI-IPC Integration Module
Handles communication between GUI Launcher and Telegram Bot via IPC
"""

import threading
import time
import json
from pathlib import Path
from typing import Callable, Optional, Dict
import logging
from bot_control_ipc import get_ipc

logger = logging.getLogger(__name__)


class GUITelegramIntegration:
    """Manages telegram bot control commands received in GUI"""
    
    def __init__(self, gui_instance=None):
        """Initialize GUI-Telegram integration
        
        Args:
            gui_instance: Reference to HFTProGUI instance
        """
        self.gui = gui_instance
        self.ipc = get_ipc()
        self.running = False
        self.command_thread = None
        self.update_interval = 0.5  # Check for commands every 500ms
    
    def start_command_listener(self):
        """Start listening for Telegram commands"""
        if self.running:
            return
        
        self.running = True
        self.command_thread = threading.Thread(target=self._command_loop, daemon=True)
        self.command_thread.start()
        logger.info("GUI Telegram Integration: Command listener started")
    
    def stop_command_listener(self):
        """Stop listening for Telegram commands"""
        self.running = False
        if self.command_thread:
            self.command_thread.join(timeout=2.0)
        logger.info("GUI Telegram Integration: Command listener stopped")
    
    def _command_loop(self):
        """Main command processing loop"""
        while self.running:
            try:
                # Get pending commands from Telegram
                commands = self.ipc.get_pending_commands()
                
                for cmd in commands:
                    try:
                        self._process_command(cmd)
                    except Exception as e:
                        logger.error(f"Error processing command {cmd.get('command_id')}: {e}")
                        self.ipc.mark_command_failed(
                            cmd.get('command_id'),
                            str(e)
                        )
                
                time.sleep(self.update_interval)
            except Exception as e:
                logger.error(f"Command loop error: {e}")
                time.sleep(1.0)
    
    def _process_command(self, cmd: Dict):
        """Process a single Telegram command
        
        Args:
            cmd: Command dictionary with keys:
                - command_id: Unique command ID
                - command: 'start' or 'stop'
                - bot_id: Bot to control
                - user_id: Telegram user ID
                - username: Telegram username
        """
        command_id = cmd.get('command_id')
        command = cmd.get('command')
        bot_id = cmd.get('bot_id')
        user_id = cmd.get('user_id')
        username = cmd.get('username', 'Unknown')
        
        # Validate bot_id
        if not bot_id or not isinstance(bot_id, str):
            error_msg = f"Invalid bot_id: {bot_id}"
            logger.warning(f"[VALIDATION ERROR] {error_msg} from user {username} ({user_id})")
            self.ipc.send_response(command_id, False, error_msg)
            self.ipc.mark_command_failed(command_id, error_msg)
            return
        
        logger.info(f"[{bot_id}] Processing command: {command} by user {username} ({user_id})")
        
        # Mark as processing
        self.ipc.mark_command_processing(command_id)
        
        try:
            if not self.gui:
                raise RuntimeError("GUI instance not available")
            
            if command == 'start':
                success, message = self._handle_start_bot(bot_id, user_id, username)
            elif command == 'stop':
                success, message = self._handle_stop_bot(bot_id, user_id, username)
            elif command == 'shutdown_engine':
                success, message = self._handle_shutdown_engine()
            elif command == 'sync_session':
                success, message = self._handle_sync_session(cmd.get('payload'))
            elif command == 'update_config':
                success, message = self._handle_update_config(bot_id, cmd.get('payload'))
            elif command == 'dashboard_action':
                success, message = self._handle_dashboard_action(bot_id, cmd.get('payload'))
            else:
                success = False
                message = f"Unknown command: {command}"
            
            # Send response back to Telegram
            self.ipc.send_response(command_id, success, message)
            
            if success:
                self.ipc.mark_command_completed(command_id)
                logger.info(f"[{bot_id}] Command {command_id} completed successfully")
            else:
                self.ipc.mark_command_failed(command_id, message)
                logger.warning(f"[{bot_id}] Command {command_id} failed: {message}")
        
        except Exception as e:
            error_msg = f"Exception: {str(e)}"
            self.ipc.send_response(command_id, False, error_msg)
            self.ipc.mark_command_failed(command_id, error_msg)
            logger.error(f"[{bot_id}] Command {command_id} exception: {e}")

    def _run_gui_callback(self, callback: Callable[[], None], timeout: float = 20.0) -> tuple:
        if not self.gui or not hasattr(self.gui, 'root'):
            return False, "GUI instance not available"

        completed = threading.Event()
        result = {'error': None}

        def run():
            try:
                callback()
            except Exception as exc:
                result['error'] = str(exc)
                logger.exception("Dashboard action failed")
            finally:
                completed.set()

        self.gui.root.after(0, run)
        if not completed.wait(timeout):
            return False, "Trading engine did not finish the dashboard action in time"
        if result['error']:
            return False, result['error']
        return True, "Dashboard action completed"

    def _handle_sync_session(self, payload: Dict) -> tuple:
        import copy

        desired = payload.get('bots') if isinstance(payload, dict) else None
        if not isinstance(desired, dict) or not desired:
            return False, "Session must contain at least one bot"

        def apply_session():
            current_bots = self.gui.bots
            removed_running = [
                bot_id for bot_id, bot in current_bots.items()
                if bot.get('is_running') and bot_id not in desired
            ]
            if removed_running:
                raise ValueError(
                    "Stop running bots before removing them: " + ", ".join(removed_running)
                )

            updated = {}
            for bot_id, bot_data in desired.items():
                config = bot_data.get('config') if isinstance(bot_data, dict) else None
                if not isinstance(config, dict):
                    raise ValueError(f"Configuration for {bot_id} must be an object")
                config = copy.deepcopy(config)
                if bot_id in current_bots:
                    bot = current_bots[bot_id]
                    persisted = self._load_saved_bot_config(bot_id)
                    if 'telegram' not in config:
                        config['telegram'] = persisted.get(
                            'telegram',
                            bot.get('config', {}).get('telegram', {'token': '', 'chat_ids': []}),
                        )
                    if bot.get('is_running'):
                        current_magic = bot['config'].get('magic_number')
                        updated_config = copy.deepcopy(config)
                        if updated_config.get('magic_number') != current_magic:
                            updated_config['magic_number'] = current_magic
                        bot['config'].update(updated_config)
                        engine = bot.get('engine')
                        if engine:
                            engine.config.update(bot['config'])
                        risk_manager = bot.get('risk_manager')
                        if risk_manager:
                            for key in (
                                'max_daily_loss',
                                'max_daily_trades',
                                'max_daily_volume',
                                'max_position_size',
                                'max_positions',
                                'max_drawdown_pct',
                            ):
                                setattr(risk_manager, key, bot['config'].get(key))
                    else:
                        bot['config'] = copy.deepcopy(config)
                else:
                    persisted = self._load_saved_bot_config(bot_id)
                    if 'telegram' not in config:
                        config['telegram'] = persisted.get('telegram', {'token': '', 'chat_ids': []})
                    bot = {
                        'config': config,
                        'engine': None,
                        'risk_manager': None,
                        'ml_predictor': None,
                        'is_running': False,
                        'update_thread': None,
                    }
                updated[bot_id] = bot

            self.gui.bots = updated
            self.gui.bot_listbox.delete(0, 'end')
            for bot_id in updated:
                self.gui.bot_listbox.insert('end', bot_id)
            active_bot_id = payload.get('active_bot_id')
            if active_bot_id not in updated:
                active_bot_id = next(iter(updated))
            self.gui.active_bot_id = active_bot_id
            selected_index = list(updated).index(active_bot_id)
            self.gui.bot_listbox.selection_clear(0, 'end')
            self.gui.bot_listbox.selection_set(selected_index)
            self.gui.load_bot_config_to_gui(active_bot_id)
            self.gui.update_button_states()
            self.gui.update_telegram_bot_selector()
            if not self.gui.save_session():
                raise RuntimeError("Could not save the synchronized bot session")

        success, message = self._run_gui_callback(apply_session)
        return success, "Bot list synchronized" if success else message

    def _handle_update_config(self, bot_id: str, payload: Dict) -> tuple:
        import copy

        incoming = payload.get('config') if isinstance(payload, dict) else None
        if not isinstance(incoming, dict):
            return False, "Configuration payload must be an object"

        def apply_config():
            if bot_id not in self.gui.bots:
                raise ValueError(f"Bot {bot_id} not found")
            previous_bot_id = self.gui.active_bot_id
            bot = self.gui.bots[bot_id]
            preserved = copy.deepcopy(bot['config'])
            persisted = self._load_saved_bot_config(bot_id)
            preserved.update(persisted)
            preserved.update(copy.deepcopy(incoming))
            bot['config'] = preserved
            self.gui.active_bot_id = bot_id
            self.gui.load_bot_config_to_gui(bot_id)
            self.gui.save_gui_config_to_bot(bot_id)
            saved = self.gui.bots[bot_id]['config']
            for key, value in preserved.items():
                saved.setdefault(key, value)
            if not self.gui.save_bot_config_to_file(bot_id):
                raise RuntimeError(f"Could not save configuration for {bot_id}")
            if previous_bot_id in self.gui.bots:
                self.gui.active_bot_id = previous_bot_id
                self.gui.load_bot_config_to_gui(previous_bot_id)
                self.gui.update_button_states()
            if not self.gui.save_session():
                raise RuntimeError("Could not save the updated bot session")

        success, message = self._run_gui_callback(apply_config)
        return success, f"Configuration applied to {bot_id}" if success else message

    @staticmethod
    def _load_saved_bot_config(bot_id: str) -> Dict:
        safe_name = ''.join(c if c.isalnum() or c in '-_ ' else '_' for c in bot_id).strip()
        if not safe_name:
            raise ValueError("Bot name must contain at least one letter or number")
        path = Path(__file__).resolve().parent / "configs" / f"{safe_name.replace(' ', '_')}_config.json"
        if not path.exists():
            return {}
        with path.open('r', encoding='utf-8') as config_file:
            config = json.load(config_file)
        if not isinstance(config, dict):
            raise ValueError(f"Configuration for {bot_id} must be a JSON object")
        return config

    def _handle_dashboard_action(self, bot_id: str, payload: Dict) -> tuple:
        if not isinstance(payload, dict):
            return False, "Dashboard action payload must be an object"
        action = payload.get('action')
        inputs = payload.get('inputs', {})
        allowed_actions = {
            'manual_close_all_positions': 'manual_close_all_positions',
            'reset_circuit_breaker': 'reset_circuit_breaker',
            'manual_trigger_cb': 'manual_trigger_cb',
            'train_ml_models': 'train_ml_models',
            'save_ml_models': 'save_ml_models',
            'load_ml_models_folder': 'load_ml_models_folder',
            'train_exit_ml_model': 'train_exit_ml_model',
            'train_ppo_model': 'train_ppo_model',
            'run_backtest': 'run_backtest',
            'cancel_backtest': 'cancel_backtest',
            'export_backtest_results': 'export_backtest_results',
            'export_trades_csv': 'export_trades_csv',
            'clear_bt_logs': 'clear_bt_logs',
            'fetch_economic_calendar': 'fetch_economic_calendar',
            'view_calendar_data': 'view_calendar_data',
            'clear_calendar_data': 'clear_calendar_data',
            'on_lbh_analyze': 'on_lbh_analyze',
            'on_lbh_export': 'on_lbh_export',
            'on_lbh_apply_and_save': 'on_lbh_apply_and_save',
            'load_lbh_optimized_config': 'load_lbh_optimized_config',
            'on_lbh_reset': 'on_lbh_reset',
            'test_telegram_token': 'test_telegram_token',
            'test_telegram_signal': 'test_telegram_signal',
            'save_telegram_config': 'save_telegram_config',
            'load_telegram_config': 'load_telegram_config',
        }
        method_name = allowed_actions.get(action)
        if not method_name or not isinstance(inputs, dict):
            return False, "Unsupported dashboard action"

        def invoke():
            if bot_id not in self.gui.bots:
                raise ValueError(f"Bot {bot_id} not found")
            self.gui.active_bot_id = bot_id
            self.gui.load_bot_config_to_gui(bot_id)
            self.gui.update_button_states()
            setters = {
                'training_days': ('training_days_var', str),
                'start_date': ('bt_start_date_var', str),
                'end_date': ('bt_end_date_var', str),
                'symbol': ('bt_symbol_var', str),
                'timeframe': ('bt_timeframe_var', str),
                'balance': ('bt_balance_var', str),
                'use_current_config': ('bt_use_current_config', bool),
                'news_days': ('news_days_var', str),
                'news_source': ('news_source_var', str),
                'history_path': ('lbh_file_path_var', str),
            }
            for input_name, (variable_name, converter) in setters.items():
                if input_name in inputs and hasattr(self.gui, variable_name):
                    getattr(self.gui, variable_name).set(converter(inputs[input_name]))
            if 'history_path' in inputs:
                self.gui.learn_by_history_file_path = inputs['history_path']
            if hasattr(self.gui, 'telegram_bot_selector'):
                self.gui.telegram_bot_selector.set(bot_id)
            method = getattr(self.gui, method_name)
            method()

        success, message = self._run_gui_callback(invoke, timeout=30.0)
        return success, f"{action} dispatched for {bot_id}" if success else message
    
    def _handle_start_bot(self, bot_id: str, user_id: int, username: str) -> tuple:
        """Handle start bot command
        
        Returns:
            (success: bool, message: str)
        """
        try:
            # Check if bot exists
            if bot_id not in self.gui.bots:
                return False, f"Bot {bot_id} not found"
            
            bot = self.gui.bots[bot_id]
            
            # Check if already running
            if bot.get('is_running', False):
                return False, f"Bot {bot_id} is already running"
            
            if not hasattr(self.gui, 'root'):
                return False, "GUI instance not properly initialized"

            def start():
                self.gui.active_bot_id = bot_id
                self.gui.start_trading()

            success, message = self._run_gui_callback(start, timeout=30.0)
            if not success:
                return False, message
            startup_deadline = time.monotonic() + 120.0
            while bot.get('starting') and time.monotonic() < startup_deadline:
                time.sleep(0.2)
            if bot.get('is_running', False):
                self._update_bot_status_in_ipc(bot_id)
                return True, f"Bot {bot_id} started successfully"
            if bot.get('starting'):
                return False, f"Bot {bot_id} is still starting; check the GUI Log tab for progress"
            error = bot.get('last_start_error')
            return False, f"Failed to start bot {bot_id}: {error}" if error else f"Failed to start bot {bot_id}"
        
        except Exception as e:
            logger.error(f"Error handling start bot: {e}")
            return False, f"Error: {str(e)}"
    
    def _handle_stop_bot(self, bot_id: str, user_id: int, username: str) -> tuple:
        """Handle stop bot command
        
        Returns:
            (success: bool, message: str)
        """
        try:
            # Check if bot exists
            if bot_id not in self.gui.bots:
                return False, f"Bot {bot_id} not found"
            
            bot = self.gui.bots[bot_id]
            
            # Check if already stopped
            if not bot.get('is_running', False):
                return False, f"Bot {bot_id} is already stopped"
            
            if not hasattr(self.gui, 'root'):
                return False, "GUI instance not properly initialized"

            def stop():
                self.gui.active_bot_id = bot_id
                self.gui.stop_trading()

            success, message = self._run_gui_callback(stop, timeout=30.0)
            if not success:
                return False, message
            if not bot.get('is_running', False):
                self._update_bot_status_in_ipc(bot_id)
                return True, f"Bot {bot_id} stopped successfully"
            return False, f"Failed to stop bot {bot_id}"
        
        except Exception as e:
            logger.error(f"Error handling stop bot: {e}")
            return False, f"Error: {str(e)}"

    def _handle_shutdown_engine(self) -> tuple:
        if not self.gui or not hasattr(self.gui, 'on_closing'):
            return False, "Trading engine is not initialized"

        success, message = self._run_gui_callback(self.gui.on_closing, timeout=30.0)
        if not success:
            return False, message
        return True, "Headless trading engine stopped"
    
    def update_bot_status(self, bot_id: str, is_running: bool, additional_info: Dict = None):
        """Update bot status in IPC (called by GUI)
        
        Args:
            bot_id: Bot identifier
            is_running: Whether bot is running
            additional_info: Additional status info (symbol, magic number, etc.)
        """
        try:
            status = {
                'is_running': is_running,
                'status_text': 'TRADING ACTIVE' if is_running else 'STOPPED'
            }
            
            if additional_info:
                status.update(additional_info)
            
            self.ipc.update_bot_status(bot_id, status)
        except Exception as e:
            logger.error(f"Error updating bot status: {e}")
    
    def _update_bot_status_in_ipc(self, bot_id: str):
        """Update bot status in IPC from GUI data"""
        try:
            if bot_id not in self.gui.bots:
                return
            
            bot = self.gui.bots[bot_id]
            config = bot.get('config', {})
            
            status = {
                'is_running': bot.get('is_running', False),
                'status_text': 'TRADING ACTIVE' if bot.get('is_running') else 'STOPPED',
                'symbol': config.get('symbol', 'N/A'),
                'magic_number': config.get('magic_number', 'N/A'),
                'volume': config.get('default_volume', 'N/A')
            }
            
            self.ipc.update_bot_status(bot_id, status)
        except Exception as e:
            logger.error(f"Error updating bot status in IPC: {e}")
    
    def update_all_bots_status(self):
        """Update status for all bots in IPC (called by GUI periodically)"""
        try:
            for bot_id in self.gui.bots.keys():
                self._update_bot_status_in_ipc(bot_id)
        except Exception as e:
            logger.error(f"Error updating all bots status: {e}")


# Global integration instance
_integration_instance = None


def get_gui_telegram_integration(gui_instance=None) -> GUITelegramIntegration:
    """Get or create global integration instance"""
    global _integration_instance
    if _integration_instance is None:
        _integration_instance = GUITelegramIntegration(gui_instance)
    elif gui_instance is not None and _integration_instance.gui is None:
        _integration_instance.gui = gui_instance
    
    return _integration_instance
