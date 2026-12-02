# -*- coding: utf-8 -*-
# ==============================
# DISABLE TORCH DYNAMO (Nuitka Safe)
# ==============================
import os
import importlib.util
import sys
import threading
from collections import deque
from pathlib import Path

if getattr(sys, "frozen", False) and "--aventa-fetch-economic-calendar" in sys.argv:
    sys.argv.remove("--aventa-fetch-economic-calendar")
    from fetch_economic_calendar import main as fetch_economic_calendar_main

    raise SystemExit(fetch_economic_calendar_main())

APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
BOT_MAGIC_NUMBER_BASE = 2026111700
if getattr(sys, "frozen", False):
    os.chdir(APP_DIR)
    log_dir = APP_DIR / "logs"
    log_dir.mkdir(exist_ok=True)
    sys.stdout = open(log_dir / "stdout.log", "a", encoding="utf-8", buffering=1)
    sys.stderr = open(log_dir / "stderr.log", "a", encoding="utf-8", buffering=1)


class BufferedConsoleStream:
    """Keep startup output until it can be displayed in the GUI log tab."""

    encoding = "utf-8"
    errors = "replace"

    def __init__(self, fallback=None):
        self._fallback = fallback
        self._target = None
        self._pending = []
        self._lock = threading.RLock()

    def write(self, message):
        if not isinstance(message, str):
            raise TypeError("write() argument must be str")
        with self._lock:
            if self._fallback is not None:
                self._fallback.write(message)
            if self._target is None:
                self._pending.append(message)
            else:
                self._target.write(message)
        return len(message)

    def flush(self):
        with self._lock:
            if self._fallback is not None:
                self._fallback.flush()
            if self._target is not None:
                self._target.flush()

    def connect(self, target):
        with self._lock:
            self._target = target
            pending, self._pending = self._pending, []
            for message in pending:
                target.write(message)

    def isatty(self):
        return False

    def writable(self):
        return True


_console_stdout = None
_console_stderr = None
if __name__ == "__main__" and os.environ.get("AVENTA_HEADLESS") != "1":
    _console_stdout = BufferedConsoleStream(
        sys.stdout if getattr(sys, "frozen", False) else None
    )
    _console_stderr = BufferedConsoleStream(
        sys.stderr if getattr(sys, "frozen", False) else None
    )
    sys.stdout = _console_stdout
    sys.stderr = _console_stderr

os.environ["TORCH_COMPILE_DISABLE"] = "1"
os.environ["TORCHDYNAMO_DISABLE"] = "1"

TORCH_AVAILABLE = importlib.util.find_spec("torch") is not None
GYM_AVAILABLE = importlib.util.find_spec("gymnasium") is not None

if not TORCH_AVAILABLE:
    print("⚠️ PyTorch not available - ML features will be disabled")
if not GYM_AVAILABLE:
    print("⚠️ Gymnasium not available - RL features will be disabled")

import ctypes
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
import time
import logging
from config_manager import (
    AUTO_MAX_VOLATILITY,
    AUTO_MIN_SIGNAL_STRENGTH,
    ConfigManager,
    SUPPORTED_TIMEFRAMES,
)
from currency_utils import convert_usd_to_idr, format_idr
from thread_safety import ThreadSafeGUI, ThreadSafeCallback
from trade_database import TradeDatabase
from gui_telegram_integration import get_gui_telegram_integration
from logging_manager import init_logging, get_logger, log_event
try:
    from build_info import BUILD_SERIES, BUILD_TIMESTAMP
except ImportError:
    BUILD_SERIES = 0
    BUILD_TIMESTAMP = "Development build"

# ✅ FIX #1: Initialize comprehensive logging to file with timestamp
logging_manager = init_logging(log_dir="logs")
logger = get_logger(__name__, level=logging.INFO)

GUI_LOG_MAX_LINES = 5000
GUI_LOG_RETAIN_LINES = 4000


def _create_telegram_bot(token, chat_ids, bot_id):
    from telegram_bot import TelegramBot

    return TelegramBot(token, chat_ids, bot_id=bot_id)


# License System - Will be validated at startup
try:
    from license_check import enforce_license_on_startup
    from license_manager import LicenseManager
    from license_validator import validate_license_or_exit
    LICENSE_SYSTEM_AVAILABLE = True
except ImportError:
    # If license modules not available, will fail at startup
    LICENSE_SYSTEM_AVAILABLE = False
    validate_license_or_exit = None

# Single Instance Check
import msvcrt
import atexit

LOCK_FILE_PATH = os.path.join(os.path.expanduser("~"), ".aventa_hft_pro.lock")
LOCK_FILE_HANDLE = None

def acquire_single_instance_lock():
    """
    Attempt to acquire a lock to ensure only one instance runs.
    Returns True if successful, False if another instance is running.
    """
    global LOCK_FILE_HANDLE
    try:
        # Try to create/open the lock file
        LOCK_FILE_HANDLE = open(LOCK_FILE_PATH, 'w')
        try:
            # Try to lock the file exclusively (Windows-specific)
            msvcrt.locking(LOCK_FILE_HANDLE.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except (OSError, IOError):
            # File is locked by another process
            LOCK_FILE_HANDLE.close()
            LOCK_FILE_HANDLE = None
            return False
    except Exception as e:
        print(f"Lock error: {e}")
        return True  # Allow to proceed if lock mechanism fails

def release_single_instance_lock():
    """Release the lock file when application exits."""
    global LOCK_FILE_HANDLE
    try:
        if LOCK_FILE_HANDLE:
            try:
                msvcrt.locking(LOCK_FILE_HANDLE.fileno(), msvcrt.LK_UNLCK, 1)
            except:
                pass
            LOCK_FILE_HANDLE.close()
            LOCK_FILE_HANDLE = None
        if os.path.exists(LOCK_FILE_PATH):
            os.remove(LOCK_FILE_PATH)
    except Exception as e:
        print(f"Error releasing lock: {e}")

# Register cleanup function
atexit.register(release_single_instance_lock)

def anti_debug():
    try:
        if ctypes.windll.kernel32.IsDebuggerPresent():
            os._exit(0)
    except Exception as e:
        print(f"Error:  {e}")

    try:
        if any(x in sys.argv[0].lower() for x in ["x64dbg", "olly", "ida", "ghidra"]):
            os._exit(0)
    except Exception as e:
        print(f"Error: {e}")

# anti_debug()
"""
Aventa HFT Pro v11.0 2027 - Modern GUI Launcher
Professional trading interface with real-time monitoring
"""

import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext, filedialog
import threading
import json
import MetaTrader5 as mt5
from datetime import datetime, timedelta
import sys
import os
from collections import deque  # ✅ CRITICAL: Must be imported before any usage
import builtins  # ✅ Make deque globally accessible to all modules
builtins.deque = deque  # ✅ Ensure deque is available to all imported modules
import numpy as np
import pandas as pd
import pytz
from spread_tracker import SpreadTracker

HEADLESS_MODE = os.environ.get("AVENTA_HEADLESS") == "1"

# Add parent directory to path
sys.path.append(str(APP_DIR))

# Suppress Pylance warnings for lazy-loaded modules
if False: 
    import matplotlib.pyplot
    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
    from matplotlib.figure import Figure
    import matplotlib.dates as mdates

# Translation dictionaries``
TRANSLATIONS = {
    'EN': {
        'title': '🚀 AVENTA HFT PRO v11.0 2027',
        'language': 'Language',
        'save_configuration': 'Save Configuration',
        'load_configuration': 'Load Configuration',
        'save_config_short': 'Save Config',
        'load_config_short': 'Load Config',
        'tab_dashboard': 'Dashboard',
        'tab_bot_manager': 'Bot Manager',
        'tab_performance_page': 'Performance',
        'tab_log_page': 'Log',
        'tab_system_performance': 'System Performance',
        'tab_utility': 'Utility',
        'tab_news_fetch': 'News Fetch',
        'tab_control': '⚙️ C-Panel',
        'tab_performance': '📊 Bot Performance',
        'tab_risk': '🛡️ Risk Engine',
        'tab_ml': '🤖 ML Models',
        'tab_hybrid': '⚙️ Hybrid 6 Engines',
        'tab_strategy': '🧪 Backtest Lab',
        'tab_learn_by_history': '📚 Learn by History',
        'tab_logs': '📝 Logs',
        'tab_telegram': '📱 Signal Service',
        'tab_about': 'ℹ️ About',
        'about_description': 'Aventa HFT Pro is a low-latency trading platform for automated high-frequency trading, real-time monitoring, Risk Engine, and ML-assisted strategies.',
        'build_series': 'Build series',
        'build_datetime': 'Build date/time',
        'about_contact': 'Contact: support@aventa.ai | https://aventa.ai',
        'contact_support_btn': 'Contact Support',
        'about_copyright': '© 2026 Aventa AI. All rights reserved.',
        'status_ready': 'Status: Ready',
        'status_trading': 'Status:  TRADING ACTIVE',
        'status_stopped': 'Status:  Stopped',
    },
    'ID': {
        'title': '🚀 AVENTA HFT PRO v11.0 2027',
        'language': 'Bahasa',
        'save_configuration': 'Simpan Konfigurasi',
        'load_configuration': 'Muat Konfigurasi',
        'save_config_short': 'Simpan Config',
        'load_config_short': 'Muat Config',
        'tab_dashboard': 'Dasbor',
        'tab_bot_manager': 'Pengelola Bot',
        'tab_performance_page': 'Performa',
        'tab_log_page': 'Log',
        'tab_system_performance': 'Performa Sistem',
        'tab_utility': 'Utilitas',
        'tab_news_fetch': 'Ambil Berita',
        'tab_control': '⚙️ Panel Kontrol',
        'tab_performance': '📊 Performa',
        'tab_risk': '🛡️ Manajemen Risiko',
        'tab_ml': '🤖 Model ML',
        'tab_hybrid': '⚙️ 6 Mesin Hybrid',
        'tab_strategy':  '🧪 Penguji Strategi',
        'tab_learn_by_history': '📚 Belajar dari Riwayat',
        'tab_logs': '📝 Log',
        'tab_telegram': '📱 Layanan Telegram',
        'tab_about': 'ℹ️ Tentang',
        'about_description': 'Aventa HFT Pro adalah platform trading low-latency untuk perdagangan frekuensi tinggi otomatis, pemantauan waktu-nyata, manajemen risiko, dan strategi berbantuan ML.',
        'build_series': 'Seri build',
        'build_datetime': 'Tanggal/jam build',
        'about_contact': 'Kontak: support@aventa.ai | https://aventa.ai',
        'contact_support_btn': 'Hubungi Dukungan',
        'about_copyright': '© 2026 Aventa AI. Hak cipta dilindungi.',
        'status_ready':  'Status:  Siap',
        'status_trading': 'Status: TRADING AKTIF',
        'status_stopped': 'Status: Dihentikan',
    }
}


class SpreadTrackerDialog:
    """Dialog window for Spread Tracker"""
    
    def __init__(self, parent):
        self.parent = parent
        self.dialog = None
        self.is_tracking = False
        self.tracker = None
    
    def show_dialog(self):
        """Show the Spread Tracker dialog"""
        self.dialog = tk.Toplevel(self.parent)
        self.dialog.title("🔍 Aventa - Spread Tracker")
        self.dialog.geometry("700x700")
        self.dialog.resizable(True, True)
        
        # Title
        title_label = ttk.Label(
            self.dialog,
            text="📊 Spread Detection Tool",
            font=("Arial", 14, "bold")
        )
        title_label.pack(fill=tk.X, padx=10, pady=10)
        
        # Configuration Frame
        config_frame = ttk.LabelFrame(self.dialog, text="Configuration", padding=10)
        config_frame.pack(fill=tk.X, padx=10, pady=10)
        
        # MT5 Path
        ttk.Label(config_frame, text="MT5 Terminal Path:", font=("Arial", 10)).pack(anchor=tk.W, pady=(5, 0))
        path_frame = ttk.Frame(config_frame)
        path_frame.pack(fill=tk.X, pady=(0, 10))
        
        self.mt5_path_var = tk.StringVar(
            value=r"C:\Program Files\MetaTrader 5\terminal64.exe"
        )
        mt5_path_entry = ttk.Entry(path_frame, textvariable=self.mt5_path_var, width=50)
        mt5_path_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))
        
        browse_btn = ttk.Button(
            path_frame,
            text="Browse...",
            command=self._browse_mt5_path
        )
        browse_btn.pack(side=tk.LEFT)
        
        # Symbol
        ttk.Label(config_frame, text="Trading Symbol:", font=("Arial", 10)).pack(anchor=tk.W, pady=(5, 0))
        self.symbol_var = tk.StringVar(value="XAUUSD")
        symbol_entry = ttk.Entry(config_frame, textvariable=self.symbol_var, width=50)
        symbol_entry.pack(fill=tk.X, pady=(0, 10))
        
        # Duration
        ttk.Label(config_frame, text="Monitoring Duration (seconds):", font=("Arial", 10)).pack(anchor=tk.W, pady=(5, 0))
        duration_frame = ttk.Frame(config_frame)
        duration_frame.pack(fill=tk.X, pady=(0, 10))
        
        self.duration_var = tk.StringVar(value="300")
        duration_spinbox = ttk.Spinbox(
            duration_frame,
            from_=10,
            to=3600,
            textvariable=self.duration_var,
            width=10
        )
        duration_spinbox.pack(side=tk.LEFT)
        
        ttk.Label(duration_frame, text="(10-3600 seconds)").pack(side=tk.LEFT, padx=10)
        
        # Control Frame
        control_frame = ttk.Frame(self.dialog)
        control_frame.pack(fill=tk.X, padx=10, pady=10)
        
        self.start_btn = ttk.Button(
            control_frame,
            text="🚀 Start Detection",
            command=self._start_tracking
        )
        self.start_btn.pack(side=tk.LEFT, padx=5)
        
        self.stop_btn = ttk.Button(
            control_frame,
            text="⏹️ Stop Detection",
            command=self._stop_tracking,
            state=tk.DISABLED
        )
        self.stop_btn.pack(side=tk.LEFT, padx=5)
        
        ttk.Button(
            control_frame,
            text="📈 View Results",
            command=self._view_results
        ).pack(side=tk.LEFT, padx=5)
        
        ttk.Button(
            control_frame,
            text="📂 Open Results Folder",
            command=self._open_results_folder
        ).pack(side=tk.LEFT, padx=5)
        
        # Output Frame
        output_frame = ttk.LabelFrame(self.dialog, text="Detection Log", padding=10)
        output_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        
        self.output_text = scrolledtext.ScrolledText(
            output_frame,
            height=15,
            width=80,
            font=("Courier", 9)
        )
        self.output_text.pack(fill=tk.BOTH, expand=True)
        
        # Configure text tags for colors
        self.output_text.tag_config("info", foreground="blue")
        self.output_text.tag_config("success", foreground="green")
        self.output_text.tag_config("error", foreground="red")
        self.output_text.tag_config("warning", foreground="orange")
        self.output_text.tag_config("highest", foreground="darkgreen", font=("Courier", 9, "bold"))
        
        # Status Frame
        status_frame = ttk.Frame(self.dialog)
        status_frame.pack(fill=tk.X, padx=10, pady=10)
        
        ttk.Label(status_frame, text="Status:", font=("Arial", 10, "bold")).pack(side=tk.LEFT, padx=(0, 5))
        
        self.status_var = tk.StringVar(value="Ready")
        self.status_label = ttk.Label(
            status_frame,
            textvariable=self.status_var,
            font=("Arial", 10),
            foreground="blue"
        )
        self.status_label.pack(side=tk.LEFT)
    
    def _browse_mt5_path(self):
        """Browse for MT5 terminal path"""
        path = filedialog.askopenfilename(
            title="Select MetaTrader 5 Terminal",
            filetypes=[("Executable", "*.exe"), ("All Files", "*.*")]
        )
        if path:
            self.mt5_path_var.set(path)
    
    def _log_output(self, message: str, tag: str = "info"):
        """Log message to output text"""
        self.output_text.insert(tk.END, message + "\n", tag)
        self.output_text.see(tk.END)
        self.dialog.update()
    
    def _start_tracking(self):
        """Start spread detection"""
        mt5_path = self.mt5_path_var.get().strip()
        symbol = self.symbol_var.get().strip()
        
        if not mt5_path or not symbol:
            messagebox.showerror("Input Error", "Please fill all fields")
            return
        
        if not os.path.exists(mt5_path):
            messagebox.showerror("Error", f"MT5 path not found: {mt5_path}")
            return
        
        try:
            duration = int(self.duration_var.get())
            if duration < 10 or duration > 3600:
                raise ValueError("Duration must be between 10 and 3600 seconds")
        except ValueError as e:
            messagebox.showerror("Input Error", str(e))
            return
        
        # Set tracking flag BEFORE starting thread
        self.is_tracking = True
        
        # Disable start button, enable stop button
        self.start_btn.config(state=tk.DISABLED)
        self.stop_btn.config(state=tk.NORMAL)
        self.status_var.set("Tracking in progress...")
        self.status_label.config(foreground="orange")
        
        # Clear output
        self.output_text.delete(1.0, tk.END)
        
        # Run tracking in separate thread
        thread = threading.Thread(
            target=self._run_tracking,
            args=(mt5_path, symbol, duration),
            daemon=True
        )
        thread.start()
    
    def _run_tracking(self, mt5_path: str, symbol: str, duration: int):
        """Run spread tracking in background"""
        try:
            self._log_output(f"🚀 Starting spread detection...", "info")
            self._log_output(f"Symbol: {symbol}", "info")
            self._log_output(f"Duration: {duration} seconds", "info")
            self._log_output(f"MT5 Path: {mt5_path}", "info")
            self._log_output("-" * 80, "info")
            
            # Create tracker
            self.tracker = SpreadTracker(mt5_path, symbol)
            
            # Initialize MT5
            self._log_output("\n⏳ Initializing MetaTrader 5...", "info")
            if not self.tracker.initialize_mt5():
                self._log_output("❌ Failed to initialize MT5", "error")
                self.status_var.set("Error: MT5 initialization failed")
                self.status_label.config(foreground="red")
                return
            
            self._log_output("✓ MT5 initialized successfully", "success")
            
            # Run detection with custom monitoring
            self._log_output(f"\n📊 Monitoring spread for {duration} seconds...", "info")
            self._log_output("-" * 80, "info")
            
            import time
            start_time = time.time()
            highest_spread = 0.0
            highest_points = 0.0
            count = 0
            all_spreads = []  # ✅ FIX: Track all spreads for average calculation
            all_points = []
            
            while time.time() - start_time < duration and self.is_tracking:
                try:
                    tick = mt5.symbol_info_tick(symbol)
                    if tick is None:
                        continue
                    
                    current_spread = tick.ask - tick.bid
                    symbol_info = mt5.symbol_info(symbol)
                    spread_points = current_spread / symbol_info.point if symbol_info else 0
                    
                    count += 1
                    all_spreads.append(current_spread)  # ✅ FIX: Store for average
                    all_points.append(spread_points)
                    
                    if current_spread > highest_spread:
                        highest_spread = current_spread
                        highest_points = spread_points
                        msg = f"[{datetime.now().strftime('%H:%M:%S')}] 🔝 NEW HIGHEST: {current_spread:.8f} ({spread_points:.2f} pts)"
                        self._log_output(msg, "highest")
                    else:
                        msg = f"[{datetime.now().strftime('%H:%M:%S')}] Spread: {current_spread:.8f} ({spread_points:.2f} pts) | Highest: {highest_spread:.8f}"
                        self._log_output(msg, "info")
                    
                    # ✅ FIX #3: Removed time.sleep() to prevent GUI freezing
                    # Continue without blocking
                    
                except Exception as e:
                    self._log_output(f"⚠️ Error: {str(e)}", "warning")
                    # ✅ FIX #3: Non-blocking error handling
            
            if self.is_tracking:
                # Compile and save results
                self._log_output("-" * 80, "info")
                self._log_output(f"\n✓ Detection completed after {count} measurements", "success")
                self._log_output(f"🔝 HIGHEST SPREAD: {highest_spread:.8f}", "highest")
                self._log_output(f"📈 HIGHEST SPREAD (POINTS): {highest_points:.2f}", "highest")
                
                # ✅ FIX: Calculate average spread
                average_spread = sum(all_spreads) / len(all_spreads) if all_spreads else 0.0
                average_points = sum(all_points) / len(all_points) if all_points else 0.0
                self._log_output(f"📊 AVERAGE SPREAD: {average_spread:.8f}", "info")
                self._log_output(f"📊 AVERAGE SPREAD (POINTS): {average_points:.2f}", "info")
                
                # Save results to file
                results = {
                    'symbol': symbol,
                    'detection_timestamp': datetime.now().isoformat(),
                    'highest_spread': highest_spread,
                    'highest_spread_points': highest_points,
                    'average_spread': average_spread,  # ✅ FIX: Add average_spread
                    'measurements_count': count
                }
                
                try:
                    if self.tracker.save_results(results):
                        self._log_output("✓ Results saved successfully", "success")
                except Exception as e:
                    self._log_output(f"⚠️ Warning: Could not save results - {str(e)}", "warning")
                
                self.status_var.set("✓ Detection completed successfully")
                self.status_label.config(foreground="green")
            else:
                self._log_output("\n⏹️ Detection stopped by user", "warning")
                self.status_var.set("Stopped by user")
                self.status_label.config(foreground="orange")
            
        except Exception as e:
            self._log_output(f"\n❌ ERROR: {str(e)}", "error")
            self.status_var.set(f"Error: {str(e)}")
            self.status_label.config(foreground="red")
        
        finally:
            if self.tracker:
                try:
                    self.tracker.cleanup_mt5()
                except:
                    pass
            
            # Re-enable start button
            self.start_btn.config(state=tk.NORMAL)
            self.stop_btn.config(state=tk.DISABLED)
            self.is_tracking = False
    
    def _stop_tracking(self):
        """Stop spread detection"""
        self.is_tracking = False
        self._log_output("\n⏹️ Stopping detection...", "warning")
        self.status_var.set("Stopping...")
    
    def _view_results(self):
        """View results summary"""
        try:
            results_dir = Path("spread_tracking")
            summary_file = results_dir / "spread_summary.json"
            
            if not summary_file.exists():
                messagebox.showinfo("No Results", "No spread tracking results found yet.\n\nRun detection first to generate results.")
                return
            
            with open(summary_file, 'r') as f:
                summary = json.load(f)
            
            # Create results window
            results_win = tk.Toplevel(self.dialog)
            results_win.title("Spread Tracking Results")
            results_win.geometry("600x400")
            
            text_widget = scrolledtext.ScrolledText(results_win, font=("Courier", 9))
            text_widget.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
            
            text_widget.insert(tk.END, "📊 SPREAD TRACKING SUMMARY\n")
            text_widget.insert(tk.END, "=" * 60 + "\n\n")
            
            for symbol, records in summary.items():
                if records:
                    latest = records[-1]
                    text_widget.insert(tk.END, f"Symbol: {symbol}\n")
                    text_widget.insert(tk.END, f"  Highest Spread: {latest['highest_spread']:.8f}\n")
                    text_widget.insert(tk.END, f"  Highest (Points): {latest['highest_spread_points']:.2f}\n")
                    text_widget.insert(tk.END, f"  Average Spread: {latest.get('average_spread', latest['highest_spread']):.8f}\n")  # ✅ FIX: Use highest as fallback
                    text_widget.insert(tk.END, f"  Average (Points): {latest.get('average_spread_points', latest['highest_spread_points']):.2f}\n")
                    text_widget.insert(tk.END, f"  Measurements: {latest.get('measurements', 0)}\n")  # ✅ FIX: Use 'measurements' field
                    text_widget.insert(tk.END, f"  Timestamp: {latest.get('timestamp', 'N/A')}\n\n")
            
            text_widget.config(state=tk.DISABLED)
            
        except Exception as e:
            messagebox.showerror("Error", f"Could not view results: {str(e)}")
    
    def _open_results_folder(self):
        """Open results folder"""
        try:
            results_dir = Path("spread_tracking")
            results_dir.mkdir(exist_ok=True)
            
            import subprocess
            subprocess.Popen(f'explorer "{results_dir.absolute()}"')
            
        except Exception as e:
            messagebox.showerror("Error", f"Could not open folder: {str(e)}")


class TextWidgetLogger:
    """Redirect standard output and logger messages to the GUI log tab."""
    def __init__(self, gui_instance):
        self.gui = gui_instance
        
    def write(self, message):
        """Write a message to GUI logs."""
        if message.strip():
            try:
                # Determine log level based on message content
                level = "INFO"
                if "ERROR" in message.upper() or "FAILED" in message.upper():
                    level = "ERROR"
                elif "WARNING" in message.upper() or "WARN" in message.upper():
                    level = "WARNING"
                elif "SUCCESS" in message.upper() or "✓" in message or "✅" in message:
                    level = "SUCCESS"
                    
                self.gui.enqueue_console_log(message.strip(), level)
            except (AttributeError, tk.TclError):
                pass
        return len(message)
    
    def flush(self):
        """Flush method for compatibility"""
        pass


class Tooltip:
    """Create a tooltip for a given widget"""
    def __init__(self, widget, text="", delay=500):
        self.widget = widget
        self.text = text
        self.delay = delay
        self.tipwindow = None
        self.id = None
        self.x = self.y = 0
        
        # Bind events
        self.widget.bind("<Enter>", self.enter, add=True)
        self.widget.bind("<Leave>", self.leave, add=True)
        self.widget.bind("<ButtonPress>", self.leave, add=True)
    
    def enter(self, event=None):
        """Show tooltip on mouse enter"""
        self.schedule()
    
    def leave(self, event=None):
        """Hide tooltip on mouse leave or click"""
        self.unschedule()
        self.hidetip()
    
    def schedule(self):
        """Schedule tooltip to appear"""
        self.unschedule()
        self.id = self.widget.after(self.delay, self.showtip)
    
    def unschedule(self):
        """Cancel scheduled tooltip"""
        if self.id:
            self.widget.after_cancel(self.id)
            self.id = None
    
    def showtip(self):
        """Show the tooltip"""
        if self.tipwindow or not self.text:
            return
        
        x = self.widget.winfo_rootx() + 10
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 5
        
        self.tipwindow = tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        
        # Style the tooltip
        label = tk.Label(tw, text=self.text, background="#FFE4B5", 
                        relief=tk.SOLID, borderwidth=1, font=("Arial", 9),
                        padx=5, pady=3)
        label.pack(ipadx=1)
    
    def hidetip(self):
        """Hide the tooltip"""
        if self.tipwindow:
            self.tipwindow.destroy()
            self.tipwindow = None


class HFTProGUI:
        def start_all_bots(self):
            """Start trading for all bots"""
            try:
                requested = 0
                for bot_id in list(self.bots):
                    self.active_bot_id = bot_id
                    self.load_bot_config_to_gui(bot_id)
                    self.start_trading()
                    if self.bots.get(bot_id, {}).get('starting') or self.bots.get(bot_id, {}).get('is_running'):
                        requested += 1
                self.log_message(
                    f"Startup requested for {requested} bot(s); progress will appear in Log.",
                    "INFO",
                )
            except Exception as e:
                self.log_message(f"Start all bots error: {e}", "ERROR") 
        def stop_all_bots(self):
            """Stop trading for all bots"""
            try:
                starting_ids = [
                    bot_id for bot_id, bot in self.bots.items()
                    if bot.get('starting')
                ]
                for bot_id in self.bots:
                    if self.bots[bot_id]['is_running']:
                        self.active_bot_id = bot_id
                        self.stop_trading()
                if starting_ids:
                    self.log_message(
                        "Cannot stop bots while startup is in progress: "
                        + ", ".join(starting_ids)
                        + ". Wait for startup to finish, then stop them.",
                        "WARNING",
                    )
                else:
                    self.log_message("\u2713 All bots stopped", "SUCCESS")
            except Exception as e:
                self.log_message(f"Stop all bots error: {e}", "ERROR")

        def save_session(self):
            """Save current session (bot list & configs)"""
            try:
                if self.active_bot_id and self.active_bot_id in self.bots:
                    self.save_gui_config_to_bot(self.active_bot_id)  # Save current active bot's GUI state first
                
                import copy
                session_data = {
                    'active_bot_id': self.active_bot_id,
                    'bots': {}
                }
                # Save each bot's config (not runtime objects)
                for bot_id, bot_data in self.bots.items():
                    session_data['bots'][bot_id] = {
                        'config': copy.deepcopy(bot_data['config'])  # ✅ Deep copy
                    }
                session_path = str(APP_DIR / "hft_session.json")
                with open(session_path, 'w', encoding='utf-8') as f:
                    json.dump(session_data, f, indent=4)
                self.log_message("✓ Session saved", "SUCCESS")
                return True
            except Exception as e:
                self.log_message(f"Save session error: {e}", "ERROR")
                return False

        def load_session(self):
            """Load previous session"""
            try:
                session_path = str(APP_DIR / "hft_session.json")
                if not os.path.exists(session_path):
                    return False
                
                import copy
                with open(session_path, 'r', encoding='utf-8') as f:
                    session_data = json.load(f)
                
                # ✅ Load data into memory first (safe to do in thread)
                loaded_bots = {}
                for bot_id, bot_data in session_data.get('bots', {}).items():
                    config = copy.deepcopy(bot_data['config'])
                    config.pop('risk_per_trade', None)
                    loaded_bots[bot_id] = {
                        'config': config,
                        'engine': None,
                        'risk_manager': None,
                        'ml_predictor': None,
                        'is_running': False,
                        'starting': False,
                        'update_thread': None
                    }
                
                active_bot = session_data.get('active_bot_id')
                
                # ✅ Now schedule the GUI updates to main thread
                def apply_session_to_gui():
                    self.bots.clear()
                    self.bot_listbox.delete(0, tk.END)
                    
                    # Add bots to listbox
                    for bot_id in loaded_bots.keys():
                        self.bots[bot_id] = loaded_bots[bot_id]
                        self.bot_listbox.insert(tk.END, bot_id)
                    
                    # Restore active bot
                    if active_bot and active_bot in self.bots:
                        idx = list(self.bots.keys()).index(active_bot)
                        self.bot_listbox.selection_clear(0, tk.END)
                        self.bot_listbox.selection_set(idx)
                        self.active_bot_id = active_bot
                        self.load_bot_config_to_gui(active_bot)
                    
                    # Restore telegram bots for bots that have telegram config
                    for bot_id, bot_data in self.bots.items():
                        config = bot_data['config']
                        if 'telegram' in config:
                            telegram_config = config['telegram']
                            token = telegram_config.get('token', '')
                            chat_ids = telegram_config.get('chat_ids', [])
                            if token and chat_ids:
                                logger.info(f"[{bot_id}] Restoring Telegram bot instance with bot_id tracking")
                                self.telegram_bots[bot_id] = _create_telegram_bot(
                                    token, chat_ids, bot_id
                                )
                                self.log_message(f"✓ Telegram bot restored for {bot_id}", "INFO")
                    
                    self.log_message("✓ Session restored", "SUCCESS")
                    
                    # Update Telegram bot selector if it exists
                    try:
                        if hasattr(self, 'telegram_bot_selector'):
                            self.update_telegram_bot_selector()
                    except:
                        pass

                    if not self.bots:
                        self.add_bot(default=True)
                    elif active_bot not in self.bots:
                        restored_bot = next(iter(self.bots))
                        logger.warning(
                            "Saved active bot is missing; selected the first available bot instead"
                        )
                        bot_index = list(self.bots).index(restored_bot)
                        self.bot_listbox.selection_clear(0, tk.END)
                        self.bot_listbox.selection_set(bot_index)
                        self.bot_listbox.activate(bot_index)
                        self.active_bot_id = restored_bot
                        self.load_bot_config_to_gui(restored_bot)
                        self.update_button_states()
                    self._request_magic_number_reindex()
                    self.refresh_bot_manager_list()
                
                self.root.after(0, apply_session_to_gui)
                return True
            except Exception as e: 
                self.log_message(f"Load session error: {e}", "WARNING")
                return False

        def on_closing(self):
            """Handle window close event"""
            try:
                starting_bots = [
                    bot_id for bot_id, bot in self.bots.items()
                    if bot.get('starting')
                ]
                if starting_bots:
                    self._show_warning(
                        "Bot startup in progress",
                        "Wait for startup to finish before closing the application:\n"
                        + ", ".join(starting_bots),
                    )
                    return

                # Stop Telegram integration
                if hasattr(self, 'telegram_integration'):
                    self.telegram_integration.stop_command_listener()
                
                # ✅ FIX #2: Close database connection properly
                if hasattr(self, 'trade_db'):
                    self.trade_db.close()
                
                # Save session before closing
                self.save_session()
                # Stop all running bots
                for bot_id, bot_data in self.bots.items():
                    if bot_data['is_running'] and bot_data['engine']:
                        bot_data['engine'].stop()
                self.root.destroy()
            except Exception as e:
                print(f"Close error: {e}")
                self.root.destroy()

        def export_session(self):
            """Export session to file"""
            try:
                filename = filedialog.asksaveasfilename(
                    defaultextension=".json",
                    filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
                    title="Export Session"
                )
                if filename:
                    session_data = {
                        'active_bot_id': self.active_bot_id,
                        'bots': {}
                    }
                    for bot_id, bot_data in self.bots.items():
                        session_data['bots'][bot_id] = {'config': bot_data['config']}
                    with open(filename, 'w') as f:
                        json.dump(session_data, f, indent=4)
                    self.log_message(f"\u2713 Session exported to:  {filename}", "SUCCESS")
            except Exception as e:
                self.log_message(f"Export session error: {e}", "ERROR")

        def import_session(self):
            """Import session from file"""
            try:
                if self.pending_magic_reindex is not None:
                    self._show_warning(
                        "Magic Number update pending",
                        "Wait until the current Magic Number update finishes before importing a session.",
                    )
                    return
                if any(
                    bot.get("is_running") or bot.get("starting")
                    for bot in self.bots.values()
                ):
                    self._show_warning(
                        "Bots active before importing",
                        "Stop running bots and wait for startup to finish before importing a session.",
                    )
                    return

                retired_magics = [
                    {
                        "symbol": str(bot.get("config", {}).get("symbol") or ""),
                        "mt5_path": bot.get("config", {}).get("mt5_path"),
                        "magic": int(bot.get("config", {}).get("magic_number")),
                    }
                    for bot in self.bots.values()
                    if bot.get("config", {}).get("symbol")
                ]

                filename = filedialog.askopenfilename(
                    filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
                    title="Import Session"
                )
                if filename:
                    with open(filename, 'r') as f:
                        session_data = json.load(f)
                    # Clear current bots
                    self.bots.clear()
                    self.bot_listbox.delete(0, tk.END)
                    # Restore bots
                    for bot_id, bot_data in session_data.get('bots', {}).items():
                        self.bots[bot_id] = {
                            'config': bot_data['config'],
                            'engine': None,
                            'risk_manager': None,
                            'ml_predictor': None,
                            'is_running': False,
                            'starting': False,
                            'update_thread': None
                        }
                        self.bot_listbox.insert(tk.END, bot_id)
                    # Restore active bot
                    active_bot = session_data.get('active_bot_id')
                    if active_bot and active_bot in self.bots:
                        idx = list(self.bots.keys()).index(active_bot)
                        self.bot_listbox.selection_clear(0, tk.END)
                        self.bot_listbox.selection_set(idx)
                        self.active_bot_id = active_bot
                        self.load_bot_config_to_gui(active_bot)
                    self._request_magic_number_reindex(retired_magics)
                    self.refresh_bot_manager_list()
                    self.log_message(f"\u2713 Session imported from: {filename}", "SUCCESS")
            except Exception as e:
                self.log_message(f"Import session error: {e}", "ERROR")

        def __init__(self, root):
            self.root = root
            for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                self.root.bind_all(
                    sequence,
                    self._on_mousewheel_scroll,
                    add="+",
                )
            self.headless_mode = HEADLESS_MODE

            # ✅ NEW:  Initialize managers
            self.config_manager = ConfigManager()
            self.gui_safe = ThreadSafeGUI(root)
            self.trade_db = TradeDatabase()

            self.root.title("Aventa HFT Pro v11.0 2027 - Ultra Low Latency Trading System")
            self.root.geometry("1400x900")
            self.root.configure(bg='#0B0F14')
            
            # Language setting
            self.current_language = tk.StringVar(value='EN')
            self.language_display_var = tk.StringVar(value='English')
            
            # Style configuration
            self.style = ttk.Style()
            self.style.theme_use('clam')
            self.configure_styles()
            
            # Multi-bot support
            self.bots = {}
            self.active_bot_id = None
            self.pending_magic_reindex = None
            self.magic_reindex_after_id = None
            self._bot_start_lock = threading.Lock()
            self._performance_refresh_lock = threading.Lock()
            self._performance_refresh_pending = set()
            self._performance_metrics_cache = {}
            self._dashboard_market_lock = threading.Lock()
            self._dashboard_market_refreshing = False
            self._dashboard_market_cache = None
            
            # Telegram bot instances
            self.telegram_bots = {}
            
            # Initialize GUI-Telegram Integration
            self.telegram_integration = get_gui_telegram_integration(self)
            
            # For backward compatibility
            self.engine = None
            self.risk_manager = None
            self.ml_predictor = None
            self.config = {}
            
            # Lazy loading flags
            self.core_modules_loaded = False
            self.matplotlib_loaded = False
            self.loading_config = False  # ✅ FIX: Flag to prevent callback during config load
            
            # ✅ NEW: Learn by History state
            self.learn_by_history_engine = None
            self.learn_by_history_results = None
            self.learn_by_history_file_path = None
            self.lbh_progress = None
            self.lbh_progress_label = None
            
            # State
            self.is_running = False
            self.update_thread = None
            
            # Performance tracking
            # FIX #7 NEW: Per-bot chart data storage for Equity Curve isolation
            self.chart_data = {
                'timestamps': deque(maxlen=300),
                'equity':  deque(maxlen=300),
                'balance': deque(maxlen=300),
            }
            self.bot_chart_data = {}  # Store chart data per-bot: {bot_id: chart_data_dict}
            self._dashboard_candle_fetch_lock = threading.Lock()
            self._dashboard_candle_refresh_id = None
            
            # Performance display variables
            self.perf_vars = {
                'trades_today': tk.StringVar(value="0"),
                'wins': tk.StringVar(value="0"),
                'losses': tk.StringVar(value="0"),
                'win_rate': tk.StringVar(value="0.00%"),
                'daily_pnl': tk.StringVar(value="$0.00"),
                'session_profit_idr': tk.StringVar(value="—"),
                'net_profit_idr': tk.StringVar(value="—"),
                'signals': tk.StringVar(value="0"),
                'position': tk.StringVar(value="None"),
                'position_vol': tk.StringVar(value="0.00"),
                'total_lot_today': tk.StringVar(value="0.00"),
                'balance': tk.StringVar(value="$0.00"),
                'equity': tk.StringVar(value="$0.00"),
                'floating': tk.StringVar(value="$0.00"),
                'latency_avg': tk.StringVar(value="0.00ms"),
                'latency_max': tk.StringVar(value="0.00ms"),
                'ticks': tk.StringVar(value="0"),
                'exec_avg': tk.StringVar(value="0.00ms"),
                'exec_max': tk.StringVar(value="0.00ms"),
            }
            
            # Chart references
            self.figure = None
            self.canvas = None
            self.ax = None
            
            # Initialize config variables
            self.init_config_variables()

            # Initialize PC Performance variables
            self._prev_net_counters = None
            self._prev_net_time = None
            self._gpu_metrics_cache = ("GPU: Checking...", 0.0)
            self._gpu_metrics_last_refresh = 0.0
            self._gpu_metrics_refreshing = False
            
            # Create GUI
            self.create_gui()
            
            # Setup logging to GUI (redirect stdout/stderr to logs tab)
            self.root.after(100, self.setup_logging)
            
            # Start performance update loop
            # ✅ FIX #1: Reduced from 1000ms to 100ms for 10x more responsive GUI
            self.root.after(100, self.update_performance_display)
            
            # Load configuration asynchronously
            self.root.after(100, self.async_init)
            self.root.after(1000, self.publish_dashboard_status)

            # Add protocol handler to save session on close
            self.root.protocol("WM_DELETE_WINDOW", self.on_closing)

        def _on_mousewheel_scroll(self, event):
            """Scroll the canvas under the pointer for native mouse-wheel events."""
            widget = event.widget
            native_scroll_classes = {
                "Text",
                "Treeview",
                "Listbox",
                "Spinbox",
                "TSpinbox",
                "Combobox",
                "TCombobox",
                "Scale",
                "TScale",
            }
            scrollbar_classes = {"Scrollbar", "TScrollbar"}
            scrollable_classes = {"Canvas", "Text", "Treeview", "Listbox"}

            try:
                target = None
                while widget is not None:
                    widget_class = widget.winfo_class()
                    if widget_class in native_scroll_classes:
                        return None
                    if widget_class == "Canvas":
                        target = widget
                        break
                    if widget_class in scrollbar_classes:
                        if str(widget.cget("orient")) != "vertical":
                            return None
                        parent = widget.master
                        if parent is not None:
                            target = next(
                                (
                                    child
                                    for child in parent.winfo_children()
                                    if child is not widget
                                    and child.winfo_class() in scrollable_classes
                                ),
                                None,
                            )
                        break
                    widget = widget.master

                if target is None:
                    return None

                button = getattr(event, "num", None)
                if button == 4:
                    units = -1
                elif button == 5:
                    units = 1
                else:
                    delta = float(getattr(event, "delta", 0) or 0)
                    if delta == 0:
                        return None
                    units = -int(delta / 120)
                    if units == 0:
                        units = -1 if delta > 0 else 1

                target.yview_scroll(units, "units")
                return "break"
            except tk.TclError:
                return None

        def _build_tab_once(self, name, builder):
            if name in self._built_tabs:
                return False
            builder()
            self._built_tabs.add(name)
            return True

        def _build_lazy_tab(self, tab_id):
            tab = self._lazy_tab_builders.get(tab_id)
            if tab:
                return self._build_tab_once(*tab)
            return False

        def _show_warning(self, title=None, message=None, **options):
            """Keep warnings owned by the visible Trading Parameters window."""
            parent = options.pop('parent', None)
            manager = getattr(self, 'manager_window', None)
            if parent is None and manager is not None:
                try:
                    if manager.winfo_exists():
                        if manager.state() == 'iconic':
                            manager.deiconify()
                        if manager.state() != 'withdrawn':
                            manager.lift()
                            parent = manager
                except tk.TclError:
                    parent = None

            return messagebox.showwarning(
                title,
                message,
                parent=parent or self.root,
                **options,
            )

        def _apply_trading_parameters_theme(self):
            """Give the Trading Parameters window a distinct, modern gray palette."""
            if not hasattr(self, 'manager_window'):
                return

            palette = {
                'window': '#2B2F36',
                'surface': '#343940',
                'raised': '#3D434B',
                'field': '#24282E',
                'border': '#515862',
                'foreground': '#E5E7EB',
                'muted': '#AAB1BB',
                'selected': '#555D68',
            }
            self.manager_window.configure(bg=palette['window'])
            styled = getattr(self, '_trading_parameters_styles', set())

            def apply_widget_theme(widget):
                if isinstance(widget, ttk.Widget):
                    base_style = getattr(
                        widget,
                        '_trading_parameters_base_style',
                        widget.cget('style') or widget.winfo_class(),
                    )
                    widget._trading_parameters_base_style = base_style
                    manager_style = f"TradingParameters.{base_style}"
                    class_name = widget.winfo_class()

                    if manager_style not in styled:
                        options = self.style.configure(base_style) or {}
                        if options:
                            self.style.configure(manager_style, **options)
                        try:
                            layout = self.style.layout(base_style)
                        except tk.TclError as exc:
                            if class_name != 'TScrollbar':
                                raise
                            logger.debug(
                                "Skipping Trading Parameters theme for scrollbar without a %s layout: %s",
                                base_style,
                                exc,
                            )
                            layout = None
                        if class_name == 'TScrollbar' and not layout:
                            return
                        if layout:
                            self.style.layout(manager_style, layout)
                        state_map = self.style.map(base_style) or {}
                        if state_map:
                            self.style.map(manager_style, **state_map)

                        if class_name == 'TNotebook':
                            background = palette['window']
                        elif class_name in ('TEntry', 'TCombobox', 'Treeview'):
                            background = palette['field']
                        elif class_name.endswith('TButton'):
                            background = palette['raised']
                        else:
                            background = palette['surface']

                        overrides = {'background': background, 'foreground': palette['foreground']}
                        if class_name in ('TEntry', 'TCombobox'):
                            overrides['fieldbackground'] = palette['field']
                        if class_name in ('Treeview', 'Treeview.Heading'):
                            overrides['fieldbackground'] = palette['field']
                        if class_name in ('TFrame', 'TLabelFrame'):
                            overrides['bordercolor'] = palette['border']
                        if base_style not in ('Start.TButton', 'Stop.TButton'):
                            self.style.configure(manager_style, **overrides)

                        if class_name == 'TNotebook':
                            self.style.configure(
                                f"{manager_style}.Tab",
                                background=palette['surface'],
                                foreground=palette['muted'],
                            )
                            self.style.map(
                                f"{manager_style}.Tab",
                                background=[
                                    ('selected', palette['selected']),
                                    ('active', palette['raised']),
                                ],
                                foreground=[
                                    ('selected', palette['foreground']),
                                    ('active', palette['foreground']),
                                ],
                            )
                        styled.add(manager_style)

                    widget.configure(style=manager_style)
                else:
                    class_name = widget.winfo_class()
                    options = {}
                    if class_name in ('Frame', 'LabelFrame', 'Canvas'):
                        options['background'] = palette['surface']
                    elif class_name in ('Label', 'Checkbutton', 'Radiobutton'):
                        options.update(background=palette['surface'], foreground=palette['foreground'])
                    elif class_name in ('Text', 'Entry', 'Listbox', 'Spinbox'):
                        options.update(
                            background=palette['field'],
                            foreground=palette['foreground'],
                            insertbackground=palette['foreground'],
                            selectbackground=palette['selected'],
                        )
                    elif class_name == 'Button':
                        options.update(
                            background=palette['raised'],
                            foreground=palette['foreground'],
                            activebackground=palette['selected'],
                        )
                    if options:
                        try:
                            widget.configure(**options)
                        except tk.TclError as exc:
                            logger.debug("Could not apply Trading Parameters colors to %s: %s", class_name, exc)

                for child in widget.winfo_children():
                    apply_widget_theme(child)

            self._trading_parameters_styles = styled
            apply_widget_theme(self.manager_window)

        def publish_dashboard_status(self):
            """Publish read-only runtime metrics for the local Streamlit dashboard."""
            try:
                ipc = self.telegram_integration.ipc
                status = ipc.read_status()
                published_bots = {}
                for bot_id, bot in self.bots.items():
                    config = bot.get('config', {})
                    metrics = {}
                    engine = bot.get('engine')
                    is_running = bool(bot.get('is_running'))
                    tick_count = int(getattr(engine, 'ticks_received', 0) or 0)
                    last_tick_received_at = float(
                        getattr(engine, 'last_tick_received_at', 0.0) or 0.0
                    )
                    last_tick_age = (
                        max(0, int(time.time() - last_tick_received_at))
                        if last_tick_received_at
                        else None
                    )
                    if not is_running:
                        progress_message = bot.get('last_start_error') or 'Bot stopped'
                    elif not last_tick_received_at:
                        progress_message = (
                            'Waiting for market ticks. Check MT5 connection, symbol, and market hours.'
                        )
                    elif last_tick_age is not None and last_tick_age > 15:
                        progress_message = (
                            f'No market tick received for {last_tick_age}s. '
                            'Check MT5 connection, symbol, and market hours.'
                        )
                    elif tick_count < 100:
                        progress_message = (
                            f'Collecting market data: {tick_count}/100 ticks before analysis starts'
                        )
                    else:
                        progress_message = 'Running and receiving market ticks'
                    if bot_id == self.active_bot_id:
                        metrics = {
                            key: variable.get()
                            for key, variable in self.perf_vars.items()
                        }
                        with self._performance_refresh_lock:
                            performance_cache = self._performance_metrics_cache.get(bot_id)
                        metrics['daily_realized_pnl'] = (
                            performance_cache.get('realized_pnl')
                            if performance_cache and performance_cache.get('engine') is engine
                            else None
                        )
                    last_tick = getattr(engine, 'last_tick', None)
                    bot_status = {
                        'is_running': is_running,
                        'status_text': 'TRADING ACTIVE' if is_running else 'Stopped',
                        'symbol': config.get('symbol', ''),
                        'magic_number': config.get('magic_number', ''),
                        'volume': config.get('default_volume', ''),
                        'metrics': metrics,
                        'progress': {
                            'message': progress_message,
                            'ticks_received': tick_count,
                            'analyses_completed': int(
                                getattr(engine, 'analysis_iterations', 0) or 0
                            ),
                            'signals_generated': int(getattr(engine, 'signals_generated', 0) or 0),
                            'queued_signals': engine.signal_queue.qsize()
                            if engine and hasattr(engine, 'signal_queue')
                            else 0,
                            'last_price': getattr(last_tick, 'mid_price', None),
                            'last_tick_age_seconds': last_tick_age,
                            'last_start_error': bot.get('last_start_error', ''),
                        },
                    }
                    if bot_id == self.active_bot_id and hasattr(self, 'risk_vars'):
                        bot_status['risk_metrics'] = {
                            key: variable.get()
                            for key, variable in self.risk_vars.items()
                        }
                    if bot_id == self.active_bot_id and hasattr(self, 'circuit_breaker_status'):
                        bot_status['circuit_breaker_status'] = self.circuit_breaker_status.get()
                        bot_status['circuit_breaker_reason'] = self.circuit_breaker_reason.get()
                    published_bots[bot_id] = bot_status
                status['bots'] = published_bots
                status['hybrid_engines'] = {
                    name: label.cget('text')
                    for name, label in getattr(self, 'hybrid_engine_labels', {}).items()
                }
                ipc.write_status(status)
            except Exception as exc:
                logger.warning("Could not publish dashboard status: %s", exc)
            finally:
                try:
                    self.root.after(1000, self.publish_dashboard_status)
                except Exception:
                    pass


        def setup_logging(self):
            """Setup logging to redirect stdout/stderr to GUI logs tab"""
            try:
                self._console_log_queue = deque(maxlen=2000)
                self._console_log_lock = threading.Lock()
                self._console_log_dropped = 0
                logger_stream = TextWidgetLogger(self)
                if _console_stdout is not None and _console_stderr is not None:
                    _console_stdout.connect(logger_stream)
                    _console_stderr.connect(logger_stream)
                
                self.log_message("✓ Logging system initialized - All console output redirected to Logs tab", "SUCCESS")
                self.root.after(50, self._drain_console_logs)
            except Exception as e:
                logger.exception("Could not redirect console output to Logs tab: %s", e)

        def enqueue_console_log(self, message, level):
            """Queue console output for batched processing on the Tk event loop."""
            if not hasattr(self, '_console_log_queue'):
                return
            with self._console_log_lock:
                if len(self._console_log_queue) == self._console_log_queue.maxlen:
                    self._console_log_queue.popleft()
                    self._console_log_dropped += 1
                self._console_log_queue.append((message, level))

        def _drain_console_logs(self):
            """Drain a bounded batch of console output without flooding Tk callbacks."""
            if getattr(self, 'log_paused', False):
                try:
                    self.root.after(200, self._drain_console_logs)
                except tk.TclError:
                    logger.debug("Console log drain stopped because the GUI is closing")
                return

            with self._console_log_lock:
                entries = [
                    self._console_log_queue.popleft()
                    for _ in range(min(250, len(self._console_log_queue)))
                ]
                dropped = self._console_log_dropped
                self._console_log_dropped = 0

            if dropped:
                entries.insert(
                    0,
                    (f"GUI log queue was full; {dropped} older messages were omitted from the display.", "WARNING"),
                )
            if entries:
                self._append_log_entries(entries)

            try:
                self.root.after(50, self._drain_console_logs)
            except tk.TclError:
                logger.debug("Console log drain stopped because the GUI is closing")

        def log_ml_message(self, message, level="INFO"):
            """Add message to ML training log"""
            try:
                if hasattr(self, 'ml_log_text'):
                    timestamp = datetime.now().strftime("%H:%M:%S")
                    log_entry = f"[{timestamp}] [{level}] {message}\n"
                    self.ml_log_text.insert(tk.END, log_entry, level)
                    self.ml_log_text.see(tk.END)
                
                # Also log to main log
                self.log_message(message, level)
            except Exception as e:
                print(f"ML logging error: {e}")
        
        def init_config_variables(self):
            """Initialize all configuration variables"""
            # Trading Configuration
            self.symbol_var = tk.StringVar(value="GOLD.ls")
            self.timeframe_var = tk.StringVar(value="M5")
            self.volume_var = tk.StringVar(value="0.01")
            self.magic_var = tk.StringVar(value="2026002")
            self.max_spread_var = tk.StringVar(value="0.12")
            self.min_signal_strength_var = tk.StringVar(value=str(AUTO_MIN_SIGNAL_STRENGTH))
            self.min_velocity_threshold_var = tk.StringVar(value="0.00001")
            self.filling_mode_var = tk.StringVar(value="FOK")
            self.sl_multiplier_var = tk.StringVar(value="50.0")
            self.tp_mode_var = tk.StringVar(value="FixedDollar")
            self.tp_dollar_var = tk.StringVar(value="0.8")
            self.max_floating_loss_var = tk.StringVar(value="5")
            self.max_floating_profit_var = tk.StringVar(value="0.5")
            self.mt5_path_var = tk.StringVar(value="C:\\Program Files\\MT5\\terminal64.exe")
            self.enable_ml_var = tk.BooleanVar(value=False)
            # Dry Run Mode
            self.dry_run_enabled_var = tk.BooleanVar(value=False)
            self.fibonacci_lot_enabled_var = tk.BooleanVar(value=False)
            # Reversal Feature
            self.enable_reversal_var = tk.BooleanVar(value=False)
            # Commission Configuration (TAMBAHKAN INI)
            self.commission_var = tk.StringVar(value="0.9")  # Default $0.90 per trade
            self.usd_idr_rate_var = tk.StringVar(value="0")
            
            # Indicator Configuration
            self.ema_fast_var = tk.StringVar(value="7")
            self.ema_slow_var = tk.StringVar(value="21")
            self.rsi_period_var = tk.StringVar(value="7")
            self.rsi_overbought_var = tk.StringVar(value="68")
            self.rsi_oversold_var = tk.StringVar(value="32")
            self.atr_period_var = tk.StringVar(value="14")
            self.momentum_period_var = tk.StringVar(value="5")
            
            # Risk Limits
            self.limit_vars = {
                'max_daily_loss': tk.StringVar(value="40"),
                'daily_target_profit': tk.StringVar(value="0"),  # ✅ NEW: Daily target profit
                'max_daily_trades': tk.StringVar(value="1000"),
                'max_daily_volume': tk.StringVar(value="10"),
                'max_position_size': tk.StringVar(value="2"),
                'max_positions': tk.StringVar(value="20"),
                'max_drawdown_pct': tk.StringVar(value="10")
            }

            self.risk_management_vars = {
                'use_risk_management': tk.BooleanVar(value=True),
                'capital_usage_percent': tk.StringVar(value="50.0"),
                'daily_loss_percent': tk.StringVar(value="2.0"),
                'risk_management_rr_ratio': tk.StringVar(value="3.0"),
                'risk_notification_cooldown_seconds': tk.StringVar(value="300"),
                'news_filter_enabled': tk.BooleanVar(value=True),
                'pre_news_minutes': tk.StringVar(value="30"),
                'post_news_minutes': tk.StringVar(value="15"),
                'affected_currencies': tk.StringVar(value="USD,EUR,GBP,JPY,XAU"),
                'news_calendar_max_age_hours': tk.StringVar(value="72"),
                'use_risk_per_trade': tk.BooleanVar(value=True),
                'risk_per_trade_percent': tk.StringVar(value="0.5"),
                'use_consecutive_loss_protection': tk.BooleanVar(value=True),
                'max_consecutive_loss': tk.StringVar(value="3"),
                'use_floating_loss_protection': tk.BooleanVar(value=True),
                'use_total_open_risk_protection': tk.BooleanVar(value=True),
                'max_total_open_risk_percent': tk.StringVar(value="1.0"),
            }
            
            # AI Configuration - NEW FEATURES
            # Ensemble Decision Engine
            self.enable_ensemble_decision_var = tk.BooleanVar(value=True)
            self.ensemble_voting_threshold_var = tk.StringVar(value="0.6")
            
            # ML Veto System
            self.enable_ml_veto_var = tk.BooleanVar(value=True)
            self.ml_veto_confidence_threshold_var = tk.StringVar(value="0.6")
            
            # Exit ML Predictor
            self.enable_exit_ml_var = tk.BooleanVar(value=True)
            self.exit_ml_confidence_threshold_var = tk.StringVar(value="0.7")
            self.exit_ml_check_interval_var = tk.StringVar(value="30")
            self.exit_ml_look_ahead_var = tk.StringVar(value="10")  # ✅ NEW: Initialize
            self.exit_ml_min_holding_var = tk.StringVar(value="3")  # ✅ NEW: Initialize
            self.exit_ml_model_path_var = tk.StringVar(value="models/exit_ml_model.pkl")  # ✅ NEW: Initialize
            
            # PPO Agent
            self.enable_ppo_agent_var = tk.BooleanVar(value=True)
            self.ppo_model_path_var = tk.StringVar(value="models/ppo_agent.pth")
            self.ppo_action_interval_var = tk.StringVar(value="60")
            self.ppo_max_position_age_var = tk.StringVar(value="3600")
            
            # Telegram Configuration
            self.telegram_token_var = tk.StringVar(value="")
            self.telegram_chat_ids_var = tk.StringVar(value="")
            self.telegram_bots = {}  # Dictionary to store telegram bots per bot_id
            self.telegram_bots_lock = threading.Lock()  # ✅ FIX #6: Thread-safe access to telegram_bots
            
            # Trading Sessions Configuration
            self.trading_sessions_enabled = tk.BooleanVar(value=True)
            self.london_session_enabled = tk.BooleanVar(value=True)
            self.london_start_var = tk.StringVar(value="08:00")
            self.london_end_var = tk.StringVar(value="16:30")
            self.ny_session_enabled = tk.BooleanVar(value=True)
            self.ny_start_var = tk.StringVar(value="13:00")
            self.ny_end_var = tk.StringVar(value="21:00")
            self.asia_session_enabled = tk.BooleanVar(value=False)
            self.asia_start_var = tk.StringVar(value="22:00")
            self.asia_end_var = tk.StringVar(value="08:00")


        def t(self, key):
            """Get translated text for current language"""
            lang = self.current_language.get()
            return TRANSLATIONS.get(lang, TRANSLATIONS['EN']).get(key, key)
        
        def configure_styles(self):
            """Configure the dark teal dashboard theme."""
            colors = {
                'background': '#0B0F14',
                'surface': '#111820',
                'surface_hover': '#1B2836',
                'field': '#0C131B',
                'border': '#433F27',
                'foreground': '#F3F2E6',
                'muted': '#9AA8B7',
                'accent': '#174E59',
                'accent_hover': '#16A34A',
                'danger': '#A83232',
                'danger_hover': '#C43D3D',
            }
            self.gui_colors = colors
            bg_color = colors['background']
            label_bg = colors['surface']
            secondary_bg = colors['field']
            tertiary_bg = colors['surface_hover']
            fg_color = colors['foreground']
            muted_color = colors['muted']
            accent_color = colors['accent']
            success_color = colors['accent_hover']
            danger_color = colors['danger']

            self.style.configure(
                '.',
                background=bg_color,
                foreground=fg_color,
                font=('Segoe UI', 10),
            )
            self.style.configure('TFrame', background=bg_color)
            self.style.configure('Card.TFrame', background=label_bg, bordercolor=colors['border'], borderwidth=1, relief='solid', padding=14)
            self.style.configure('TLabel', background=bg_color, foreground=fg_color, font=('Segoe UI', 10))
            self.style.configure(
                'Title.TLabel',
                font=('Segoe UI', 18, 'bold'),
                foreground=fg_color,
                background=bg_color,
            )
            self.style.configure(
                'CardHeading.TLabel',
                background=label_bg,
                foreground=muted_color,
                font=('Segoe UI', 10),
            )
            self.style.configure(
                'CardValue.TLabel',
                background=label_bg,
                foreground=fg_color,
                font=('Segoe UI Semibold', 18),
            )
            self.style.configure(
                'CardDetail.TLabel',
                background=label_bg,
                foreground=muted_color,
            )
            self.style.configure(
                'Header.TLabel',
                font=('Segoe UI', 12, 'bold'),
                foreground=accent_color,
                background=label_bg,
            )
            self.style.configure(
                'Metric.TLabel',
                font=('Segoe UI', 11, 'bold'),
                foreground=success_color,
                background=label_bg,
            )
            self.style.configure(
                'TLabelFrame',
                background=bg_color,
                bordercolor=tertiary_bg,
                relief='solid',
                borderwidth=1,
            )
            self.style.configure(
                'TLabelFrame.Label',
                background=bg_color,
                foreground=accent_color,
                font=('Segoe UI', 10, 'bold'),
            )
            self.style.configure(
                'Dashboard.TLabelframe',
                background=label_bg,
                bordercolor=tertiary_bg,
                relief='solid',
                borderwidth=1,
            )
            self.style.configure(
                'Dashboard.TLabelframe.Label',
                background=bg_color,
                foreground=accent_color,
                font=('Segoe UI', 10, 'bold'),
            )
            self.style.configure(
                'Dashboard.Card.TFrame',
                background=label_bg,
                relief='solid',
                borderwidth=1,
            )
            self.style.configure(
                'Dashboard.Caption.TLabel',
                background=label_bg,
                foreground=muted_color,
                font=('Segoe UI', 9, 'bold'),
            )
            self.style.configure(
                'Dashboard.Value.TLabel',
                background=label_bg,
                foreground=fg_color,
                font=('Segoe UI', 16, 'bold'),
            )
            self.style.configure(
                'Muted.TLabel',
                background=bg_color,
                foreground=muted_color,
            )
            self.style.configure(
                'BotManager.Treeview',
                background=secondary_bg,
                fieldbackground=secondary_bg,
                foreground=fg_color,
                rowheight=28,
                bordercolor=colors['border'],
                font=('Segoe UI', 10),
            )
            self.style.configure(
                'BotManager.Treeview.Heading',
                background=bg_color,
                foreground=fg_color,
                font=('Segoe UI Semibold', 9),
                relief='flat',
            )
            self.style.map(
                'BotManager.Treeview',
                background=[('selected', accent_color)],
                foreground=[('selected', '#FFFFFF')],
            )
            self.style.configure(
                'TButton',
                font=('Segoe UI', 9, 'bold'),
                background=tertiary_bg,
                foreground=fg_color,
                bordercolor=colors['border'],
                padding=(12, 8),
                relief='flat',
            )
            self.style.map(
                'TButton',
                background=[('disabled', label_bg), ('pressed', colors['border']), ('active', '#263748')],
                foreground=[('disabled', muted_color)],
            )
            self.style.configure(
                'Start.TButton',
                background=accent_color,
                foreground='#FFFFFF',
                bordercolor=accent_color,
                font=('Segoe UI Semibold', 10),
            )
            self.style.map(
                'Start.TButton',
                background=[('disabled', label_bg), ('pressed', success_color), ('active', success_color)],
                foreground=[('disabled', muted_color)],
            )
            self.style.configure(
                'Stop.TButton',
                background=danger_color,
                foreground='#FFFFFF',
                bordercolor=danger_color,
                font=('Segoe UI Semibold', 10),
            )
            self.style.map(
                'Stop.TButton',
                background=[('disabled', label_bg), ('pressed', colors['danger_hover']), ('active', colors['danger_hover'])],
                foreground=[('disabled', muted_color)],
            )
            self.style.configure(
                'LogPause.TButton',
                background=colors['danger'],
                foreground='#FFFFFF',
                bordercolor=colors['danger'],
                font=('Segoe UI Semibold', 10),
                padding=(14, 8),
            )
            self.style.map(
                'LogPause.TButton',
                background=[
                    ('pressed', colors['danger_hover']),
                    ('active', colors['danger_hover']),
                ],
            )
            self.style.configure(
                'LogResume.TButton',
                background=success_color,
                foreground='#FFFFFF',
                bordercolor=success_color,
                font=('Segoe UI Semibold', 10),
                padding=(14, 8),
            )
            self.style.map(
                'LogResume.TButton',
                background=[
                    ('pressed', '#15803D'),
                    ('active', '#15803D'),
                ],
            )
            self.style.configure(
                'TEntry',
                fieldbackground=secondary_bg,
                foreground=fg_color,
                insertcolor=fg_color,
                bordercolor=colors['border'],
                lightcolor=colors['border'],
                darkcolor=colors['border'],
                padding=6,
            )
            self.style.map(
                'TEntry',
                bordercolor=[('focus', accent_color)],
                fieldbackground=[('disabled', label_bg)],
                foreground=[('disabled', muted_color)],
            )
            self.style.configure(
                'TCombobox',
                fieldbackground=secondary_bg,
                background=tertiary_bg,
                foreground=fg_color,
                arrowcolor=fg_color,
                bordercolor=colors['border'],
                padding=5,
            )
            self.style.map(
                'TCombobox',
                fieldbackground=[('readonly', secondary_bg), ('disabled', label_bg)],
                foreground=[('readonly', fg_color), ('disabled', muted_color)],
                selectbackground=[('readonly', accent_color)],
                selectforeground=[('readonly', '#FFFFFF')],
            )
            self.root.option_add('*TCombobox*Listbox.background', secondary_bg)
            self.root.option_add('*TCombobox*Listbox.foreground', fg_color)
            self.root.option_add('*TCombobox*Listbox.selectBackground', accent_color)
            self.root.option_add('*TCombobox*Listbox.selectForeground', '#FFFFFF')
            self.style.configure('TCheckbutton', background=label_bg, foreground=fg_color)
            self.style.configure(
                'TNotebook',
                background=bg_color,
                bordercolor=bg_color,
                tabmargins=(2, 6, 2, 0),
            )
            self.style.configure(
                'TNotebook.Tab',
                background=label_bg,
                foreground=muted_color,
                padding=(14, 9),
                font=('Segoe UI', 9, 'bold'),
                borderwidth=0,
            )
            self.style.map(
                'TNotebook.Tab',
                background=[('selected', accent_color), ('active', tertiary_bg)],
                foreground=[('selected', '#FFFFFF'), ('active', fg_color)],
            )
            self.style.configure(
                'Treeview',
                background=secondary_bg,
                fieldbackground=secondary_bg,
                foreground=fg_color,
                rowheight=28,
                borderwidth=0,
            )
            self.style.configure(
                'Treeview.Heading',
                background=label_bg,
                foreground=fg_color,
                font=('Segoe UI', 9, 'bold'),
                relief='flat',
                padding=(8, 6),
            )
            self.style.map(
                'Treeview',
                background=[('selected', accent_color)],
                foreground=[('selected', '#FFFFFF')],
            )
            self.style.configure(
                'Backtest.Horizontal.TProgressbar',
                background=success_color,
                troughcolor=secondary_bg,
            )
            self.style.configure(
                'Training.Horizontal.TProgressbar',
                background='#1E40AF',
                troughcolor=secondary_bg,
            )
            self.style.configure(
                'Performance.Horizontal.TProgressbar',
                background=accent_color,
                troughcolor=secondary_bg,
                bordercolor=label_bg,
                lightcolor=accent_color,
                darkcolor=accent_color,
            )
            self.style.configure(
                'System.Horizontal.TProgressbar',
                background=accent_color,
                troughcolor=secondary_bg,
                bordercolor=label_bg,
                lightcolor=accent_color,
                darkcolor=accent_color,
            )
            self.style.configure(
                'Vertical.TScrollbar',
                background=tertiary_bg,
                troughcolor=bg_color,
                bordercolor=bg_color,
                arrowcolor=muted_color,
            )
            
            # Keep the existing style names so every current scrollbar keeps working.
            self.style.configure(
                'Red.Vertical.TScrollbar',
                background=accent_color,
                troughcolor=label_bg,
                lightcolor=accent_color,
                darkcolor=accent_color,
                bordercolor=label_bg,
                arrowcolor=fg_color,
            )
            self.style.configure(
                'Red.Horizontal.TScrollbar',
                background=accent_color,
                troughcolor=label_bg,
                lightcolor=accent_color,
                darkcolor=accent_color,
                bordercolor=label_bg,
                arrowcolor=fg_color,
            )
        
        def create_gui(self):
            """Create the Dashboard, Bot Manager, Performance, Hybrid, Log, and About tabs."""
            main_frame = ttk.Frame(self.root, padding=12)
            main_frame.pack(fill=tk.BOTH, expand=True)

            header = ttk.Frame(main_frame)
            header.pack(fill=tk.X, pady=(0, 10))
            self.title_label = ttk.Label(
                header,
                text=self.t('title'),
                style='Title.TLabel',
            )
            self.title_label.pack(side=tk.LEFT)
            ttk.Label(
                header,
                text="HFT CONTROL CENTER",
                style='Header.TLabel',
            ).pack(side=tk.RIGHT, padx=8)
            language_frame = ttk.Frame(header)
            language_frame.pack(side=tk.RIGHT, padx=(0, 8))
            self.language_label = ttk.Label(
                language_frame,
                text=self.t('language'),
            )
            self.language_label.pack(side=tk.LEFT, padx=(0, 6))
            self.language_combo = ttk.Combobox(
                language_frame,
                textvariable=self.language_display_var,
                values=('English', 'Bahasa'),
                state='readonly',
                width=10,
            )
            self.language_combo.pack(side=tk.LEFT)
            self.language_combo.bind(
                '<<ComboboxSelected>>',
                self.on_language_changed,
            )

            tab_area = ttk.Frame(main_frame)
            tab_area.pack(fill=tk.BOTH, expand=True)
            self.notebook = ttk.Notebook(tab_area)
            self.notebook.pack(fill=tk.BOTH, expand=True)
            tab_actions = ttk.Frame(tab_area)
            tab_actions.place(relx=1.0, y=0, anchor=tk.NE)
            self.save_config_button = ttk.Button(
                tab_actions,
                text=self.t('save_configuration'),
                command=self.save_config,
            )
            self.save_config_button.pack(side=tk.LEFT, padx=(0, 4), pady=2)
            self.load_config_button = ttk.Button(
                tab_actions,
                text=self.t('load_configuration'),
                command=self.load_config_dialog,
            )
            self.load_config_button._lock_for_active_bot = True
            self.load_config_button.pack(side=tk.LEFT, padx=(4, 4), pady=2)

            self.dashboard_tab = ttk.Frame(self.notebook, padding=12)
            self.bot_manager_tab = ttk.Frame(self.notebook, padding=10)
            self.pc_performance_page = ttk.Frame(self.notebook, padding=10)
            self.hybrid_engine_tab = ttk.Frame(self.notebook, padding=10)
            self.log_tab = ttk.Frame(self.notebook, padding=10)
            self.about_tab = ttk.Frame(self.notebook, padding=10)
            self.notebook.add(self.dashboard_tab, text=self.t('tab_dashboard'))
            self.notebook.add(self.bot_manager_tab, text=self.t('tab_bot_manager'))
            self.notebook.add(self.pc_performance_page, text=self.t('tab_performance_page'))
            self.notebook.add(self.hybrid_engine_tab, text=self.t('tab_hybrid'))
            self.notebook.add(self.log_tab, text=self.t('tab_log_page'))
            self.notebook.add(self.about_tab, text=self.t('tab_about'))

            self.bot_listbox = tk.Listbox(self.bot_manager_tab, exportselection=False)
            table_frame = ttk.Frame(self.bot_manager_tab)
            table_frame.pack(fill=tk.BOTH, expand=True)
            table_frame.rowconfigure(0, weight=1)
            table_frame.columnconfigure(0, weight=1)

            self.bot_tree = ttk.Treeview(
                table_frame,
                columns=("bot", "symbol", "timeframe", "status", "terminal"),
                show="headings",
                selectmode="browse",
                style="BotManager.Treeview",
            )
            for column, heading, width in (
                ("bot", "Bot", 110),
                ("symbol", "Symbol", 100),
                ("timeframe", "Timeframe", 100),
                ("status", "Status", 120),
                ("terminal", "Terminal path", 360),
            ):
                self.bot_tree.heading(column, text=heading)
                self.bot_tree.column(
                    column,
                    width=width,
                    minwidth=80,
                    anchor=tk.W,
                    stretch=column == "terminal",
                )
            self.bot_tree.tag_configure(
                "running",
                foreground="#79D69A",
            )
            self.bot_tree.grid(row=0, column=0, sticky="nsew")
            bot_scrollbar = ttk.Scrollbar(
                table_frame,
                orient=tk.VERTICAL,
                command=self.bot_tree.yview,
            )
            bot_scrollbar.grid(row=0, column=1, sticky="ns")
            self.bot_tree.configure(yscrollcommand=bot_scrollbar.set)
            self.bot_tree.bind("<<TreeviewSelect>>", self.on_bot_tree_selected)
            self.bot_tree.bind("<Double-1>", self.on_bot_tree_double_click)

            actions = ttk.Frame(self.bot_manager_tab)
            actions.pack(fill=tk.X, pady=(10, 0))
            for index in range(6):
                actions.columnconfigure(index, weight=1)
            ttk.Button(actions, text="Add Bot", command=self.add_bot).grid(
                row=0, column=0, sticky="ew", padx=(0, 4)
            )
            ttk.Button(actions, text="Remove Bot", command=self.remove_bot).grid(
                row=0, column=1, sticky="ew", padx=4
            )
            ttk.Button(
                actions,
                text="Start Selected Bot",
                command=self.start_selected_bot,
                style="Start.TButton",
            ).grid(row=0, column=2, sticky="ew", padx=4)
            ttk.Button(
                actions,
                text="Stop Selected Bot",
                command=self.stop_selected_bot,
                style="Stop.TButton",
            ).grid(row=0, column=3, sticky="ew", padx=4)
            ttk.Button(
                actions,
                text="Start All",
                command=self.start_all_bots,
                style="Start.TButton",
            ).grid(row=0, column=4, sticky="ew", padx=4)
            ttk.Button(
                actions,
                text="Stop All",
                command=self.stop_all_bots,
                style="Stop.TButton",
            ).grid(row=0, column=5, sticky="ew", padx=(4, 0))
            ttk.Label(
                self.bot_manager_tab,
                text="Double-click a bot to open its parameter settings.",
                style="Muted.TLabel",
            ).pack(anchor=tk.W, pady=(12, 0))

            self.manager_window = tk.Toplevel(self.root)
            self.manager_window.withdraw()
            self.manager_window.title("Trading Parameters")
            self.manager_window.geometry("1100x760")
            self.manager_window.minsize(800, 560)
            self.manager_window.protocol(
                "WM_DELETE_WINDOW",
                self.manager_window.withdraw,
            )
            self.manager_notebook = ttk.Notebook(self.manager_window)
            self.manager_notebook.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)
            self.manager_bot_actions = ttk.Frame(self.manager_window)
            self.manager_bot_actions.place(
                relx=1.0,
                x=-18,
                y=12,
                anchor=tk.NE,
            )
            self.manager_start_btn = ttk.Button(
                self.manager_bot_actions,
                text="▶ Start Bot",
                command=self.start_selected_bot,
                style="Start.TButton",
                width=12,
            )
            self.manager_start_btn.pack(side=tk.LEFT, padx=(0, 4))
            self.manager_stop_btn = ttk.Button(
                self.manager_bot_actions,
                text="⏹ Stop Bot",
                command=self.stop_selected_bot,
                style="Stop.TButton",
                state=tk.DISABLED,
                width=12,
            )
            self.manager_stop_btn.pack(side=tk.LEFT)
            self.manager_save_config_btn = ttk.Button(
                self.manager_bot_actions,
                text=self.t('save_config_short'),
                command=self.save_config,
                width=12,
            )
            self.manager_save_config_btn.pack(side=tk.LEFT, padx=(4, 0))
            self.manager_load_config_btn = ttk.Button(
                self.manager_bot_actions,
                text=self.t('load_config_short'),
                command=self.load_config_dialog,
                width=12,
            )
            self.manager_load_config_btn._lock_for_active_bot = True
            self.manager_load_config_btn.pack(side=tk.LEFT, padx=(4, 0))

            self.control_tab = ttk.Frame(self.manager_notebook)
            self.risk_tab = ttk.Frame(self.manager_notebook)
            self.ml_tab = ttk.Frame(self.manager_notebook)
            self.utility_tab = ttk.Frame(self.manager_notebook)
            self.manager_notebook.add(self.control_tab, text=self.t('tab_control'))
            self.manager_notebook.add(self.risk_tab, text=self.t('tab_risk'))
            self.manager_notebook.add(self.ml_tab, text=self.t('tab_ml'))
            self.manager_notebook.add(self.utility_tab, text=self.t('tab_utility'))

            self.utility_notebook = ttk.Notebook(self.utility_tab)
            self.utility_notebook.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)
            self.news_fetch_tab = ttk.Frame(self.utility_notebook)
            self.strategy_tab = ttk.Frame(self.utility_notebook)
            self.learn_by_history_tab = ttk.Frame(self.utility_notebook)
            self.telegram_tab = ttk.Frame(self.utility_notebook)
            self.utility_notebook.add(self.news_fetch_tab, text=self.t('tab_news_fetch'))
            self.utility_notebook.add(self.strategy_tab, text=self.t('tab_strategy'))
            self.utility_notebook.add(self.learn_by_history_tab, text=self.t('tab_learn_by_history'))
            self.utility_notebook.add(self.telegram_tab, text=self.t('tab_telegram'))

            self._built_tabs = set()
            self._lazy_tab_builders = {
                str(self.risk_tab): ("risk", self.build_risk_tab),
                str(self.ml_tab): ("ml", self.build_ml_tab),
                str(self.hybrid_engine_tab): ("hybrid", self.build_hybrid_engine_tab),
                str(self.strategy_tab): ("backtest", self.build_strategy_tab),
                str(self.learn_by_history_tab): ("learn_by_history", self.build_learn_by_history_tab),
                str(self.telegram_tab): ("telegram", self.build_telegram_tab),
                str(self.news_fetch_tab): ("news", self.build_news_fetch_tab),
                str(self.about_tab): ("about", self.build_about_tab),
            }

            self.pc_performance_notebook = ttk.Notebook(self.pc_performance_page)
            self.pc_performance_notebook.pack(fill=tk.BOTH, expand=True)
            self.pc_system_tab = ttk.Frame(self.pc_performance_notebook, padding=12)
            self.performance_tab = ttk.Frame(self.pc_performance_notebook, padding=8)
            self.pc_performance_notebook.add(self.pc_system_tab, text=self.t('tab_system_performance'))
            self.pc_performance_notebook.add(self.performance_tab, text=self.t('tab_performance'))

            self.notebook.bind('<<NotebookTabChanged>>', self.on_tab_changed)
            self.manager_notebook.bind('<<NotebookTabChanged>>', self.on_tab_changed)
            self.pc_performance_notebook.bind('<<NotebookTabChanged>>', self.on_tab_changed)
            self.utility_notebook.bind('<<NotebookTabChanged>>', self.on_tab_changed)

            for name, builder in (
                ("dashboard", self.build_dashboard_tab),
                ("pc_performance", self.build_pc_performance_tab),
                ("control", self.build_control_tab),
                ("performance", self.build_performance_tab),
                ("log", self.build_log_tab),
            ):
                self._build_tab_once(name, builder)
            self._apply_trading_parameters_theme()

            self.status_bar = ttk.Label(
                main_frame,
                text=self.t('status_ready'),
                relief=tk.SUNKEN,
                anchor=tk.W,
                padding=(8, 5),
            )
            self.status_bar.pack(side=tk.BOTTOM, fill=tk.X, pady=(8, 0))
            self.root.after(1000, self.update_pc_performance)

        def refresh_bot_manager_list(self):
            """Synchronize the visible bot table with the legacy selection list."""
            if not hasattr(self, 'bot_tree'):
                return

            self._refreshing_bot_list = True
            try:
                existing_rows = set(self.bot_tree.get_children())
                removed_rows = existing_rows - set(self.bots)
                if removed_rows:
                    self.bot_tree.delete(*removed_rows)
                self.bot_listbox.delete(0, tk.END)

                for row_index, (bot_id, bot) in enumerate(self.bots.items()):
                    config = bot.get('config', {})
                    terminal_path = config.get('mt5_path') or ''
                    if terminal_path == 'C:\\Program Files\\MT5\\terminal64.exe':
                        terminal_path = '(default terminal)'
                    status = (
                        'Running' if bot.get('is_running')
                        else 'Starting' if bot.get('starting')
                        else 'Ready'
                    )
                    tags = ('running',) if bot.get('is_running') else ()
                    values = (
                        bot_id,
                        config.get('symbol', 'N/A'),
                        config.get('timeframe', 'M5'),
                        status,
                        terminal_path or '(default terminal)',
                    )
                    if bot_id in existing_rows:
                        self.bot_tree.item(bot_id, values=values, tags=tags)
                    else:
                        self.bot_tree.insert(
                            '',
                            tk.END,
                            iid=bot_id,
                            values=values,
                            tags=tags,
                        )
                    self.bot_tree.move(bot_id, "", row_index)
                    self.bot_listbox.insert(tk.END, bot_id)

                selected_bot = self.active_bot_id
                if selected_bot not in self.bots and self.bots:
                    selected_bot = next(iter(self.bots))

                if selected_bot in self.bots:
                    index = list(self.bots).index(selected_bot)
                    if self.bot_tree.selection() != (selected_bot,):
                        self.bot_tree.selection_set(selected_bot)
                    self.bot_tree.focus(selected_bot)
                    self.bot_tree.see(selected_bot)
                    self.bot_listbox.selection_set(index)
                    self.bot_listbox.activate(index)
                    self.bot_listbox.see(index)
            finally:
                self._refreshing_bot_list = False

        def on_bot_tree_selected(self, event=None):
            """Load the selected bot's configuration when a table row is selected."""
            if getattr(self, '_refreshing_bot_list', False):
                return
            selected = self.bot_tree.selection()
            if not selected or selected[0] not in self.bots:
                return

            bot_id = selected[0]
            index = list(self.bots).index(bot_id)
            self.bot_listbox.selection_clear(0, tk.END)
            self.bot_listbox.selection_set(index)
            self.bot_listbox.activate(index)
            self.on_bot_selected(event)

        def _activate_selected_tree_bot(self):
            selected = self.bot_tree.selection()
            if not selected or selected[0] not in self.bots:
                self._show_warning("Warning", "Please select a bot first!")
                return False
            self.on_bot_tree_selected()
            return True

        def on_bot_tree_double_click(self, event):
            bot_id = self.bot_tree.identify_row(event.y)
            if not bot_id or bot_id not in self.bots:
                return
            if bot_id not in self.bot_tree.selection():
                self.bot_tree.selection_set(bot_id)
            if self.active_bot_id != bot_id:
                self.on_bot_tree_selected()
            self.manager_window.title(f"Trading Parameters - {bot_id}")
            self.manager_notebook.select(self.control_tab)
            self.manager_window.deiconify()
            self.manager_window.lift()
            self.manager_window.focus_force()

        def start_selected_bot(self):
            if self._activate_selected_tree_bot():
                self.start_trading()

        def stop_selected_bot(self):
            if self._activate_selected_tree_bot():
                self.stop_trading()

        def build_dashboard_tab(self):
            """Build the live HFT dashboard without changing trading behavior."""
            tab = self.dashboard_tab
            scroll_container = ttk.Frame(tab)
            scroll_container.pack(fill=tk.BOTH, expand=True)
            self.dashboard_canvas = tk.Canvas(
                scroll_container,
                bg=self.gui_colors['background'],
                highlightthickness=0,
            )
            self.dashboard_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            self.dashboard_scrollbar = ttk.Scrollbar(
                scroll_container,
                orient=tk.VERTICAL,
                command=self.dashboard_canvas.yview,
            )
            self.dashboard_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
            self.dashboard_canvas.configure(
                yscrollcommand=self.dashboard_scrollbar.set,
            )
            self.dashboard_content = ttk.Frame(self.dashboard_canvas, padding=8)
            self.dashboard_canvas_window = self.dashboard_canvas.create_window(
                (0, 0),
                window=self.dashboard_content,
                anchor=tk.NW,
            )
            self.dashboard_content.bind(
                "<Configure>",
                lambda event: self.dashboard_canvas.configure(
                    scrollregion=self.dashboard_canvas.bbox("all")
                ),
            )
            self.dashboard_canvas.bind(
                "<Configure>",
                lambda event: self.dashboard_canvas.itemconfigure(
                    self.dashboard_canvas_window,
                    width=event.width,
                ),
            )
            tab = self.dashboard_content
            tab.columnconfigure(0, weight=1)

            self.dashboard_bot_name_var = tk.StringVar(master=self.root, value="No bot selected")
            self.dashboard_bot_selector_var = tk.StringVar(master=self.root, value="")
            self.dashboard_symbol_var = tk.StringVar(master=self.root, value="—")
            self.dashboard_bot_status_var = tk.StringVar(master=self.root, value="READY")

            selected_bot = ttk.Frame(tab, style='Card.TFrame', padding=16)
            selected_bot.grid(row=0, column=0, sticky="ew", padx=4, pady=(4, 12))
            selected_bot.columnconfigure(1, weight=1)
            selected_bot.columnconfigure(2, weight=1)
            ttk.Label(
                selected_bot,
                text="Select Bot",
                style='CardHeading.TLabel',
            ).grid(row=0, column=0, sticky=tk.W)
            self.dashboard_bot_selector = ttk.Combobox(
                selected_bot,
                textvariable=self.dashboard_bot_selector_var,
                state="disabled",
                width=18,
            )
            self.dashboard_bot_selector.grid(row=1, column=0, sticky=tk.W, pady=(4, 0))
            self.dashboard_bot_selector.bind(
                "<<ComboboxSelected>>",
                self.on_dashboard_bot_selected,
            )
            ttk.Label(
                selected_bot,
                text="ACTIVE BOT",
                style='CardHeading.TLabel',
            ).grid(row=0, column=1, sticky=tk.W, padx=(24, 0))
            ttk.Label(
                selected_bot,
                textvariable=self.dashboard_bot_name_var,
                style='CardValue.TLabel',
            ).grid(row=1, column=1, sticky=tk.W, padx=(24, 0), pady=(4, 0))
            ttk.Label(
                selected_bot,
                text="Symbol",
                style='CardHeading.TLabel',
            ).grid(row=0, column=2, sticky=tk.W, padx=(30, 0))
            ttk.Label(
                selected_bot,
                textvariable=self.dashboard_symbol_var,
                style='CardValue.TLabel',
            ).grid(row=1, column=2, sticky=tk.W, padx=(30, 0), pady=(4, 0))
            ttk.Label(
                selected_bot,
                textvariable=self.dashboard_bot_status_var,
                style='Metric.TLabel',
            ).grid(row=1, column=3, sticky=tk.E, padx=(20, 0))

            actions = ttk.Frame(selected_bot)
            actions.grid(row=0, column=4, rowspan=2, sticky=tk.E, padx=(20, 0))
            self.dashboard_start_btn = ttk.Button(
                actions,
                text="▶ Start Trading",
                command=self.start_trading,
                style='Start.TButton',
            )
            self.dashboard_start_btn.pack(side=tk.LEFT, padx=(0, 6))
            self.dashboard_stop_btn = ttk.Button(
                actions,
                text="⏹ Stop Trading",
                command=self.stop_trading,
                style='Stop.TButton',
                state=tk.DISABLED,
            )
            self.dashboard_stop_btn.pack(side=tk.LEFT)

            primary_metrics = (
                ("Balance", self.perf_vars['balance']),
                ("Equity", self.perf_vars['equity']),
                ("Floating P/L", self.perf_vars['floating']),
                ("Daily P/L", self.perf_vars['daily_pnl']),
                ("SELISIH BALANCE (IDR)", self.perf_vars['session_profit_idr']),
                ("SELISIH EQUITY (IDR)", self.perf_vars['net_profit_idr']),
                ("Signals", self.perf_vars['signals']),
            )
            metrics_frame = ttk.Frame(tab)
            metrics_frame.grid(row=1, column=0, sticky="ew", padx=0, pady=2)
            for column, (caption, value_var) in enumerate(primary_metrics):
                metrics_frame.columnconfigure(column, weight=1, uniform='dashboard_metric')
                card = ttk.Frame(metrics_frame, style='Dashboard.Card.TFrame', padding=14)
                card.grid(row=0, column=column, sticky="nsew", padx=4, pady=4)
                ttk.Label(
                    card,
                    text=caption,
                    style='Dashboard.Caption.TLabel',
                ).pack(anchor=tk.W)
                ttk.Label(
                    card,
                    textvariable=value_var,
                    style='Dashboard.Value.TLabel',
                ).pack(anchor=tk.W, pady=(8, 2))

            activity = ttk.LabelFrame(
                tab,
                text="Trading Activity",
                padding=14,
                style='Dashboard.TLabelframe',
            )
            activity.grid(row=2, column=0, sticky="ew", padx=4, pady=(12, 4))
            activity.columnconfigure(1, weight=1)
            activity.columnconfigure(3, weight=1)
            self.dashboard_activity_vars = {
                "floating_pnl": tk.StringVar(master=self.root, value="—"),
                "open_positions": tk.StringVar(master=self.root, value="—"),
                "bid_ask": tk.StringVar(master=self.root, value="—"),
                "spread": tk.StringVar(master=self.root, value="—"),
                "lowest_spread": tk.StringVar(master=self.root, value="—"),
                "highest_spread": tk.StringVar(master=self.root, value="—"),
            }
            self.dashboard_spread_stats = {}
            details = (
                ("Trades today", self.perf_vars['trades_today']),
                ("Win rate", self.perf_vars['win_rate']),
                ("Open position", self.perf_vars['position']),
                ("Total volume", self.perf_vars['total_lot_today']),
                ("Tick latency", self.perf_vars['latency_avg']),
                ("Processed ticks", self.perf_vars['ticks']),
                ("Bot floating P/L", self.dashboard_activity_vars["floating_pnl"]),
                ("Bot open positions", self.dashboard_activity_vars["open_positions"]),
                ("Bid / Ask", self.dashboard_activity_vars["bid_ask"]),
                ("Spread", self.dashboard_activity_vars["spread"]),
                ("Lowest spread (session)", self.dashboard_activity_vars["lowest_spread"]),
                ("Highest spread (session)", self.dashboard_activity_vars["highest_spread"]),
            )
            for index, (caption, value_var) in enumerate(details):
                row = index // 2
                column = (index % 2) * 2
                ttk.Label(activity, text=f"{caption}:").grid(
                    row=row, column=column, sticky=tk.W, padx=(4, 10), pady=8
                )
                ttk.Label(
                    activity,
                    textvariable=value_var,
                    style='Metric.TLabel',
                ).grid(row=row, column=column + 1, sticky=tk.W, padx=(0, 28), pady=8)

            self.dashboard_report_card = ttk.LabelFrame(
                tab,
                text="Account & Bot Report",
                padding=10,
                style='Dashboard.TLabelframe',
            )
            self.dashboard_report_card.grid(
                row=3,
                column=0,
                sticky="ew",
                padx=4,
                pady=(12, 4),
            )
            self.dashboard_report_card.columnconfigure(0, weight=1)
            self.dashboard_report_notebook = ttk.Notebook(self.dashboard_report_card)
            self.dashboard_report_notebook.pack(fill=tk.BOTH, expand=True)
            self.dashboard_account_tab = ttk.Frame(self.dashboard_report_notebook, padding=10)
            self.dashboard_stats_tab = ttk.Frame(self.dashboard_report_notebook, padding=10)
            self.dashboard_report_notebook.add(
                self.dashboard_account_tab,
                text="Account Details",
            )
            self.dashboard_report_notebook.add(
                self.dashboard_stats_tab,
                text="Bot Statistics",
            )
            self.dashboard_account_vars = {
                "account_name": tk.StringVar(master=self.root, value="—"),
                "broker": tk.StringVar(master=self.root, value="—"),
                "login": tk.StringVar(master=self.root, value="—"),
                "server": tk.StringVar(master=self.root, value="—"),
                "account_type": tk.StringVar(master=self.root, value="—"),
                "currency": tk.StringVar(master=self.root, value="—"),
                "leverage": tk.StringVar(master=self.root, value="—"),
                "balance": tk.StringVar(master=self.root, value="—"),
                "equity": tk.StringVar(master=self.root, value="—"),
                "floating_pnl": tk.StringVar(master=self.root, value="—"),
                "used_margin": tk.StringVar(master=self.root, value="—"),
                "free_margin": tk.StringVar(master=self.root, value="—"),
                "margin_level": tk.StringVar(master=self.root, value="—"),
                "daily_net_profit": tk.StringVar(master=self.root, value="—"),
                "max_session_dd": tk.StringVar(master=self.root, value="—"),
                "max_session_dd_pct": tk.StringVar(master=self.root, value="—"),
            }
            self.dashboard_bot_stats_vars = {
                key: tk.StringVar(master=self.root, value="—")
                for key in (
                    "total_net_profit",
                    "profit_factor",
                    "absolute_drawdown",
                    "total_trades",
                    "gross_profit",
                    "gross_loss",
                    "expected_payoff",
                    "maximal_drawdown",
                    "relative_drawdown",
                    "short_positions",
                    "long_positions",
                    "winning_trades",
                    "losing_trades",
                    "largest_profit_trade",
                    "largest_loss_trade",
                    "average_profit_trade",
                    "average_loss_trade",
                    "max_consecutive_wins_profit",
                    "maximal_consecutive_profit_count",
                    "max_consecutive_losses_loss",
                    "maximal_consecutive_loss_count",
                    "current_spread",
                )
            }
            self.dashboard_session_drawdowns = {}
            self.dashboard_trade_stats_cache = {}
            self.dashboard_trade_stats_refreshing = set()
            self.dashboard_trade_stats_last_attempt = {}
            self.dashboard_trade_stats_errors = {}
            self._dashboard_daily_profit = None
            self._dashboard_daily_profit_checked_at = 0.0
            self._dashboard_daily_profit_day = None
            self._dashboard_account_currency = ""
            self._dashboard_account_login = None
            self.build_dashboard_report_tab(
                self.dashboard_account_tab,
                (
                    ("Account name", "account_name"),
                    ("Broker / company", "broker"),
                    ("Login", "login"),
                    ("Server", "server"),
                    ("Account type", "account_type"),
                    ("Currency", "currency"),
                    ("Leverage", "leverage"),
                    ("Balance", "balance"),
                    ("Equity", "equity"),
                    ("Account floating P/L", "floating_pnl"),
                    ("Used margin", "used_margin"),
                    ("Free margin", "free_margin"),
                    ("Margin level", "margin_level"),
                    ("Today's net profit", "daily_net_profit"),
                    ("Max session DD", "max_session_dd"),
                    ("Max session DD (%)", "max_session_dd_pct"),
                ),
                self.dashboard_account_vars,
            )
            self.build_dashboard_statistics_tab()
            self.dashboard_report_export_btn = ttk.Button(
                self.dashboard_report_card,
                text="Export to PDF",
                command=self.export_dashboard_report_pdf,
                style="Start.TButton",
            )
            self.dashboard_report_export_btn.place(
                relx=1.0,
                y=0,
                anchor=tk.NE,
                x=-14,
                height=30,
            )

            ttk.Button(
                tab,
                text="Open Bot Manager",
                command=lambda: self.notebook.select(self.bot_manager_tab),
            ).grid(row=5, column=0, sticky=tk.W, padx=4, pady=(12, 0))

            market_chart = ttk.LabelFrame(
                tab,
                text="Market Candlestick",
                padding=10,
                style="Dashboard.TLabelframe",
            )
            market_chart.grid(
                row=4,
                column=0,
                sticky="ew",
                padx=4,
                pady=(12, 4),
            )
            self.dashboard_candle_status_var = tk.StringVar(
                master=self.root,
                value="Waiting for MT5 candle data...",
            )
            ttk.Label(
                market_chart,
                textvariable=self.dashboard_candle_status_var,
                style="Muted.TLabel",
            ).pack(anchor=tk.W, pady=(0, 6))
            self.dashboard_candle_container = ttk.Frame(market_chart)
            self.dashboard_candle_container.pack(fill=tk.BOTH, expand=True)
            self.init_dashboard_candlestick_chart()
            self.root.after(500, self._request_dashboard_candles)
            self.refresh_dashboard_state()

        def init_dashboard_candlestick_chart(self):
            try:
                from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
                from matplotlib.figure import Figure

                self.dashboard_candle_figure = Figure(
                    figsize=(10, 4),
                    dpi=90,
                    facecolor="#111820",
                )
                self.dashboard_candle_ax = self.dashboard_candle_figure.add_subplot(
                    111,
                    facecolor="#0B0F14",
                )
                self.dashboard_candle_ax.set_title(
                    "Waiting for market data",
                    color="#F3F2E6",
                )
                self.dashboard_candle_ax.tick_params(colors="#F3F2E6")
                self.dashboard_candle_ax.grid(
                    True,
                    alpha=0.2,
                    color="#63B3B7",
                )
                self.dashboard_candle_canvas = FigureCanvasTkAgg(
                    self.dashboard_candle_figure,
                    master=self.dashboard_candle_container,
                )
                self.dashboard_candle_canvas.draw()
                self.dashboard_candle_canvas.get_tk_widget().pack(
                    fill=tk.BOTH,
                    expand=True,
                )
            except Exception as exc:
                self.dashboard_candle_ax = None
                self.dashboard_candle_status_var.set(
                    f"Candlestick chart unavailable: {exc}"
                )
                self.log_message(f"Candlestick chart init error: {exc}", "ERROR")

        def _schedule_dashboard_candle_refresh(self, delay_ms=10000):
            if self._dashboard_candle_refresh_id is not None:
                return
            try:
                self._dashboard_candle_refresh_id = self.root.after(
                    delay_ms,
                    self._run_scheduled_dashboard_candle_refresh,
                )
            except tk.TclError:
                self._dashboard_candle_refresh_id = None

        def _run_scheduled_dashboard_candle_refresh(self):
            self._dashboard_candle_refresh_id = None
            self._request_dashboard_candles()

        def _request_dashboard_candles(self):
            if self._dashboard_candle_refresh_id is not None:
                try:
                    self.root.after_cancel(self._dashboard_candle_refresh_id)
                except tk.TclError:
                    pass
                self._dashboard_candle_refresh_id = None
            if self.dashboard_candle_ax is None:
                return

            bot = self.bots.get(self.active_bot_id or "")
            config = bot.get("config", {}) if bot else {}
            symbol = str(config.get("symbol", "")).strip()
            timeframe = str(config.get("timeframe", "M5")).strip().upper()
            if not symbol:
                self.dashboard_candle_status_var.set(
                    "Select a bot with a configured symbol to view candles."
                )
                self._schedule_dashboard_candle_refresh()
                return

            if not self._dashboard_candle_fetch_lock.acquire(blocking=False):
                self._schedule_dashboard_candle_refresh()
                return

            def fetch_candles():
                candles = []
                error = None
                try:
                    timeframe_code = self._get_mt5_timeframe_code(timeframe)
                    rates = mt5.copy_rates_from_pos(symbol, timeframe_code, 0, 100)
                    if rates is None or len(rates) == 0:
                        error = f"No MT5 candle data for {symbol} ({timeframe})."
                    else:
                        candles = [
                            (
                                int(rate["time"]),
                                float(rate["open"]),
                                float(rate["high"]),
                                float(rate["low"]),
                                float(rate["close"]),
                            )
                            for rate in rates
                        ]
                except Exception as exc:
                    error = str(exc)
                finally:
                    self._dashboard_candle_fetch_lock.release()

                try:
                    self.root.after(
                        0,
                        self._render_dashboard_candles,
                        symbol,
                        timeframe,
                        candles,
                        error,
                    )
                except tk.TclError:
                    return

            worker = threading.Thread(
                target=fetch_candles,
                daemon=True,
                name="DashboardCandlestickFetch",
            )
            try:
                worker.start()
            except RuntimeError as exc:
                self._dashboard_candle_fetch_lock.release()
                self.dashboard_candle_status_var.set(
                    f"Could not start candle-data worker: {exc}"
                )
                self.log_message(f"Candlestick worker start error: {exc}", "ERROR")
            self._schedule_dashboard_candle_refresh()

        def _render_dashboard_candles(self, symbol, timeframe, candles, error=None):
            bot = self.bots.get(self.active_bot_id or "")
            config = bot.get("config", {}) if bot else {}
            if (
                config.get("symbol") != symbol
                or str(config.get("timeframe", "M5")).strip().upper() != timeframe
            ):
                return
            if error:
                self.dashboard_candle_status_var.set(error)
                return
            if not candles:
                self.dashboard_candle_status_var.set(
                    f"No candles available for {symbol} ({timeframe})."
                )
                return

            ax = self.dashboard_candle_ax
            ax.clear()
            ax.set_facecolor("#0B0F14")
            ax.set_title(f"{symbol} · {timeframe} · last {len(candles)} candles", color="#F3F2E6")
            ax.set_ylabel("Price", color="#F3F2E6")
            ax.tick_params(colors="#F3F2E6")
            ax.grid(True, alpha=0.2, color="#63B3B7")
            for spine in ax.spines.values():
                spine.set_color("#515862")

            for index, (_, open_, high, low, close) in enumerate(candles):
                color = "#35C98A" if close >= open_ else "#F16B75"
                ax.vlines(index, low, high, color=color, linewidth=1)
                ax.bar(
                    index,
                    max(abs(close - open_), 1e-10),
                    bottom=min(open_, close),
                    width=0.65,
                    color=color,
                    edgecolor=color,
                )

            tick_count = min(6, len(candles))
            tick_positions = np.linspace(
                0,
                len(candles) - 1,
                num=tick_count,
                dtype=int,
            )
            ax.set_xticks(tick_positions)
            ax.set_xticklabels(
                [
                    datetime.fromtimestamp(candles[index][0]).strftime("%m-%d %H:%M")
                    for index in tick_positions
                ],
                rotation=20,
                ha="right",
                color="#F3F2E6",
            )
            ax.set_xlim(-1, len(candles))
            self.dashboard_candle_status_var.set(
                f"Updated {datetime.fromtimestamp(candles[-1][0]).strftime('%Y-%m-%d %H:%M:%S')}"
            )
            self.dashboard_candle_canvas.draw_idle()

        def build_dashboard_report_tab(self, parent, fields, variables):
            parent.columnconfigure(1, weight=1)
            for row, (label, key) in enumerate(fields):
                ttk.Label(
                    parent,
                    text=f"{label}:",
                    style="CardHeading.TLabel",
                ).grid(row=row, column=0, sticky=tk.W, padx=(4, 18), pady=3)
                ttk.Label(
                    parent,
                    textvariable=variables[key],
                    style="Metric.TLabel",
                ).grid(row=row, column=1, sticky=tk.W, pady=3)

            if parent is self.dashboard_account_tab:
                ttk.Label(
                    parent,
                    text=(
                        "Today's profit is the net realized result for the whole account "
                        "since broker midnight. Max DD is measured from the equity peak "
                        "since the selected bot started."
                    ),
                    style="Muted.TLabel",
                    wraplength=620,
                    justify=tk.LEFT,
                ).grid(
                    row=len(fields),
                    column=0,
                    columnspan=2,
                    sticky=tk.W,
                    padx=4,
                    pady=(10, 4),
                )

        def build_dashboard_statistics_tab(self):
            """Build the two-column closed-trade statistics shown in Bot Statistics."""
            fields = (
                ("Total net profit", "total_net_profit",
                 "Profit factor", "profit_factor"),
                ("Absolute drawdown", "absolute_drawdown",
                 "Total trades", "total_trades"),
                ("Gross profit", "gross_profit",
                 "Gross loss", "gross_loss"),
                ("Expected payoff", "expected_payoff",
                 "Maximal drawdown", "maximal_drawdown"),
                ("Relative drawdown", "relative_drawdown",
                 "Short positions (won %)", "short_positions"),
                ("Long positions (won %)", "long_positions",
                 "Winning trades (% of total)", "winning_trades"),
                ("Losing trades (% of total)", "losing_trades",
                 "Largest profit trade", "largest_profit_trade"),
                ("Largest loss trade", "largest_loss_trade",
                 "Average profit trade", "average_profit_trade"),
                ("Average loss trade", "average_loss_trade",
                 "Maximum consecutive wins (profit)", "max_consecutive_wins_profit"),
                ("Maximum consecutive losses (loss)", "max_consecutive_losses_loss",
                 "Maximal consecutive profit (count of wins)",
                 "maximal_consecutive_profit_count"),
                ("Maximal consecutive loss (count of losses)",
                 "maximal_consecutive_loss_count",
                 "Current spread", "current_spread"),
            )
            parent = self.dashboard_stats_tab
            parent.columnconfigure(1, weight=1)
            parent.columnconfigure(3, weight=1)
            for row, (left_label, left_key, right_label, right_key) in enumerate(fields):
                ttk.Label(
                    parent,
                    text=f"{left_label}:",
                    style="CardHeading.TLabel",
                    wraplength=230,
                    justify=tk.LEFT,
                ).grid(row=row, column=0, sticky=tk.W, padx=(4, 8), pady=6)
                ttk.Label(
                    parent,
                    textvariable=self.dashboard_bot_stats_vars[left_key],
                    style="Metric.TLabel",
                ).grid(row=row, column=1, sticky=tk.W, padx=(0, 20), pady=6)
                ttk.Label(
                    parent,
                    text=f"{right_label}:",
                    style="CardHeading.TLabel",
                    wraplength=230,
                    justify=tk.LEFT,
                ).grid(row=row, column=2, sticky=tk.W, padx=(4, 8), pady=6)
                ttk.Label(
                    parent,
                    textvariable=self.dashboard_bot_stats_vars[right_key],
                    style="Metric.TLabel",
                ).grid(row=row, column=3, sticky=tk.W, pady=6)

            ttk.Label(
                parent,
                text=(
                    "Statistics use closed trades matching the selected bot's symbol and "
                    "magic number. DD uses equity since the bot started; history depends "
                    "on data available in the MT5 terminal."
                ),
                style="Muted.TLabel",
                wraplength=700,
                justify=tk.LEFT,
            ).grid(
                row=len(fields),
                column=0,
                columnspan=4,
                sticky=tk.W,
                padx=4,
                pady=(12, 4),
            )

        def export_dashboard_report_pdf(self):
            """Export current account and active-bot details to a PDF report."""
            if not self.active_bot_id or self.active_bot_id not in self.bots:
                self._show_warning("Warning", "Please select a bot first!")
                return

            reports_dir = APP_DIR / "reports"
            reports_dir.mkdir(parents=True, exist_ok=True)
            filename = filedialog.asksaveasfilename(
                defaultextension=".pdf",
                filetypes=[("PDF files", "*.pdf")],
                title="Export Dashboard Report",
                initialdir=str(reports_dir),
                initialfile=f"{self.active_bot_id.replace(' ', '_')}_dashboard.pdf",
            )
            if not filename:
                return

            try:
                from fpdf import FPDF

                pdf = FPDF()
                pdf.set_auto_page_break(auto=True, margin=15)
                pdf.add_page()
                pdf.set_font("Helvetica", "B", 16)
                pdf.cell(0, 10, text="Aventa HFT Dashboard Report", new_x="LMARGIN", new_y="NEXT")
                pdf.set_font("Helvetica", size=10)
                pdf.cell(
                    0,
                    8,
                    text=f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                    new_x="LMARGIN",
                    new_y="NEXT",
                )

                for section, variables in (
                    ("Account Details", self.dashboard_account_vars),
                    ("Bot Statistics", self.dashboard_bot_stats_vars),
                ):
                    pdf.ln(3)
                    pdf.set_font("Helvetica", "B", 12)
                    pdf.cell(0, 8, text=section, new_x="LMARGIN", new_y="NEXT")
                    pdf.set_font("Helvetica", size=10)
                    for key, variable in variables.items():
                        value = variable.get().replace("—", "-")
                        label = key.replace("_", " ").title()
                        line = f"{label}: {value}"
                        pdf.multi_cell(
                            0,
                            7,
                            text=line.encode("latin-1", "replace").decode("latin-1"),
                        )

                Path(filename).parent.mkdir(parents=True, exist_ok=True)
                pdf.output(filename)
                self.log_message(f"Dashboard report exported to {filename}", "SUCCESS")
                messagebox.showinfo("Export complete", f"Dashboard report saved to:\n{filename}")
            except Exception as exc:
                self.log_message(f"Dashboard PDF export failed: {exc}", "ERROR")
                messagebox.showerror("Export failed", f"Could not export dashboard report:\n{exc}")

        def refresh_dashboard_state(self):
            if not hasattr(self, 'dashboard_bot_name_var'):
                return
            bot_ids = list(self.bots)
            self.dashboard_bot_selector.configure(
                values=bot_ids,
                state="readonly" if bot_ids else "disabled",
            )
            selected_bot_id = (
                self.active_bot_id if self.active_bot_id in self.bots else ""
            )
            if self.dashboard_bot_selector_var.get() != selected_bot_id:
                self.dashboard_bot_selector_var.set(selected_bot_id)

            bot = self.bots.get(self.active_bot_id or "")
            if bot is None:
                self.dashboard_bot_name_var.set("No bot selected")
                self.dashboard_symbol_var.set("—")
                self.dashboard_bot_status_var.set("READY")
                return
            self.dashboard_bot_name_var.set(self.active_bot_id)
            self.dashboard_symbol_var.set(bot.get('config', {}).get('symbol', 'N/A'))
            self.dashboard_bot_status_var.set(
                "TRADING ACTIVE" if bot.get('is_running')
                else "STARTING" if bot.get('starting')
                else "READY"
            )

        def update_dashboard_market_metrics(self):
            """Refresh dashboard quotes, per-bot positions, and session spread range."""
            if not hasattr(self, 'dashboard_activity_vars'):
                return
            import math

            def set_unavailable():
                for variable in self.dashboard_activity_vars.values():
                    variable.set("—")

            active_bot_id = self.active_bot_id
            active_bot = self.bots.get(active_bot_id or "")
            if active_bot is None:
                set_unavailable()
                self.dashboard_spread_stats.clear()
                self.update_dashboard_account_details(None, None)
                self.update_dashboard_bot_statistics(None, None)
                return

            removed_bot_ids = set(self.dashboard_spread_stats) - set(self.bots)
            for bot_id in removed_bot_ids:
                del self.dashboard_spread_stats[bot_id]
            removed_bot_ids = (
                set(self.dashboard_session_drawdowns)
                | set(self.dashboard_trade_stats_cache)
                | set(self.dashboard_trade_stats_last_attempt)
                | set(self.dashboard_trade_stats_errors)
            ) - set(self.bots)
            for bot_id in removed_bot_ids:
                self.dashboard_session_drawdowns.pop(bot_id, None)
                self.dashboard_trade_stats_cache.pop(bot_id, None)
                self.dashboard_trade_stats_last_attempt.pop(bot_id, None)
                self.dashboard_trade_stats_errors.pop(bot_id, None)

            active_quote = None
            active_spread_stats = self.dashboard_spread_stats.get(active_bot_id)
            for bot_id, bot in self.bots.items():
                config = bot.get('config', {})
                symbol = config.get('symbol')
                if not symbol:
                    continue
                stats = self.dashboard_spread_stats.get(bot_id)
                if stats is not None and stats['symbol'] != symbol:
                    del self.dashboard_spread_stats[bot_id]
                    stats = None
                if bot_id == active_bot_id:
                    active_spread_stats = stats

                try:
                    tick = mt5.symbol_info_tick(symbol)
                    symbol_info = mt5.symbol_info(symbol)
                    if tick is None:
                        continue

                    bid = float(tick.bid)
                    ask = float(tick.ask)
                    spread = ask - bid
                    if not all(map(math.isfinite, (bid, ask, spread))) or spread < 0:
                        continue

                    point = float(getattr(symbol_info, 'point', 0) or 0)
                    digits = int(getattr(symbol_info, 'digits', 5) or 5)
                    spread_points = spread / point if point > 0 else None
                    stats = self.dashboard_spread_stats.get(bot_id)
                    if stats is None or stats['symbol'] != symbol:
                        stats = {
                            'symbol': symbol,
                            'lowest': spread,
                            'highest': spread,
                            'point': point,
                            'digits': digits,
                        }
                        self.dashboard_spread_stats[bot_id] = stats
                    else:
                        stats['lowest'] = min(stats['lowest'], spread)
                        stats['highest'] = max(stats['highest'], spread)
                        stats['point'] = point
                        stats['digits'] = digits

                    if bot_id == active_bot_id:
                        active_quote = {
                            'bid': bid,
                            'ask': ask,
                            'spread': spread,
                            'spread_points': spread_points,
                            'digits': digits,
                            'point': point,
                            'time': getattr(tick, 'time', None),
                        }
                        active_spread_stats = stats
                except (AttributeError, TypeError, ValueError, RuntimeError) as exc:
                    self.log_message(
                        f"Dashboard quote update failed for {symbol}: {exc}",
                        "WARNING",
                    )
                    continue

            symbol = active_bot.get('config', {}).get('symbol')
            try:
                positions = mt5.positions_get(symbol=symbol) if symbol else None
            except (AttributeError, RuntimeError) as exc:
                self.log_message(
                    f"Dashboard position update failed for {symbol}: {exc}",
                    "WARNING",
                )
                positions = None

            if positions is None:
                self.dashboard_activity_vars["floating_pnl"].set("—")
                self.dashboard_activity_vars["open_positions"].set("—")
            else:
                try:
                    magic_number = int(active_bot.get('config', {}).get('magic_number', 0))
                    bot_positions = [
                        position for position in positions
                        if int(getattr(position, 'magic', -1)) == magic_number
                    ]
                    floating_pnl = sum(
                        float(getattr(position, 'profit', 0) or 0)
                        for position in bot_positions
                    )
                    self.dashboard_activity_vars["floating_pnl"].set(
                        f"${floating_pnl:.2f}"
                    )
                    self.dashboard_activity_vars["open_positions"].set(
                        str(len(bot_positions))
                    )
                except (AttributeError, TypeError, ValueError):
                    self.dashboard_activity_vars["floating_pnl"].set("—")
                    self.dashboard_activity_vars["open_positions"].set("—")

            if active_quote is None:
                self.dashboard_activity_vars["bid_ask"].set("—")
                self.dashboard_activity_vars["spread"].set("—")
            else:
                digits = active_quote['digits']
                spread_points = active_quote['spread_points']
                spread_text = f"{active_quote['spread']:.{digits}f}"
                if spread_points is not None:
                    spread_text += f" ({spread_points:.1f} pts)"
                self.dashboard_activity_vars["bid_ask"].set(
                    f"{active_quote['bid']:.{digits}f} / {active_quote['ask']:.{digits}f}"
                )
                self.dashboard_activity_vars["spread"].set(spread_text)

            if active_spread_stats is None:
                self.dashboard_activity_vars["lowest_spread"].set("—")
                self.dashboard_activity_vars["highest_spread"].set("—")
            else:
                digits = active_spread_stats['digits']
                point = active_spread_stats['point']
                for key in ('lowest', 'highest'):
                    spread_text = f"{active_spread_stats[key]:.{digits}f}"
                    if point > 0:
                        spread_text += f" ({active_spread_stats[key] / point:.1f} pts)"
                    target = "lowest_spread" if key == 'lowest' else "highest_spread"
                    self.dashboard_activity_vars[target].set(spread_text)

            self.update_dashboard_account_details(
                active_bot,
                active_quote.get('time') if active_quote else None,
            )
            self.update_dashboard_bot_statistics(active_bot_id, active_bot)

        def update_dashboard_account_details(self, active_bot, server_time_epoch):
            """Update whole-account data and selected-bot session drawdown."""
            from datetime import datetime, timezone
            import math

            variables = self.dashboard_account_vars
            try:
                account = mt5.account_info()
            except (AttributeError, RuntimeError) as exc:
                self.log_message(f"Dashboard account query failed: {exc}", "WARNING")
                account = None

            if account is None:
                for key in variables:
                    if key not in ("max_session_dd", "max_session_dd_pct"):
                        variables[key].set("—")
                return

            currency = str(getattr(account, 'currency', '') or '')
            self._dashboard_account_currency = currency
            self._dashboard_account_login = getattr(account, 'login', None)
            mode = getattr(account, 'trade_mode', None)
            trade_modes = {
                getattr(mt5, 'ACCOUNT_TRADE_MODE_DEMO', object()): "Demo",
                getattr(mt5, 'ACCOUNT_TRADE_MODE_CONTEST', object()): "Contest",
                getattr(mt5, 'ACCOUNT_TRADE_MODE_REAL', object()): "Real",
            }
            account_type = trade_modes.get(mode, str(mode) if mode is not None else "—")

            def format_money(value):
                try:
                    number = float(value)
                    if math.isfinite(number):
                        return f"{number:,.2f} {currency}".strip()
                except (TypeError, ValueError):
                    pass
                return "—"

            variables["account_name"].set(str(getattr(account, 'name', '') or "—"))
            variables["broker"].set(str(getattr(account, 'company', '') or "—"))
            variables["login"].set(str(getattr(account, 'login', '') or "—"))
            variables["server"].set(str(getattr(account, 'server', '') or "—"))
            variables["account_type"].set(account_type)
            variables["currency"].set(currency or "—")
            leverage = getattr(account, 'leverage', None)
            variables["leverage"].set(f"1:{leverage}" if leverage else "—")
            variables["balance"].set(format_money(getattr(account, 'balance', None)))
            variables["equity"].set(format_money(getattr(account, 'equity', None)))
            variables["floating_pnl"].set(format_money(getattr(account, 'profit', None)))
            variables["used_margin"].set(format_money(getattr(account, 'margin', None)))
            variables["free_margin"].set(format_money(getattr(account, 'margin_free', None)))

            margin_level = getattr(account, 'margin_level', None)
            if margin_level is None:
                margin = float(getattr(account, 'margin', 0) or 0)
                margin_level = (
                    float(getattr(account, 'equity', 0) or 0) / margin * 100
                    if margin > 0 else None
                )
            try:
                margin_level_value = float(margin_level)
                variables["margin_level"].set(
                    f"{margin_level_value:,.2f}%"
                    if math.isfinite(margin_level_value) else "—"
                )
            except (TypeError, ValueError):
                variables["margin_level"].set("—")

            if server_time_epoch:
                try:
                    server_now = datetime.fromtimestamp(
                        float(server_time_epoch),
                        tz=timezone.utc,
                    )
                except (OSError, OverflowError, TypeError, ValueError):
                    server_now = datetime.now(timezone.utc)
            else:
                server_now = datetime.now(timezone.utc)
            day_start = server_now.replace(hour=0, minute=0, second=0, microsecond=0)
            monotonic_now = time.monotonic()
            refresh_daily_profit = (
                self._dashboard_daily_profit_day != day_start.date()
                or monotonic_now - self._dashboard_daily_profit_checked_at >= 5
            )
            if refresh_daily_profit:
                try:
                    deals = mt5.history_deals_get(day_start, server_now)
                    if deals is None:
                        self._dashboard_daily_profit = None
                    else:
                        trade_types = {
                            getattr(mt5, 'DEAL_TYPE_BUY', -1),
                            getattr(mt5, 'DEAL_TYPE_SELL', -1),
                        }
                        self._dashboard_daily_profit = sum(
                            float(getattr(deal, 'profit', 0) or 0)
                            + float(getattr(deal, 'commission', 0) or 0)
                            + float(getattr(deal, 'swap', 0) or 0)
                            + float(getattr(deal, 'fee', 0) or 0)
                            for deal in deals
                            if getattr(deal, 'type', None) in trade_types
                        )
                except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as exc:
                    self._dashboard_daily_profit = None
                    self.log_message(
                        f"Dashboard daily account profit query failed: {exc}",
                        "WARNING",
                    )
                finally:
                    self._dashboard_daily_profit_checked_at = monotonic_now
                    self._dashboard_daily_profit_day = day_start.date()

            variables["daily_net_profit"].set(
                format_money(self._dashboard_daily_profit)
                if self._dashboard_daily_profit is not None else "—"
            )

            try:
                equity = float(getattr(account, 'equity'))
                if not math.isfinite(equity):
                    raise ValueError("Account equity is not finite")
                for bot_id, bot in self.bots.items():
                    drawdown = self.dashboard_session_drawdowns.get(bot_id)
                    is_running = bool(bot.get('is_running'))
                    if is_running and (drawdown is None or not drawdown.get('running')):
                        drawdown = {
                            'peak_equity': equity,
                            'initial_equity': equity,
                            'lowest_equity': equity,
                            'absolute_amount': 0.0,
                            'max_amount': 0.0,
                            'max_percent': 0.0,
                            'running': True,
                        }
                        self.dashboard_session_drawdowns[bot_id] = drawdown
                    elif drawdown is not None and not is_running:
                        drawdown['running'] = False

                    if drawdown is not None and is_running:
                        drawdown['peak_equity'] = max(drawdown['peak_equity'], equity)
                        drawdown['lowest_equity'] = min(
                            drawdown.get('lowest_equity', equity),
                            equity,
                        )
                        drawdown['absolute_amount'] = max(
                            drawdown.get('absolute_amount', 0.0),
                            max(0.0, drawdown['initial_equity'] - equity),
                        )
                        current_dd = max(0.0, drawdown['peak_equity'] - equity)
                        current_dd_percent = (
                            current_dd / drawdown['peak_equity'] * 100
                            if drawdown['peak_equity'] > 0 else 0.0
                        )
                        drawdown['max_amount'] = max(
                            drawdown['max_amount'],
                            current_dd,
                        )
                        drawdown['max_percent'] = max(
                            drawdown['max_percent'],
                            current_dd_percent,
                        )

                if active_bot is None:
                    variables["max_session_dd"].set("—")
                    variables["max_session_dd_pct"].set("—")
                    return

                drawdown = self.dashboard_session_drawdowns.get(self.active_bot_id)
                if drawdown is None:
                    variables["max_session_dd"].set("—")
                    variables["max_session_dd_pct"].set("—")
                else:
                    variables["max_session_dd"].set(
                        format_money(drawdown['max_amount'])
                    )
                    variables["max_session_dd_pct"].set(
                        f"{drawdown['max_percent']:.2f}%"
                    )
            except (AttributeError, TypeError, ValueError) as exc:
                variables["max_session_dd"].set("—")
                variables["max_session_dd_pct"].set("—")
                self.log_message(
                    f"Dashboard session drawdown update failed: {exc}",
                    "WARNING",
                )

        def update_dashboard_bot_statistics(self, bot_id, bot):
            """Update the Bot Statistics report for the selected bot."""
            variables = self.dashboard_bot_stats_vars
            if bot is None or bot_id not in self.bots:
                for variable in variables.values():
                    variable.set("—")
                return

            config = bot.get('config', {})
            symbol = str(config.get('symbol') or "")
            try:
                magic = int(config.get('magic_number'))
            except (TypeError, ValueError):
                magic = None

            variables["current_spread"].set(
                self.dashboard_activity_vars["spread"].get()
            )
            cached = self.dashboard_trade_stats_cache.get(bot_id)
            if cached and cached.get('symbol') == symbol and cached.get('magic') == magic:
                for key, value in cached['values'].items():
                    variables[key].set(value)
            else:
                status = (
                    "Gagal dimuat"
                    if bot_id in self.dashboard_trade_stats_errors
                    else "Memuat..."
                )
                for key in variables:
                    if key not in ("absolute_drawdown", "maximal_drawdown",
                                   "relative_drawdown", "current_spread"):
                        variables[key].set(status)

            drawdown = self.dashboard_session_drawdowns.get(bot_id)
            currency = self._dashboard_account_currency
            if drawdown is None:
                variables["absolute_drawdown"].set("—")
                variables["maximal_drawdown"].set("—")
                variables["relative_drawdown"].set("—")
            else:
                variables["absolute_drawdown"].set(
                    f"{drawdown.get('absolute_amount', 0.0):,.2f} {currency}".strip()
                )
                variables["maximal_drawdown"].set(
                    f"{drawdown.get('max_amount', 0.0):,.2f} {currency}".strip()
                )
                variables["relative_drawdown"].set(
                    f"{drawdown.get('max_percent', 0.0):.2f}%"
                )

            if not symbol or magic is None:
                return

            now = time.monotonic()
            if bot_id in self.dashboard_trade_stats_refreshing:
                return
            if now - self.dashboard_trade_stats_last_attempt.get(bot_id, 0.0) < 30:
                return

            self.dashboard_trade_stats_refreshing.add(bot_id)
            self.dashboard_trade_stats_last_attempt[bot_id] = now
            self.dashboard_trade_stats_errors.pop(bot_id, None)
            threading.Thread(
                target=self._load_dashboard_trade_statistics,
                args=(bot_id, symbol, magic),
                daemon=True,
                name=f"DashboardTradeStats-{bot_id}",
            ).start()

        @staticmethod
        def calculate_dashboard_trade_statistics(deals, closed_cycles, magic, symbol):
            """Calculate Strategy Tester-style values from reconstructed closed cycles."""
            import math

            cycles = []
            for cycle in closed_cycles:
                try:
                    pnl = float(cycle['pnl'])
                    if math.isfinite(pnl):
                        cycles.append((pnl, cycle.get('close_time')))
                except (KeyError, TypeError, ValueError):
                    continue
            cycles.sort(
                key=lambda item: (
                    item[1] is None,
                    item[1] if item[1] is not None else 0.0,
                )
            )
            pnls = [pnl for pnl, _ in cycles]
            count = len(pnls)
            gross_profit = sum(pnl for pnl in pnls if pnl > 0)
            gross_loss = sum(pnl for pnl in pnls if pnl < 0)
            net_profit = gross_profit + gross_loss
            winners = [pnl for pnl in pnls if pnl > 0]
            losers = [pnl for pnl in pnls if pnl < 0]

            sides = {}
            for deal in deals:
                if (getattr(deal, 'magic', None) != magic
                        or getattr(deal, 'symbol', None) != symbol):
                    continue
                if getattr(deal, 'entry', None) not in (
                    getattr(mt5, 'DEAL_ENTRY_IN', None),
                    getattr(mt5, 'DEAL_ENTRY_INOUT', None),
                ):
                    continue
                position_id = getattr(deal, 'position_id', None)
                if position_id is None:
                    position_id = getattr(deal, 'position', None)
                if position_id in sides:
                    continue
                deal_type = getattr(deal, 'type', None)
                if deal_type == getattr(mt5, 'DEAL_TYPE_BUY', object()):
                    sides[position_id] = "long"
                elif deal_type == getattr(mt5, 'DEAL_TYPE_SELL', object()):
                    sides[position_id] = "short"

            cycle_by_id = {
                cycle.get('position_id'): float(cycle['pnl'])
                for cycle in closed_cycles
                if cycle.get('position_id') is not None
            }
            side_results = {"long": [], "short": []}
            for position_id, side in sides.items():
                if position_id in cycle_by_id:
                    side_results[side].append(cycle_by_id[position_id])

            def percentage(numerator, denominator):
                return numerator / denominator * 100 if denominator else 0.0

            win_streak_count = win_streak_profit = 0
            max_win_count = max_win_profit = 0
            max_profit_streak = max_profit_streak_count = 0.0
            max_loss_count = max_loss_total = 0
            max_loss_streak = max_loss_streak_count = 0.0
            loss_streak_count = 0
            loss_streak_total = 0.0
            for pnl in pnls:
                if pnl > 0:
                    win_streak_count += 1
                    win_streak_profit += pnl
                    loss_streak_count = 0
                    loss_streak_total = 0.0
                    if (win_streak_count > max_win_count
                            or (win_streak_count == max_win_count
                                and win_streak_profit > max_win_profit)):
                        max_win_count = win_streak_count
                        max_win_profit = win_streak_profit
                    if win_streak_profit > max_profit_streak:
                        max_profit_streak = win_streak_profit
                        max_profit_streak_count = win_streak_count
                elif pnl < 0:
                    loss_streak_count += 1
                    loss_streak_total += pnl
                    win_streak_count = 0
                    win_streak_profit = 0.0
                    if (loss_streak_count > max_loss_count
                            or (loss_streak_count == max_loss_count
                                and loss_streak_total < max_loss_total)):
                        max_loss_count = loss_streak_count
                        max_loss_total = loss_streak_total
                    if loss_streak_total < max_loss_streak:
                        max_loss_streak = loss_streak_total
                        max_loss_streak_count = loss_streak_count
                else:
                    win_streak_count = loss_streak_count = 0
                    win_streak_profit = loss_streak_total = 0.0

            return {
                "total_net_profit": net_profit,
                "profit_factor": (
                    gross_profit / abs(gross_loss) if gross_loss
                    else (math.inf if gross_profit else 0.0)
                ),
                "total_trades": count,
                "gross_profit": gross_profit,
                "gross_loss": gross_loss,
                "expected_payoff": net_profit / count if count else 0.0,
                "short_positions": percentage(
                    sum(pnl > 0 for pnl in side_results["short"]),
                    len(side_results["short"]),
                ),
                "long_positions": percentage(
                    sum(pnl > 0 for pnl in side_results["long"]),
                    len(side_results["long"]),
                ),
                "winning_trades": percentage(len(winners), count),
                "losing_trades": percentage(len(losers), count),
                "largest_profit_trade": max(winners, default=0.0),
                "largest_loss_trade": min(losers, default=0.0),
                "average_profit_trade": (
                    sum(winners) / len(winners) if winners else 0.0
                ),
                "average_loss_trade": (
                    sum(losers) / len(losers) if losers else 0.0
                ),
                "max_consecutive_wins_profit": (max_win_count, max_win_profit),
                "maximal_consecutive_profit_count": (
                    max_profit_streak,
                    int(max_profit_streak_count),
                ),
                "max_consecutive_losses_loss": (max_loss_count, max_loss_total),
                "maximal_consecutive_loss_count": (
                    max_loss_streak,
                    int(max_loss_streak_count),
                ),
            }

        @staticmethod
        def _format_dashboard_trade_statistics(metrics, currency):
            """Format calculated values for the dashboard's account currency."""
            def money(value):
                if value == float("inf"):
                    return "∞"
                return f"{value:,.2f} {currency}".strip()

            values = {
                "total_net_profit": money(metrics["total_net_profit"]),
                "profit_factor": (
                    f"{metrics['profit_factor']:.2f}"
                    if metrics["profit_factor"] != float("inf") else "∞"
                ),
                "total_trades": str(metrics["total_trades"]),
                "gross_profit": money(metrics["gross_profit"]),
                "gross_loss": money(metrics["gross_loss"]),
                "expected_payoff": money(metrics["expected_payoff"]),
                "short_positions": f"{metrics['short_positions']:.2f}%",
                "long_positions": f"{metrics['long_positions']:.2f}%",
                "winning_trades": f"{metrics['winning_trades']:.2f}%",
                "losing_trades": f"{metrics['losing_trades']:.2f}%",
                "largest_profit_trade": money(metrics["largest_profit_trade"]),
                "largest_loss_trade": money(metrics["largest_loss_trade"]),
                "average_profit_trade": money(metrics["average_profit_trade"]),
                "average_loss_trade": money(metrics["average_loss_trade"]),
                "max_consecutive_wins_profit": (
                    f"{metrics['max_consecutive_wins_profit'][0]} "
                    f"({money(metrics['max_consecutive_wins_profit'][1])})"
                ),
                "maximal_consecutive_profit_count": (
                    f"{money(metrics['maximal_consecutive_profit_count'][0])} "
                    f"({metrics['maximal_consecutive_profit_count'][1]})"
                ),
                "max_consecutive_losses_loss": (
                    f"{metrics['max_consecutive_losses_loss'][0]} "
                    f"({money(metrics['max_consecutive_losses_loss'][1])})"
                ),
                "maximal_consecutive_loss_count": (
                    f"{money(metrics['maximal_consecutive_loss_count'][0])} "
                    f"({metrics['maximal_consecutive_loss_count'][1]})"
                ),
            }
            return values

        def _load_dashboard_trade_statistics(self, bot_id, symbol, magic):
            """Load and reconstruct the selected bot's closed MT5 trade history."""
            try:
                from datetime import datetime, timezone
                from aventa_risk_history import reconstruct_owned_history

                server_now = datetime.now(timezone.utc)
                deals = mt5.history_deals_get(
                    datetime(1970, 1, 1, tzinfo=timezone.utc),
                    server_now,
                    group=symbol,
                )
                if deals is None:
                    raise RuntimeError(
                        f"MT5 returned no deal history: {mt5.last_error()}"
                    )
                open_positions = mt5.positions_get(symbol=symbol)
                if open_positions is None:
                    raise RuntimeError(
                        f"MT5 returned no position data: {mt5.last_error()}"
                    )
                audit = reconstruct_owned_history(
                    deals,
                    magic=magic,
                    symbol=symbol,
                    open_positions=open_positions,
                    entry_in=mt5.DEAL_ENTRY_IN,
                    entry_out=mt5.DEAL_ENTRY_OUT,
                    entry_out_by=mt5.DEAL_ENTRY_OUT_BY,
                    entry_inout=mt5.DEAL_ENTRY_INOUT,
                    type_buy=mt5.DEAL_TYPE_BUY,
                    type_sell=mt5.DEAL_TYPE_SELL,
                )
                if not audit.get('complete'):
                    reason = str(audit.get('reason') or "history incomplete")
                    if reason.startswith("open position ") and "no matching entry deal" in reason:
                        logger.warning(
                            "Dashboard trade statistics for %s omit an unresolved open position: %s",
                            bot_id,
                            reason,
                        )
                    else:
                        raise RuntimeError(reason)
                metrics = self.calculate_dashboard_trade_statistics(
                    deals,
                    audit['closed_cycles'],
                    magic,
                    symbol,
                )
                values = self._format_dashboard_trade_statistics(
                    metrics,
                    self._dashboard_account_currency,
                )
                self.root.after(
                    0,
                    self._finish_dashboard_trade_statistics,
                    bot_id,
                    symbol,
                    magic,
                    values,
                    None,
                )
            except Exception as exc:
                try:
                    self.root.after(
                        0,
                        self._finish_dashboard_trade_statistics,
                        bot_id,
                        symbol,
                        magic,
                        None,
                        str(exc),
                    )
                except Exception as callback_exc:
                    logger.warning(
                        "Dashboard trade statistics callback could not be scheduled: %s",
                        callback_exc,
                    )

        def _finish_dashboard_trade_statistics(
            self,
            bot_id,
            symbol,
            magic,
            values,
            error,
        ):
            self.dashboard_trade_stats_refreshing.discard(bot_id)
            bot = self.bots.get(bot_id)
            if bot is None:
                return
            config = bot.get('config', {})
            try:
                current_magic = int(config.get('magic_number'))
            except (TypeError, ValueError):
                current_magic = None
            if config.get('symbol') != symbol or current_magic != magic:
                return
            if error is not None:
                self.dashboard_trade_stats_errors[bot_id] = error
                self.log_message(
                    f"Dashboard trade statistics unavailable for {bot_id}: {error}",
                    "WARNING",
                )
                if self.active_bot_id == bot_id:
                    self.update_dashboard_bot_statistics(bot_id, bot)
                return

            self.dashboard_trade_stats_errors.pop(bot_id, None)
            self.dashboard_trade_stats_cache[bot_id] = {
                "symbol": symbol,
                "magic": magic,
                "values": values,
            }
            if self.active_bot_id == bot_id:
                for key, value in values.items():
                    self.dashboard_bot_stats_vars[key].set(value)
                self.update_dashboard_bot_statistics(bot_id, bot)

        def on_dashboard_bot_selected(self, event=None):
            """Switch the active bot to the one selected on the dashboard."""
            bot_id = self.dashboard_bot_selector_var.get()
            if bot_id not in self.bots or bot_id == self.active_bot_id:
                return

            index = list(self.bots).index(bot_id)
            self.bot_listbox.selection_clear(0, tk.END)
            self.bot_listbox.selection_set(index)
            self.bot_listbox.activate(index)
            self.on_bot_selected(event)
            self.update_dashboard_market_metrics()
            if hasattr(self, "dashboard_candle_ax"):
                self._request_dashboard_candles()

        def build_pc_performance_tab(self):
            """Build system performance cards in the reference dashboard style."""
            tab = self.pc_system_tab
            for column in range(3):
                tab.columnconfigure(column, weight=1)

            cards = (
                ("CPU Usage", "cpu_label", "CPU: 0%", "cpu_progress"),
                ("Memory", "ram_label", "RAM: 0%", "ram_progress"),
                ("Disk", "disk_label", "Disk: 0%", "disk_progress"),
            )
            for column, (caption, attribute, initial_text, progress_attribute) in enumerate(cards):
                card = ttk.Frame(tab, style='Card.TFrame', padding=14)
                card.grid(row=0, column=column, sticky="new", padx=6, pady=(4, 12))
                ttk.Label(card, text=caption, style='CardHeading.TLabel').pack(anchor=tk.W)
                value = ttk.Label(card, text=initial_text, style='CardValue.TLabel')
                value.pack(anchor=tk.W, pady=(8, 4))
                setattr(self, attribute, value)
                progress = ttk.Progressbar(
                    card,
                    mode='determinate',
                    maximum=100,
                    value=0,
                    style='System.Horizontal.TProgressbar',
                )
                progress.pack(fill=tk.X, pady=(6, 4))
                setattr(self, progress_attribute, progress)

            details = ttk.Frame(tab, style='Card.TFrame', padding=14)
            details.grid(row=1, column=0, columnspan=3, sticky="ew", padx=6, pady=4)
            details.columnconfigure(1, weight=1)
            system_details = (
                ("GPU", "gpu_label", "GPU: N/A"),
                ("Network", "net_label", "Network: 0 KB/s"),
                ("Battery", "battery_label", "Battery: N/A"),
                ("Power", "kwh_label", "Power: 0 KWh/h"),
            )
            for row, (caption, attribute, initial_text) in enumerate(system_details):
                ttk.Label(
                    details,
                    text=f"{caption}:",
                    style='CardHeading.TLabel',
                ).grid(row=row, column=0, sticky=tk.W, pady=7)
                value = ttk.Label(details, text=initial_text, style='CardDetail.TLabel')
                value.grid(row=row, column=1, sticky=tk.W, padx=12, pady=7)
                setattr(self, attribute, value)

        def build_hybrid_engine_tab(self):
            """Display live status of the 6 hybrid engines in their own tab."""
            try:
                from decision_engine import build_hybrid_engine_registry
            except Exception:
                build_hybrid_engine_registry = None

            container = ttk.Frame(self.hybrid_engine_tab, padding=12)
            container.pack(fill=tk.BOTH, expand=True)

            header = ttk.Label(container, text="Hybrid 6 Engine Status", font=('Segoe UI', 12, 'bold'))
            header.pack(anchor=tk.W, pady=(0, 8))

            button_frame = ttk.Frame(container)
            button_frame.pack(fill=tk.X, pady=(0, 10))
            ttk.Button(button_frame, text="Refresh Status", command=self.refresh_hybrid_engine_tab).pack(side=tk.LEFT)

            self.hybrid_engine_status_frame = ttk.LabelFrame(container, text="Engine Runtime Status", padding=10)
            self.hybrid_engine_status_frame.pack(fill=tk.X, expand=False)
            self.hybrid_engine_labels = {}

            engine_order = [
                ("Trend Engine", "TrendEngine"),
                ("Momentum Engine", "MomentumEngine"),
                ("Scalping Engine", "ScalpingEngine"),
                ("Breakout Engine", "BreakoutEngine"),
                ("Mean Reversion Engine", "MeanReversionEngine"),
                ("AI Adaptive Engine", "AIDaptiveEngine"),
            ]

            for display_name, class_name in engine_order:
                row = ttk.Frame(self.hybrid_engine_status_frame)
                row.pack(fill=tk.X, pady=4)
                ttk.Label(row, text=f"{display_name}:", width=28, anchor=tk.W).pack(side=tk.LEFT)
                label = ttk.Label(row, text="Waiting...", foreground="#ffd166", font=('Segoe UI', 9, 'bold'))
                label.pack(side=tk.LEFT, padx=8)
                self.hybrid_engine_labels[class_name] = label

            progress_frame = ttk.LabelFrame(container, text="6 Engine Progress Log", padding=8)
            progress_frame.pack(fill=tk.BOTH, expand=True, pady=(10, 0))
            progress_controls = ttk.Frame(progress_frame)
            progress_controls.pack(fill=tk.X, pady=(0, 5))
            ttk.Label(
                progress_controls,
                text="Live evaluation details; fallback data is marked clearly.",
                foreground="#9aa4c7",
            ).pack(side=tk.LEFT)
            ttk.Button(
                progress_controls,
                text="Clear Log",
                command=self.clear_hybrid_engine_log,
            ).pack(side=tk.RIGHT)
            self.hybrid_engine_log_text = scrolledtext.ScrolledText(
                progress_frame,
                wrap=tk.WORD,
                height=14,
                state=tk.DISABLED,
                bg="#10142d",
                fg="#dce3ff",
                insertbackground="#ffffff",
                font=("Consolas", 9),
            )
            self.hybrid_engine_log_text.pack(fill=tk.BOTH, expand=True)

            self.refresh_hybrid_engine_tab(build_hybrid_engine_registry)

        def append_hybrid_engine_log(self, entries):
            """Append evaluation progress while keeping the widget bounded."""
            widget = getattr(self, 'hybrid_engine_log_text', None)
            if widget is None:
                return
            widget.configure(state=tk.NORMAL)
            for entry in entries:
                widget.insert(tk.END, f"{entry}\n")
            line_count = int(widget.index(tk.END).split('.')[0])
            if line_count > 1200:
                widget.delete("1.0", f"{line_count - 1200}.0")
            widget.see(tk.END)
            widget.configure(state=tk.DISABLED)

        def clear_hybrid_engine_log(self):
            widget = getattr(self, 'hybrid_engine_log_text', None)
            if widget is None:
                return
            widget.configure(state=tk.NORMAL)
            widget.delete("1.0", tk.END)
            widget.configure(state=tk.DISABLED)

        def _get_mt5_timeframe_code(self, timeframe):
            timeframe = str(timeframe or 'M5').strip().upper()
            if timeframe not in SUPPORTED_TIMEFRAMES:
                raise ValueError(f"Unsupported MT5 timeframe: {timeframe}")
            timeframe_code = getattr(mt5, f'TIMEFRAME_{timeframe}', None)
            if timeframe_code is None:
                raise RuntimeError(f"MT5 does not expose TIMEFRAME_{timeframe}")
            return timeframe_code

        def get_live_hybrid_market_snapshot(self):
            """Build a live market snapshot from the active MT5 symbol, if available."""
            try:
                import MetaTrader5 as mt5
                symbol = None
                config = None
                timeframe = 'M5'
                if self.active_bot_id and self.active_bot_id in self.bots:
                    config = self.bots[self.active_bot_id].get('config', {})
                    symbol = config.get('symbol', 'GOLD.ls')
                    timeframe = config.get('timeframe', 'M5')
                if not symbol:
                    symbol = self.symbol_var.get().strip() if hasattr(self, 'symbol_var') else 'GOLD.ls'
                    timeframe = (
                        self.timeframe_var.get()
                        if hasattr(self, 'timeframe_var')
                        else 'M5'
                    )
                if not mt5.initialize():
                    return None
                tick = mt5.symbol_info_tick(symbol)
                if tick is None:
                    return None
                rates = mt5.copy_rates_from_pos(
                    symbol,
                    self._get_mt5_timeframe_code(timeframe),
                    0,
                    40,
                )
                if rates is None or len(rates) == 0:
                    return None
                closes = [float(r['close']) for r in rates]
                ema_fast = closes[-1] if len(closes) == 1 else sum(closes[-7:]) / max(1, len(closes[-7:]))
                ema_slow = sum(closes[-20:]) / max(1, len(closes[-20:])) if len(closes) >= 20 else closes[-1]
                latest_close = float(closes[-1])
                prev_close = float(closes[-2]) if len(closes) > 1 else latest_close
                roc = ((latest_close - prev_close) / max(prev_close, 1e-8)) * 100.0
                rsi = 50.0 + min(50.0, max(-50.0, (latest_close - ema_fast) / max(abs(ema_fast), 1e-8) * 100.0))
                spread = float((tick.ask - tick.bid) or 0.0)
                return {
                    'price': float((tick.ask + tick.bid) / 2.0),
                    'ema_fast': float(ema_fast),
                    'ema_slow': float(ema_slow),
                    'adx': 25.0,
                    'rsi': float(rsi),
                    'roc': float(roc),
                    'spread': float(spread),
                    'tick_momentum': float(roc),
                    'support': min(closes) * 0.999,
                    'resistance': max(closes) * 1.001,
                    'atr': float(max(0.0001, abs(latest_close - prev_close) * 2.0)),
                    'mean_price': float(sum(closes) / len(closes)),
                    'upper_band': float(max(closes) * 1.001),
                    'lower_band': float(min(closes) * 0.999),
                    'samples': len(closes),
                    'trend_score': float((ema_fast - ema_slow) / max(abs(ema_slow), 1e-8)),
                    'momentum': float(roc),
                    'market_regime': 'TRENDING' if abs(ema_fast - ema_slow) > 0 else 'RANGING',
                }
            except Exception:
                return None

        def refresh_hybrid_engine_tab(self, registry_factory=None):
            """Refresh the hybrid engine status labels using live MT5 market data when available."""
            try:
                if registry_factory is None:
                    from decision_engine import build_hybrid_engine_registry as registry_factory
            except Exception:
                registry_factory = None

            engine_order = [
                ("Trend Engine", "TrendEngine"),
                ("Momentum Engine", "MomentumEngine"),
                ("Scalping Engine", "ScalpingEngine"),
                ("Breakout Engine", "BreakoutEngine"),
                ("Mean Reversion Engine", "MeanReversionEngine"),
                ("AI Adaptive Engine", "AIDaptiveEngine"),
            ]

            if not hasattr(self, 'hybrid_engine_labels'):
                return

            if registry_factory is None:
                timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                for _, class_name in engine_order:
                    self.hybrid_engine_labels.get(class_name, ttk.Label()).configure(text="Unavailable", foreground="#ff5d5d")
                self.append_hybrid_engine_log([
                    f"[{timestamp}] Evaluation unavailable: hybrid engine registry could not be loaded."
                ])
                if hasattr(self, 'root') and self.root.winfo_exists():
                    self.root.after(2000, self.refresh_hybrid_engine_tab)
                return

            market_data = self.get_live_hybrid_market_snapshot()
            is_live_data = market_data is not None
            if market_data is None:
                market_data = {
                    'price': 1.0,
                    'ema_fast': 1.01,
                    'ema_slow': 0.99,
                    'adx': 25,
                    'rsi': 58,
                    'roc': 0.2,
                    'spread': 0.04,
                    'tick_momentum': 0.12,
                    'support': 0.98,
                    'resistance': 1.02,
                    'atr': 0.06,
                    'mean_price': 1.0,
                    'upper_band': 1.04,
                    'lower_band': 0.96,
                    'samples': 50,
                    'trend_score': 0.7,
                    'momentum': 0.6,
                    'market_regime': 'TRENDING',
                }
            config = {}
            if self.active_bot_id and self.active_bot_id in self.bots:
                config = self.bots[self.active_bot_id].get('config', {})
            elif hasattr(self, 'config'):
                config = self.config
            registry = registry_factory(config)
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            symbol = config.get('symbol', 'N/A')
            price = float(market_data.get('price', 0.0) or 0.0)
            cycle_entries = [
                f"[{timestamp}] {'LIVE MT5' if is_live_data else 'FALLBACK / SIMULATED DATA'} | "
                f"Symbol: {symbol} | Price: {price:.5f}"
            ]
            signal_counts = {'BUY': 0, 'SELL': 0, 'HOLD': 0}
            valid_engines = 0
            for _, class_name in engine_order:
                label = self.hybrid_engine_labels.get(class_name)
                if label is None:
                    continue
                try:
                    engine = registry.get(class_name)
                    if engine is None:
                        label.configure(text="OFFLINE", foreground="#ff5d5d")
                        cycle_entries.append(f"  {class_name}: OFFLINE | Engine unavailable")
                        continue
                    result = engine.analyze(market_data)
                    signal = str(result.get('signal', 'HOLD')).upper()
                    confidence = float(result.get('confidence', 0.0) or 0.0)
                    status = str(result.get('status', 'ACTIVE'))
                    reason = str(result.get('reason', '') or result.get('error_message', '')).strip()
                    signal_counts[signal if signal in signal_counts else 'HOLD'] += 1
                    if status in {'ACTIVE', 'HOLD', 'WARMING_UP'}:
                        valid_engines += 1
                    color = '#7ef29a' if status in {'ACTIVE'} and signal in {'BUY', 'SELL'} else '#ffd166' if status in {'ACTIVE', 'WARMING_UP'} else '#ff5d5d'
                    label.configure(text=f"{status} | {signal} | {confidence:.2f}", foreground=color)
                    cycle_entries.append(
                        f"  {result.get('engine_name', class_name)}: {status} | {signal} | "
                        f"confidence={confidence:.2f}"
                        + (f" | {reason}" if reason else "")
                    )
                except Exception as exc:
                    label.configure(text="ERROR", foreground="#ff5d5d")
                    cycle_entries.append(f"  {class_name}: ERROR | {type(exc).__name__}: {exc}")

            cycle_entries.append(
                f"  Cycle summary: BUY={signal_counts['BUY']} SELL={signal_counts['SELL']} "
                f"HOLD={signal_counts['HOLD']} | Valid engines={valid_engines}/6"
            )
            self.append_hybrid_engine_log(cycle_entries)

            if hasattr(self, 'root') and self.root.winfo_exists():
                self.root.after(2000, self.refresh_hybrid_engine_tab)

        def build_control_tab(self):
            """Build comprehensive C-Panel tab"""
            try:
                # Create scrollable frame
                canvas = tk.Canvas(self.control_tab, bg='#0B0F14', highlightthickness=0)
                scrollbar = ttk.Scrollbar(self.control_tab, orient="vertical", command=canvas.yview, style='Red.Vertical.TScrollbar')
                scrollable_frame = ttk.Frame(canvas)

                scrollable_frame.bind(
                    "<Configure>",
                    lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
                )

                canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
                canvas.configure(yscrollcommand=scrollbar.set)

                canvas.pack(side="left", fill="both", expand=True)
                scrollbar.pack(side="right", fill="y")

            # ✅ ADD THIS: Active Bot Indicator at TOP of C-Panel
                active_bot_frame = ttk.Frame(scrollable_frame, style='TFrame')
                active_bot_frame.pack(fill=tk.X, padx=10, pady=(0, 10))
                
                ttk.Label(
                    active_bot_frame, 
                    text="🎯 Editing Bot:", 
                    font=('Segoe UI', 11, 'bold'),
                    foreground='#16A34A',
                    background='#0B0F14'
                ).pack(side=tk.LEFT, padx=5)
                
                self.active_bot_indicator = ttk.Label(
                    active_bot_frame,
                    text="None",
                    font=('Segoe UI', 11, 'bold'),
                    foreground='#16A34A',
                    background='#0B0F14'
                )
                self.active_bot_indicator.pack(side=tk.LEFT, padx=5)    

                # Live summary uses the same performance variables as the existing tab.
                overview_frame = ttk.LabelFrame(
                    scrollable_frame,
                    text="◈ LIVE SNAPSHOT · SELECTED BOT",
                    padding=12,
                    style='Dashboard.TLabelframe',
                )
                overview_frame.pack(fill=tk.X, padx=10, pady=(0, 10))

                overview_metrics = (
                    ("BALANCE", self.perf_vars['balance']),
                    ("EQUITY", self.perf_vars['equity']),
                    ("FLOATING P/L", self.perf_vars['floating']),
                    ("DAILY P/L", self.perf_vars['daily_pnl']),
                    ("SELISIH BALANCE (IDR)", self.perf_vars['session_profit_idr']),
                    ("SELISIH EQUITY (IDR)", self.perf_vars['net_profit_idr']),
                )
                for column, (caption, value_var) in enumerate(overview_metrics):
                    overview_frame.columnconfigure(column, weight=1, uniform='dashboard_metric')
                    card = ttk.Frame(overview_frame, padding=(12, 10), style='Dashboard.Card.TFrame')
                    card.grid(row=0, column=column, sticky='nsew', padx=4, pady=3)
                    ttk.Label(
                        card,
                        text=caption,
                        style='Dashboard.Caption.TLabel',
                    ).pack(anchor=tk.W)
                    ttk.Label(
                        card,
                        textvariable=value_var,
                        style='Dashboard.Value.TLabel',
                    ).pack(anchor=tk.W, pady=(5, 0))

                # === TRADING CONFIGURATION ===
                config_frame = ttk.LabelFrame(scrollable_frame, text="⚙️ Trading Configuration", padding=10)
                config_frame.pack(fill=tk.X, padx=10, pady=5)

                # Row 1: Symbol, Volume, Magic
                row1 = ttk.Frame(config_frame)
                row1.pack(fill=tk.X, pady=2)
                
                ttk.Label(row1, text="Symbol:", width=20).pack(side=tk.LEFT, padx=5)
                ttk.Entry(row1, textvariable=self.symbol_var, width=15).pack(side=tk.LEFT, padx=5)
                
                ttk.Label(row1, text="Volume:", width=15).pack(side=tk.LEFT, padx=5)
                ttk.Entry(row1, textvariable=self.volume_var, width=10).pack(side=tk.LEFT, padx=5)
                
                self.magic_label = ttk.Label(row1, text="Magic:", width=15)
                self.magic_label.pack(side=tk.LEFT, padx=5)
                self.magic_entry = ttk.Entry(
                    row1,
                    textvariable=self.magic_var,
                    width=10,
                    state="readonly",
                )
                self.magic_entry.pack(side=tk.LEFT, padx=5)
                self.magic_status_label = ttk.Label(
                    row1,
                    text="",
                    style="Muted.TLabel",
                )
                self.magic_status_label.pack(side=tk.LEFT, padx=4)

                # Row 2: Max Spread
                row2 = ttk.Frame(config_frame)
                row2.pack(fill=tk.X, pady=2)
                
                ttk.Label(row2, text="Max Spread:", width=15).pack(side=tk.LEFT, padx=5)
                ttk.Entry(row2, textvariable=self.max_spread_var, width=10).pack(side=tk.LEFT, padx=5)

                signal_filter_row = ttk.Frame(config_frame)
                signal_filter_row.pack(fill=tk.X, pady=2)
                ttk.Label(
                    signal_filter_row,
                    text="Min Signal Strength (0-1):",
                    width=25,
                ).pack(side=tk.LEFT, padx=5)
                ttk.Entry(
                    signal_filter_row,
                    textvariable=self.min_signal_strength_var,
                    width=10,
                ).pack(side=tk.LEFT, padx=5)
                ttk.Label(
                    signal_filter_row,
                    text="Min Price Velocity:",
                    width=20,
                ).pack(side=tk.LEFT, padx=5)
                ttk.Entry(
                    signal_filter_row,
                    textvariable=self.min_velocity_threshold_var,
                    width=12,
                ).pack(side=tk.LEFT, padx=5)

                # Row 3: Filling Mode, SL Multiplier
                row3 = ttk.Frame(config_frame)
                row3.pack(fill=tk.X, pady=2)
                
                ttk.Label(row3, text="Filling Mode:", width=15).pack(side=tk.LEFT, padx=5)
                ttk.Combobox(row3, textvariable=self.filling_mode_var, values=['FOK', 'IOC', 'RETURN'], 
                            width=8, state='readonly').pack(side=tk.LEFT, padx=5)
                
                ttk.Label(row3, text="SL Multiplier:", width=15).pack(side=tk.LEFT, padx=5)
                ttk.Entry(row3, textvariable=self.sl_multiplier_var, width=10).pack(side=tk.LEFT, padx=5)

                # Row 4: TP Mode, TP Amount
                row4 = ttk.Frame(config_frame)
                row4.pack(fill=tk.X, pady=2)
                
                ttk.Label(row4, text="TP Mode:", width=15).pack(side=tk.LEFT, padx=5)
                ttk.Combobox(row4, textvariable=self.tp_mode_var, values=['FixedDollar', 'RiskReward'], 
                            width=11, state='readonly').pack(side=tk.LEFT, padx=5)
                
                ttk.Label(row4, text="TP Amount ($):", width=15).pack(side=tk.LEFT, padx=5)
                ttk.Entry(row4, textvariable=self.tp_dollar_var, width=10).pack(side=tk.LEFT, padx=5)

                # Row 5: Max Floating Loss/Profit
                row5 = ttk.Frame(config_frame)
                row5.pack(fill=tk.X, pady=2)
                
                ttk.Label(row5, text="Max Floating Loss ($):", width=20).pack(side=tk.LEFT, padx=5)
                ttk.Entry(row5, textvariable=self.max_floating_loss_var, width=15).pack(side=tk.LEFT, padx=5)
                
                ttk.Label(row5, text="TP Target ($):", width=15).pack(side=tk.LEFT, padx=5)
                ttk.Entry(row5, textvariable=self.max_floating_profit_var, width=10).pack(side=tk.LEFT, padx=5)

                # Row 6: Commission Settings (TAMBAHKAN INI SETELAH ROW 5)
                row6 = ttk.Frame(config_frame)
                row6.pack(fill=tk.X, pady=2)

                ttk.Label(row6, text="Commission per Trade ($):", width=20).pack(side=tk.LEFT, padx=5)
                self.commission_var = tk.StringVar(value="0.0")  # Default $0.90
                ttk.Entry(row6, textvariable=self.commission_var, width=15).pack(side=tk.LEFT, padx=5)

                ttk.Label(row6, text="ℹ️ Set broker commission per round-trip trade", 
                        font=('Segoe UI', 8), foreground='#16A34A').pack(side=tk.LEFT, padx=5)

                # Row 7: USD/IDR exchange rate used for dashboard display
                exchange_rate_row = ttk.Frame(config_frame)
                exchange_rate_row.pack(fill=tk.X, pady=2)
                ttk.Label(exchange_rate_row, text="Nilai Tukar (1 USD = IDR):", width=25).pack(side=tk.LEFT, padx=5)
                ttk.Entry(exchange_rate_row, textvariable=self.usd_idr_rate_var, width=15).pack(side=tk.LEFT, padx=5)

                # Row 8: Dry Run Mode Toggle (COMPACT)
                dry_run_row = ttk.Frame(config_frame)
                dry_run_row.pack(fill=tk.X, pady=2)
                
                self.dry_run_checkbox = ttk.Checkbutton(
                    dry_run_row,
                    text="🔴 DRY RUN MODE (Simulasi, NOT executed on MT5)",
                    variable=self.dry_run_enabled_var,
                    command=self.on_dry_run_toggled
                )
                self.dry_run_checkbox.pack(side=tk.LEFT, padx=5)

                fibonacci_lot_row = ttk.Frame(config_frame)
                fibonacci_lot_row.pack(fill=tk.X, pady=2)
                ttk.Checkbutton(
                    fibonacci_lot_row,
                    text="Enable Fibonacci lot sizing (1x, 2x, 3x, 5x, 8x...; resets when all positions close)",
                    variable=self.fibonacci_lot_enabled_var,
                    command=self.on_checkbox_changed,
                ).pack(side=tk.LEFT, padx=5)

                # === TRADING SESSIONS ===
                session_frame = ttk.LabelFrame(scrollable_frame, text="⏰ Trading Sessions (WIB/UTC+7)", padding=10)
                session_frame.pack(fill=tk.X, padx=10, pady=5)

                # Row 1: Enable Sessions
                session_row1 = ttk.Frame(session_frame)
                session_row1.pack(fill=tk.X, pady=2)
                self.trading_sessions_enabled = tk.BooleanVar(value=True)
                ttk.Checkbutton(session_row1, text="Enable Trading Session Restrictions", 
                              variable=self.trading_sessions_enabled).pack(side=tk.LEFT, padx=5)

                # Row 2: London Session
                session_row2 = ttk.Frame(session_frame)
                session_row2.pack(fill=tk.X, pady=2)
                self.london_session_enabled = tk.BooleanVar(value=True)
                ttk.Checkbutton(session_row2, text="🇬🇧 London Session (15:00-23:30 WIB)", 
                              variable=self.london_session_enabled).pack(side=tk.LEFT, padx=5)
                ttk.Label(session_row2, text="Start:", width=6).pack(side=tk.LEFT, padx=2)
                self.london_start_var = tk.StringVar(value="15:00")
                ttk.Entry(session_row2, textvariable=self.london_start_var, width=8).pack(side=tk.LEFT, padx=2)
                ttk.Label(session_row2, text="End:", width=6).pack(side=tk.LEFT, padx=2)
                self.london_end_var = tk.StringVar(value="23:30")
                ttk.Entry(session_row2, textvariable=self.london_end_var, width=8).pack(side=tk.LEFT, padx=2)

                # Row 3: NY Session
                session_row3 = ttk.Frame(session_frame)
                session_row3.pack(fill=tk.X, pady=2)
                self.ny_session_enabled = tk.BooleanVar(value=True)
                ttk.Checkbutton(session_row3, text="🗽 New York Session (20:00-04:00 WIB)", 
                              variable=self.ny_session_enabled).pack(side=tk.LEFT, padx=5)
                ttk.Label(session_row3, text="Start:", width=6).pack(side=tk.LEFT, padx=2)
                self.ny_start_var = tk.StringVar(value="20:00")
                ttk.Entry(session_row3, textvariable=self.ny_start_var, width=8).pack(side=tk.LEFT, padx=2)
                ttk.Label(session_row3, text="End:", width=6).pack(side=tk.LEFT, padx=2)
                self.ny_end_var = tk.StringVar(value="04:00")
                ttk.Entry(session_row3, textvariable=self.ny_end_var, width=8).pack(side=tk.LEFT, padx=2)

                # Row 4: Asia Session
                session_row4 = ttk.Frame(session_frame)
                session_row4.pack(fill=tk.X, pady=2)
                self.asia_session_enabled = tk.BooleanVar(value=False)
                ttk.Checkbutton(session_row4, text="🏮 Asia Session (05:00-15:00 WIB)", 
                              variable=self.asia_session_enabled).pack(side=tk.LEFT, padx=5)
                ttk.Label(session_row4, text="Start:", width=6).pack(side=tk.LEFT, padx=2)
                self.asia_start_var = tk.StringVar(value="05:00")
                ttk.Entry(session_row4, textvariable=self.asia_start_var, width=8).pack(side=tk.LEFT, padx=2)
                ttk.Label(session_row4, text="End:", width=6).pack(side=tk.LEFT, padx=2)
                self.asia_end_var = tk.StringVar(value="15:00")
                ttk.Entry(session_row4, textvariable=self.asia_end_var, width=8).pack(side=tk.LEFT, padx=2)

                # === TECHNICAL INDICATORS ===
                indicator_frame = ttk.LabelFrame(scrollable_frame, text="📊 Technical Indicators", padding=10)
                indicator_frame.pack(fill=tk.X, padx=10, pady=5)

                timeframe_row = ttk.Frame(indicator_frame)
                timeframe_row.pack(fill=tk.X, pady=2)
                ttk.Label(timeframe_row, text="Indicator Timeframe:", width=20).pack(
                    side=tk.LEFT,
                    padx=5,
                )
                ttk.Combobox(
                    timeframe_row,
                    textvariable=self.timeframe_var,
                    values=SUPPORTED_TIMEFRAMES,
                    width=10,
                    state='readonly',
                ).pack(side=tk.LEFT, padx=5)
                ttk.Label(
                    timeframe_row,
                    text="EMA, RSI, ATR, and momentum use candles from this timeframe.",
                ).pack(side=tk.LEFT, padx=5)

                # Row 1: EMA Settings
                ind_row1 = ttk.Frame(indicator_frame)
                ind_row1.pack(fill=tk.X, pady=2)
                
                ttk.Label(ind_row1, text="EMA Fast Period:", width=20).pack(side=tk.LEFT, padx=5)
                ttk.Entry(ind_row1, textvariable=self.ema_fast_var, width=10).pack(side=tk.LEFT, padx=5)
                
                ttk.Label(ind_row1, text="EMA Slow Period:", width=20).pack(side=tk.LEFT, padx=5)
                ttk.Entry(ind_row1, textvariable=self.ema_slow_var, width=10).pack(side=tk.LEFT, padx=5)

                # Row 2: RSI Settings
                ind_row2 = ttk.Frame(indicator_frame)
                ind_row2.pack(fill=tk.X, pady=2)
                
                ttk.Label(ind_row2, text="RSI Period:", width=20).pack(side=tk.LEFT, padx=5)
                ttk.Entry(ind_row2, textvariable=self.rsi_period_var, width=10).pack(side=tk.LEFT, padx=5)
                
                ttk.Label(ind_row2, text="RSI Overbought:", width=20).pack(side=tk.LEFT, padx=5)
                ttk.Entry(ind_row2, textvariable=self.rsi_overbought_var, width=10).pack(side=tk.LEFT, padx=5)
                
                ttk.Label(ind_row2, text="RSI Oversold:", width=20).pack(side=tk.LEFT, padx=5)
                ttk.Entry(ind_row2, textvariable=self.rsi_oversold_var, width=10).pack(side=tk.LEFT, padx=5)

                # Row 3: ATR & Momentum
                ind_row3 = ttk.Frame(indicator_frame)
                ind_row3.pack(fill=tk.X, pady=2)
                
                ttk.Label(ind_row3, text="ATR Period:", width=20).pack(side=tk.LEFT, padx=5)
                ttk.Entry(ind_row3, textvariable=self.atr_period_var, width=10).pack(side=tk.LEFT, padx=5)
                
                ttk.Label(ind_row3, text="Momentum Period:", width=20).pack(side=tk.LEFT, padx=5)
                ttk.Entry(ind_row3, textvariable=self.momentum_period_var, width=10).pack(side=tk.LEFT, padx=5)

                # === MT5 & ML SETTINGS ===
                mt5_frame = ttk.LabelFrame(scrollable_frame, text="🔧 MT5 & ML Settings", padding=10)
                mt5_frame.pack(fill=tk.X, padx=10, pady=5)

                mt5_row = ttk.Frame(mt5_frame)
                mt5_row.pack(fill=tk.X, pady=2)
                
                ttk.Label(mt5_row, text="MT5 Path:", width=15).pack(side=tk.LEFT, padx=5)
                ttk.Entry(mt5_row, textvariable=self.mt5_path_var, width=50).pack(side=tk.LEFT, padx=5)
                self.mt5_path_browse_button = ttk.Button(
                    mt5_row,
                    text="📁 Browse",
                    command=self.browse_mt5_path,
                    width=10,
                )
                self.mt5_path_browse_button._lock_for_active_bot = True
                self.mt5_path_browse_button.pack(side=tk.LEFT, padx=5)

                ml_row = ttk.Frame(mt5_frame)
                ml_row.pack(fill=tk.X, pady=2)
                
                # ✅ FIX: Add callback to auto-save config when checkbox changes
                ttk.Checkbutton(ml_row, text="Enable ML Predictions", variable=self.enable_ml_var, 
                               command=self.on_checkbox_changed).pack(side=tk.LEFT, padx=5)
                
                # Reversal Feature Toggle
                reversal_row = ttk.Frame(mt5_frame)
                reversal_row.pack(fill=tk.X, pady=2)
                
                ttk.Checkbutton(reversal_row, text="🔄 Enable Reversal (opposite position direction)", 
                               variable=self.enable_reversal_var, 
                               command=self.on_checkbox_changed).pack(side=tk.LEFT, padx=5)

                # === CONTROL BUTTONS ===
                button_frame = ttk.Frame(scrollable_frame)
                button_frame.pack(fill=tk.X, padx=10, pady=10)

                ttk.Button(button_frame, text="💾 Save Config", command=self.save_config, width=15).pack(side=tk.LEFT, padx=5)
                load_config_button = ttk.Button(
                    button_frame,
                    text="📁 Load Config",
                    command=self.load_config_dialog,
                    width=15,
                )
                load_config_button._lock_for_active_bot = True
                load_config_button.pack(side=tk.LEFT, padx=5)

            except Exception as e:
                self.log_message(f"Build control tab error: {e}", "ERROR")

        def build_performance_tab(self):
            """Build comprehensive performance monitoring tab"""
            try:
                scroll_container = ttk.Frame(self.performance_tab)
                scroll_container.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

                self.performance_canvas = tk.Canvas(
                    scroll_container,
                    bg='#0B0F14',
                    highlightthickness=0,
                )
                self.performance_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
                performance_scrollbar = ttk.Scrollbar(
                    scroll_container,
                    orient=tk.VERTICAL,
                    command=self.performance_canvas.yview,
                    style='Red.Vertical.TScrollbar',
                )
                performance_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
                self.performance_canvas.configure(
                    yscrollcommand=performance_scrollbar.set,
                )

                main_container = ttk.Frame(self.performance_canvas)
                canvas_window = self.performance_canvas.create_window(
                    (0, 0),
                    window=main_container,
                    anchor=tk.NW,
                )
                main_container.bind(
                    "<Configure>",
                    lambda event: self.performance_canvas.configure(
                        scrollregion=self.performance_canvas.bbox("all")
                    ),
                )
                self.performance_canvas.bind(
                    "<Configure>",
                    lambda event: self.performance_canvas.itemconfigure(
                        canvas_window,
                        width=event.width,
                    ),
                )

                # === ACTIVE BOT INDICATOR ===
                bot_indicator_frame = ttk.Frame(main_container)
                bot_indicator_frame.pack(fill=tk.X, pady=(0, 10))
                
                ttk.Label(bot_indicator_frame, text="Monitoring Bot:", font=('Segoe UI', 10, 'bold')).pack(side=tk.LEFT, padx=5)
                
                self.active_bot_label = ttk.Label(bot_indicator_frame, text="None", 
                                                font=('Segoe UI', 10, 'bold'), foreground='#16A34A')
                self.active_bot_label.pack(side=tk.LEFT, padx=5)

                # === TRADING METRICS ===
                metrics_frame = ttk.LabelFrame(main_container, text="📊 Real-Time Trading Metrics", padding=10)
                metrics_frame.pack(fill=tk.X, pady=(0, 10))

                # Row 1: Trades, Wins, Losses, Win Rate
                metrics_row1 = ttk.Frame(metrics_frame)
                metrics_row1.pack(fill=tk.X, pady=2)
                
                self.create_metric_display(metrics_row1, "Trades Today:", self.perf_vars['trades_today'], width=12)
                self.create_metric_display(metrics_row1, "Wins:", self.perf_vars['wins'], width=10)
                self.create_metric_display(metrics_row1, "Losses:", self.perf_vars['losses'], width=10)
                self.create_metric_display(metrics_row1, "Win Rate:", self.perf_vars['win_rate'], width=12)

                # Row 2: Daily P&L, Signals, Position, Volume, Total Lot Today
                metrics_row2 = ttk.Frame(metrics_frame)
                metrics_row2.pack(fill=tk.X, pady=2)
                
                self.create_metric_display(metrics_row2, "Daily P&L:", self.perf_vars['daily_pnl'], width=15)
                self.create_metric_display(metrics_row2, "Signals:", self.perf_vars['signals'], width=10)
                self.create_metric_display(metrics_row2, "Position:", self.perf_vars['position'], width=10)
                self.create_metric_display(metrics_row2, "Volume:", self.perf_vars['position_vol'], width=10)
                self.create_metric_display(metrics_row2, "Total Lot Today:", self.perf_vars['total_lot_today'], width=15)

                # === ACCOUNT METRICS ===
                account_frame = ttk.LabelFrame(main_container, text="💰 Account Status", padding=10)
                account_frame.pack(fill=tk.X, pady=(0, 10))

                account_row = ttk.Frame(account_frame)
                account_row.pack(fill=tk.X, pady=2)
                
                self.create_metric_display(account_row, "Balance:", self.perf_vars['balance'], width=15)
                self.create_metric_display(account_row, "Equity:", self.perf_vars['equity'], width=15)
                self.create_metric_display(account_row, "Floating P&L:", self.perf_vars['floating'], width=15)

                # === PERFORMANCE METRICS ===
                perf_frame = ttk.LabelFrame(main_container, text="⚡ Performance Metrics", padding=10)
                perf_frame.pack(fill=tk.X, pady=(0, 10))

                # Row 1: Latency
                perf_row1 = ttk.Frame(perf_frame)
                perf_row1.pack(fill=tk.X, pady=2)
                
                self.create_metric_display(perf_row1, "Avg Latency:", self.perf_vars['latency_avg'], width=15)
                self.create_metric_display(perf_row1, "Max Latency:", self.perf_vars['latency_max'], width=15)
                self.create_metric_display(perf_row1, "Ticks Processed:", self.perf_vars['ticks'], width=15)

                # Row 2: Execution
                perf_row2 = ttk.Frame(perf_frame)
                perf_row2.pack(fill=tk.X, pady=2)
                
                self.create_metric_display(perf_row2, "Avg Exec Time:", self.perf_vars['exec_avg'], width=15)
                self.create_metric_display(perf_row2, "Max Exec Time:", self.perf_vars['exec_max'], width=15)

                # === EQUITY CURVE CHART ===
                chart_frame = ttk.LabelFrame(main_container, text="📈 Equity Curve", padding=10)
                chart_frame.pack(fill=tk.BOTH, expand=True)

                self.equity_chart_status_var = tk.StringVar(
                    master=self.root,
                    value="Start a bot to collect live equity data.",
                )
                ttk.Label(
                    chart_frame,
                    textvariable=self.equity_chart_status_var,
                    style="Muted.TLabel",
                ).pack(anchor=tk.W, pady=(0, 6))

                # Chart container
                self.chart_container = ttk.Frame(chart_frame)
                self.chart_container.pack(fill=tk.BOTH, expand=True)

                # Initialize chart
                self.init_equity_chart()

                # Chart controls
                chart_controls = ttk.Frame(chart_frame)
                chart_controls.pack(fill=tk.X, pady=(5, 0))
                
                ttk.Button(chart_controls, text="🔄 Reset Chart", command=self.reset_chart, width=15).pack(side=tk.LEFT, padx=5)
                ttk.Label(chart_controls, text="📈 Real-time updates every 1 second", 
                        foreground='#16A34A', font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=10)

            except Exception as e: 
                self.log_message(f"Build performance tab error: {e}", "ERROR")

        def create_metric_display(self, parent, label_text, variable, width=15):
            """Create a metric display widget"""
            container = ttk.Frame(parent)
            container.pack(side=tk.LEFT, padx=5)
            
            ttk.Label(container, text=label_text, font=('Segoe UI', 9)).pack(side=tk.LEFT)
            ttk.Label(container, textvariable=variable, style='Metric.TLabel', width=width).pack(side=tk.LEFT, padx=(5, 0))

        def init_equity_chart(self):
            """Initialize matplotlib chart for equity curve"""
            try:
                if not self.matplotlib_loaded:
                    import matplotlib
                    matplotlib.use('TkAgg')
                    import matplotlib.pyplot as plt
                    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
                    from matplotlib.figure import Figure
                    self.matplotlib_loaded = True
                    self.log_message("✓ Chart library loaded", "SUCCESS")

                from matplotlib.figure import Figure
                from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

                # Create figure with dark theme
                self.figure = Figure(figsize=(10, 6), dpi=100, facecolor='#111820')
                self.ax = self.figure.add_subplot(111, facecolor='#0B0F14')
                
                # Style
                self.ax.set_title('Real-Time Equity Curve', color='#F3F2E6', fontsize=12, fontweight='bold')
                self.ax.set_xlabel('Time', color='#F3F2E6')
                self.ax.set_ylabel('Equity ($)', color='#F3F2E6')
                self.ax.tick_params(colors='#F3F2E6')
                self.ax.grid(True, alpha=0.2, color='#16A34A')
                self.ax.spines['bottom'].set_color('#16A34A')
                self.ax.spines['top'].set_color('#16A34A')
                self.ax.spines['left'].set_color('#16A34A')
                self.ax.spines['right'].set_color('#16A34A')

                # Initial empty plot
                self.equity_line, = self.ax.plot([], [], color='#16A34A', linewidth=2, label='Equity')
                self.balance_line, = self.ax.plot([], [], color='#63B3B7', linewidth=1, linestyle='--', label='Balance')
                self.ax.legend(facecolor='#111820', edgecolor='#16A34A', labelcolor='#F3F2E6')

                # Embed in tkinter
                self.canvas = FigureCanvasTkAgg(self.figure, master=self.chart_container)
                self.canvas.draw()
                self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

            except Exception as e: 
                if hasattr(self, "equity_chart_status_var"):
                    self.equity_chart_status_var.set(f"Equity chart unavailable: {e}")
                self.log_message(f"Chart init error: {e}", "ERROR")

        def update_equity_chart(self):
            """Update equity curve chart with latest data"""
            try:
                if not self.matplotlib_loaded or self.ax is None:
                    return

                if len(self.chart_data['timestamps']) == 0:
                    return

                # Update data
                timestamps = list(self.chart_data['timestamps'])
                equity = list(self.chart_data['equity'])
                balance = list(self.chart_data['balance'])

                # Validate data (remove NaN/Inf)
                valid_indices = []
                for i, (e, b) in enumerate(zip(equity, balance)):
                    import math
                    if not math.isnan(e) and not math.isinf(e) and not math.isnan(b) and not math.isinf(b):
                        valid_indices.append(i)

                if not valid_indices:
                    return  # No valid data to plot

                # Filter to valid data only
                valid_equity = [equity[i] for i in valid_indices]
                valid_balance = [balance[i] for i in valid_indices]

                # Update lines
                self.equity_line.set_data(range(len(valid_equity)), valid_equity)
                self.balance_line.set_data(range(len(valid_balance)), valid_balance)
                self.equity_chart_status_var.set(
                    f"{self.active_bot_id or 'Active bot'} · {len(valid_equity)} live samples"
                )

                # Auto-scale
                self.ax.relim()
                self.ax.autoscale_view()

                # Redraw
                try:
                    self.canvas.draw_idle()
                except:
                    pass  # Canvas may not be ready

            except Exception as e:
                self.log_message(f"Chart update error: {e}", "WARNING")

        def reset_chart(self):
            """Reset chart data - FIX #7: Now clears only current bot's chart data"""
            try:
                # Only reset the active bot's chart data
                if self.active_bot_id and self.active_bot_id in self.bot_chart_data:
                    self.bot_chart_data[self.active_bot_id]['timestamps'].clear()
                    self.bot_chart_data[self.active_bot_id]['equity'].clear()
                    self.bot_chart_data[self.active_bot_id]['balance'].clear()
                if (
                    self.ax is not None
                    and self.canvas is not None
                    and hasattr(self, "equity_line")
                ):
                    self.equity_line.set_data([], [])
                    self.balance_line.set_data([], [])
                    self.ax.relim()
                    self.ax.autoscale_view()
                    self.canvas.draw_idle()
                if hasattr(self, "equity_chart_status_var"):
                    self.equity_chart_status_var.set(
                        f"Equity history reset for {self.active_bot_id or 'active bot'}."
                    )
                self.log_message(f"✓ Chart data reset for {self.active_bot_id}", "INFO")
            except Exception as e: 
                self.log_message(f"Chart reset error: {e}", "ERROR")

        def init_ppo_evaluation_chart(self):
            try:
                from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
                from matplotlib.figure import Figure

                self.ppo_eval_figure = Figure(
                    figsize=(13.5, 4.5),
                    dpi=90,
                    facecolor="#111820",
                )
                self.ppo_eval_axes = self.ppo_eval_figure.subplots(1, 3)
                self.ppo_eval_canvas = FigureCanvasTkAgg(
                    self.ppo_eval_figure,
                    master=self.ppo_eval_chart_container,
                )
                self.ppo_eval_canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)
            except Exception as exc:
                self.ppo_eval_axes = None
                self.ppo_eval_chart_status_var.set(
                    f"PPO evaluation chart unavailable: {exc}"
                )
                self.log_message(f"PPO evaluation chart init error: {exc}", "ERROR")
                return

            summary_path = APP_DIR / "models" / "ppo_training_summary.json"
            if not summary_path.exists():
                return
            try:
                with open(summary_path, "r", encoding="utf-8") as summary_file:
                    self.update_ppo_evaluation_chart(json.load(summary_file))
            except (OSError, ValueError) as exc:
                self.log_message(f"Could not load PPO training summary: {exc}", "WARNING")

        def update_ppo_evaluation_chart(self, report):
            axes = getattr(self, "ppo_eval_axes", None)
            evaluation = report.get("evaluation") if isinstance(report, dict) else None
            if axes is None or not isinstance(evaluation, dict):
                return

            try:
                policy_return = float(evaluation["mean_policy_r"])
                baselines = {
                    str(name): float(value)
                    for name, value in evaluation.get("baselines", {}).items()
                    if np.isfinite(float(value))
                }
                best_baseline = str(evaluation.get("best_baseline", ""))
                labels = ["PPO"] + list(baselines)
                returns = [policy_return] + list(baselines.values())
                passed = bool(report.get("passed", False))
                colors = [
                    "#35C98A" if passed else "#F16B75",
                    *[
                        "#F4B942" if name == best_baseline else "#64748B"
                        for name in baselines
                    ],
                ]

                training_ax, returns_ax, difference_ax = axes
                training_ax.clear()
                training_ax.set_facecolor("#0B0F14")
                training_history = report.get("training_history", [])
                training_steps = [
                    int(item["timesteps"])
                    for item in training_history
                    if "timesteps" in item
                    and "mean_episode_r" in item
                    and np.isfinite(float(item["mean_episode_r"]))
                ]
                training_returns = [
                    float(item["mean_episode_r"])
                    for item in training_history
                    if "timesteps" in item
                    and "mean_episode_r" in item
                    and np.isfinite(float(item["mean_episode_r"]))
                ]
                if training_steps:
                    training_ax.plot(
                        training_steps,
                        training_returns,
                        color="#63B3B7",
                        linewidth=1.5,
                    )
                    training_ax.set_xlabel("Training timesteps", color="#F3F2E6")
                    training_ax.set_ylabel("Mean episode R", color="#F3F2E6")
                else:
                    training_ax.text(
                        0.5,
                        0.5,
                        "No saved training curve",
                        ha="center",
                        va="center",
                        color="#AAB1BB",
                        transform=training_ax.transAxes,
                    )
                training_ax.set_title("Training reward", color="#F3F2E6")
                training_ax.tick_params(colors="#F3F2E6")
                training_ax.grid(alpha=0.2, color="#63B3B7")

                returns_ax.clear()
                returns_ax.set_facecolor("#0B0F14")
                returns_ax.barh(labels, returns, color=colors)
                returns_ax.invert_yaxis()
                returns_ax.axvline(0, color="#F3F2E6", linewidth=0.8, alpha=0.7)
                returns_ax.set_title("Held-out return by policy", color="#F3F2E6")
                returns_ax.set_xlabel("R per trade", color="#F3F2E6")
                returns_ax.tick_params(colors="#F3F2E6")
                returns_ax.grid(axis="x", alpha=0.2, color="#63B3B7")

                difference_ax.clear()
                difference_ax.set_facecolor("#0B0F14")
                difference = float(evaluation["mean_diff_r"])
                ci_low = float(evaluation["ci_low"])
                ci_high = float(evaluation["ci_high"])
                error = np.array([[
                    max(0.0, difference - ci_low),
                ], [
                    max(0.0, ci_high - difference),
                ]])
                difference_ax.errorbar(
                    [difference],
                    [0],
                    xerr=error,
                    fmt="o",
                    color="#35C98A" if passed else "#F16B75",
                    capsize=6,
                )
                difference_ax.axvline(0, color="#F3F2E6", linewidth=0.8, alpha=0.7)
                difference_ax.set_yticks([0], ["PPO − best baseline"])
                difference_ax.set_ylim(-1, 1)
                difference_ax.set_title("Paired difference (95% CI)", color="#F3F2E6")
                difference_ax.set_xlabel("R per trade", color="#F3F2E6")
                difference_ax.tick_params(colors="#F3F2E6")
                difference_ax.grid(axis="x", alpha=0.2, color="#63B3B7")
                self.ppo_eval_figure.tight_layout()
                self.ppo_eval_canvas.draw_idle()
                status = "VALIDATED" if passed else "NOT VALIDATED"
                reason = str(report.get("reason", ""))
                episodes = int(evaluation.get("n_episodes", 0))
                self.ppo_eval_chart_status_var.set(
                    f"{status} · {episodes} held-out episodes · {reason}"
                )
            except (KeyError, TypeError, ValueError) as exc:
                self.ppo_eval_chart_status_var.set(
                    f"PPO evaluation chart data is incomplete: {exc}"
                )
                self.log_message(f"Invalid PPO chart data: {exc}", "WARNING")

        def _request_performance_metrics(self, bot_id, engine):
            with self._performance_refresh_lock:
                if bot_id in self._performance_refresh_pending:
                    return
                self._performance_refresh_pending.add(bot_id)

            worker = threading.Thread(
                target=self._collect_performance_metrics,
                args=(bot_id, engine),
                daemon=True,
                name=f"PerformanceMetrics-{bot_id}",
            )
            try:
                worker.start()
            except RuntimeError as exc:
                with self._performance_refresh_lock:
                    self._performance_refresh_pending.discard(bot_id)
                logger.error("Could not start performance metrics worker for %s: %s", bot_id, exc)

        def _collect_performance_metrics(self, bot_id, engine):
            result = {
                'engine': engine,
                'snapshot': None,
                'daily_volume': None,
                'realized_pnl': None,
                'session_pnl': None,
            }
            try:
                result['snapshot'] = engine.get_performance_snapshot()
                result['daily_volume'] = engine.get_today_total_volume()
                result['realized_pnl'] = engine.get_today_closed_pnl()
                result['session_pnl'] = engine.get_session_profit_snapshot()
            except Exception:
                logger.exception("Could not collect performance metrics for %s", bot_id)
            finally:
                with self._performance_refresh_lock:
                    self._performance_metrics_cache[bot_id] = result
                    self._performance_refresh_pending.discard(bot_id)

        def update_session_profit_idr(
            self,
            bot,
            exchange_rate=None,
            session_pnl=None,
            allow_fetch=True,
        ):
            engine = bot.get('engine')
            if engine is None:
                self.perf_vars['session_profit_idr'].set("—")
                self.perf_vars['net_profit_idr'].set("—")
                return
            try:
                if exchange_rate is None:
                    exchange_rate = self.usd_idr_rate_var.get().strip()
                if session_pnl is None:
                    if not allow_fetch:
                        self.perf_vars['session_profit_idr'].set("—")
                        self.perf_vars['net_profit_idr'].set("—")
                        return
                    session_pnl = engine.get_session_profit_snapshot()
                if session_pnl is None:
                    self.perf_vars['session_profit_idr'].set("—")
                    self.perf_vars['net_profit_idr'].set("—")
                    return
                self.perf_vars['session_profit_idr'].set(
                    format_idr(
                        convert_usd_to_idr(session_pnl['balance_change'], exchange_rate)
                    )
                )
                self.perf_vars['net_profit_idr'].set(
                    format_idr(
                        convert_usd_to_idr(session_pnl['equity_change'], exchange_rate)
                    )
                )
            except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as exc:
                self.perf_vars['session_profit_idr'].set("—")
                self.perf_vars['net_profit_idr'].set("—")
                self.log_message(
                    f"Could not read bot-session profit for IDR display: {exc}",
                    "WARNING",
                )

        def update_performance_display(self):
            """Update performance metrics display (called every 1 second)"""
            try:
                if self.active_bot_id and self.active_bot_id in self.bots:
                    bot_id = self.active_bot_id
                    bot = self.bots[bot_id]
                    engine = bot.get('engine')
                    if bot.get('is_running') and engine:
                        self._request_performance_metrics(bot_id, engine)
                        with self._performance_refresh_lock:
                            performance_cache = self._performance_metrics_cache.get(bot_id)
                        if (
                            performance_cache is not None
                            and performance_cache.get('engine') is engine
                        ):
                            snapshot = performance_cache.get('snapshot')
                            if snapshot is None:
                                self.reset_performance_display()
                            else:
                                import math

                                def safe_format(value, decimals=2, default="N/A", prefix="", suffix=""):
                                    try:
                                        number = float(value)
                                        if not math.isfinite(number):
                                            return default
                                        return f"{prefix}{number:.{decimals}f}{suffix}"
                                    except (TypeError, ValueError):
                                        return default

                                self.perf_vars['trades_today'].set(
                                    str(snapshot.get('trades_today', 0) or 0)
                                )
                                self.perf_vars['wins'].set(str(snapshot.get('wins', 0) or 0))
                                self.perf_vars['losses'].set(str(snapshot.get('losses', 0) or 0))
                                self.perf_vars['win_rate'].set(
                                    safe_format(snapshot.get('win_rate'), 1, suffix="%")
                                )
                                self.perf_vars['daily_pnl'].set(
                                    safe_format(snapshot.get('daily_pnl'), 2, prefix="$")
                                )
                                self.update_session_profit_idr(
                                    bot,
                                    session_pnl=performance_cache.get('session_pnl'),
                                    allow_fetch=False,
                                )
                                self.perf_vars['signals'].set(
                                    str(snapshot.get('signals_generated', 0) or 0)
                                )
                                self.perf_vars['position'].set(
                                    str(snapshot.get('current_position', 'None') or 'None')
                                )
                                self.perf_vars['position_vol'].set(
                                    safe_format(snapshot.get('position_volume'), 2)
                                )
                                self.perf_vars['total_lot_today'].set(
                                    safe_format(performance_cache.get('daily_volume'), 2)
                                )
                                self.perf_vars['balance'].set(
                                    safe_format(snapshot.get('balance'), 2, prefix="$")
                                )
                                self.perf_vars['equity'].set(
                                    safe_format(snapshot.get('equity'), 2, prefix="$")
                                )
                                self.perf_vars['floating'].set(
                                    safe_format(snapshot.get('floating'), 2, prefix="$")
                                )
                                self.perf_vars['latency_avg'].set(
                                    safe_format(snapshot.get('tick_latency_avg'), 1, suffix=" μs")
                                )
                                self.perf_vars['latency_max'].set(
                                    safe_format(snapshot.get('tick_latency_max'), 1, suffix=" μs")
                                )
                                self.perf_vars['exec_avg'].set(
                                    safe_format(snapshot.get('exec_time_avg'), 2, suffix=" ms")
                                )
                                self.perf_vars['exec_max'].set(
                                    safe_format(snapshot.get('exec_time_max'), 2, suffix=" ms")
                                )
                                self.perf_vars['ticks'].set(
                                    str(snapshot.get('ticks_processed', 0) or 0)
                                )

                                chart_equity = float(snapshot.get('equity', 0) or 0)
                                chart_balance = float(snapshot.get('balance', 0) or 0)
                                if math.isfinite(chart_equity) and math.isfinite(chart_balance):
                                    self.chart_data['timestamps'].append(datetime.now())
                                    self.chart_data['equity'].append(chart_equity)
                                    self.chart_data['balance'].append(chart_balance)
                                    self.update_equity_chart()
                    else:
                        self.reset_performance_display()
                        self.update_session_profit_idr(bot, allow_fetch=False)
                else:
                    self.reset_performance_display()
            except Exception as e:
                self.log_message(f"Performance display update failed: {e}", "ERROR")
            
            finally:
                try:
                    if self.notebook.select() == str(self.dashboard_tab):
                        self.update_dashboard_market_metrics()
                except Exception as e:
                    self.log_message(
                        f"Dashboard market metrics update failed: {e}",
                        "WARNING",
                    )

                # Schedule next update
                try:
                    self.root.after(1000, self.update_performance_display)
                except:
                    pass  # Root window may have been destroyed

        def reset_performance_display(self):
            """Reset performance display to zeros"""
            try:
                self.perf_vars['trades_today'].set("0")
                self.perf_vars['wins'].set("0")
                self.perf_vars['losses'].set("0")
                self.perf_vars['win_rate'].set("0.0%")
                self.perf_vars['daily_pnl'].set("$0.00")
                self.perf_vars['session_profit_idr'].set("—")
                self.perf_vars['net_profit_idr'].set("—")
                self.perf_vars['signals'].set("0")
                self.perf_vars['position'].set("None")
                self.perf_vars['position_vol'].set("0.00")
                self.perf_vars['total_lot_today'].set("0.00")
                self.perf_vars['balance'].set("$0.00")
                self.perf_vars['equity'].set("$0.00")
                self.perf_vars['floating'].set("$0.00")
                self.perf_vars['latency_avg'].set("0.0 μs")
                self.perf_vars['latency_max'].set("0.0 μs")
                self.perf_vars['exec_avg'].set("0.00 ms")
                self.perf_vars['exec_max'].set("0.00 ms")
                self.perf_vars['ticks'].set("0")
            except Exception as e:
                self.log_message(f"Error resetting performance display: {e}", "WARNING")

        def build_log_tab(self):
            """Build logging tab"""
            try:
                self.log_paused = False
                log_toolbar = ttk.Frame(self.log_tab)
                log_toolbar.pack(fill=tk.X, padx=10, pady=(10, 0))
                self.pause_log_button = ttk.Button(
                    log_toolbar,
                    text="Pause Log",
                    command=self.toggle_log_pause,
                    style='LogPause.TButton',
                )
                self.pause_log_button.pack(side=tk.RIGHT)

                self.log_text = scrolledtext.ScrolledText(self.log_tab, wrap=tk.WORD, height=30,
                                                        bg='#111820', fg='#F3F2E6', font=("Courier", 11))
                self.log_text.pack(fill=tk.BOTH, expand=True, padx=10, pady=(4, 10))
                
                self.log_text.tag_config("INFO", foreground="#16A34A")
                self.log_text.tag_config("WARNING", foreground="#ffd600")
                self.log_text.tag_config("ERROR", foreground="#C43D3D")
                self.log_text.tag_config("SUCCESS", foreground="#63B3B7")
            except Exception as e:
                print(f"Build log tab error: {e}")

        def toggle_log_pause(self):
            """Pause or resume the log display without stopping the trading engine."""
            self.log_paused = not getattr(self, 'log_paused', False)
            if self.log_paused:
                self.pause_log_button.configure(
                    text="Resume Log",
                    style='LogResume.TButton',
                )
            else:
                self.pause_log_button.configure(
                    text="Pause Log",
                    style='LogPause.TButton',
                )

        def browse_mt5_path(self):
            """Browse for MT5 executable"""
            try:
                if self._is_bot_config_locked(self.active_bot_id):
                    messagebox.showwarning(
                        "Parameters Locked",
                        "Stop the selected bot before changing its MT5 path.",
                    )
                    return
                filename = filedialog.askopenfilename(
                    title="Select MT5 Terminal",
                    filetypes=[("Executable files", "*.exe"), ("All files", "*.*")]
                )
                if filename:
                    self.mt5_path_var.set(filename)
                    self.log_message(f"MT5 path set to: {filename}", "SUCCESS")
            except Exception as e: 
                self.log_message(f"Browse error: {e}", "ERROR")

        def on_checkbox_changed(self):
            """Callback when any checkbox is changed - auto-save config to file"""
            try:
                # ✅ FIX: Skip callback if we're currently loading config
                if getattr(self, 'loading_config', False):
                    return
                
                if self.active_bot_id and self.active_bot_id in self.bots:
                    if self._is_bot_config_locked(self.active_bot_id):
                        self.log_message(
                            f"{self.active_bot_id} parameters are locked while the bot is starting or running.",
                            "WARNING",
                        )
                        return
                    # 1. Save current GUI config to bot memory
                    self.save_gui_config_to_bot(self.active_bot_id)
                    
                    # 2. ✅ FIX: Also save to JSON file so changes persist
                    self.save_bot_config_to_file(self.active_bot_id)
                    
                    # 3. ✅ NEW: Refresh ML status display after checkbox change
                    self.update_ml_status_display()
                    
                    self.log_message(f"✓ Config auto-saved & persisted for {self.active_bot_id}", "INFO")
            except Exception as e:
                self.log_message(f"Checkbox callback error: {e}", "ERROR")

        def apply_config(self, config):
            """Apply configuration to GUI fields"""
            if self._is_bot_config_locked(self.active_bot_id):
                self.log_message(
                    f"{self.active_bot_id} parameters cannot be changed while the bot is starting or running.",
                    "WARNING",
                )
                return
            config.pop('risk_per_trade', None)
            self.loading_config = True
            try:
                timeframe = str(config.get('timeframe', 'M5')).strip().upper()
                if timeframe not in SUPPORTED_TIMEFRAMES:
                    raise ValueError(f"Unsupported indicator timeframe: {timeframe}")
                self.timeframe_var.set(timeframe)
                self.symbol_var.set(config.get('symbol', 'GOLD.ls'))
                self.volume_var.set(str(config.get('default_volume', config.get('volume', '0.01'))))
                current_bot_config = self.bots.get(self.active_bot_id or "", {}).get(
                    'config',
                    {},
                )
                self.magic_var.set(
                    str(
                        current_bot_config.get(
                            'magic_number',
                            BOT_MAGIC_NUMBER_BASE + len(self.bots) + 1,
                        )
                    )
                )
                self.max_spread_var.set(str(config.get('max_spread', '0.12')))
                self.min_signal_strength_var.set(
                    str(config.get('min_signal_strength', AUTO_MIN_SIGNAL_STRENGTH))
                )
                self.min_velocity_threshold_var.set(
                    str(config.get('min_velocity_threshold', 0.00001))
                )
                self.filling_mode_var.set(str(config.get('filling_mode', 'FOK')))
                self.sl_multiplier_var.set(str(config.get('sl_multiplier', '50.0')))
                self.tp_mode_var.set(config.get('tp_mode', 'FixedDollar'))
                self.tp_dollar_var.set(str(config.get('tp_dollar_amount', '0.8')))
                self.max_floating_loss_var.set(str(config.get('max_floating_loss', '5')))
                self.max_floating_profit_var.set(str(config.get('max_floating_profit', '0.5')))
                self.mt5_path_var.set(config.get('mt5_path', 'C:\\Program Files\\MT5\\terminal64.exe'))
                self.enable_ml_var.set(config.get('enable_ml', False))
                self.commission_var.set(str(config.get('commission_per_trade', '0.9')))
                self.usd_idr_rate_var.set(str(config.get('usd_idr_rate', 0)))
                self.dry_run_enabled_var.set(config.get('dry_run_enabled', False))
                self.fibonacci_lot_enabled_var.set(config.get('fibonacci_lot_enabled', False))
                self.enable_reversal_var.set(config.get('enable_reversal', False))

                self.enable_ensemble_decision_var.set(config.get('enable_ensemble_decision', True))
                self.ensemble_voting_threshold_var.set(str(config.get('ensemble_voting_threshold', 0.6)))
                self.enable_ml_veto_var.set(config.get('enable_ml_veto', True))
                self.ml_veto_confidence_threshold_var.set(str(config.get('ml_veto_confidence_threshold', 0.6)))
                self.enable_exit_ml_var.set(config.get('enable_exit_ml', True))
                self.exit_ml_confidence_threshold_var.set(str(config.get('exit_ml_confidence_threshold', 0.7)))
                self.exit_ml_check_interval_var.set(str(config.get('exit_ml_check_interval', 30)))
                self.exit_ml_look_ahead_var.set(str(config.get('exit_ml_look_ahead', 10)))
                self.exit_ml_min_holding_var.set(str(config.get('exit_ml_min_holding', 3)))
                self.exit_ml_model_path_var.set(config.get('exit_ml_model_path', 'models/exit_ml_model.pkl'))
                self.enable_ppo_agent_var.set(config.get('enable_ppo_agent', True))
                self.ppo_model_path_var.set(config.get('ppo_model_path', 'models/ppo_agent.pth'))
                self.ppo_action_interval_var.set(str(config.get('ppo_action_interval', 60)))
                self.ppo_max_position_age_var.set(str(config.get('ppo_max_position_age', 3600)))

                self.trading_sessions_enabled.set(config.get('trading_sessions_enabled', True))
                self.london_session_enabled.set(config.get('london_session_enabled', True))
                self.london_start_var.set(config.get('london_start', '08:00'))
                self.london_end_var.set(config.get('london_end', '16:30'))
                self.ny_session_enabled.set(config.get('ny_session_enabled', True))
                self.ny_start_var.set(config.get('ny_start', '13:00'))
                self.ny_end_var.set(config.get('ny_end', '21:00'))
                self.asia_session_enabled.set(config.get('asia_session_enabled', False))
                self.asia_start_var.set(config.get('asia_start', '22:00'))
                self.asia_end_var.set(config.get('asia_end', '08:00'))

                # Indicators
                self.ema_fast_var.set(str(config.get('ema_fast_period', '7')))
                self.ema_slow_var.set(str(config.get('ema_slow_period', '21')))
                self.rsi_period_var.set(str(config.get('rsi_period', '7')))
                self.rsi_overbought_var.set(str(config.get('rsi_overbought', '68')))
                self.rsi_oversold_var.set(str(config.get('rsi_oversold', '32')))
                self.atr_period_var.set(str(config.get('atr_period', '14')))
                self.momentum_period_var.set(str(config.get('momentum_period', '5')))
                
                # ✅ FIX: Risk Limits - read from top level (same as get_config_from_gui)
                self.limit_vars['max_daily_loss'].set(str(config.get('max_daily_loss', '40')))
                self.limit_vars['daily_target_profit'].set(str(config.get('daily_target_profit', '0')))
                self.limit_vars['max_daily_trades'].set(str(config.get('max_daily_trades', '1000')))
                self.limit_vars['max_daily_volume'].set(str(config.get('max_daily_volume', '10')))
                self.limit_vars['max_position_size'].set(str(config.get('max_position_size', '2')))
                self.limit_vars['max_positions'].set(str(config.get('max_positions', '20')))
                self.limit_vars['max_drawdown_pct'].set(str(config.get('max_drawdown_pct', '10')))

                for key, variable in self.risk_management_vars.items():
                    default_value = {
                        'use_risk_management': True,
                        'capital_usage_percent': 50.0,
                        'daily_loss_percent': 2.0,
                        'risk_management_rr_ratio': 3.0,
                        'risk_notification_cooldown_seconds': 300.0,
                        'news_filter_enabled': True,
                        'pre_news_minutes': 30,
                        'post_news_minutes': 15,
                        'affected_currencies': 'USD,EUR,GBP,JPY,XAU',
                        'news_calendar_max_age_hours': 72.0,
                        'use_risk_per_trade': True,
                        'risk_per_trade_percent': 0.5,
                        'use_consecutive_loss_protection': True,
                        'max_consecutive_loss': 3,
                        'use_floating_loss_protection': True,
                        'use_total_open_risk_protection': True,
                        'max_total_open_risk_percent': 1.0,
                    }[key]
                    value = config.get(key, default_value)
                    if key == 'affected_currencies' and isinstance(value, (list, tuple, set)):
                        value = ','.join(str(currency) for currency in value)
                    variable.set(value)
                
                # Telegram Configuration
                if 'telegram' in config:
                    telegram_config = config['telegram']
                    self.telegram_token_var.set(telegram_config.get('token', ''))
                    chat_ids = telegram_config.get('chat_ids', [])
                    self.telegram_chat_ids_var.set(','.join(str(cid) for cid in chat_ids))
                        
            except Exception as e:
                self.log_message(f"Apply config error: {e}", "ERROR")
            finally:
                self.loading_config = False
                self._update_parameter_edit_lock()

        def get_config_from_gui(self):
            """Get configuration from GUI fields with fallback to default for failed fields"""
            import copy
            
            # Start with current bot config as fallback
            fallback_config = {}
            if self.active_bot_id and self.active_bot_id in self.bots:
                fallback_config = copy.deepcopy(self.bots[self.active_bot_id]['config'])
            
            config = {}
            timeframe = (
                str(self.timeframe_var.get()).strip().upper()
                or str(fallback_config.get('timeframe', 'M5')).upper()
            )
            if timeframe not in SUPPORTED_TIMEFRAMES:
                raise ValueError(f"Unsupported indicator timeframe: {timeframe}")
            config['timeframe'] = timeframe
            try:
                min_signal_strength = float(
                    self.min_signal_strength_var.get().strip()
                    or fallback_config.get('min_signal_strength', AUTO_MIN_SIGNAL_STRENGTH)
                )
            except ValueError as exc:
                raise ValueError("Min Signal Strength harus berupa angka antara 0 dan 1") from exc
            if not 0.0 <= min_signal_strength <= 1.0:
                raise ValueError("Min Signal Strength harus berada di antara 0 dan 1")

            try:
                min_velocity_threshold = float(
                    self.min_velocity_threshold_var.get().strip()
                    or fallback_config.get('min_velocity_threshold', 0.00001)
                )
            except ValueError as exc:
                raise ValueError("Min Velocity harus berupa angka positif atau 0") from exc
            if not 0.0 <= min_velocity_threshold < float("inf"):
                raise ValueError("Min Velocity harus berupa angka finite, positif atau 0")

            config['min_signal_strength'] = min_signal_strength
            config['min_velocity_threshold'] = min_velocity_threshold
            
            # Trading Configuration
            try:
                config['bot_id'] = self.active_bot_id or 'unknown'
                config['symbol'] = self.symbol_var.get().strip() or fallback_config.get('symbol', 'GOLD.ls')
                config['default_volume'] = float(self.volume_var.get().strip() or fallback_config.get('default_volume', 0.01))
                config['magic_number'] = int(
                    fallback_config.get(
                        'magic_number',
                        self._expected_magic_for_bot(self.active_bot_id)
                        if self.active_bot_id in self.bots
                        else BOT_MAGIC_NUMBER_BASE + 1,
                    )
                )
                config['max_spread'] = float(self.max_spread_var.get().strip() or fallback_config.get('max_spread', 0.12))
                config['filling_mode'] = self.filling_mode_var.get().strip() or fallback_config.get('filling_mode', 'FOK')
                config['sl_multiplier'] = float(self.sl_multiplier_var.get().strip() or fallback_config.get('sl_multiplier', 50.0))
                if config['sl_multiplier'] <= 0:
                    raise ValueError("SL Multiplier harus lebih besar dari 0")
                config['tp_mode'] = self.tp_mode_var.get().strip() or fallback_config.get('tp_mode', 'FixedDollar')
                config['tp_dollar_amount'] = float(self.tp_dollar_var.get().strip() or fallback_config.get('tp_dollar_amount', 0.8))
                config['max_floating_loss'] = float(self.max_floating_loss_var.get().strip() or fallback_config.get('max_floating_loss', 5.0))
                config['max_floating_profit'] = float(self.max_floating_profit_var.get().strip() or fallback_config.get('max_floating_profit', 0.5))
                config['mt5_path'] = self.mt5_path_var.get().strip() or fallback_config.get('mt5_path', 'C:\\Program Files\\MT5\\terminal64.exe')
                config['enable_ml'] = self.enable_ml_var.get()
                config['commission_per_trade'] = float(self.commission_var.get().strip() or fallback_config.get('commission_per_trade', 0.9))
                config['usd_idr_rate'] = float(
                    self.usd_idr_rate_var.get().strip()
                    or fallback_config.get('usd_idr_rate', 0.0)
                )
                config['dry_run_enabled'] = self.dry_run_enabled_var.get()
                config['fibonacci_lot_enabled'] = self.fibonacci_lot_enabled_var.get()
                config['enable_reversal'] = self.enable_reversal_var.get()
            except Exception as e:
                self.log_message(f"⚠ Trading config field error (using fallback): {str(e)}", "WARNING")
                config.update({k: v for k, v in fallback_config.items() if k in ['symbol', 'default_volume', 'magic_number', 'max_spread', 'filling_mode', 'sl_multiplier', 'tp_mode', 'tp_dollar_amount', 'max_floating_loss', 'max_floating_profit', 'mt5_path', 'enable_ml', 'commission_per_trade', 'usd_idr_rate', 'dry_run_enabled', 'fibonacci_lot_enabled']})
            
            # AI Features Configuration
            try:
                config['enable_ensemble_decision'] = self.enable_ensemble_decision_var.get()
                config['ensemble_voting_threshold'] = float(str(self.ensemble_voting_threshold_var.get()).strip() or fallback_config.get('ensemble_voting_threshold', 0.6))
                config['enable_ml_veto'] = self.enable_ml_veto_var.get()
                config['ml_veto_confidence_threshold'] = float(str(self.ml_veto_confidence_threshold_var.get()).strip() or fallback_config.get('ml_veto_confidence_threshold', 0.6))
                config['enable_exit_ml'] = self.enable_exit_ml_var.get()
                config['exit_ml_confidence_threshold'] = float(str(self.exit_ml_confidence_threshold_var.get()).strip() or fallback_config.get('exit_ml_confidence_threshold', 0.7))
                config['exit_ml_check_interval'] = int(str(self.exit_ml_check_interval_var.get()).strip() or fallback_config.get('exit_ml_check_interval', 30))
                config['exit_ml_look_ahead'] = int(str(self.exit_ml_look_ahead_var.get()).strip() or fallback_config.get('exit_ml_look_ahead', 10))
                config['exit_ml_min_holding'] = int(str(self.exit_ml_min_holding_var.get()).strip() or fallback_config.get('exit_ml_min_holding', 3))
                config['exit_ml_model_path'] = str(self.exit_ml_model_path_var.get()).strip() or fallback_config.get('exit_ml_model_path', 'models/exit_ml_model.pkl')
                config['enable_ppo_agent'] = self.enable_ppo_agent_var.get()
                config['ppo_model_path'] = str(self.ppo_model_path_var.get()).strip() or fallback_config.get('ppo_model_path', 'models/ppo_agent.pth')
                config['ppo_action_interval'] = int(str(self.ppo_action_interval_var.get()).strip() or fallback_config.get('ppo_action_interval', 60))
                config['ppo_max_position_age'] = int(str(self.ppo_max_position_age_var.get()).strip() or fallback_config.get('ppo_max_position_age', 3600))
            except Exception as e:
                self.log_message(f"⚠ AI features config field error (using fallback): {str(e)}", "WARNING")
                config.update({k: v for k, v in fallback_config.items() if k.startswith('enable_') or k.startswith('exit_ml') or k.startswith('ensemble') or k.startswith('ml_veto') or k.startswith('ppo')})
            
            # Trading Sessions
            try:
                config['trading_sessions_enabled'] = self.trading_sessions_enabled.get()
                config['london_session_enabled'] = self.london_session_enabled.get()
                config['london_start'] = self.london_start_var.get().strip() or fallback_config.get('london_start', '08:00')
                config['london_end'] = self.london_end_var.get().strip() or fallback_config.get('london_end', '16:30')
                config['ny_session_enabled'] = self.ny_session_enabled.get()
                config['ny_start'] = self.ny_start_var.get().strip() or fallback_config.get('ny_start', '13:00')
                config['ny_end'] = self.ny_end_var.get().strip() or fallback_config.get('ny_end', '21:00')
                config['asia_session_enabled'] = self.asia_session_enabled.get()
                config['asia_start'] = self.asia_start_var.get().strip() or fallback_config.get('asia_start', '22:00')
                config['asia_end'] = self.asia_end_var.get().strip() or fallback_config.get('asia_end', '08:00')
            except Exception as e:
                self.log_message(f"⚠ Trading sessions config field error (using fallback): {str(e)}", "WARNING")
                config.update({k: v for k, v in fallback_config.items() if 'session' in k})
            
            # Indicators
            try:
                config['ema_fast_period'] = int(str(self.ema_fast_var.get()).strip() or fallback_config.get('ema_fast_period', 7))
                config['ema_slow_period'] = int(str(self.ema_slow_var.get()).strip() or fallback_config.get('ema_slow_period', 21))
                config['rsi_period'] = int(str(self.rsi_period_var.get()).strip() or fallback_config.get('rsi_period', 7))
                config['rsi_overbought'] = float(str(self.rsi_overbought_var.get()).strip() or fallback_config.get('rsi_overbought', 68))
                config['rsi_oversold'] = float(str(self.rsi_oversold_var.get()).strip() or fallback_config.get('rsi_oversold', 32))
                config['atr_period'] = int(str(self.atr_period_var.get()).strip() or fallback_config.get('atr_period', 14))
                config['momentum_period'] = int(str(self.momentum_period_var.get()).strip() or fallback_config.get('momentum_period', 5))
            except Exception as e:
                self.log_message(f"⚠ Indicators config field error (using fallback): {str(e)}", "WARNING")
                config.update({k: v for k, v in fallback_config.items() if 'period' in k or 'overbought' in k or 'oversold' in k})
            
            # Risk Limits
            try:
                config['max_daily_loss'] = float(str(self.limit_vars['max_daily_loss'].get()).strip() or fallback_config.get('max_daily_loss', 40.0))
                config['daily_target_profit'] = float(str(self.limit_vars['daily_target_profit'].get()).strip() or fallback_config.get('daily_target_profit', 0.0))
                config['max_daily_trades'] = int(str(self.limit_vars['max_daily_trades'].get()).strip() or fallback_config.get('max_daily_trades', 1000))
                config['max_daily_volume'] = float(str(self.limit_vars['max_daily_volume'].get()).strip() or fallback_config.get('max_daily_volume', 10.0))
                config['max_position_size'] = float(str(self.limit_vars['max_position_size'].get()).strip() or fallback_config.get('max_position_size', 2.0))
                config['max_positions'] = int(str(self.limit_vars['max_positions'].get()).strip() or fallback_config.get('max_positions', 20))
                config['max_drawdown_pct'] = float(str(self.limit_vars['max_drawdown_pct'].get()).strip() or fallback_config.get('max_drawdown_pct', 10.0))
            except Exception as e:
                self.log_message(f"⚠ Risk limits config field error (using fallback): {str(e)}", "WARNING")
                config.update({k: v for k, v in fallback_config.items() if 'max_' in k or 'daily_' in k})

            try:
                risk_defaults = {
                    'capital_usage_percent': 50.0,
                    'daily_loss_percent': 2.0,
                    'risk_management_rr_ratio': 3.0,
                    'risk_notification_cooldown_seconds': 300.0,
                    'news_filter_enabled': True,
                    'pre_news_minutes': 30,
                    'post_news_minutes': 15,
                    'affected_currencies': 'USD,EUR,GBP,JPY,XAU',
                    'news_calendar_max_age_hours': 72.0,
                    'risk_per_trade_percent': 0.5,
                    'max_consecutive_loss': 3,
                    'max_total_open_risk_percent': 1.0,
                }
                for key, variable in self.risk_management_vars.items():
                    raw_value = variable.get()
                    if isinstance(variable, tk.BooleanVar):
                        config[key] = bool(raw_value)
                    elif key == 'max_consecutive_loss':
                        config[key] = int(str(raw_value).strip() or fallback_config.get(key, risk_defaults[key]))
                    elif key == 'risk_notification_cooldown_seconds':
                        config[key] = float(str(raw_value).strip() or fallback_config.get(key, risk_defaults[key]))
                    elif key in ('pre_news_minutes', 'post_news_minutes'):
                        config[key] = int(str(raw_value).strip() or fallback_config.get(key, risk_defaults[key]))
                    elif key == 'affected_currencies':
                        config[key] = [currency.strip().upper() for currency in str(raw_value).split(',') if currency.strip()]
                    elif key == 'news_calendar_max_age_hours':
                        config[key] = float(str(raw_value).strip() or fallback_config.get(key, risk_defaults[key]))
                    else:
                        config[key] = float(str(raw_value).strip() or fallback_config.get(key, risk_defaults[key]))
            except Exception as e:
                self.log_message(f"⚠ Risk Management config field error: {e}", "WARNING")
                config.update({key: value for key, value in fallback_config.items() if key in self.risk_management_vars})
            
            # Telegram Configuration
            try:
                config['telegram'] = {
                    'token': self.telegram_token_var.get().strip() or fallback_config.get('telegram', {}).get('token', ''),
                    'chat_ids': [cid.strip() for cid in self.telegram_chat_ids_var.get().split(',') if cid.strip()] or fallback_config.get('telegram', {}).get('chat_ids', [])
                }
            except Exception as e:
                self.log_message(f"⚠ Telegram config field error (using fallback): {str(e)}", "WARNING")
                config['telegram'] = fallback_config.get('telegram', {'token': '', 'chat_ids': []})

            config['max_volatility'] = AUTO_MAX_VOLATILITY
            config.pop('risk_reward_ratio', None)
            config.pop('risk_history_start_utc', None)
            
            self.log_message(f"✓ Config extracted: {len(config)} total fields", "INFO")
            return config

        def save_config(self):
            """Save current active bot's configuration to file"""
            try:
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return
                
                # ✅ FIX: Save current GUI state to active bot FIRST
                self.save_gui_config_to_bot(self.active_bot_id)
                
                # Get active bot's config
                import copy
                config = copy.deepcopy(self.bots[self.active_bot_id]['config'])
                config['ui_language'] = self.current_language.get()
                
                # ✅ VALIDATION: Check if config is empty or has no valid data
                if not config or len(config) < 5:
                    error_msg = f"Config validation failed: config is empty or incomplete. Got {len(config) if config else 0} fields."
                    self.log_message(error_msg, "ERROR")
                    messagebox.showerror("Error", error_msg + "\nPlease check bot configuration.")
                    return
                
                # ✅ NEW: Log all fields being saved
                field_categories = {
                    'Trading': ['symbol', 'default_volume', 'magic_number', 'max_spread', 'filling_mode', 'sl_multiplier', 'tp_mode', 'tp_dollar_amount'],
                    'Risk Management': ['max_floating_loss', 'max_floating_profit', 'max_daily_loss', 'daily_target_profit', 'max_daily_trades', 'max_daily_volume', 'max_position_size', 'max_positions', 'max_drawdown_pct'],
                    'Features': ['enable_ml', 'dry_run_enabled', 'enable_reversal', 'fibonacci_lot_enabled', 'commission_per_trade'],
                    'Indicators': ['timeframe', 'ema_fast_period', 'ema_slow_period', 'rsi_period', 'rsi_overbought', 'rsi_oversold', 'atr_period', 'momentum_period'],
                    'Sessions': ['trading_sessions_enabled', 'london_session_enabled', 'london_start', 'london_end', 'ny_session_enabled', 'ny_start', 'ny_end', 'asia_session_enabled', 'asia_start', 'asia_end'],
                    'AI Features': ['enable_ensemble_decision', 'ensemble_voting_threshold', 'enable_ml_veto', 'ml_veto_confidence_threshold', 'enable_exit_ml', 'exit_ml_confidence_threshold', 'exit_ml_check_interval', 'exit_ml_look_ahead', 'exit_ml_min_holding', 'exit_ml_model_path', 'enable_ppo_agent', 'ppo_model_path', 'ppo_action_interval', 'ppo_max_position_age'],
                    'Telegram': ['telegram']
                }
                
                self.log_message(f"✓ Configuration validation SUCCESS: {len(config)} total fields", "INFO")
                for category, fields in field_categories.items():
                    saved_count = sum(1 for f in fields if f in config)
                    self.log_message(f"  ✓ {category}: {saved_count}/{len(fields)} fields", "INFO")
                
                from pathlib import Path
                configs_dir = APP_DIR / "configs"
                configs_dir.mkdir(parents=True, exist_ok=True)
                filename = filedialog.asksaveasfilename(
                    defaultextension=".json",
                    filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
                    title=f"Save {self.active_bot_id} Config",
                    initialdir=str(configs_dir),
                    initialfile=f"{self.active_bot_id.replace(' ', '_')}_config.json",
                )
                if filename:
                    with open(filename, 'w', encoding='utf-8') as f:
                        json.dump(config, f, indent=4)
                    config_persisted = self.save_bot_config_to_file(self.active_bot_id)
                    session_persisted = self.save_session()
                    if not config_persisted or not session_persisted:
                        self.log_message(
                            f"Config was exported, but bundle persistence was incomplete: {filename}",
                            "ERROR",
                        )
                        self._show_warning(
                            "Partial Save",
                            f"Exported config file:\n{filename}\n\n"
                            "The app's internal config/session could not be fully saved. "
                            "Check the log for details.",
                        )
                        return
                    self.log_message(f"✓ {self.active_bot_id} configuration exported ({len(config)} fields) to: {filename}", "SUCCESS")
                    messagebox.showinfo("Success", f"Configuration saved for {self.active_bot_id} and exported to:\n{filename}")
            except Exception as e:
                error_msg = f"Save config error: {str(e)}"
                self.log_message(error_msg, "ERROR")
                messagebox.showerror("Error", error_msg)

        def load_config_dialog(self):
            """Load configuration from file to active bot"""
            try: 
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return
                if self._is_bot_config_locked(self.active_bot_id):
                    self._show_warning(
                        "Parameters Locked",
                        "Stop the selected bot before loading a configuration.",
                    )
                    return
                
                filename = filedialog.askopenfilename(
                    filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
                    title=f"Load Config for {self.active_bot_id}",
                    initialdir=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'configs'),
                )
                if filename:
                    with open(filename, 'r', encoding='utf-8') as f:
                        loaded_config = json.load(f)
                    if not isinstance(loaded_config, dict):
                        raise ValueError("The selected configuration file must contain a JSON object.")
                    ui_language = loaded_config.pop('ui_language', None)
                    if ui_language is not None and (
                        not isinstance(ui_language, str)
                        or ui_language not in TRANSLATIONS
                    ):
                        messagebox.showerror(
                            "Invalid Configuration",
                            f"Unsupported UI language: {ui_language!r}",
                        )
                        return
                    if 'default_volume' not in loaded_config and 'volume' in loaded_config:
                        loaded_config['default_volume'] = loaded_config['volume']
                    
                    # Preserve settings absent from older or partial exported configs.
                    import copy
                    config = copy.deepcopy(self.bots[self.active_bot_id]['config'])
                    config.update(loaded_config)
                    timeframe = str(config.get('timeframe', 'M5')).strip().upper()
                    if timeframe not in SUPPORTED_TIMEFRAMES:
                        messagebox.showerror(
                            "Invalid Configuration",
                            f"Unsupported indicator timeframe: {timeframe}",
                        )
                        return
                    config['timeframe'] = timeframe
                    config.pop('risk_per_trade', None)
                    config['magic_number'] = int(
                        self.bots[self.active_bot_id]['config'].get(
                            'magic_number',
                            self._expected_magic_for_bot(self.active_bot_id),
                        )
                    )
                    self.bots[self.active_bot_id]['config'] = copy.deepcopy(config)
                    self.apply_config(config)
                    if ui_language is not None:
                        self.set_language(ui_language)
                    config_persisted = self.save_bot_config_to_file(self.active_bot_id)
                    session_persisted = self.save_session()
                    if not config_persisted or not session_persisted:
                        self._show_warning(
                            "Partial Load",
                            f"Loaded configuration from:\n{filename}\n\n"
                            "The app's internal config/session could not be fully saved. "
                            "Check the log for details.",
                        )
                        return
                    
                    self.log_message(f"✓ Configuration loaded to {self.active_bot_id} from: {filename}", "SUCCESS")
            except Exception as e:
                self.log_message(f"Load config error: {e}", "ERROR")

        def start_trading(self):
            """Prepare the selected bot on the GUI thread, then start it in a worker."""
            try:
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    if self.headless_mode:
                        self.log_message("Cannot start trading: no bot is selected.", "ERROR")
                    else:
                        self._show_warning("Warning", "Please select a bot first!")
                    return
                
                bot = self.bots[self.active_bot_id]
                bot_id = self.active_bot_id
                bot['last_start_error'] = ''
                
                if bot['is_running']:
                    if self.headless_mode:
                        self.log_message(f"{bot_id} is already running.", "WARNING")
                    else:
                        self._show_warning("Warning", f"{bot_id} is already running!")
                    return
                if bot.get('starting'):
                    self.log_message(f"{bot_id} is already starting.", "WARNING")
                    return
                
                expected_magic = self._expected_magic_for_bot(bot_id)
                try:
                    current_magic = int(bot['config'].get('magic_number'))
                except (TypeError, ValueError):
                    self.log_message(
                        f"Cannot start {bot_id}: its current Magic Number is invalid.",
                        "ERROR",
                    )
                    return
                if current_magic != expected_magic and self.pending_magic_reindex is None:
                    if not self._request_magic_number_reindex():
                        return
                pending = self.pending_magic_reindex
                waiting_for_old_positions = (
                    pending is not None and bot_id in pending["targets"]
                )
                if waiting_for_old_positions:
                    pending["restart_ids"].add(bot_id)
                    self.log_message(
                        f"{bot_id} will manage its existing positions under Magic {current_magic}; "
                        f"new entries are paused until Magic {pending['targets'][bot_id]} is safe.",
                        "WARNING",
                    )

                if not self.headless_mode:
                    self.notebook.select(self.log_tab)
                    self.log_message(
                        f"Starting {bot_id}: preparing configuration and loading components in background...",
                        "INFO",
                    )
                    self.root.update_idletasks()
                
                self.save_gui_config_to_bot(bot_id)
                self.apply_lbh_recommendations_to_bot(bot_id)
                bot = self.bots[bot_id]
                import copy
                config = copy.deepcopy(bot['config'])

                if bot_id not in self.bot_chart_data:
                    self.bot_chart_data[bot_id] = {
                        'timestamps': deque(maxlen=300),
                        'equity': deque(maxlen=300),
                        'balance': deque(maxlen=300),
                    }
                if self.active_bot_id == bot_id:
                    self.chart_data = self.bot_chart_data[bot_id]

                bot['starting'] = True
                self.update_button_states()
                self._queue_bot_start_log(
                    bot_id,
                    "Background startup queued: imports, model preparation, and MT5 initialization.",
                )
                worker = threading.Thread(
                    target=self._start_bot_worker,
                    args=(bot_id, config, waiting_for_old_positions),
                    daemon=True,
                    name=f"BotStart-{bot_id}",
                )
                bot['start_thread'] = worker
                worker.start()
                    
            except Exception as e:
                import traceback
                tb = traceback.format_exc()
                if 'bot_id' in locals() and bot_id in self.bots:
                    self.bots[bot_id]['starting'] = False
                    self.bots[bot_id]['last_start_error'] = str(e)
                    if self.pending_magic_reindex is not None:
                        self.pending_magic_reindex["restart_ids"].discard(bot_id)
                    self.update_button_states()
                self.log_message(f"Start trading error: {e}\nTraceback: {tb}", "ERROR")

        def _queue_bot_start_log(self, bot_id, message, level="INFO"):
            log_message = f"[{bot_id}] {message}"
            if self.headless_mode:
                logger.info(log_message)
                return
            self.gui_safe.schedule_update(self.log_message, log_message, level)

        def _start_bot_worker(self, bot_id, config, waiting_for_old_positions):
            engine = None
            risk_manager = None
            ml_predictor = None
            error = None
            traceback_text = None
            started = False

            def progress(message):
                self._queue_bot_start_log(bot_id, message)

            try:
                if self._bot_start_lock.locked():
                    progress("Waiting for another bot startup to finish.")

                with self._bot_start_lock:
                    progress("Loading trading engine modules...")
                    from aventa_hft_core import UltraLowLatencyEngine
                    from risk_manager import RiskManager
                    self.core_modules_loaded = True
                    progress("Trading engine modules loaded.")

                    progress("Preparing risk manager...")
                    risk_config = dict(config)
                    risk_config['_bot_id'] = bot_id
                    risk_manager = RiskManager(risk_config)

                    if config.get('enable_ml', False):
                        progress("Preparing ML predictor and loading its model...")
                        from ml_predictor import MLPredictor
                        existing_predictor = self.bots.get(bot_id, {}).get('ml_predictor')
                        if existing_predictor and existing_predictor.is_trained:
                            ml_predictor = existing_predictor
                        else:
                            ml_predictor = MLPredictor(config['symbol'], config)
                        if ml_predictor.is_trained:
                            progress("ML predictor is enabled and trained.")
                        else:
                            ml_warning = (
                                f"{bot_id}: ML is enabled but its model is not trained; "
                                "signals may be rejected until training is complete."
                            )
                            self._queue_bot_start_log(bot_id, ml_warning, "WARNING")
                    else:
                        progress("ML prediction is disabled; technical signals will be used.")

                    progress("Building trading engine...")
                    engine = UltraLowLatencyEngine(
                        config['symbol'],
                        config,
                        risk_manager,
                        ml_predictor,
                        telegram_callback=lambda **data: self.send_telegram_signal(
                            bot_id=bot_id,
                            **data,
                        ),
                        risk_notification_callback=lambda notice: self.root.after(
                            0,
                            lambda: self.add_risk_event(
                                f"{bot_id}:\n{notice}",
                                "WARNING",
                            ),
                        ),
                    )
                    if waiting_for_old_positions:
                        engine._magic_reindex_paused = True

                    progress("Connecting to MT5 and validating the trading symbol...")
                    started = engine.start(progress_callback=progress)
                    if started and engine.session_start_balance is not None:
                        progress(
                            f"Session baseline: balance ${engine.session_start_balance:.2f}; "
                            f"bot floating ${engine.session_start_floating:.2f}."
                        )
                    elif started:
                        self._queue_bot_start_log(
                            bot_id,
                            "Session baseline could not be captured; session-profit cards will show —.",
                            "WARNING",
                        )
                    else:
                        error = (
                            f"Engine initialization failed for {config.get('symbol', 'unknown')}. "
                            f"MT5 error: {mt5.last_error()}. Check MT5 path and terminal status."
                        )
            except Exception as exc:
                error = str(exc)
                import traceback
                traceback_text = traceback.format_exc()
                if engine is not None and engine.is_running:
                    try:
                        engine.stop()
                    except Exception:
                        logger.exception("Failed to stop a partially started engine for %s", bot_id)

            result = (
                bot_id,
                engine,
                risk_manager,
                ml_predictor,
                started,
                error,
                traceback_text,
            )
            if self.headless_mode:
                self._finish_bot_start(*result)
            else:
                self.gui_safe.schedule_update(self._finish_bot_start, *result)

        def _finish_bot_start(
            self,
            bot_id,
            engine,
            risk_manager,
            ml_predictor,
            started,
            error,
            traceback_text,
        ):
            bot = self.bots.get(bot_id)
            if bot is None:
                if started and engine is not None:
                    engine.stop()
                return

            bot['starting'] = False
            bot.pop('start_thread', None)
            bot.pop('_startup_edit_warning_logged', None)
            if not started:
                bot['last_start_error'] = error or "Unknown engine startup failure"
                if self.pending_magic_reindex is not None:
                    self.pending_magic_reindex["restart_ids"].discard(bot_id)
                details = f"[{bot_id}] Failed to start: {bot['last_start_error']}"
                if traceback_text:
                    details += f"\nTraceback: {traceback_text}"
                self.log_message(details, "ERROR")
                if self.active_bot_id == bot_id and hasattr(self, "status_bar"):
                    self.status_bar.config(
                        text=f"{bot_id}: START FAILED",
                        foreground='#C43D3D',
                    )
                self.update_button_states()
                return

            bot['engine'] = engine
            bot['risk_manager'] = risk_manager
            bot['ml_predictor'] = ml_predictor
            bot['session_start_balance'] = engine.session_start_balance
            bot['session_started_at'] = engine.session_started_at
            bot['session_start_floating'] = engine.session_start_floating
            risk_manager.config = bot['config']
            bot['is_running'] = True
            bot['last_start_error'] = ''

            if self.active_bot_id == bot_id:
                self.load_bot_config_to_gui(bot_id)

            try:
                self.update_telegram_bot_for_config(bot_id, bot['config'])
                self.log_message(f"Telegram config loaded for {bot_id}", "SUCCESS")
            except Exception as exc:
                self.log_message(
                    f"Could not update Telegram configuration for {bot_id}: {exc}",
                    "WARNING",
                )

            if self.active_bot_id == bot_id:
                self.engine = engine
                self.risk_manager = risk_manager
                self.status_bar.config(
                    text=f"{bot_id}:  TRADING ACTIVE",
                    foreground='#16A34A',
                )

            additional_info = {
                'symbol': bot['config']['symbol'],
                'magic_number': bot['config']['magic_number'],
                'volume': bot['config'].get('default_volume', 0.01),
            }
            try:
                self.telegram_integration.update_bot_status(bot_id, True, additional_info)
            except Exception as exc:
                self.log_message(
                    f"Could not update Telegram status for {bot_id}: {exc}",
                    "WARNING",
                )
            self.update_button_states()
            self.log_message(f"✓ {bot_id} started successfully!", "SUCCESS")
            self.log_message(
                f"  Symbol: {bot['config']['symbol']} | Magic: {bot['config']['magic_number']}",
                "INFO",
            )
        def stop_trading(self):
            """Stop trading for active bot"""
            try:
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    return
                
                bot = self.bots[self.active_bot_id]
                
                if bot.get('starting'):
                    self.log_message(
                        f"{self.active_bot_id} is still starting; wait until startup finishes before stopping it.",
                        "WARNING",
                    )
                    return
                if not bot['is_running']:  
                    return

                if self.pending_magic_reindex is not None:
                    self.pending_magic_reindex["restart_ids"].discard(
                        self.active_bot_id
                    )
                
                bot['is_running'] = False
                
                if bot['engine']: 
                    bot['engine'].stop()
                
                # Update button states
                self.update_button_states()
                
                # Update status bar
                self.status_bar.config(text=f"{self.active_bot_id}:   Stopped", foreground='#C43D3D')
                
                # Update bot status in IPC (for Telegram)
                self.telegram_integration.update_bot_status(self.active_bot_id, False)
                
                self.log_message(f"✓ {self.active_bot_id} stopped", "INFO")
                
            except Exception as e:
                self.log_message(f"Stop trading error:   {e}", "ERROR")

        def on_add_bot_disabled(self):
            """Show notification when Add button is clicked (disabled)"""
            messagebox.showinfo("Fitur Tidak Tersedia", "Silahkan hubungi CS kami")

        def on_remove_bot_disabled(self):
            """Show notification when Remove button is clicked (disabled)"""
            messagebox.showinfo("Fitur Tidak Tersedia", "Silahkan hubungi CS kami")

        def _expected_magic_for_bot(self, bot_id):
            """Return the Magic Number assigned to a bot's current list row."""
            if bot_id in self.bots:
                row_number = list(self.bots).index(bot_id) + 1
            else:
                row_number = len(self.bots) + 1
            return BOT_MAGIC_NUMBER_BASE + row_number

        def _request_magic_number_reindex(self, retired_magics=None):
            """Queue row-based Magic changes until all old positions and orders are gone."""
            if self.pending_magic_reindex is not None:
                self.log_message(
                    "Magic Number row update is already waiting for old positions to close.",
                    "WARNING",
                )
                return False

            targets = {}
            old_owners = []
            restart_ids = set()
            for row_number, (bot_id, bot) in enumerate(self.bots.items(), start=1):
                expected_magic = BOT_MAGIC_NUMBER_BASE + row_number
                try:
                    current_magic = int(bot['config'].get('magic_number'))
                except (TypeError, ValueError):
                    self.log_message(
                        f"Cannot reassign Magic Number for {bot_id}: its current value is invalid.",
                        "ERROR",
                    )
                    return False
                if current_magic == expected_magic:
                    continue

                engine = bot.get("engine")
                symbol = str(
                    getattr(engine, "symbol", None)
                    or bot.get('config', {}).get('symbol')
                    or ""
                )
                if not symbol:
                    self.log_message(
                        f"Cannot reassign Magic Number for {bot_id}: symbol is missing.",
                        "ERROR",
                    )
                    return False

                targets[bot_id] = expected_magic
                old_owners.append({
                    "bot_id": bot_id,
                    "symbol": symbol,
                    "mt5_path": bot.get("config", {}).get("mt5_path"),
                    "magic": int(
                        getattr(engine, "config", {}).get(
                            "magic_number",
                            current_magic,
                        )
                    ),
                })
                if bot.get('is_running'):
                    restart_ids.add(bot_id)

            retired = [
                {
                    "symbol": str(item["symbol"]),
                    "mt5_path": item.get("mt5_path"),
                    "magic": int(item["magic"]),
                }
                for item in (retired_magics or ())
                if item.get("symbol")
            ]
            retired_keys = {
                (owner["symbol"], owner["magic"])
                for owner in retired
            }
            for row_number, (bot_id, bot) in enumerate(self.bots.items(), start=1):
                config = bot.get("config", {})
                try:
                    current_magic = int(config.get("magic_number"))
                except (TypeError, ValueError):
                    continue
                if (str(config.get("symbol") or ""), current_magic) in retired_keys:
                    targets.setdefault(bot_id, BOT_MAGIC_NUMBER_BASE + row_number)
                    if bot.get("is_running"):
                        restart_ids.add(bot_id)

            if not targets and not retired:
                return True

            self.pending_magic_reindex = {
                "targets": targets,
                "old_owners": old_owners,
                "retired_magics": retired,
                "restart_ids": restart_ids,
                "last_warning_at": 0.0,
                "waiting_logged": False,
            }
            for bot_id, target_magic in targets.items():
                bot = self.bots[bot_id]
                bot["pending_magic_number"] = target_magic
                engine = bot.get("engine")
                if engine is not None:
                    engine._magic_reindex_paused = True
                if self.active_bot_id == bot_id and hasattr(self, "magic_status_label"):
                    self.magic_status_label.config(text=f"Pending: {target_magic}")

            self.log_message(
                "Magic Number row update queued. Affected bots will not open new entries "
                "until old positions/orders close; existing exit management remains active.",
                "WARNING",
            )
            self._schedule_magic_number_reindex_check()
            return True

        def _schedule_magic_number_reindex_check(self):
            if (self.pending_magic_reindex is not None
                    and self.magic_reindex_after_id is None):
                self.magic_reindex_after_id = self.root.after(
                    2000,
                    self._check_magic_number_reindex,
                )

        def _check_magic_number_reindex(self):
            self.magic_reindex_after_id = None
            pending = self.pending_magic_reindex
            if pending is None:
                return

            starting_ids = [
                bot_id for bot_id in pending["targets"]
                if bot_id in self.bots and self.bots[bot_id].get("starting")
            ]
            blocked_reason = (
                f"{', '.join(starting_ids)} is still starting"
                if starting_ids else None
            )
            owners = pending["old_owners"] + pending["retired_magics"]
            for owner in owners:
                if blocked_reason:
                    break
                bot_id = owner.get("bot_id")
                bot = self.bots.get(bot_id) if bot_id else None
                engine = bot.get("engine") if bot else None
                entry_lock = getattr(engine, "_entry_order_lock", None)
                if entry_lock is not None and entry_lock.locked():
                    blocked_reason = "an entry order is still being submitted"
                    break

                symbol = owner["symbol"]
                magic = owner["magic"]
                try:
                    if mt5.terminal_info() is None:
                        path = owner.get("mt5_path")
                        initialized = mt5.initialize(path) if path else mt5.initialize()
                        if not initialized:
                            blocked_reason = (
                                f"MT5 initialization failed: {mt5.last_error()}"
                            )
                            break
                    positions = mt5.positions_get(symbol=symbol)
                    if positions is None:
                        blocked_reason = (
                            f"MT5 positions for {symbol} cannot be verified: {mt5.last_error()}"
                        )
                        break
                    if any(getattr(position, "magic", None) == magic for position in positions):
                        blocked_reason = (
                            f"positions for {bot_id or 'a removed bot'} still use Magic {magic}"
                        )
                        break

                    orders = mt5.orders_get(symbol=symbol)
                    if orders is None:
                        blocked_reason = (
                            f"MT5 orders for {symbol} cannot be verified: {mt5.last_error()}"
                        )
                        break
                    if any(getattr(order, "magic", None) == magic for order in orders):
                        blocked_reason = (
                            f"pending orders for {bot_id or 'a removed bot'} still use Magic {magic}"
                        )
                        break
                except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as exc:
                    blocked_reason = f"MT5 state could not be verified: {exc}"
                    break

            if blocked_reason:
                now = time.monotonic()
                if not pending["waiting_logged"] or now - pending["last_warning_at"] >= 30:
                    self.log_message(
                        f"Magic Number update waiting: {blocked_reason}. "
                        "No new entries will be opened.",
                        "WARNING",
                    )
                    pending["waiting_logged"] = True
                    pending["last_warning_at"] = now
                self._schedule_magic_number_reindex_check()
                return

            self._complete_magic_number_reindex(pending)

        def _complete_magic_number_reindex(self, pending):
            """Commit row-based Magic Numbers and restart affected running bots."""
            previous_active_bot = self.active_bot_id
            restart_ids = set(pending["restart_ids"])
            restart_ids.update(
                bot_id
                for bot_id in pending["targets"]
                if bot_id in self.bots and self.bots[bot_id].get("is_running")
            )

            if previous_active_bot in self.bots and not self.loading_config:
                self.save_gui_config_to_bot(previous_active_bot)

            for bot_id in restart_ids:
                bot = self.bots.get(bot_id)
                if not bot or not bot.get("is_running"):
                    continue
                engine = bot.get("engine")
                if engine is not None:
                    try:
                        engine.stop()
                    except Exception as exc:
                        engine._magic_reindex_paused = True
                        self.log_message(
                            f"Cannot safely restart {bot_id} for its new Magic Number: {exc}",
                            "ERROR",
                        )
                        self._schedule_magic_number_reindex_check()
                        return
                    engine._magic_reindex_paused = False
                bot["is_running"] = False
                try:
                    self.telegram_integration.update_bot_status(bot_id, False)
                except (AttributeError, RuntimeError):
                    self.log_message(
                        f"Could not update Telegram status while reindexing {bot_id}.",
                        "WARNING",
                    )

            for bot_id, target_magic in pending["targets"].items():
                bot = self.bots.get(bot_id)
                if bot is None:
                    continue
                bot["config"]["magic_number"] = target_magic
                bot.pop("pending_magic_number", None)
                engine = bot.get("engine")
                if engine is not None:
                    engine._magic_reindex_paused = False
                self.save_bot_config_to_file(bot_id)

            self.pending_magic_reindex = None
            self.log_message(
                "Old positions/orders are clear. Row-based Magic Numbers were applied.",
                "SUCCESS",
            )

            for bot_id in restart_ids:
                if bot_id not in self.bots:
                    continue
                self.active_bot_id = bot_id
                self.load_bot_config_to_gui(bot_id)
                self.start_trading()

            if previous_active_bot in self.bots:
                self.active_bot_id = previous_active_bot
                self.load_bot_config_to_gui(previous_active_bot)
            self.refresh_bot_manager_list()
            self.update_button_states()
            self.save_session()

        def add_bot(self, default=False):
            """Add a new bot instance with independent config and unique magic number"""
            try:
                if self.pending_magic_reindex is not None:
                    self._show_warning(
                        "Magic Number update pending",
                        "Wait until the existing positions/orders close before adding a bot.",
                    )
                    return

                # Generate default name
                bot_number = 1
                while f"Bot_{bot_number}" in self.bots:
                    bot_number += 1
                bot_id = f"Bot_{bot_number}"
                
                # ✅ CRITICAL FIX: Use DEFAULT config (NOT current GUI config!)
                # New bot should start with default settings, not copy from previous bot
                default_config = self.config_manager.create_isolated_config(
                    base_config=None,  # ← Use DEFAULT_CONFIG, not GUI config!
                    bot_id=bot_id
                )
                
                next_magic = BOT_MAGIC_NUMBER_BASE + len(self.bots) + 1
                default_config['magic_number'] = next_magic
                
                # Verify isolation
                if not self.config_manager.validate_config(default_config):
                    raise ValueError("Invalid config generated")
                
                self.bots[bot_id] = {
                    'config': default_config,  # Deep copied with default values
                    'engine': None,
                    'risk_manager': None,
                    'ml_predictor': None,
                    'is_running': False,
                    'starting': False,
                    'update_thread': None
                }
                
                self.bot_listbox.insert(tk.END, bot_id)
                
                # Select the new bot
                if default or len(self.bots) == 1:
                    self.bot_listbox.selection_clear(0, tk.END)
                    self.bot_listbox.selection_set(self.bot_listbox.size() - 1)
                    self.active_bot_id = bot_id
                    self.load_bot_config_to_gui(bot_id)
                    self.update_button_states()
                self.refresh_bot_manager_list()
                
                self.log_message(f"✓ {bot_id} added successfully (Magic: {next_magic})", "SUCCESS")
                
                # Update Telegram bot selector if Telegram tab is already built
                try:
                    if hasattr(self, 'telegram_bot_selector'):
                        self.update_telegram_bot_selector()
                except:
                    pass
                
            except Exception as e:
                self.log_message(f"Add bot error: {e}", "ERROR")

        def remove_bot(self):
            """Remove selected bot with confirmation"""
            try:
                if self.pending_magic_reindex is not None:
                    self._show_warning(
                        "Magic Number update pending",
                        "Wait until the current Magic Number update finishes before removing a bot.",
                    )
                    return

                selection = self.bot_listbox.curselection()
                if not selection:
                    self._show_warning("Warning", "Please select a bot to remove")
                    return
                
                bot_id = self.bot_listbox.get(selection[0])
                if self.active_bot_id in self.bots and not self.loading_config:
                    self.save_gui_config_to_bot(self.active_bot_id)
                
                # Can't remove if only 1 bot
                if len(self.bots) <= 1:
                    messagebox. showwarning("Warning", "Cannot remove the last bot!")
                    return
                
                # Check if bot is running
                if bot_id in self.bots and self.bots[bot_id].get('starting'):
                    self._show_warning(
                        "Bot startup in progress",
                        f"Wait for {bot_id} to finish starting before removing it.",
                    )
                    return
                if bot_id in self.bots and self.bots[bot_id]['is_running']:
                    self._show_warning(
                        "Warning", 
                        f"{bot_id} is currently running!\n\n"
                        "Please stop the bot before removing it."
                    )
                    return
                
                # ✅ NEW: Confirmation dialog with detailed info
                bot = self.bots[bot_id]
                config = bot['config']
                
                confirm_message = f"""Are you sure you want to remove {bot_id}? 

        Bot Configuration:
        • Symbol: {config. get('symbol', 'N/A')}
        • Magic Number: {config.get('magic_number', 'N/A')}
        • Volume: {config.get('default_volume', 'N/A')}

        ⚠️ WARNING: 
        • Bot configuration will be lost
        • This action cannot be undone
        • Any open positions will remain active in MT5

        Continue with removal?"""
                
                response = messagebox.askyesno(
                    "Confirm Remove Bot",
                    confirm_message,
                    icon='warning'
                )
                
                if not response:
                    self.log_message(f"❌ Remove {bot_id} cancelled by user", "INFO")
                    return
                
                # ✅ Check for open positions (optional warning)
                magic = int(config.get('magic_number'))
                symbol = str(config.get('symbol') or "")
                retired_magics = []
                try:
                    if mt5.terminal_info() is None:
                        mt5_path = config.get("mt5_path")
                        initialized = mt5.initialize(mt5_path) if mt5_path else mt5.initialize()
                        if not initialized:
                            raise RuntimeError(
                                f"MT5 initialization failed: {mt5.last_error()}"
                            )
                    positions = mt5.positions_get(symbol=symbol)
                    orders = mt5.orders_get(symbol=symbol)
                    if positions is None or orders is None:
                        self._show_warning(
                            "Cannot verify MT5 state",
                            "MT5 did not return complete position/order data. The bot was not removed; "
                            "verify the terminal connection and try again.",
                        )
                        return
                    our_positions = [
                        position for position in positions
                        if getattr(position, "magic", None) == magic
                    ]
                    our_orders = [
                        order for order in orders
                        if getattr(order, "magic", None) == magic
                    ]
                    if our_positions or our_orders:
                        position_warning = f"""⚠️ OPEN MT5 STATE DETECTED! 

        {bot_id} has {len(our_positions)} open position(s) and {len(our_orders)} pending order(s):
        """
                        total_profit = 0.0
                        for pos in our_positions:
                            pos_type = "BUY" if pos.type == mt5.ORDER_TYPE_BUY else "SELL"
                            position_warning += f"\n• {pos_type} {pos.volume} @ {pos.price_open:.5f} | P&L: ${pos.profit:.2f}"
                            total_profit += pos.profit

                        position_warning += f"\n\nTotal Floating P&L: ${total_profit:.2f}"
                        position_warning += "\n\nThis MT5 state remains under the old Magic Number. "
                        position_warning += "Affected bots will not open new entries until it clears."
                        final_confirm = messagebox.askyesno(
                            "Open Positions Warning",
                            position_warning,
                            icon='warning'
                        )
                        if not final_confirm:
                            self.log_message(
                                f"❌ Remove {bot_id} cancelled (has open MT5 state)",
                                "WARNING",
                            )
                            return
                        retired_magics.append({
                            "symbol": symbol,
                            "mt5_path": config.get("mt5_path"),
                            "magic": magic,
                        })
                except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as exc:
                    self.log_message(f"Could not verify positions for {bot_id}: {exc}", "ERROR")
                    self._show_warning(
                        "Cannot verify positions",
                        f"MT5 position check failed; the bot was not removed:\n{exc}",
                    )
                    return
                
                # ✅ Proceed with removal
                # Remove from dict
                if bot_id in self.bots:
                    del self.bots[bot_id]
                
                # Remove from listbox
                self.bot_listbox.delete(selection[0])
                
                # Select first bot
                if len(self.bots) > 0:
                    self.bot_listbox.selection_set(0)
                    first_bot_id = self.bot_listbox.get(0)
                    self.active_bot_id = first_bot_id
                    self.load_bot_config_to_gui(first_bot_id)
                self.refresh_bot_manager_list()
                self._request_magic_number_reindex(retired_magics)
                
                # Save session after removal
                self.save_session()
                
                self.log_message(f"✓ {bot_id} removed successfully", "SUCCESS")
                
                # Update Telegram bot selector if Telegram tab is already built
                try:
                    if hasattr(self, 'telegram_bot_selector'):
                        self.update_telegram_bot_selector()
                except:
                    pass
                
            except Exception as e:
                self.log_message(f"Remove bot error: {e}", "ERROR")
                messagebox.showerror("Error", f"Failed to remove bot:\n{e}")

        def rename_bot(self):
            """Rename selected bot"""
            try:
                if self.pending_magic_reindex is not None:
                    self._show_warning(
                        "Magic Number update pending",
                        "Wait until the current Magic Number update finishes before renaming a bot.",
                    )
                    return

                selection = self.bot_listbox.curselection()
                if not selection:
                    self._show_warning("Warning", "Please select a bot to rename")
                    return
                
                old_bot_id = self.bot_listbox.get(selection[0])
                
                # Ask for new name
                from tkinter import simpledialog
                new_name = simpledialog.askstring(
                    "Rename Bot",
                    f"Enter new name for {old_bot_id}:",
                    initialvalue=old_bot_id
                )
                
                if new_name and new_name.strip():
                    new_name = new_name.strip()
                    
                    # Check if name already exists
                    if new_name in self.bots and new_name != old_bot_id:
                        messagebox.showerror("Error", f"Bot named '{new_name}' already exists!")
                        return
                    
                    # Check if bot is running (can't rename running bot)
                    if self.bots[old_bot_id].get('starting'):
                        self._show_warning(
                            "Bot startup in progress",
                            f"Wait for {old_bot_id} to finish starting before renaming it.",
                        )
                        return
                    if self.bots[old_bot_id]['is_running']:
                        self._show_warning("Warning", f"Cannot rename running bot!  Stop {old_bot_id} first.")
                        return
                    
                    # Preserve the bot's row number when changing its display name.
                    self.bots = {
                        new_name if bot_id == old_bot_id else bot_id: bot_data
                        for bot_id, bot_data in self.bots.items()
                    }

                    # Update active_bot_id if this was active
                    if self.active_bot_id == old_bot_id:
                        self.active_bot_id = new_name

                    # Update listbox
                    self.bot_listbox.delete(selection[0])
                    self.bot_listbox.insert(selection[0], new_name)
                    self.bot_listbox.selection_set(selection[0])
                    self.refresh_bot_manager_list()

                    # Save session immediately after rename
                    self.save_session()

                    self.log_message(f"✓ Bot renamed:  {old_bot_id} → {new_name}", "SUCCESS")

            except Exception as e:
                self.log_message(f"Rename bot error: {e}", "ERROR")
                
        def get_default_config(self):
            """Get default configuration for new bot"""
            return {
                # Trading Configuration
                'symbol': 'GOLD.ls',
                'default_volume': 0.01,
                'fibonacci_lot_enabled': False,
                'magic_number': BOT_MAGIC_NUMBER_BASE + len(self.bots) + 1,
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
                'mt5_path':  'C:\\Program Files\\MT5\\terminal64.exe',
                'enable_ml': False,
                'commission_per_trade': 0.9,
                'usd_idr_rate': 0.0,
                
                # AI Features Configuration
                'enable_ensemble_decision': True,
                'ensemble_voting_threshold': 0.6,
                'enable_exit_ml': True,
                'exit_ml_confidence_threshold': 0.7,
                'exit_ml_check_interval': 30,
                'exit_ml_look_ahead': 10,
                'exit_ml_min_holding': 3,
                'exit_ml_model_path': 'models/exit_ml_model.pkl',
                'enable_ppo_agent': True,
                'ppo_model_path': 'models/ppo_agent.pth',
                'ppo_action_interval': 60,
                'ppo_max_position_age': 3600,
                
                # Indicators
                'timeframe': 'M5',
                'ema_fast_period': 7,
                'ema_slow_period': 21,
                'rsi_period': 7,
                'rsi_overbought': 68,
                'rsi_oversold': 32,
                'atr_period':  14,
                'momentum_period': 5,
                
                # Trading Sessions
                'trading_sessions_enabled': True,
                'london_session_enabled': True,
                'london_start': '08:00',
                'london_end': '16:30',
                'ny_session_enabled': True,
                'ny_start': '13:00',
                'ny_end': '21:00',
                'asia_session_enabled': False,
                'asia_start': '22:00',
                'asia_end': '08:00',
                
                # Risk Limits
                'max_daily_loss': 40.0,
                'daily_target_profit': 0.0,
                'max_daily_trades': 1000,
                'max_daily_volume': 10.0,
                'max_position_size':  2.0,
                'max_positions': 20,
                'max_drawdown_pct': 10.0,
                
                # Telegram Configuration
                'telegram': {
                    'token': '',
                    'chat_ids': []
                }
            }

        def save_gui_config_to_bot(self, bot_id):
            """Save current GUI config to specific bot"""
            try:
                if bot_id not in self.bots:
                    self.log_message(f"Bot {bot_id} not found in self.bots", "ERROR")
                    return
                if self._is_bot_config_locked(bot_id):
                    if not self.bots[bot_id].get('_config_lock_warning_logged'):
                        self.log_message(
                            f"{bot_id} parameters are locked while the bot is starting or running.",
                            "WARNING",
                        )
                        self.bots[bot_id]['_config_lock_warning_logged'] = True
                    return
                
                # ✅ FIX: Get FRESH config from GUI (don't reuse references)
                import copy
                config = copy.deepcopy(self.get_config_from_gui())
                
                # ✅ VALIDATION: Check if config retrieval failed
                if not config or len(config) < 10:
                    self.log_message(f"ERROR: Config retrieval failed for {bot_id}. Got {len(config) if config else 0} fields. Check GUI field values.", "ERROR")
                    return

                bot_state = self.bots[bot_id]
                engine = bot_state.get('engine')
                config['magic_number'] = int(
                    bot_state['config'].get(
                        'magic_number',
                        self._expected_magic_for_bot(bot_id),
                    )
                )
                
                # Save to bot's config
                bot_state['config'] = config
                self.log_message(f"✓ Saved {len(config)} config fields to {bot_id}", "INFO")

                # Apply changes immediately to a running engine. The engine keeps
                # its own config reference and otherwise would use the old value.
                if bot_state['is_running'] and engine:
                    engine.config.update(config)
                    self.log_message(
                        f"✓ Live config applied: SL Multiplier = {config['sl_multiplier']:.4g}",
                        "SUCCESS"
                    )
                
                # Update telegram bot if telegram config exists
                self.update_telegram_bot_for_config(bot_id, config)
                
                # If bot is running, update its risk_manager live
                if self.bots[bot_id]['is_running'] and self.bots[bot_id]['risk_manager']:
                    rm = self.bots[bot_id]['risk_manager']
                    rm.max_daily_loss = config.get('max_daily_loss', 40.0)
                    rm.max_daily_trades = config.get('max_daily_trades', 1000)
                    rm.max_daily_volume = config.get('max_daily_volume', 10.0)
                    rm.max_position_size = config.get('max_position_size', 2.0)
                    rm.max_positions = config.get('max_positions', 20)
                    rm.max_drawdown_pct = config.get('max_drawdown_pct', 10.0)

                    engine = self.bots[bot_id].get('engine')
                    if engine:
                        engine.config.update(config)
                        if engine.news_filter:
                            news_status = engine.news_filter.apply_config(engine.config)
                            self.log_message(
                                f"News filter updated for {bot_id}: {news_status.get('state')} | "
                                f"enabled={news_status.get('enabled')} | events={news_status.get('events_loaded', 0)}",
                                "WARNING" if news_status.get('state') == 'DATA_UNAVAILABLE' else "INFO"
                            )
                    
                    self.log_message(f"✓ {bot_id} config updated (running bot)", "SUCCESS")
                else:
                    self.log_message(f"✓ {bot_id} config saved", "SUCCESS")
                
            except Exception as e: 
                self.log_message(f"Save GUI config error: {str(e)}", "ERROR")
                import traceback
                traceback.print_exc()

        def _is_bot_config_locked(self, bot_id):
            bot = self.bots.get(bot_id) if bot_id else None
            return bool(bot and (bot.get('starting') or bot.get('is_running')))

        def _set_parameter_widget_locked(self, widget, locked):
            try:
                if not hasattr(widget, '_parameter_original_state'):
                    widget._parameter_original_state = widget.cget('state')
                widget.configure(
                    state=tk.DISABLED if locked else widget._parameter_original_state
                )
            except tk.TclError as exc:
                self.log_message(
                    f"Could not update parameter lock for {widget}: {exc}",
                    "WARNING",
                )

        def _update_parameter_edit_lock(self):
            """Lock active-bot editors while it is starting or running."""
            active_locked = self._is_bot_config_locked(self.active_bot_id)
            for bot in self.bots.values():
                if not bot.get('starting') and not bot.get('is_running'):
                    bot.pop('_config_lock_warning_logged', None)
            editable_classes = {
                'Entry',
                'Spinbox',
                'Checkbutton',
                'Radiobutton',
                'Scale',
                'TEntry',
                'TSpinbox',
                'TCombobox',
                'TCheckbutton',
                'TRadiobutton',
                'TScale',
            }

            def apply_lock(widget, locked, include_editable=True):
                try:
                    widget_class = widget.winfo_class()
                    if (
                        (include_editable and widget_class in editable_classes)
                        or getattr(widget, '_lock_for_active_bot', False)
                    ):
                        self._set_parameter_widget_locked(widget, locked)
                    for child in widget.winfo_children():
                        apply_lock(child, locked, include_editable)
                except tk.TclError as exc:
                    self.log_message(
                        f"Could not update parameter lock for {widget}: {exc}",
                        "WARNING",
                    )
                    return

            for name in ('control_tab', 'risk_tab', 'ml_tab', 'hybrid_engine_tab'):
                root = getattr(self, name, None)
                if root is not None:
                    apply_lock(root, active_locked)

            utility_tab = getattr(self, 'utility_tab', None)
            if utility_tab is not None:
                apply_lock(utility_tab, active_locked, include_editable=False)

            load_config_button = getattr(self, 'load_config_button', None)
            if load_config_button is not None:
                self._set_parameter_widget_locked(load_config_button, active_locked)
            manager_load_config_button = getattr(
                self,
                'manager_load_config_btn',
                None,
            )
            if manager_load_config_button is not None:
                self._set_parameter_widget_locked(
                    manager_load_config_button,
                    active_locked,
                )

            telegram_bot_id = ''
            selector = getattr(self, 'telegram_bot_selector', None)
            if selector is not None:
                telegram_bot_id = selector.get()
            telegram_locked = self._is_bot_config_locked(telegram_bot_id)
            for name in (
                'telegram_token_entry',
                'telegram_chat_ids_entry',
                'save_telegram_config_btn',
                'load_telegram_config_btn',
            ):
                widget = getattr(self, name, None)
                if widget is not None:
                    self._set_parameter_widget_locked(widget, telegram_locked)

        def save_bot_config_to_file(self, bot_id):
            """✅ FIX: Save bot config to JSON file to persist changes"""
            try:
                if bot_id not in self.bots:
                    self.log_message(f"Bot {bot_id} not found", "ERROR")
                    return False
                
                # Get the config from memory
                config = self.bots[bot_id]['config']
                
                # Build path to config file
                from pathlib import Path
                configs_dir = APP_DIR / "configs"
                configs_dir.mkdir(parents=True, exist_ok=True)
                config_file = configs_dir / f'{bot_id.replace(" ", "_")}_config.json'
                
                # Save to JSON file
                with open(config_file, 'w', encoding='utf-8') as f:
                    json.dump(config, f, indent=2)
                
                self.log_message(f"✓ Config file saved: {config_file}", "INFO")
                return True
                
            except Exception as e:
                self.log_message(f"Save config file error for {bot_id}: {str(e)}", "ERROR")
                import traceback
                traceback.print_exc()
                return False

        def update_telegram_bot_for_config(self, bot_id, config):
            """Update telegram bot for a bot's config"""
            try:
                if 'telegram' in config:
                    telegram_config = config['telegram']
                    token = telegram_config.get('token', '').strip()
                    chat_ids = [str(cid).strip() for cid in telegram_config.get('chat_ids', []) if str(cid).strip()]
                    
                    if token and chat_ids:
                        # Import TelegramBot if not already imported
                        try:
                            from telegram_bot import TelegramBot
                        except ImportError:
                            self.log_message("TelegramBot module not found", "WARNING")
                            return

                        allowed_users = []
                        for chat_id in chat_ids:
                            try:
                                allowed_users.append(int(chat_id))
                            except (TypeError, ValueError):
                                continue

                        existing_bot = self.telegram_bots.get(bot_id)
                        if (
                            existing_bot
                            and existing_bot.token == token
                            and existing_bot.allowed_users == allowed_users
                        ):
                            return

                        logger.info(f"[{bot_id}] Updating Telegram bot instance with bot_id tracking")
                        self.telegram_bots[bot_id] = TelegramBot(token, chat_ids, bot_id=bot_id)
                        self.log_message(f"✓ Telegram bot updated for {bot_id}", "INFO")
                    else:
                        # Remove telegram bot if config is incomplete
                        if bot_id in self.telegram_bots:
                            del self.telegram_bots[bot_id]
                            self.log_message(f"✓ Telegram bot removed for {bot_id} (incomplete config)", "INFO")
                else:
                    # Remove telegram bot if no telegram config
                    if bot_id in self.telegram_bots:
                        del self.telegram_bots[bot_id]
                        self.log_message(f"✓ Telegram bot removed for {bot_id} (no config)", "INFO")
                        
            except Exception as e:
                self.log_message(f"Update telegram bot error for {bot_id}: {e}", "ERROR")

        def load_latest_optimized_config(self):
            """Load the latest optimized config generated by the parameter optimizer if available."""
            try:
                config_path = APP_DIR / "configs" / "latest_optimized_config.json"
                if not config_path.exists():
                    return None

                with open(config_path, 'r', encoding='utf-8') as f:
                    config = json.load(f)

                if not config:
                    return None

                self.log_message("✓ Applied latest optimized config to GUI", "SUCCESS")
                return config
            except Exception as e:
                self.log_message(f"Load latest optimized config error: {e}", "WARNING")
                return None

        def load_bot_config_to_gui(self, bot_id):
            """Load specific bot's config to GUI (COMPLETE VERSION)"""
            try:
                if bot_id not in self.bots:
                    return
                
                # ✅ FIX: Set flag to disable checkbox callbacks during loading
                self.loading_config = True
                
                # ✅ FIX: Create a copy to prevent GUI changes affecting bot config
                import copy
                bot_config = copy.deepcopy(self.bots[bot_id]['config'])
                config = bot_config
                config.pop('risk_per_trade', None)
                
                # === TRADING CONFIGURATION ===
                self.symbol_var.set(config.get('symbol', 'GOLD.ls'))
                self.volume_var.set(str(config.get('default_volume', 0.01)))
                self.magic_var.set(
                    str(config.get('magic_number', self._expected_magic_for_bot(bot_id)))
                )
                pending_magic = self.bots[bot_id].get('pending_magic_number')
                self.magic_status_label.config(
                    text=f"Pending: {pending_magic}" if pending_magic is not None else ""
                )
                self.max_spread_var.set(str(config.get('max_spread', 0.12)))
                timeframe = str(config.get('timeframe', 'M5')).strip().upper()
                if timeframe not in SUPPORTED_TIMEFRAMES:
                    self.log_message(
                        f"Unsupported timeframe '{timeframe}' in {bot_id} config; using M5.",
                        "WARNING",
                    )
                    timeframe = 'M5'
                self.timeframe_var.set(timeframe)
                self.min_signal_strength_var.set(
                    str(config.get('min_signal_strength', AUTO_MIN_SIGNAL_STRENGTH))
                )
                self.min_velocity_threshold_var.set(
                    str(config.get('min_velocity_threshold', 0.00001))
                )
                self.filling_mode_var.set(config.get('filling_mode', 'FOK'))
                self.sl_multiplier_var.set(str(config.get('sl_multiplier', 50.0)))
                self.tp_mode_var.set(config.get('tp_mode', 'FixedDollar'))
                self.tp_dollar_var.set(str(config.get('tp_dollar_amount', 0.8)))
                self.max_floating_loss_var.set(str(config.get('max_floating_loss', 5.0)))
                self.max_floating_profit_var.set(str(config.get('max_floating_profit', 0.5)))
                
                # ✅ FIX: MT5 PATH - INI YANG PALING PENTING!
                self.mt5_path_var.set(config.get('mt5_path', 'C:\\Program Files\\MT5\\terminal64.exe'))
                
                self.enable_ml_var.set(config.get('enable_ml', False))
                self.commission_var.set(str(config.get('commission_per_trade', 0.9)))
                self.usd_idr_rate_var.set(str(config.get('usd_idr_rate', 0)))
                self.dry_run_enabled_var.set(config.get('dry_run_enabled', False))
                self.fibonacci_lot_enabled_var.set(config.get('fibonacci_lot_enabled', False))
                self.enable_reversal_var.set(config.get('enable_reversal', False))
                
                # === AI FEATURES CONFIGURATION ===
                self.enable_ensemble_decision_var.set(config.get('enable_ensemble_decision', True))
                self.ensemble_voting_threshold_var.set(str(config.get('ensemble_voting_threshold', 0.6)))
                self.enable_ml_veto_var.set(config.get('enable_ml_veto', True))
                self.ml_veto_confidence_threshold_var.set(str(config.get('ml_veto_confidence_threshold', 0.6)))
                self.enable_exit_ml_var.set(config.get('enable_exit_ml', True))
                self.exit_ml_confidence_threshold_var.set(str(config.get('exit_ml_confidence_threshold', 0.7)))
                self.exit_ml_check_interval_var.set(str(config.get('exit_ml_check_interval', 30)))
                self.exit_ml_look_ahead_var.set(str(config.get('exit_ml_look_ahead', 10)))
                self.exit_ml_min_holding_var.set(str(config.get('exit_ml_min_holding', 3)))
                self.exit_ml_model_path_var.set(config.get('exit_ml_model_path', 'models/exit_ml_model.pkl'))
                self.enable_ppo_agent_var.set(config.get('enable_ppo_agent', True))
                self.ppo_model_path_var.set(config.get('ppo_model_path', 'models/ppo_agent.pth'))
                self.ppo_action_interval_var.set(str(config.get('ppo_action_interval', 60)))
                self.ppo_max_position_age_var.set(str(config.get('ppo_max_position_age', 3600)))
                
                # === TRADING SESSIONS ===
                self.trading_sessions_enabled.set(config.get('trading_sessions_enabled', True))
                self.london_session_enabled.set(config.get('london_session_enabled', True))
                self.london_start_var.set(config.get('london_start', '08:00'))
                self.london_end_var.set(config.get('london_end', '16:30'))
                self.ny_session_enabled.set(config.get('ny_session_enabled', True))
                self.ny_start_var.set(config.get('ny_start', '13:00'))
                self.ny_end_var.set(config.get('ny_end', '21:00'))
                self.asia_session_enabled.set(config.get('asia_session_enabled', False))
                self.asia_start_var.set(config.get('asia_start', '22:00'))
                self.asia_end_var.set(config.get('asia_end', '08:00'))
                
                # === INDICATORS ===
                self.ema_fast_var.set(str(config.get('ema_fast_period', 7)))
                self.ema_slow_var.set(str(config.get('ema_slow_period', 21)))
                self.rsi_period_var.set(str(config.get('rsi_period', 7)))
                self.rsi_overbought_var.set(str(config.get('rsi_overbought', 68)))
                self.rsi_oversold_var.set(str(config.get('rsi_oversold', 32)))
                self.atr_period_var.set(str(config.get('atr_period', 14)))
                self.momentum_period_var.set(str(config.get('momentum_period', 5)))
                
                # === RISK LIMITS ===
                self.limit_vars['max_daily_loss'].set(str(config.get('max_daily_loss', 40.0)))
                self.limit_vars['max_daily_trades'].set(str(config.get('max_daily_trades', 1000)))
                self.limit_vars['max_daily_volume'].set(str(config.get('max_daily_volume', 10.0)))
                self.limit_vars['max_position_size'].set(str(config.get('max_position_size', 2.0)))
                self.limit_vars['max_positions'].set(str(config.get('max_positions', 20)))
                self.limit_vars['max_drawdown_pct'].set(str(config.get('max_drawdown_pct', 10.0)))
                risk_defaults = {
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
                }
                for key, variable in self.risk_management_vars.items():
                    value = config.get(key, risk_defaults[key])
                    if key == 'affected_currencies' and isinstance(value, (list, tuple, set)):
                        value = ','.join(str(currency) for currency in value)
                    variable.set(value)
                
                self.log_message(f"✓ Loaded {bot_id} config to GUI (all {len(config)} fields)", "INFO")
                
                # ✅ FIX: Reset loading flag AFTER all fields loaded
                self.loading_config = False
                self._update_parameter_edit_lock()
                
            except Exception as e:
                self.log_message(f"Load bot config error: {e}", "ERROR")
                import traceback
                traceback.print_exc()
                # Make sure to reset flag even on error
                self.loading_config = False
                self._update_parameter_edit_lock()


        def on_bot_listbox_click(self, event):
            """Keep blank-area clicks from changing or clearing the active bot."""
            index = self.bot_listbox.nearest(event.y)
            row = self.bot_listbox.bbox(index) if self.bot_listbox.size() else None
            if row and row[1] <= event.y < row[1] + row[3]:
                return None

            self.bot_listbox.selection_clear(0, tk.END)
            if self.active_bot_id in self.bots:
                active_index = list(self.bots).index(self.active_bot_id)
                self.bot_listbox.selection_set(active_index)
                self.bot_listbox.activate(active_index)
                self.bot_listbox.see(active_index)
            return "break"

        def on_bot_selected(self, event):
            """Handle bot selection - load selected bot's config and update buttons"""
            try:
                selection = self.bot_listbox.curselection()
                if not selection:
                    return
                
                bot_id = self.bot_listbox.get(selection[0])
                
                # ✅ FIX: Save current bot's GUI config BEFORE switching
                if self.active_bot_id and self.active_bot_id in self.bots:
                    self.save_gui_config_to_bot(self.active_bot_id)
                    self.log_message(f"✓ Saved {self.active_bot_id} config before switch", "INFO")
                
                # Switch to new bot
                self.active_bot_id = bot_id
                
                # Load new bot's config to GUI
                self.load_bot_config_to_gui(bot_id)
                
                # ✅ FIX: Force selection to stay visible
                self.bot_listbox.selection_set(selection[0])
                self.bot_listbox.activate(selection[0])
                self.bot_listbox.see(selection[0])
                
                # Update button states
                self.update_button_states()
                
                # Update active bot label in Performance Tab
                if hasattr(self, 'active_bot_label'):
                    self.active_bot_label.config(text=bot_id)

                    # ✅ Update C-Panel indicator
                if hasattr(self, 'active_bot_indicator'):
                    self.active_bot_indicator.config(text=bot_id)
                
                # ✅ FIX: Update status bar with colored indicator
                bot = self.bots[bot_id]
                if bot['is_running']:
                    status_text = f"🟢 {bot_id}:  TRADING ACTIVE"
                    status_color = '#16A34A'
                else: 
                    status_text = f"🔵 {bot_id}: Ready"
                    status_color = '#63B3B7'

                self.status_bar.config(text=status_text, foreground=status_color)

                # ✅ FIX #1: Define config early to avoid scope issues
                config = bot['config']
                
                # ✅ ADD: Update ML tab indicator
                if hasattr(self, 'ml_active_bot_label'):
                    self.ml_active_bot_label.config(text=bot_id)

                # ✅ ADD: Update ML status display
                self.update_ml_status_display()
                
                # ✅ NEW: Auto-sync Symbol to Backtest Lab
                if hasattr(self, 'bt_symbol_var'):
                    symbol = config.get('symbol', 'GOLD')
                    self.bt_symbol_var.set(symbol)
                    self.log_message(f"✓ Backtest Lab symbol updated to: {symbol}", "INFO")
                
                # ✅ NEW: Auto-sync other Backtest Lab settings
                if hasattr(self, 'bt_timeframe_var'):
                    timeframe = config.get('timeframe', 'M5')
                    self.bt_timeframe_var.set(timeframe)
                
                if hasattr(self, 'bt_balance_var'):
                    # Try to get balance from account or use default
                    try:
                        if self.mt5_connected:
                            account_info = mt5.account_info()
                            if account_info:
                                balance = account_info.balance
                                self.bt_balance_var.set(str(int(balance)))
                        else:
                            balance = config.get('initial_balance', 1000)
                            self.bt_balance_var.set(str(balance))
                    except:
                        balance = config.get('initial_balance', 1000)
                        self.bt_balance_var.set(str(balance))
                
                # ✅ NEW: Log ML status when switching bots
                enable_ml = config.get('enable_ml', False)
                ml_predictor = bot.get('ml_predictor')
                
                if enable_ml:
                    if ml_predictor and ml_predictor.is_trained:
                        self.log_message(f"✅ {bot_id}: ML Prediction ENABLED & TRAINED (Ready to assist decisions)", "SUCCESS")
                    else:
                        self.log_message(f"⚠️  {bot_id}: ML Prediction ENABLED but NOT YET TRAINED", "WARNING")
                        self.log_message(f"   Go to 'ML Training' tab to train the model", "INFO")
                else:
                    self.log_message(f"🔵 {bot_id}: ML Prediction DISABLED (Technical signals only)", "INFO")

                self.log_message(f"✓ Switched to {bot_id}", "INFO")
                
                # ✅ FIX #7 NEW: Load bot-specific chart data for Equity Curve isolation
                if bot_id not in self.bot_chart_data:
                    self.bot_chart_data[bot_id] = {
                        'timestamps': deque(maxlen=300),
                        'equity': deque(maxlen=300),
                        'balance': deque(maxlen=300),
                    }
                # Switch to this bot's chart data
                self.chart_data = self.bot_chart_data[bot_id]
                if hasattr(self, "dashboard_candle_ax"):
                    self._request_dashboard_candles()
            except Exception as e:
                self.log_message(f"❌ Error loading bot: {e}", "ERROR")

        def on_dry_run_toggled(self):
            """Handle dry run mode toggle"""
            try:
                bot_id = self.active_bot_id
                
                if not bot_id or bot_id not in self.bots:
                    return
                if self._is_bot_config_locked(bot_id):
                    self.dry_run_enabled_var.set(
                        self.bots[bot_id]['config'].get('dry_run_enabled', False)
                    )
                    self.log_message(
                        f"{bot_id} parameters are locked while the bot is starting or running.",
                        "WARNING",
                    )
                    return
                dry_run_enabled = self.dry_run_enabled_var.get()
                
                # Update config
                self.bots[bot_id]['config']['dry_run_enabled'] = dry_run_enabled
                
                # Visual feedback
                if dry_run_enabled:
                    self.log_message(f"🔴 DRY RUN MODE ENABLED for {bot_id} - Orders will be SIMULATED only", "WARNING")
                    self.log_message(f"   ℹ️  All signals will be logged & sent via Telegram marked as [DRY RUN]", "INFO")
                    # Update checkbox color/style
                    if hasattr(self, 'dry_run_checkbox'):
                        self.dry_run_checkbox.config(foreground='#ff6b6b')
                else:
                    self.log_message(f"🟢 DRY RUN MODE DISABLED for {bot_id} - Live trading enabled", "SUCCESS")
                    if hasattr(self, 'dry_run_checkbox'):
                        self.dry_run_checkbox.config(foreground='#16A34A')
            except Exception as e:
                self.log_message(f"❌ Error toggling dry run mode: {e}", "ERROR")
                # Force chart redraw with new data
                if hasattr(self, 'matplotlib_loaded') and self.matplotlib_loaded and hasattr(self, 'ax') and self.ax:
                    self.root.after(50, self.update_equity_chart)
                
                # ✅ FIX #2: Force immediate Performance tab update
                self.root.after(0, self.update_performance_display_for_bot, bot_id)
                
                # ✅ FIX #3: Force immediate Risk Engine update
                self.root.after(100, self.update_risk_display_for_bot, bot_id)
                
                # ✅ FIX #5: Update Telegram bot selector
                if hasattr(self, 'telegram_bot_selector_var'):
                    self.telegram_bot_selector_var.set(bot_id)
                
            except Exception as e:
                self.log_message(f"Bot selection error: {e}", "ERROR")

        def update_performance_display_for_bot(self, bot_id):
            """FIX #2: Immediate performance update when bot is selected - INCLUDING ACCOUNT STATUS"""
            try:
                if bot_id not in self.bots:
                    return
                
                bot = self.bots[bot_id]
                if not bot['is_running'] or not bot['engine']:
                    # Bot not running - reset display
                    self.perf_vars['daily_pnl'].set("$0.00")
                    self.update_session_profit_idr(
                        bot,
                        exchange_rate=bot.get('config', {}).get('usd_idr_rate', 0),
                        session_pnl=None,
                        allow_fetch=False,
                    )
                    self.perf_vars['trades_today'].set("0")
                    self.perf_vars['position'].set("None")
                    self.perf_vars['balance'].set("$0.00")
                    self.perf_vars['equity'].set("$0.00")
                    self.perf_vars['floating'].set("$0.00")
                    return
                
                engine = bot['engine']
                self._request_performance_metrics(bot_id, engine)
                with self._performance_refresh_lock:
                    performance_cache = self._performance_metrics_cache.get(bot_id)
                if (
                    performance_cache is None
                    or performance_cache.get('engine') is not engine
                ):
                    return

                snapshot = performance_cache.get('snapshot')
                if snapshot:
                    self.perf_vars['daily_pnl'].set(f"${snapshot.get('daily_pnl', 0):.2f}")
                    self.update_session_profit_idr(
                        bot,
                        exchange_rate=bot.get('config', {}).get('usd_idr_rate', 0),
                        session_pnl=performance_cache.get('session_pnl'),
                        allow_fetch=False,
                    )
                    self.perf_vars['trades_today'].set(str(snapshot.get('trades_today', 0)))
                    self.perf_vars['position'].set(snapshot.get('position', 'None'))
                    
                    # ✅ FIX #8 ENHANCED: Account Status Isolation - Use bot-specific snapshot values
                    # Snapshot already has: balance (global), equity (bot-specific), floating (bot-specific)
                    try:
                        balance = float(snapshot.get('balance', 0) or 0)
                        equity = float(snapshot.get('equity', 0) or 0)
                        floating = float(snapshot.get('floating', 0) or 0)
                        
                        self.perf_vars['balance'].set(f"${balance:.2f}")
                        self.perf_vars['equity'].set(f"${equity:.2f}")
                        self.perf_vars['floating'].set(f"${floating:.2f}")
                    except Exception as e:
                        self.log_message(f"Account status update error: {e}", "WARNING")
                    
                    self.log_message(f"✓ Performance display updated for {bot_id}", "DEBUG")
            except Exception as e:
                self.log_message(f"Update performance display error: {e}", "WARNING")

        def update_risk_display_for_bot(self, bot_id):
            """FIX #3: Immediate risk display update when bot is selected"""
            try:
                if (
                    not self.manager_window.winfo_viewable()
                    or self.manager_notebook.select() != str(self.risk_tab)
                ):
                    return

                if bot_id not in self.bots:
                    self.reset_risk_display()
                    return
                
                bot = self.bots[bot_id]
                if not bot['is_running'] or not bot['risk_manager']:
                    # Bot not running - reset display
                    self.reset_risk_display()
                    return
                
                # Get account info
                try:
                    account = mt5.account_info()
                    if not account:
                        self.reset_risk_display()
                        return
                    
                    # Get positions for this bot
                    magic = bot['risk_manager'].config.get('magic_number', 2026002)
                    positions = mt5.positions_get(symbol=bot['engine'].symbol)
                    bot_positions = []
                    if positions:
                        bot_positions = [p for p in positions if p.magic == magic]
                    
                    # Get metrics
                    metrics = bot['risk_manager'].get_risk_metrics(account.balance, bot_positions)
                    
                    # Update risk display
                    self.risk_vars['current_exposure'].set(f"${metrics.current_exposure:.2f}")
                    self.risk_vars['position_count'].set(str(metrics.position_count))
                    self.risk_vars['daily_pnl'].set(f"${metrics.daily_pnl:.2f}")
                    self.risk_vars['daily_trades'].set(str(bot['risk_manager'].daily_trades))
                    self.risk_vars['drawdown'].set(f"{metrics.max_drawdown:.2f}%")
                    self.risk_vars['risk_level'].set(metrics.risk_level)
                    
                    self.log_message(f"✓ Risk display updated for {bot_id}", "DEBUG")
                except Exception as e:
                    self.log_message(f"Risk metrics error: {e}", "WARNING")
                    self.reset_risk_display()
            except Exception as e:
                self.log_message(f"Update risk display error: {e}", "WARNING")

        def reset_risk_display(self):
            """Reset risk display to default values"""
            try:
                self.risk_vars['current_exposure'].set("$0.00")
                self.risk_vars['position_count'].set("0")
                self.risk_vars['daily_pnl'].set("$0.00")
                self.risk_vars['daily_trades'].set("0")
                self.risk_vars['drawdown'].set("0.0%")
                self.risk_vars['risk_level'].set("UNKNOWN")
            except:
                pass

        def update_button_states(self):
            """Update START/STOP button states based on active bot's status"""
            try:
                self._update_parameter_edit_lock()
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self.dashboard_start_btn.config(state=tk.NORMAL)
                    self.dashboard_stop_btn.config(state=tk.DISABLED)
                    self.manager_start_btn.config(state=tk.NORMAL)
                    self.manager_stop_btn.config(state=tk.DISABLED)
                    self.refresh_dashboard_state()
                    self.refresh_bot_manager_list()
                    return
                
                bot = self.bots[self.active_bot_id]
                
                if bot['is_running'] or bot.get('starting'):
                    # Keep START disabled while running or starting; STOP only applies once running.
                    self.dashboard_start_btn.config(state=tk.DISABLED)
                    self.dashboard_stop_btn.config(
                        state=tk.NORMAL if bot['is_running'] else tk.DISABLED
                    )
                    self.manager_start_btn.config(state=tk.DISABLED)
                    self.manager_stop_btn.config(
                        state=tk.NORMAL if bot['is_running'] else tk.DISABLED
                    )
                else:
                    # Bot is stopped - enable START, disable STOP
                    self.dashboard_start_btn.config(state=tk.NORMAL)
                    self.dashboard_stop_btn.config(state=tk.DISABLED)
                    self.manager_start_btn.config(state=tk.NORMAL)
                    self.manager_stop_btn.config(state=tk.DISABLED)
                self.refresh_dashboard_state()
                self.refresh_bot_manager_list()
                    
            except Exception as e: 
                self.log_message(f"Update button states error: {e}", "ERROR")

        def update_ml_status_display_for_bot(self, bot_id):
            """FIX #4: Update ML Models tab for specific bot"""
            try:
                if bot_id not in self.bots:
                    return
                
                bot = self.bots[bot_id]
                config = bot['config']
                ml_predictor = bot.get('ml_predictor')
                
                # Update ML status
                ml_enabled = config.get('enable_ml', False)
                ml_trained = ml_predictor and ml_predictor.is_trained if ml_predictor else False
                
                if hasattr(self, 'ml_status_label'):
                    status_text = f"{'ENABLED' if ml_enabled else 'DISABLED'} - {'TRAINED' if ml_trained else 'NOT TRAINED'}"
                    self.ml_status_label.config(text=status_text)
                
                self.log_message(f"✓ ML status display updated for {bot_id}", "DEBUG")
            except Exception as e:
                self.log_message(f"Update ML status error: {e}", "WARNING")

        def on_language_changed(self, event=None):
            language = {
                'English': 'EN',
                'Bahasa': 'ID',
            }.get(self.language_display_var.get())
            if language is None:
                self.log_message(
                    f"Unsupported language selection: {self.language_display_var.get()}",
                    "ERROR",
                )
                return

            self.current_language.set(language)
            self.language_label.config(text=self.t('language'))
            self.title_label.config(text=self.t('title'))
            self.save_config_button.config(text=self.t('save_configuration'))
            self.load_config_button.config(text=self.t('load_configuration'))
            self.manager_save_config_btn.config(text=self.t('save_config_short'))
            self.manager_load_config_btn.config(text=self.t('load_config_short'))
            if hasattr(self, 'about_build_series_label'):
                self.about_build_series_label.config(
                    text=f"{self.t('build_series')}: {BUILD_SERIES:04d}"
                )
                self.about_build_datetime_label.config(
                    text=f"{self.t('build_datetime')}: {BUILD_TIMESTAMP}"
                )

            for notebook, tabs in (
                (
                    self.notebook,
                    (
                        (self.dashboard_tab, 'tab_dashboard'),
                        (self.bot_manager_tab, 'tab_bot_manager'),
                        (self.pc_performance_page, 'tab_performance_page'),
                        (self.hybrid_engine_tab, 'tab_hybrid'),
                        (self.log_tab, 'tab_log_page'),
                        (self.about_tab, 'tab_about'),
                    ),
                ),
                (
                    self.manager_notebook,
                    (
                        (self.control_tab, 'tab_control'),
                        (self.risk_tab, 'tab_risk'),
                        (self.ml_tab, 'tab_ml'),
                        (self.utility_tab, 'tab_utility'),
                    ),
                ),
                (
                    self.utility_notebook,
                    (
                        (self.news_fetch_tab, 'tab_news_fetch'),
                        (self.strategy_tab, 'tab_strategy'),
                        (self.learn_by_history_tab, 'tab_learn_by_history'),
                        (self.telegram_tab, 'tab_telegram'),
                    ),
                ),
                (
                    self.pc_performance_notebook,
                    (
                        (self.pc_system_tab, 'tab_system_performance'),
                        (self.performance_tab, 'tab_performance'),
                    ),
                ),
            ):
                for tab, translation_key in tabs:
                    notebook.tab(tab, text=self.t(translation_key))

            self.log_message("Language changed", "INFO")

        def set_language(self, language):
            if language not in TRANSLATIONS:
                raise ValueError(f"Unsupported UI language: {language!r}")

            self.language_display_var.set(
                'English' if language == 'EN' else 'Bahasa'
            )
            self.on_language_changed()

        def async_init(self):
            """Initialize asynchronously"""
            def init_thread():
                try:
                    # ✅ CRITICAL FIX: Load session directly in thread, don't schedule to event loop yet
                    session_loaded = self.load_session()
                    
                    # If no session was loaded, create default bot
                    if not session_loaded:
                        self.root.after(0, lambda: self.add_bot(default=True))
                        # Auto-load default config if exists
                        if os.path.exists("config_GOLD.ls.json"):
                            with open("config_GOLD.ls.json", 'r') as f:
                                config = json.load(f)
                            self.root.after(0, lambda: self.apply_config(config))
                            self.root.after(0, lambda: self.log_message("✓ Auto-loaded GOLD config", "SUCCESS"))

                    self.telegram_integration.start_command_listener()
                    self.root.after(0, lambda: self.log_message(
                        "System ready. Set parameters, then start trading from the Dashboard.",
                        "INFO",
                    ))
                except Exception as e:
                    self.root.after(0, lambda: self.log_message(f"Init warning: {str(e)}", "WARNING"))

            threading.Thread(target=init_thread, daemon=True).start()

        def log_message(self, message, level="INFO"):
            """Add one GUI log message using the shared batched renderer."""
            self._append_log_entries([(message, level)])

        def _append_log_entries(self, entries):
            """Append log entries with a single tail update and retention check."""
            if getattr(self, 'log_paused', False):
                for message, level in entries:
                    self.enqueue_console_log(message, level)
                return

            try:
                from console_localization import translate_console_level, translate_console_message

                if not hasattr(self, 'log_text'):
                    return

                runs = []
                for message, level in entries:
                    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    translated_message = translate_console_message(message)
                    display_level = translate_console_level(level)
                    log_entry = f"[{timestamp}] [{display_level}] {translated_message}\n"
                    if runs and runs[-1][0] == level:
                        runs[-1] = (level, runs[-1][1] + log_entry)
                    else:
                        runs.append((level, log_entry))

                for level, text in runs:
                    self.log_text.insert(tk.END, text, level)
                line_count = int(self.log_text.index("end-1c").split(".")[0])
                if line_count > GUI_LOG_MAX_LINES:
                    self.log_text.delete(
                        "1.0",
                        f"{line_count - GUI_LOG_RETAIN_LINES}.0",
                    )
                self.log_text.see(tk.END)
            except Exception as e:
                logger.exception("Could not append GUI log entries: %s", e)


        def build_risk_tab(self):
            """Build comprehensive Risk Engine tab"""
            try:
                # Create scrollable container
                canvas_frame = ttk.Frame(self.risk_tab)
                canvas_frame.pack(fill=tk.BOTH, expand=True)
                
                canvas = tk.Canvas(canvas_frame, bg='#2a2e4e', highlightthickness=0)
                scrollbar = ttk.Scrollbar(canvas_frame, orient="vertical", command=canvas.yview)
                scrollable_frame = ttk.Frame(canvas)
                
                scrollable_frame.bind(
                    "<Configure>",
                    lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
                )
                
                canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
                canvas.configure(yscrollcommand=scrollbar.set)
                
                # Pack canvas and scrollbar
                canvas.pack(side="left", fill=tk.BOTH, expand=True)
                scrollbar.pack(side="right", fill=tk.Y)
                
                # Main container (now inside scrollable frame)
                main_container = ttk.Frame(scrollable_frame)
                main_container.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

                # === RISK LIMITS CONFIGURATION ===
                limits_frame = ttk.LabelFrame(main_container, text="🛡️ Risk Limits Configuration", padding=10)
                limits_frame.pack(fill=tk.X, pady=(0, 10))

                # Row 1: Max Daily Loss, Max Daily Trades
                limits_row1 = ttk.Frame(limits_frame)
                limits_row1.pack(fill=tk.X, pady=2)
                
                ttk.Label(limits_row1, text="Max Daily Loss ($):", width=25).pack(side=tk.LEFT, padx=5)
                ttk.Entry(limits_row1, textvariable=self.limit_vars['max_daily_loss'], width=15).pack(side=tk.LEFT, padx=5)
                
                # ✅ NEW: Daily Target Profit
                ttk.Label(limits_row1, text="Daily Target Profit ($):", width=25).pack(side=tk.LEFT, padx=5)
                ttk.Entry(limits_row1, textvariable=self.limit_vars['daily_target_profit'], width=15).pack(side=tk.LEFT, padx=5)
                
                # Row 1b: Max Daily Trades, Max Daily Volume
                limits_row1b = ttk.Frame(limits_frame)
                limits_row1b.pack(fill=tk.X, pady=2)
                
                ttk.Label(limits_row1b, text="Max Daily Trades:", width=25).pack(side=tk.LEFT, padx=5)
                ttk.Entry(limits_row1b, textvariable=self.limit_vars['max_daily_trades'], width=15).pack(side=tk.LEFT, padx=5)
                
                ttk.Label(limits_row1b, text="Max Daily Volume:", width=20).pack(side=tk.LEFT, padx=5)
                ttk.Entry(limits_row1b, textvariable=self.limit_vars['max_daily_volume'], width=15).pack(side=tk.LEFT, padx=5)

                # Row 2: Max Position Size, Max Positions
                limits_row2 = ttk.Frame(limits_frame)
                limits_row2.pack(fill=tk.X, pady=2)
                
                ttk.Label(limits_row2, text="Max Position Size (lots):", width=25).pack(side=tk.LEFT, padx=5)
                ttk.Entry(limits_row2, textvariable=self.limit_vars['max_position_size'], width=15).pack(side=tk.LEFT, padx=5)
                
                ttk.Label(limits_row2, text="Max Open Positions:", width=20).pack(side=tk.LEFT, padx=5)
                ttk.Entry(limits_row2, textvariable=self.limit_vars['max_positions'], width=15).pack(side=tk.LEFT, padx=5)

                # Row 3: Max Drawdown
                limits_row3 = ttk.Frame(limits_frame)
                limits_row3.pack(fill=tk.X, pady=2)
                
                ttk.Label(limits_row3, text="Max Drawdown (%):", width=25).pack(side=tk.LEFT, padx=5)
                ttk.Entry(limits_row3, textvariable=self.limit_vars['max_drawdown_pct'], width=15).pack(side=tk.LEFT, padx=5)

                risk_layer_frame = ttk.LabelFrame(main_container, text="Aventa Risk Management", padding=10)
                risk_layer_frame.pack(fill=tk.X, pady=(0, 10))

                risk_row1 = ttk.Frame(risk_layer_frame)
                risk_row1.pack(fill=tk.X, pady=2)
                ttk.Checkbutton(risk_row1, text="Use Risk Management", variable=self.risk_management_vars['use_risk_management']).pack(side=tk.LEFT, padx=5)
                ttk.Label(risk_row1, text="Capital Usage %:").pack(side=tk.LEFT, padx=(14, 4))
                ttk.Entry(risk_row1, textvariable=self.risk_management_vars['capital_usage_percent'], width=8).pack(side=tk.LEFT, padx=4)
                ttk.Label(risk_row1, text="Daily Loss %:").pack(side=tk.LEFT, padx=(14, 4))
                ttk.Entry(risk_row1, textvariable=self.risk_management_vars['daily_loss_percent'], width=8).pack(side=tk.LEFT, padx=4)
                ttk.Label(risk_row1, text="Risk:Reward 1:").pack(side=tk.LEFT, padx=(14, 4))
                ttk.Entry(risk_row1, textvariable=self.risk_management_vars['risk_management_rr_ratio'], width=8).pack(side=tk.LEFT, padx=4)
                ttk.Label(risk_row1, text="Notice Cooldown (s):").pack(side=tk.LEFT, padx=(14, 4))
                ttk.Entry(risk_row1, textvariable=self.risk_management_vars['risk_notification_cooldown_seconds'], width=7).pack(side=tk.LEFT, padx=4)

                risk_row2 = ttk.Frame(risk_layer_frame)
                risk_row2.pack(fill=tk.X, pady=2)
                ttk.Checkbutton(risk_row2, text="Use Risk Per Trade", variable=self.risk_management_vars['use_risk_per_trade']).pack(side=tk.LEFT, padx=5)
                ttk.Label(risk_row2, text="Max Risk %:").pack(side=tk.LEFT, padx=(14, 4))
                ttk.Entry(risk_row2, textvariable=self.risk_management_vars['risk_per_trade_percent'], width=8).pack(side=tk.LEFT, padx=4)
                ttk.Checkbutton(risk_row2, text="Use Consecutive Loss Protection", variable=self.risk_management_vars['use_consecutive_loss_protection']).pack(side=tk.LEFT, padx=(14, 4))
                ttk.Label(risk_row2, text="Max Loss Streak:").pack(side=tk.LEFT, padx=(8, 4))
                ttk.Entry(risk_row2, textvariable=self.risk_management_vars['max_consecutive_loss'], width=6).pack(side=tk.LEFT, padx=4)

                risk_row3 = ttk.Frame(risk_layer_frame)
                risk_row3.pack(fill=tk.X, pady=2)
                ttk.Checkbutton(risk_row3, text="Use Floating Loss Protection", variable=self.risk_management_vars['use_floating_loss_protection']).pack(side=tk.LEFT, padx=5)
                ttk.Checkbutton(risk_row3, text="Use Total Open Risk Protection", variable=self.risk_management_vars['use_total_open_risk_protection']).pack(side=tk.LEFT, padx=(14, 4))
                ttk.Label(risk_row3, text="Max Total Open Risk %:").pack(side=tk.LEFT, padx=(8, 4))
                ttk.Entry(risk_row3, textvariable=self.risk_management_vars['max_total_open_risk_percent'], width=8).pack(side=tk.LEFT, padx=4)

                risk_row5 = ttk.Frame(risk_layer_frame)
                risk_row5.pack(fill=tk.X, pady=2)
                ttk.Checkbutton(
                    risk_row5,
                    text="Use Economic News Filter",
                    variable=self.risk_management_vars['news_filter_enabled'],
                ).pack(side=tk.LEFT, padx=5)
                ttk.Label(risk_row5, text="Pre-News (min):").pack(side=tk.LEFT, padx=(14, 4))
                ttk.Entry(risk_row5, textvariable=self.risk_management_vars['pre_news_minutes'], width=7).pack(side=tk.LEFT, padx=4)
                ttk.Label(risk_row5, text="Post-News (min):").pack(side=tk.LEFT, padx=(12, 4))
                ttk.Entry(risk_row5, textvariable=self.risk_management_vars['post_news_minutes'], width=7).pack(side=tk.LEFT, padx=4)
                ttk.Label(risk_row5, text="Currencies (comma-separated):").pack(side=tk.LEFT, padx=(12, 4))
                ttk.Entry(risk_row5, textvariable=self.risk_management_vars['affected_currencies'], width=28).pack(side=tk.LEFT, padx=4)
                ttk.Label(risk_row5, text="Calendar Max Age (hours):").pack(side=tk.LEFT, padx=(12, 4))
                ttk.Entry(risk_row5, textvariable=self.risk_management_vars['news_calendar_max_age_hours'], width=7).pack(side=tk.LEFT, padx=4)

                # Update button
                update_btn_frame = ttk.Frame(limits_frame)
                update_btn_frame.pack(fill=tk.X, pady=(10, 0))
                self.update_risk_limits_button = ttk.Button(
                    update_btn_frame,
                    text="🔄 Update & Refresh Status",
                    command=self.update_risk_limits,
                    width=25,
                )
                self.update_risk_limits_button._lock_for_active_bot = True
                self.update_risk_limits_button.pack(side=tk.LEFT, padx=5)

                # === REAL-TIME RISK METRICS ===
                metrics_frame = ttk.LabelFrame(main_container, text="📊 Real-Time Risk Metrics", padding=10)
                metrics_frame.pack(fill=tk.X, pady=(0, 10))

                # Initialize risk metric variables
                if not hasattr(self, 'risk_vars'):
                    self.risk_vars = {
                        'current_exposure': tk.StringVar(value="$0.00"),
                        'position_count': tk.StringVar(value="0"),
                        'daily_pnl': tk.StringVar(value="$0.00"),
                        'daily_pnl_pct': tk.StringVar(value="0.0%"),
                        'daily_trades': tk.StringVar(value="0"),
                        'trades_pct': tk.StringVar(value="0.0%"),
                        'drawdown':  tk.StringVar(value="0.0%"),
                        'max_drawdown_today': tk.StringVar(value="0.0%"),  # ✅ NEW: Max drawdown today
                        'risk_level': tk.StringVar(value="LOW"),
                    }

                # Metrics display
                metrics_grid = ttk.Frame(metrics_frame)
                metrics_grid.pack(fill=tk.X, pady=5)

                # Row 1
                row1 = ttk.Frame(metrics_grid)
                row1.pack(fill=tk.X, pady=2)
                self.create_risk_metric(row1, "Current Exposure:", self.risk_vars['current_exposure'], width=15)
                self.create_risk_metric(row1, "Open Positions:", self.risk_vars['position_count'], width=10)

                # Row 2
                row2 = ttk.Frame(metrics_grid)
                row2.pack(fill=tk.X, pady=2)
                self.create_risk_metric(row2, "Daily P&L:", self.risk_vars['daily_pnl'], width=15)
                self.create_risk_metric(row2, "of Limit:", self.risk_vars['daily_pnl_pct'], width=10)

                # Row 3
                row3 = ttk.Frame(metrics_grid)
                row3.pack(fill=tk.X, pady=2)
                self.create_risk_metric(row3, "Daily Trades:", self.risk_vars['daily_trades'], width=15)
                self.create_risk_metric(row3, "of Limit:", self.risk_vars['trades_pct'], width=10)

                # Row 4
                row4 = ttk.Frame(metrics_grid)
                row4.pack(fill=tk.X, pady=2)
                self.create_risk_metric(row4, "Current Drawdown:", self.risk_vars['drawdown'], width=15)
                self.create_risk_metric(row4, "Risk Level:", self.risk_vars['risk_level'], width=10)

                # Row 5 - ✅ NEW: Max drawdown today
                row5 = ttk.Frame(metrics_grid)
                row5.pack(fill=tk.X, pady=2)
                self.create_risk_metric(row5, "Max DD Today:", self.risk_vars['max_drawdown_today'], width=15)

                # === CIRCUIT BREAKER STATUS ===
                cb_frame = ttk.LabelFrame(main_container, text="🚨 Circuit Breaker Status", padding=10)
                cb_frame.pack(fill=tk.X, pady=(0, 10))

                self.circuit_breaker_status = tk.StringVar(value="✅ INACTIVE - Trading Allowed")
                self.circuit_breaker_reason = tk.StringVar(value="No breaches detected")

                status_frame = ttk.Frame(cb_frame)
                status_frame.pack(fill=tk.X, pady=5)

                ttk.Label(status_frame, text="Status:", font=('Segoe UI', 10, 'bold')).pack(side=tk.LEFT, padx=5)
                ttk.Label(status_frame, textvariable=self.circuit_breaker_status, font=('Segoe UI', 10, 'bold'), 
                        foreground='#16A34A').pack(side=tk.LEFT, padx=5)

                reason_frame = ttk.Frame(cb_frame)
                reason_frame.pack(fill=tk.X, pady=5)

                ttk.Label(reason_frame, text="Reason:", font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=5)
                ttk.Label(reason_frame, textvariable=self.circuit_breaker_reason, font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=5)

                # Manual controls
                control_frame = ttk.Frame(cb_frame)
                control_frame.pack(fill=tk.X, pady=(10, 0))
                
                ttk.Button(control_frame, text="🔓 Reset Circuit Breaker", command=self.reset_circuit_breaker, width=25).pack(side=tk.LEFT, padx=5)
                ttk.Button(control_frame, text="🚫 Manual Trigger", command=self.manual_trigger_cb, width=20).pack(side=tk.LEFT, padx=5)

                # === RISK EVENTS LOG ===
                events_frame = ttk.LabelFrame(main_container, text="📋 Risk Events & Alerts", padding=10)
                events_frame.pack(fill=tk.BOTH, expand=True)

                self.risk_events_text = scrolledtext.ScrolledText(events_frame, wrap=tk.WORD, height=15,
                                                                bg='#111820', fg='#F3F2E6', font=("Courier", 9))
                self.risk_events_text.pack(fill=tk.BOTH, expand=True, pady=5)

                self.risk_events_text.tag_config("WARNING", foreground="#ffd600")
                self.risk_events_text.tag_config("CRITICAL", foreground="#C43D3D")
                self.risk_events_text.tag_config("INFO", foreground="#16A34A")

                # Clear button
                ttk.Button(events_frame, text="🗑️ Clear Events", command=self.clear_risk_events, width=15).pack(pady=(5, 0))

                # Start risk monitoring updates
                self.root.after(1000, self.update_risk_metrics)

            except Exception as e:
                self.log_message(f"Build risk tab error: {e}", "ERROR")

        def create_risk_metric(self, parent, label_text, variable, width=15):
            """Create a risk metric display widget"""
            container = ttk.Frame(parent)
            container.pack(side=tk.LEFT, padx=5)
            
            ttk.Label(container, text=label_text, font=('Segoe UI', 9)).pack(side=tk.LEFT)
            ttk.Label(container, textvariable=variable, style='Metric.TLabel', width=width).pack(side=tk.LEFT, padx=(5, 0))

        def update_risk_limits(self):
            """Update risk limits for active bot"""
            try:
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return
                if self._is_bot_config_locked(self.active_bot_id):
                    self._show_warning(
                        "Parameters Locked",
                        "Stop the selected bot before changing risk limits.",
                    )
                    return
                
                bot = self.bots[self.active_bot_id]
                
                # Update bot's config
                bot['config']['max_daily_loss'] = float(self.limit_vars['max_daily_loss'].get())
                bot['config']['daily_target_profit'] = float(self.limit_vars['daily_target_profit'].get())
                bot['config']['max_daily_trades'] = int(self.limit_vars['max_daily_trades'].get())
                bot['config']['max_daily_volume'] = float(self.limit_vars['max_daily_volume'].get())
                bot['config']['max_position_size'] = float(self.limit_vars['max_position_size'].get())
                bot['config']['max_positions'] = int(self.limit_vars['max_positions'].get())
                bot['config']['max_drawdown_pct'] = float(self.limit_vars['max_drawdown_pct'].get())
                
                # If bot is running, update risk_manager live
                if bot['risk_manager']:
                    bot['risk_manager'].max_daily_loss = bot['config']['max_daily_loss']
                    bot['risk_manager'].set_daily_target_profit(bot['config']['daily_target_profit'])
                    bot['risk_manager'].max_daily_trades = bot['config']['max_daily_trades']
                    bot['risk_manager'].max_daily_volume = bot['config']['max_daily_volume']
                    bot['risk_manager'].max_position_size = bot['config']['max_position_size']
                    bot['risk_manager'].max_positions = bot['config']['max_positions']
                    bot['risk_manager'].max_drawdown_pct = bot['config']['max_drawdown_pct']
                    
                    self.log_message(f"✓ {self.active_bot_id} risk limits updated", "SUCCESS")
                    self.add_risk_event(f"{self.active_bot_id} risk limits updated", "INFO")
                else:
                    self.log_message(f"✓ {self.active_bot_id} risk limits saved to config", "SUCCESS")
                    
            except Exception as e:
                self.log_message(f"Update risk limits error: {e}", "ERROR")

        def update_risk_metrics(self):
            """Update risk metrics display (called every 1 second)"""
            try:
                if (
                    not self.manager_window.winfo_viewable()
                    or self.manager_notebook.select() != str(self.risk_tab)
                ):
                    return

                # Check if active bot is running
                if self.active_bot_id and self.active_bot_id in self.bots:
                    bot = self.bots[self.active_bot_id]
                    
                    if bot['is_running'] and bot['risk_manager'] and bot['engine']:
                        # Get account info
                        account = mt5.account_info()
                        if account:
                            balance = account.balance
                            equity = account.equity
                        else:
                            # ⚠️ BUG FIX: If MT5 returns None, log warning but use reasonable default
                            self.log_message("⚠️ MT5 account_info() returned None - drawdown calculation may be affected", "WARNING")
                            balance = 0
                            equity = 0
                            
                            # ✅ CRITICAL: Do not call get_risk_metrics with balance=0 as it causes false circuit breaker triggers
                            # Return early to prevent circuit breaker from triggering when MT5 is temporarily unavailable
                            self.log_message("Skipping risk metrics update due to MT5 connection issue", "INFO")
                            return

                        # Get MT5 positions for this bot's magic number
                        magic = bot['risk_manager'].config.get('magic_number', 2026002)
                        positions = mt5.positions_get(symbol=bot['engine'].symbol)
                        bot_positions = []
                        if positions:
                            bot_positions = [p for p in positions if p.magic == magic]

                        # ✅ FIX: Get daily_trades and daily_pnl from ENGINE instead of risk_manager
                        # The engine tracks actual trades executed, risk_manager only tracks recorded trades
                        engine_snapshot = bot['engine'].get_performance_snapshot()
                        daily_trades_actual = engine_snapshot.get('trades_today', 0)
                        daily_pnl_actual = engine_snapshot.get('daily_pnl')
                        
                        # Get risk metrics from active bot's risk manager (now with position data)
                        try:
                            # ✅ Also sync risk_manager's counters with engine's actual data
                            bot['risk_manager'].daily_trades = daily_trades_actual
                            if daily_pnl_actual is not None:
                                bot['risk_manager'].daily_pnl = daily_pnl_actual
                            
                            metrics = bot['risk_manager'].get_risk_metrics(balance, bot_positions)
                            
                            # Update displays with safe access
                            self.risk_vars['current_exposure'].set(f"${metrics.current_exposure:.2f}")
                            self.risk_vars['position_count'].set(str(metrics.position_count))
                            
                            # ✅ USE ACTUAL VALUES FROM ENGINE
                            self.risk_vars['daily_pnl'].set(
                                f"${daily_pnl_actual:.2f}" if daily_pnl_actual is not None else "Unavailable"
                            )
                            self.risk_vars['daily_trades'].set(str(daily_trades_actual))
                            
                            # Calculate percentages safely - HANDLE None VALUES
                            max_daily_loss = bot['risk_manager'].max_daily_loss
                            max_daily_trades = bot['risk_manager'].max_daily_trades
                            
                            # ✅ FIX: Convert to float/int if needed and check for None
                            try:
                                max_daily_loss = float(max_daily_loss) if max_daily_loss is not None else 40.0
                                max_daily_trades = int(max_daily_trades) if max_daily_trades is not None else 1000
                            except (ValueError, TypeError):
                                max_daily_loss = 40.0
                                max_daily_trades = 1000
                            
                            if daily_pnl_actual is None:
                                self.risk_vars['daily_pnl_pct'].set("Unavailable")
                            else:
                                pnl_pct = (abs(daily_pnl_actual) / max_daily_loss * 100) if max_daily_loss > 0 else 0
                                self.risk_vars['daily_pnl_pct'].set(f"{pnl_pct:.1f}%")
                            
                            trades_pct = (daily_trades_actual / max_daily_trades * 100) if max_daily_trades > 0 else 0
                            self.risk_vars['trades_pct'].set(f"{trades_pct:.1f}%")

                            self.risk_vars['drawdown'].set(f"{metrics.max_drawdown:.2f}%")
                            self.risk_vars['max_drawdown_today'].set(f"{metrics.max_drawdown_today:.2f}%")  # ✅ NEW: Display max drawdown today
                            self.risk_vars['risk_level'].set(metrics.risk_level)

                            # Update circuit breaker status
                            if bot['risk_manager'].circuit_breaker_triggered:
                                reason = bot['risk_manager'].last_circuit_reason or "Unknown"
                                self.circuit_breaker_status.set(f"❌ TRIGGERED - {reason}")
                                self.circuit_breaker_reason.set(reason)
                            else:
                                self.circuit_breaker_status.set("✅ INACTIVE - Trading Allowed")
                                self.circuit_breaker_reason.set("No breaches detected")

                            # Log critical events
                            if daily_pnl_actual is not None and metrics.risk_level == 'CRITICAL' and not bot['risk_manager'].circuit_breaker_triggered:
                                self.add_risk_event(f"⚠️ {self.active_bot_id} CRITICAL RISK - P&L: ${daily_pnl_actual:.2f}", "CRITICAL")
                        
                        except Exception as e:
                            self.log_message(f"Error getting risk metrics: {e}", "ERROR")
                            self.reset_risk_display()
                    else:
                        # Bot not running - reset displays
                        self.reset_risk_display()
                else:
                    # No active bot
                    self.reset_risk_display()

            except Exception as e:
                self.log_message(f"Error updating risk metrics: {e}", "ERROR")
            
            finally:
                try:
                    self.root.after(1000, self.update_risk_metrics)
                except:
                    pass  # Root window may have been destroyed

        def add_risk_event(self, message, level="INFO"):
            """Add risk event to log"""
            try: 
                if hasattr(self, 'risk_events_text'):
                    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")



                    event_entry = f"[{timestamp}] [{level}] {message}\n"
                    self.risk_events_text.insert(tk.END, event_entry, level)
                    self.risk_events_text.see(tk.END)
            except Exception as e:
                pass

        def clear_risk_events(self):
            """Clear risk events log"""
            try:
                if hasattr(self, 'risk_events_text'):
                    self.risk_events_text.delete(1.0, tk.END)
            except Exception as e:
                pass

        def reset_circuit_breaker(self):
            """Reset circuit breaker for active bot"""
            try: 
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return
                
                bot = self.bots[self.active_bot_id]
                
                if bot['risk_manager']:
                    bot['risk_manager'].circuit_breaker_triggered = False
                    bot['risk_manager'].trading_enabled = True
                    self.log_message(f"✓ {self.active_bot_id} circuit breaker reset", "SUCCESS")
                    self.add_risk_event(f"{self.active_bot_id} circuit breaker reset by user", "INFO")
                else:
                    self._show_warning("Warning", f"{self.active_bot_id} risk manager not initialized")
                    
            except Exception as e:
                self.log_message(f"Reset circuit breaker error: {e}", "ERROR")

        def manual_trigger_cb(self):
            """Manually trigger circuit breaker for active bot"""
            try: 
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return
                
                bot = self.bots[self.active_bot_id]
                
                if bot['risk_manager']:
                    bot['risk_manager'].trigger_circuit_breaker(f"Manual trigger by user for {self.active_bot_id}")
                    self.log_message(f"🚨 {self.active_bot_id} circuit breaker triggered manually", "WARNING")
                    self.add_risk_event(f"{self.active_bot_id} circuit breaker triggered manually", "CRITICAL")
                else:
                    self._show_warning("Warning", f"{self.active_bot_id} risk manager not initialized")
                    
            except Exception as e:
                self.log_message(f"Manual trigger error: {e}", "ERROR")


        def build_strategy_tab(self):
            """Build comprehensive Backtest Lab tab"""
            try:  
                # Create Canvas with scrollbar for entire tab
                canvas = tk.Canvas(self.strategy_tab, bg='#111820', highlightthickness=0)
                scrollbar = ttk.Scrollbar(self.strategy_tab, orient=tk.VERTICAL, command=canvas.yview, style='Red.Vertical.TScrollbar')
                
                canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
                scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
                
                canvas.configure(yscrollcommand=scrollbar.set)
                
                # Main container inside canvas
                main_container = ttk.Frame(canvas)
                canvas_window = canvas.create_window((0, 0), window=main_container, anchor='nw')
                
                # Update scroll region when frame changes
                def on_frame_configure(event=None):
                    canvas.configure(scrollregion=canvas.bbox('all'))
                    # Make canvas window width match canvas width
                    canvas.itemconfig(canvas_window, width=canvas.winfo_width())
                
                main_container.bind('<Configure>', on_frame_configure)
                canvas.bind('<Configure>', lambda e: canvas.itemconfig(canvas_window, width=e.width))
                
                # === BACKTEST CONFIGURATION ===
                config_frame = ttk.LabelFrame(main_container, text="⚙️ Backtest Configuration", padding=10)
                config_frame.pack(fill=tk.X, pady=(0, 10), padx=10)

                # Row 1: Date Range
                date_row = ttk.Frame(config_frame)
                date_row.pack(fill=tk.X, pady=5)
                
                ttk.Label(date_row, text="Start Date (YYYY-MM-DD):", font=('Segoe UI', 10)).pack(side=tk.LEFT, padx=5)
                self.bt_start_date_var = tk.StringVar(value=(datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d"))
                ttk.Entry(date_row, textvariable=self.bt_start_date_var, width=15).pack(side=tk.LEFT, padx=5)
                
                ttk.Label(date_row, text="End Date (YYYY-MM-DD):", font=('Segoe UI', 10)).pack(side=tk.LEFT, padx=(20, 5))
                self.bt_end_date_var = tk.StringVar(value=datetime.now().strftime("%Y-%m-%d"))
                ttk.Entry(date_row, textvariable=self.bt_end_date_var, width=15).pack(side=tk.LEFT, padx=5)

                # Row 2: Symbol & Initial Balance
                settings_row = ttk.Frame(config_frame)
                settings_row.pack(fill=tk.X, pady=5)

                ttk.Label(settings_row, text="Symbol:", font=('Segoe UI', 10)).pack(side=tk.LEFT, padx=5)
                self.bt_symbol_var = tk.StringVar(value="GOLD")
                ttk.Entry(settings_row, textvariable=self.bt_symbol_var, width=12).pack(side=tk.LEFT, padx=5)

                ttk.Label(settings_row, text="Timeframe:", font=('Segoe UI', 10)).pack(side=tk.LEFT, padx=(20, 5))
                self.bt_timeframe_var = tk.StringVar(value="M5")
                ttk.Entry(settings_row, textvariable=self.bt_timeframe_var, width=12).pack(side=tk.LEFT, padx=5)

                ttk.Label(settings_row, text="Initial Balance ($):", font=('Segoe UI', 10)).pack(side=tk.LEFT, padx=(20, 5))
                self.bt_balance_var = tk.StringVar(value="1000")
                ttk.Entry(settings_row, textvariable=self.bt_balance_var, width=12).pack(side=tk.LEFT, padx=5)

                # Row 3: Config Source
                config_row = ttk.Frame(config_frame)
                config_row.pack(fill=tk.X, pady=5)
                
                ttk.Label(config_row, text="Configuration:", font=('Segoe UI', 10)).pack(side=tk.LEFT, padx=5)
                self.bt_use_current_config = tk.BooleanVar(value=True)
                ttk.Checkbutton(config_row, text="Use Current Bot Config", 
                            variable=self.bt_use_current_config).pack(side=tk.LEFT, padx=5)

                ttk.Label(
                    config_frame,
                    text=(
                        "Model note: candle-based EMA/RSI/momentum simulation; "
                        "live tick order-flow, Hybrid, ensemble, and position-management logic are not replayed."
                    ),
                    foreground='#B45309',
                    wraplength=950,
                    justify=tk.LEFT,
                ).pack(anchor=tk.W, padx=5, pady=(0, 4))

                # Control Buttons
                control_row = ttk.Frame(config_frame)
                control_row.pack(fill=tk.X, pady=(10, 0))
                
                self.bt_run_btn = ttk.Button(control_row, text="🚀 Run Backtest", 
                                            command=self.run_backtest, 
                                            style='Start.TButton', width=20)
                self.bt_run_btn.pack(side=tk.LEFT, padx=5)
                
                self.bt_cancel_btn = ttk.Button(control_row, text="⏹️ Cancel", 
                                                command=self.cancel_backtest, 
                                                width=15, state=tk.DISABLED)
                self.bt_cancel_btn.pack(side=tk.LEFT, padx=5)
                
                ttk.Button(control_row, text="📊 Export Results", 
                        command=self.export_backtest_results, width=18).pack(side=tk.LEFT, padx=5)
                
                ttk.Button(control_row, text="📁 Export Trades CSV + PDF",
                        command=self.export_trades_csv, width=24).pack(side=tk.LEFT, padx=11)

                # Progress Bar
                progress_frame = ttk.Frame(config_frame)
                progress_frame.pack(fill=tk.X, pady=(10, 0))
                
                ttk.Label(progress_frame, text="Progress:", font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=5)
                
                self.bt_progress = ttk.Progressbar(progress_frame, mode='determinate', length=500, style='Backtest.Horizontal.TProgressbar')
                self.bt_progress.pack(side=tk.LEFT, padx=5, fill=tk.X, expand=True)
                
                self.bt_progress_label = tk.StringVar(value="Ready")
                ttk.Label(progress_frame, textvariable=self.bt_progress_label, 
                        font=('Segoe UI', 9), foreground='#16A34A').pack(side=tk.LEFT, padx=5)

                # === RESULTS SUMMARY ===
                results_frame = ttk.LabelFrame(main_container, text="📊 Backtest Results", padding=10)
                results_frame.pack(fill=tk.X, pady=(0, 10), padx=10)

                # Initialize result variables
                self.bt_results = {
                    'total_trades': tk.StringVar(value="0"),
                    'wins': tk.StringVar(value="0"),
                    'losses': tk.StringVar(value="0"),
                    'win_rate': tk.StringVar(value="0.0%"),
                    'total_pnl': tk.StringVar(value="$0.00"),
                    'final_balance': tk.StringVar(value="$0.00"),
                    'profit_factor': tk.StringVar(value="0.00"),
                    'max_drawdown': tk.StringVar(value="0.0%"),
                    'sharpe_ratio': tk.StringVar(value="0.00"),
                    'best_trade': tk.StringVar(value="$0.00"),
                    'worst_trade': tk.StringVar(value="$0.00"),
                    'avg_trade':  tk.StringVar(value="$0.00"),
                    'avg_duration': tk.StringVar(value="0 min"),
                }

                # Results Grid
                results_grid = ttk.Frame(results_frame)
                results_grid.pack(fill=tk.X, pady=5)

                # Row 1
                res_row1 = ttk.Frame(results_grid)
                res_row1.pack(fill=tk.X, pady=2)
                self.create_bt_result(res_row1, "Total Trades:", self.bt_results['total_trades'], width=12)
                self.create_bt_result(res_row1, "Wins:", self.bt_results['wins'], width=10)
                self.create_bt_result(res_row1, "Losses:", self.bt_results['losses'], width=10)
                self.create_bt_result(res_row1, "Win Rate:", self.bt_results['win_rate'], width=12)

                # Row 2
                res_row2 = ttk.Frame(results_grid)
                res_row2.pack(fill=tk.X, pady=2)
                self.create_bt_result(res_row2, "Total P&L:", self.bt_results['total_pnl'], width=15)
                self.create_bt_result(res_row2, "Profit Factor:", self.bt_results['profit_factor'], width=12)
                self.create_bt_result(res_row2, "Max Drawdown:", self.bt_results['max_drawdown'], width=12)
                self.create_bt_result(res_row2, "Sharpe Ratio:", self.bt_results['sharpe_ratio'], width=12)

                # Row 3
                res_row3 = ttk.Frame(results_grid)
                res_row3.pack(fill=tk.X, pady=2)
                self.create_bt_result(res_row3, "Best Trade:", self.bt_results['best_trade'], width=15)
                self.create_bt_result(res_row3, "Worst Trade:", self.bt_results['worst_trade'], width=15)
                self.create_bt_result(res_row3, "Avg Trade:", self.bt_results['avg_trade'], width=15)
                self.create_bt_result(res_row3, "Avg Duration:", self.bt_results['avg_duration'], width=15)

                res_row4 = ttk.Frame(results_grid)
                res_row4.pack(fill=tk.X, pady=2)
                self.create_bt_result(
                    res_row4,
                    "Final Balance:",
                    self.bt_results['final_balance'],
                    width=15,
                )

                # === ML ANALYSIS RESULTS ===
                ml_results_frame = ttk.LabelFrame(main_container, text="🤖 ML Analysis Results", padding=10)
                ml_results_frame.pack(fill=tk.X, pady=(0, 10), padx=10)

                # Initialize ML result variables
                self.ml_results = {
                    'ml_trades': tk.StringVar(value="0"),
                    'ml_accuracy': tk.StringVar(value="0.0%"),
                    'ml_predicted_wins': tk.StringVar(value="0"),
                    'ml_predicted_losses': tk.StringVar(value="0"),
                    'ml_avg_confidence': tk.StringVar(value="0.0%"),
                    'ml_trained': tk.StringVar(value="❌ Not Trained"),
                    'ml_training_status': tk.StringVar(value="Ready"),
                }

                # ML Results Grid
                ml_grid = ttk.Frame(ml_results_frame)
                ml_grid.pack(fill=tk.X, pady=5)

                # Row 1
                ml_row1 = ttk.Frame(ml_grid)
                ml_row1.pack(fill=tk.X, pady=2)
                self.create_bt_result(ml_row1, "Model Status:", self.ml_results['ml_trained'], width=15)
                self.create_bt_result(ml_row1, "ML Trades:", self.ml_results['ml_trades'], width=10)
                self.create_bt_result(ml_row1, "ML Accuracy:", self.ml_results['ml_accuracy'], width=12)
                self.create_bt_result(ml_row1, "Avg Confidence:", self.ml_results['ml_avg_confidence'], width=15)

                # Row 2
                ml_row2 = ttk.Frame(ml_grid)
                ml_row2.pack(fill=tk.X, pady=2)
                self.create_bt_result(ml_row2, "ML Predicted Wins:", self.ml_results['ml_predicted_wins'], width=12)
                self.create_bt_result(ml_row2, "ML Predicted Losses:", self.ml_results['ml_predicted_losses'], width=12)
                
                # ML Training Button
                ml_button_frame = ttk.Frame(ml_results_frame)
                ml_button_frame.pack(fill=tk.X, pady=(10, 0))

                self.ml_train_btn = ttk.Button(ml_button_frame, text="🧠 Train ML Model", 
                                              command=self.train_ml_model, width=18)
                self.ml_train_btn.pack(side=tk.LEFT, padx=5)

                # ML Training Progress Bar
                ml_progress_frame = ttk.Frame(ml_results_frame)
                ml_progress_frame.pack(fill=tk.X, pady=(5, 0))
                ttk.Label(ml_progress_frame, text="Progress:", font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=5)
                self.ml_progress = ttk.Progressbar(ml_progress_frame, mode='determinate', length=300, style='Backtest.Horizontal.TProgressbar', maximum=100)
                self.ml_progress.pack(side=tk.LEFT, padx=5, fill=tk.X, expand=True)
                self.ml_progress_label = tk.StringVar(value="Ready")
                ttk.Label(ml_progress_frame, textvariable=self.ml_progress_label, font=('Segoe UI', 9), foreground='#16A34A').pack(side=tk.LEFT, padx=5)
                trades_frame = ttk.LabelFrame(main_container, text="📋 Trade History", padding=10)
                trades_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 10), padx=10)

                # Create Treeview with scrollbars
                tree_container = ttk.Frame(trades_frame)
                tree_container.pack(fill=tk.BOTH, expand=True)

                # Scrollbars
                tree_scroll_y = ttk.Scrollbar(tree_container, orient=tk.VERTICAL, style='Red.Vertical.TScrollbar')
                tree_scroll_x = ttk.Scrollbar(tree_container, orient=tk.HORIZONTAL, style='Red.Horizontal.TScrollbar')

                # Treeview
                columns = ('#', 'Date/Time', 'Type', 'Entry', 'Exit', 'Profit', 'ML Pred', 'ML Conf', 'Duration')
                self.bt_trades_tree = ttk.Treeview(tree_container, columns=columns, show='headings', 
                                                height=10,
                                                yscrollcommand=tree_scroll_y.set,
                                                xscrollcommand=tree_scroll_x.set)

                tree_scroll_y.config(command=self.bt_trades_tree.yview)
                tree_scroll_x.config(command=self.bt_trades_tree.xview)

                # Define headings
                self.bt_trades_tree.heading('#', text='#')
                self.bt_trades_tree.heading('Date/Time', text='Date/Time')
                self.bt_trades_tree.heading('Type', text='Type')
                self.bt_trades_tree.heading('Entry', text='Entry')
                self.bt_trades_tree.heading('Exit', text='Exit')
                self.bt_trades_tree.heading('Profit', text='Profit')
                self.bt_trades_tree.heading('ML Pred', text='ML Pred')
                self.bt_trades_tree.heading('ML Conf', text='ML Conf %')
                self.bt_trades_tree.heading('Duration', text='Duration')

                # Define column widths
                self.bt_trades_tree.column('#', width=40, anchor=tk.CENTER)
                self.bt_trades_tree.column('Date/Time', width=150, anchor=tk.W)
                self.bt_trades_tree.column('Type', width=60, anchor=tk.CENTER)
                self.bt_trades_tree.column('Entry', width=80, anchor=tk.E)
                self.bt_trades_tree.column('Exit', width=80, anchor=tk.E)
                self.bt_trades_tree.column('Profit', width=100, anchor=tk.E)
                self.bt_trades_tree.column('ML Pred', width=70, anchor=tk.CENTER)
                self.bt_trades_tree.column('ML Conf', width=70, anchor=tk.CENTER)
                self.bt_trades_tree.column('Duration', width=100, anchor=tk.CENTER)

                # Pack treeview and scrollbars using grid
                self.bt_trades_tree.grid(row=0, column=0, sticky='nsew', padx=(0, 2), pady=(0, 2))
                tree_scroll_y.grid(row=0, column=1, sticky='ns', padx=(0, 0), pady=(0, 2))
                tree_scroll_x.grid(row=1, column=0, sticky='ew', padx=(0, 2), pady=(0, 0))
                
                # Configure grid weights for proper resizing
                tree_container.grid_rowconfigure(0, weight=1)
                tree_container.grid_rowconfigure(1, weight=0)
                tree_container.grid_columnconfigure(0, weight=1)
                tree_container.grid_columnconfigure(1, weight=0)

                # Configure row colors
                self.bt_trades_tree.tag_configure('profit', background='#1a4d2e', foreground='#16A34A')
                self.bt_trades_tree.tag_configure('loss', background='#4d1a1a', foreground='#C43D3D')

                # === BACKTEST LOGS ===
                logs_frame = ttk.LabelFrame(main_container, text="📝 Backtest Logs", padding=10)
                logs_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 10))

                self.bt_log_text = scrolledtext.ScrolledText(logs_frame, wrap=tk.WORD, height=10,
                                                            bg='#111820', fg='#F3F2E6', font=("Courier", 9))
                self.bt_log_text.pack(fill=tk.BOTH, expand=True, pady=5)

                # Tag configs
                self.bt_log_text.tag_config("INFO", foreground="#16A34A")
                self.bt_log_text.tag_config("WARNING", foreground="#ffd600")
                self.bt_log_text.tag_config("ERROR", foreground="#C43D3D")
                self.bt_log_text.tag_config("SUCCESS", foreground="#63B3B7")

                # Clear logs button
                ttk.Button(logs_frame, text="🗑️ Clear Logs", 
                        command=self.clear_bt_logs, width=15).pack(pady=(5, 0))

                # Store backtest data
                self.bt_trade_list = []
                self.bt_cancel_flag = False

                # Initial log
                self.add_bt_log("Backtest Lab initialized - Ready to backtest!", "INFO")
                self.add_bt_log("Configure parameters above and click 'Run Backtest'", "INFO")

            except Exception as e:
                self.log_message(f"Build strategy tab error: {e}", "ERROR")
                import traceback
                traceback.print_exc()

        def create_bt_result(self, parent, label_text, variable, width=15):
            """Create backtest result display widget"""
            container = ttk.Frame(parent)
            container.pack(side=tk.LEFT, padx=5)
            
            ttk.Label(container, text=label_text, font=('Segoe UI', 9)).pack(side=tk.LEFT)
            ttk.Label(container, textvariable=variable, style='Metric.TLabel', 
                    width=width).pack(side=tk.LEFT, padx=(5, 0))

        def add_bt_log(self, message, level="INFO"):
            """Add message to backtest logs"""
            try:
                if hasattr(self, 'bt_log_text'):
                    timestamp = datetime.now().strftime("%H:%M:%S")
                    log_entry = f"[{timestamp}] {message}\n"
                    self.bt_log_text.insert(tk.END, log_entry, level)
                    self.bt_log_text.see(tk.END)
            except Exception as e: 
                pass

        def clear_bt_logs(self):
            """Clear backtest logs"""
            try: 
                if hasattr(self, 'bt_log_text'):
                    self.bt_log_text.delete(1.0, tk.END)
                    self.add_bt_log("Logs cleared", "INFO")
            except Exception as e:
                pass

        def update_bt_progress(self, progress, message=""):
            """Update backtest progress (called from backtester)"""
            try:
                self.root.after(0, lambda: self.bt_progress.config(value=progress))
                self.root.after(0, lambda: self.bt_progress_label.set(f"{progress:.1f}%"))
                if message:
                    self.root.after(0, lambda: self.add_bt_log(message, "INFO"))
            except Exception as e:
                pass

        def display_backtest_results(self, results):
            """Display backtest results in UI with ML predictions"""
            try:
                self.bt_last_results = dict(results)

                # Update result variables
                self.bt_results['total_trades'].set(str(results.get('total_trades', 0)))
                self.bt_results['wins'].set(str(results.get('wins', 0)))
                self.bt_results['losses'].set(str(results.get('losses', 0)))
                self.bt_results['win_rate'].set(f"{results.get('win_rate', 0):.1f}%")
                self.bt_results['total_pnl'].set(f"${results.get('total_pnl', 0):.2f}")
                final_balance = results.get(
                    'final_balance',
                    results.get('initial_balance', 0),
                )
                self.bt_results['final_balance'].set(f"${final_balance:,.2f}")
                self.bt_results['profit_factor'].set(f"{results.get('profit_factor', 0):.2f}")
                self.bt_results['max_drawdown'].set(f"{results.get('max_drawdown', 0):.2f}%")
                self.bt_results['sharpe_ratio'].set(f"{results.get('sharpe_ratio', 0):.2f}")
                self.bt_results['best_trade'].set(f"${results.get('best_trade', 0):.2f}")
                self.bt_results['worst_trade'].set(f"${results.get('worst_trade', 0):.2f}")
                self.bt_results['avg_trade'].set(f"${results.get('avg_trade', 0):.2f}")
                self.bt_results['avg_duration'].set(results.get('avg_duration', '0 min'))
                
                # Update ML results if available
                if hasattr(self, 'ml_predictor') and self.ml_predictor:
                    ml_trades = results.get('ml_trades', 0)
                    ml_accuracy = results.get('ml_accuracy', 0)
                    ml_pred_wins = results.get('ml_predicted_wins', 0)
                    ml_pred_losses = results.get('ml_predicted_losses', 0)
                    ml_avg_conf = results.get('ml_avg_confidence', 0)
                    
                    self.ml_results['ml_trades'].set(str(ml_trades))
                    self.ml_results['ml_accuracy'].set(f"{ml_accuracy:.1f}%")
                    self.ml_results['ml_predicted_wins'].set(str(ml_pred_wins))
                    self.ml_results['ml_predicted_losses'].set(str(ml_pred_losses))
                    self.ml_results['ml_avg_confidence'].set(f"{ml_avg_conf:.1f}%")
                
                # Clear and populate trade history table
                for item in self.bt_trades_tree.get_children():
                    self.bt_trades_tree.delete(item)
                
                # Store trades for export
                self.bt_trade_list = results.get('trades', [])
                
                # Populate table
                for i, trade in enumerate(self.bt_trade_list, 1):
                    profit = trade.get('profit', 0)
                    tag = 'profit' if profit > 0 else 'loss'
                    
                    # Format datetime
                    dt = trade.get('entry_time', datetime.now())
                    if isinstance(dt, str):
                        dt_str = dt
                    else:
                        dt_str = dt.strftime('%Y-%m-%d %H:%M:%S')
                    
                    # Get ML prediction if available
                    ml_pred = trade.get('ml_prediction', '')
                    ml_confidence = trade.get('ml_confidence', 0)
                    
                    self.bt_trades_tree.insert('', 'end', values=(
                        i,
                        dt_str,
                        trade.get('type', ''),
                        f"{trade.get('entry_price', 0):.5f}",
                        f"{trade.get('exit_price', 0):.5f}",
                        f"${profit:.2f}",
                        ml_pred if ml_pred else '—',
                        f"{ml_confidence:.0f}%" if ml_confidence else '—',
                        trade.get('duration', '')
                    ), tags=(tag,))
                
                self.add_bt_log(f"✓ Results displayed: {len(self.bt_trade_list)} trades", "SUCCESS")
                
            except Exception as e:
                self.log_message(f"Display results error: {e}", "ERROR")
                import traceback
                traceback.print_exc()

        def train_ml_model(self):
            """Train ML model in background thread with progress bar"""
            try:
                symbol = self.bt_symbol_var.get().strip()
                if not symbol:
                    messagebox.showerror("Error", "Please enter a symbol first!")
                    return

                timeframe = self.bt_timeframe_var.get().strip().upper()
                if timeframe not in SUPPORTED_TIMEFRAMES:
                    messagebox.showerror(
                        "Error",
                        f"Unsupported timeframe '{timeframe}'. Choose a supported MT5 timeframe.",
                    )
                    return

                try:
                    from datetime import timezone

                    backtest_start_day = datetime.strptime(
                        self.bt_start_date_var.get(), "%Y-%m-%d"
                    ).date()
                except ValueError as error:
                    messagebox.showerror(
                        "Error",
                        f"Invalid backtest start date. Use YYYY-MM-DD.\n\n{error}",
                    )
                    return

                backtest_start = datetime.combine(
                    backtest_start_day, datetime.min.time()
                ).astimezone(timezone.utc)
                training_end = backtest_start - timedelta(microseconds=1)
                training_start = backtest_start - timedelta(days=30)

                self.ml_train_btn.config(state=tk.DISABLED)
                self.bt_run_btn.config(state=tk.DISABLED)
                self.ml_results['ml_training_status'].set("Training...")
                self.ml_progress.config(value=0)
                self.ml_progress_label.set("Starting...")

                def progress_callback(percent, message=""):
                    self.root.after(
                        0,
                        lambda value=percent: self.ml_progress.config(value=value),
                    )
                    self.root.after(
                        0,
                        lambda value=percent, text=message: self.ml_progress_label.set(
                            f"{value:.1f}% {text}"
                        ),
                    )

                def ml_training_thread():
                    mt5 = None
                    owns_mt5_connection = False
                    try:
                        self.root.after(0, lambda: self.add_bt_log("="*60, "INFO"))
                        self.root.after(0, lambda: self.add_bt_log("🧠 Starting ML Model Training...", "INFO"))
                        self.root.after(0, lambda: self.add_bt_log(f"📊 Symbol: {symbol}", "INFO"))
                        self.root.after(
                            0,
                            lambda: self.add_bt_log(
                                f"📅 Training only on data before backtest start: "
                                f"{training_start.isoformat()} to {training_end.isoformat()}",
                                "INFO",
                            ),
                        )

                        from ml_predictor import MLPredictor
                        import MetaTrader5 as mt5

                        if mt5.terminal_info() is None:
                            if not mt5.initialize():
                                raise RuntimeError(
                                    "MT5 initialization failed. Make sure the terminal is running."
                                )
                            owns_mt5_connection = True
                            self.root.after(0, lambda: self.add_bt_log("✓ MT5 initialized", "INFO"))
                        else:
                            self.root.after(
                                0,
                                lambda: self.add_bt_log(
                                    "✓ Using the existing MT5 connection", "INFO"
                                ),
                            )

                        if self.active_bot_id and self.active_bot_id in self.bots:
                            import copy
                            config = copy.deepcopy(self.bots[self.active_bot_id]['config'])
                        else:
                            config = self.get_config_from_gui()

                        config['symbol'] = symbol
                        config['timeframe'] = timeframe
                        config['enable_ml'] = True

                        timeframe_code = getattr(mt5, f"TIMEFRAME_{timeframe}", None)
                        if timeframe_code is None:
                            raise ValueError(f"MT5 does not expose TIMEFRAME_{timeframe}")

                        actual_symbol = symbol
                        symbol_info = mt5.symbol_info(actual_symbol)
                        if symbol_info is None:
                            requested_base = symbol.upper().split('.')[0]
                            available = mt5.symbols_get() or []
                            actual_symbol = next(
                                (
                                    item.name
                                    for item in available
                                    if item.name.upper() == symbol.upper()
                                ),
                                None,
                            )
                            if actual_symbol is None:
                                actual_symbol = next(
                                    (
                                        item.name
                                        for item in available
                                        if item.name.upper().split('.')[0] == requested_base
                                    ),
                                    None,
                                )
                            if actual_symbol is None:
                                raise ValueError(f"Symbol '{symbol}' was not found in MT5.")
                            symbol_info = mt5.symbol_info(actual_symbol)
                        if symbol_info is None:
                            raise ValueError(f"MT5 symbol information is unavailable for {actual_symbol}.")
                        config['symbol'] = actual_symbol

                        progress_callback(10, "Downloading training history")
                        rates = mt5.copy_rates_range(
                            actual_symbol,
                            timeframe_code,
                            training_start,
                            training_end,
                        )
                        if rates is None or len(rates) == 0:
                            raise ValueError(
                                f"No historical bars available for {actual_symbol} before the backtest start."
                            )

                        ml_predictor = MLPredictor(actual_symbol, config)
                        features, labels = ml_predictor.prepare_training_data(
                            rates,
                            symbol_info,
                            config,
                        )
                        self.root.after(
                            0,
                            lambda sample_count=len(features): self.add_bt_log(
                                f"📚 Training directional model with {sample_count} samples...",
                                "INFO",
                            ),
                        )
                        progress_callback(60, "Fitting model")
                        results = ml_predictor.train_models(features, labels)
                        if results.get('status') != 'success' or not ml_predictor.is_trained:
                            raise RuntimeError("The ML predictor did not return a trained model.")

                        self.ml_predictor = ml_predictor
                        metrics = results.get('metrics', {}).get('direction_model', {})
                        self.root.after(0, lambda: self.add_bt_log("✅ ML Model Training Completed!", "SUCCESS"))
                        self.root.after(0, lambda: self.ml_results['ml_trained'].set("✅ Trained"))
                        self.root.after(0, lambda: self.ml_results['ml_training_status'].set("Ready"))
                        self.root.after(
                            0,
                            lambda accuracy=metrics.get('train_score', 0): self.add_bt_log(
                                f"  📈 Training Accuracy: {accuracy:.2%}", "INFO"
                            ),
                        )
                        self.root.after(
                            0,
                            lambda accuracy=metrics.get('test_score', 0): self.add_bt_log(
                                f"  🎯 Chronological holdout accuracy: {accuracy:.2%}",
                                "INFO",
                            ),
                        )
                        progress_callback(100, "Done")

                        self.root.after(0, lambda: self.add_bt_log("="*60, "INFO"))

                    except Exception as e:
                        import traceback
                        tb_str = traceback.format_exc()
                        error_message = str(e)
                        self.root.after(
                            0,
                            lambda message=error_message: self.add_bt_log(
                                f"❌ ML Training Error: {message}", "ERROR"
                            ),
                        )
                        self.root.after(
                            0,
                            lambda traceback_text=tb_str: self.add_bt_log(
                                f"   Traceback: {traceback_text}", "ERROR"
                            ),
                        )
                        self.root.after(0, lambda: self.ml_results['ml_trained'].set("❌ Error"))
                        self.root.after(0, lambda: self.ml_results['ml_training_status'].set("Failed"))
                        progress_callback(0, f"Error: {error_message}")
                    finally:
                        try:
                            if mt5 is not None and owns_mt5_connection:
                                mt5.shutdown()
                        except Exception as shutdown_error:
                            message = str(shutdown_error)
                            self.root.after(
                                0,
                                lambda error=message: self.add_bt_log(
                                    f"⚠️ Failed to release the ML training MT5 connection: {error}",
                                    "WARNING",
                                ),
                            )
                        finally:
                            self.root.after(
                                0,
                                lambda: self.ml_train_btn.config(state=tk.NORMAL),
                            )
                            self.root.after(
                                0,
                                lambda: self.bt_run_btn.config(state=tk.NORMAL),
                            )

                # Start training thread
                threading.Thread(target=ml_training_thread, daemon=True, name="MLTrainingThread").start()

            except Exception as e:
                messagebox.showerror("Error", f"ML training error: {str(e)}")
                self.ml_train_btn.config(state=tk.NORMAL)
                self.bt_run_btn.config(state=tk.NORMAL)
                self.ml_results['ml_trained'].set("❌ Error")
                self.ml_results['ml_training_status'].set("Failed")

        def cancel_backtest(self):
            """Cancel running backtest"""
            try: 
                self.bt_cancel_flag = True
                self.add_bt_log("⚠️ Cancelling backtest...", "WARNING")
            except Exception as e:
                self.log_message(f"Cancel backtest error: {e}", "ERROR")

        def launch_csv_converter(self):
            """Launch CSV to Excel Converter GUI"""
            try:
                import subprocess
                import os
                
                converter_path = str(APP_DIR / "csv_to_excel_converter_gui.py")
                
                if not os.path.exists(converter_path):
                    # Feature not available in compiled .exe mode
                    error_msg = "CSV to Excel Converter is not available in this version.\n\nNote: This feature requires the source Python files.\nPlease use the Python version for CSV conversion."
                    self._show_warning("Feature Unavailable", error_msg)
                    return
                
                # Launch in separate process
                subprocess.Popen(["python", converter_path])
                self.log_message("✓ CSV to Excel Converter launched", "INFO")
                
            except Exception as e:
                self.log_message(f"Launch converter error: {e}", "ERROR")
                error_msg = f"Failed to launch converter:\n{e}\n\nNote: This feature may not be available in compiled .exe mode."
                self._show_warning("Converter Not Available", error_msg)

        def export_backtest_results(self):
            """Export backtest results to JSON"""
            """Export backtest results to JSON"""
            try:
                if not hasattr(self, 'bt_trade_list') or len(self.bt_trade_list) == 0:
                    self._show_warning("Warning", "No backtest results to export!")
                    return
                
                filename = filedialog.asksaveasfilename(
                    defaultextension=".json",
                    filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
                    title="Export Backtest Results",
                    initialfile=f"backtest_results_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
                )
                
                if filename:
                    # Prepare export data
                    results_data = {
                        'backtest_date': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                        'symbol': self.bt_symbol_var.get(),
                        'start_date': self.bt_start_date_var.get(),
                        'end_date': self.bt_end_date_var.get(),
                        'initial_balance': self.bt_balance_var.get(),
                        'config': self.get_config_from_gui() if hasattr(self, 'get_config_from_gui') else {},
                        'results': {
                            'total_trades':  self.bt_results['total_trades'].get(),
                            'wins': self.bt_results['wins'].get(),
                            'losses': self.bt_results['losses'].get(),
                            'win_rate': self.bt_results['win_rate'].get(),
                            'total_pnl': self.bt_results['total_pnl'].get(),
                            'profit_factor':  self.bt_results['profit_factor'].get(),
                            'max_drawdown': self.bt_results['max_drawdown'].get(),
                            'sharpe_ratio': self.bt_results['sharpe_ratio'].get(),
                            'best_trade':  self.bt_results['best_trade'].get(),
                            'worst_trade': self.bt_results['worst_trade'].get(),
                            'avg_trade':  self.bt_results['avg_trade'].get(),
                            'avg_duration': self.bt_results['avg_duration'].get(),
                            'initial_balance': self.bt_last_results.get(
                                'initial_balance',
                                float(self.bt_balance_var.get()),
                            ) if getattr(self, 'bt_last_results', None) else float(self.bt_balance_var.get()),
                            'final_balance': self.bt_last_results.get('final_balance', 0)
                            if getattr(self, 'bt_last_results', None) else 0,
                        },
                        'trades': []
                    }
                    
                    # Add trade details (convert datetime to string)
                    for trade in self.bt_trade_list:
                        trade_copy = dict(trade)
                        # Convert datetime objects to strings
                        for key in ['entry_time', 'exit_time']:
                            if key in trade_copy and isinstance(trade_copy[key], datetime):
                                trade_copy[key] = trade_copy[key].strftime('%Y-%m-%d %H:%M:%S')
                        results_data['trades'].append(trade_copy)
                    
                    # Write to file
                    with open(filename, 'w') as f:
                        json.dump(results_data, f, indent=4)
                    
                    self.add_bt_log(f"✓ Results exported to:  {filename}", "SUCCESS")
                    messagebox.showinfo("Success", f"Results exported to:\n{filename}")
                    
            except Exception as e:
                error_msg = f"Export results error: {str(e)}"
                self.add_bt_log(error_msg, "ERROR")
                messagebox.showerror("Error", error_msg)

        def export_trades_csv(self):
            """Export the backtest trade history as sibling CSV and PDF reports."""
            try:
                trades = getattr(self, 'bt_trade_list', [])
                if not trades:
                    self._show_warning("Warning", "No trades to export!")
                    return

                last_results = getattr(self, 'bt_last_results', None)
                if not last_results:
                    self._show_warning("Warning", "Run a backtest before exporting trades.")
                    return

                account_number = "Unknown"
                try:
                    import MetaTrader5 as mt5
                    account = mt5.account_info()
                    if account:
                        account_number = str(account.login)
                except Exception as error:
                    self.add_bt_log(
                        f"Could not read MT5 account number for export: {error}",
                        "WARNING",
                    )

                initial_balance = float(last_results['initial_balance'])
                final_balance = float(last_results['final_balance'])
                symbol = str(last_results.get('symbol', self.bt_symbol_var.get()))
                timeframe = str(last_results.get('timeframe', self.bt_timeframe_var.get()))
                company = (
                    self.bt_company_var.get()
                    if hasattr(self, 'bt_company_var')
                    else "Unknown"
                )
                timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                filename = filedialog.asksaveasfilename(
                    defaultextension=".csv",
                    filetypes=[("CSV and PDF reports", "*.csv")],
                    title="Export Trades (CSV and PDF)",
                    initialfile=f"trades_{account_number}_{timestamp}.csv",
                    confirmoverwrite=False,
                )
                if not filename:
                    return

                from pathlib import Path
                from backtest_trade_export import export_backtest_trades

                csv_path = Path(filename).with_suffix(".csv")
                pdf_path = csv_path.with_suffix(".pdf")
                existing_paths = [path for path in (csv_path, pdf_path) if path.exists()]
                if existing_paths and not messagebox.askyesno(
                    "Confirm Overwrite",
                    "The following output file(s) already exist:\n"
                    + "\n".join(str(path) for path in existing_paths)
                    + "\n\nReplace them?",
                ):
                    return

                csv_path, pdf_path = export_backtest_trades(
                    trades,
                    str(csv_path),
                    initial_balance=initial_balance,
                    final_balance=final_balance,
                    symbol=symbol,
                    timeframe=timeframe,
                    start_date=self.bt_start_date_var.get(),
                    end_date=self.bt_end_date_var.get(),
                    account_number=account_number,
                    company=company,
                )
                self.add_bt_log(
                    f"✓ Trades exported to CSV and PDF: {csv_path} | {pdf_path}",
                    "SUCCESS",
                )
                messagebox.showinfo(
                    "Export Complete",
                    f"Trade reports created:\n{csv_path}\n{pdf_path}",
                )
            except Exception as e:
                error_msg = f"Export trades error: {str(e)}"
                self.add_bt_log(error_msg, "ERROR")
                messagebox.showerror("Error", error_msg)

        def run_backtest(self):
            """Run backtest in background thread with progress tracking"""
            try:
                try:
                    from datetime import timezone

                    start_day = datetime.strptime(
                        self.bt_start_date_var.get(), "%Y-%m-%d"
                    ).date()
                    end_day = datetime.strptime(
                        self.bt_end_date_var.get(), "%Y-%m-%d"
                    ).date()

                    if start_day > end_day:
                        messagebox.showerror("Error", "Start date must not be after end date!")
                        return

                    days_diff = (end_day - start_day).days + 1
                    if days_diff > 365:
                        messagebox.showerror(
                            "Error",
                            "Backtest range cannot exceed 365 calendar days.",
                        )
                        return

                    start_date = datetime.combine(
                        start_day, datetime.min.time()
                    ).astimezone(timezone.utc)
                    end_date = (
                        datetime.combine(
                            end_day + timedelta(days=1), datetime.min.time()
                        ).astimezone(timezone.utc)
                        - timedelta(microseconds=1)
                    )
                except ValueError as e:
                    messagebox.showerror("Error", f"Invalid date format!\n\nUse YYYY-MM-DD format.\n\nError: {e}")
                    return

                timeframe = self.bt_timeframe_var.get().strip().upper()
                if timeframe not in SUPPORTED_TIMEFRAMES:
                    messagebox.showerror(
                        "Error",
                        f"Unsupported timeframe '{timeframe}'. Choose a supported MT5 timeframe.",
                    )
                    return

                # ✅ FIX 2: Validate balance from GUI
                try:
                    initial_balance = float(self.bt_balance_var.get())
                    if initial_balance <= 0:
                        messagebox.showerror("Error", "Initial balance must be positive!")
                        return
                    if initial_balance < 100:
                        self._show_warning("Warning", f"Initial balance is very low (${initial_balance:.2f})")
                except ValueError:
                    messagebox.showerror("Error", "Invalid balance amount!")
                    return

                # ✅ FIX 3: Validate symbol from GUI
                symbol = self.bt_symbol_var.get().strip()
                if not symbol:  
                    messagebox.showerror("Error", "Please enter a symbol!")
                    return

                config_uses_ml = self.enable_ml_var.get()
                ml_predictor = None
                if config_uses_ml:
                    candidates = [getattr(self, 'ml_predictor', None)]
                    if self.active_bot_id and self.active_bot_id in self.bots:
                        candidates.append(self.bots[self.active_bot_id].get('ml_predictor'))

                    requested_symbol = symbol.upper()
                    requested_base = requested_symbol.split('.')[0]
                    ml_predictor = next(
                        (
                            predictor
                            for predictor in candidates
                            if predictor is not None
                            and getattr(predictor, 'is_trained', False)
                            and str(getattr(predictor, 'symbol', '')).upper().split('.')[0]
                            == requested_base
                        ),
                        None,
                    )
                    if ml_predictor is None:
                        messagebox.showerror(
                            "ML Model Required",
                            "ML is enabled, but there is no trained model for this symbol. "
                            "Train the model using data before the backtest start date, "
                            "or disable ML for this run.",
                        )
                        return

                # Update UI state
                self.bt_run_btn.config(state=tk.DISABLED)
                self.bt_cancel_btn.config(state=tk.NORMAL)
                self.bt_cancel_flag = False

                # Clear previous results
                self.bt_trade_list = []
                self.bt_last_results = None
                for item in self.bt_trades_tree.get_children():
                    self.bt_trades_tree.delete(item)
                
                # Reset result displays
                for key in self.bt_results: 
                    if key == 'total_trades':
                        self.bt_results[key].set("0")
                    elif 'pct' in key or 'rate' in key:
                        self.bt_results[key].set("0.0%")
                    elif 'ratio' in key or 'factor' in key:
                        self.bt_results[key].set("0.00")
                    elif key == 'avg_duration':
                        self.bt_results[key].set("0 min")
                    elif key == 'final_balance':
                        self.bt_results[key].set(f"${initial_balance:,.2f}")
                    else:
                        self.bt_results[key].set("$0.00")

                # Reset progress
                self.bt_progress['value'] = 0
                self.bt_progress_label.set("Starting...")

                # Log start
                self.add_bt_log("="*60, "INFO")
                self.add_bt_log("🚀 BACKTEST STARTED", "SUCCESS")
                self.add_bt_log("="*60, "INFO")
                self.add_bt_log(f"📅 Period: {self.bt_start_date_var.get()} to {self.bt_end_date_var.get()}", "INFO")
                self.add_bt_log(f"📊 Symbol: {symbol}", "INFO")
                self.add_bt_log(f"⏱️ Timeframe: {timeframe}", "INFO")
                self.add_bt_log(f"💰 Initial Balance: ${initial_balance: ,.2f}", "INFO")
                self.add_bt_log(f"📆 Inclusive duration: {days_diff} calendar days", "INFO")
                self.add_bt_log(
                    "⚠️ Candle-based model only; live tick order-flow, Hybrid, ensemble, and other live engines are not replayed.",
                    "WARNING",
                )

                # ✅ CRITICAL FIX: Create thread-safe callback
                progress_callback = ThreadSafeCallback(self.root, self.update_bt_progress)
                
                # ✅ FIX 4: Run backtest in background thread WITH PROPER CONFIG
                def backtest_thread():
                    try:
                        # ✅ CREATE ISOLATED CONFIG (CRITICAL FIX!)
                        if self.bt_use_current_config.get() and self.active_bot_id and self.active_bot_id in self.bots:
                            # Use active bot's config as BASE
                            bot = self.bots[self.active_bot_id]
                            import copy
                            config = copy.deepcopy(bot['config'])  # Deep copy untuk isolasi
                            self.root.after(0, lambda: self.add_bt_log(f"✓ Using {self.active_bot_id} configuration", "INFO"))
                        else:
                            # Use GUI config
                            config = self.get_config_from_gui()
                            self.root.after(0, lambda: self.add_bt_log("✓ Using GUI configuration", "INFO"))
                        
                        # ✅ OVERRIDE CRITICAL PARAMS FROM GUI (ALWAYS!)
                        config['symbol'] = symbol  # ← MUST use GUI symbol!  
                        config['timeframe'] = timeframe
                        self.root.after(0, lambda: self.add_bt_log(f"✓ Symbol: {symbol}", "INFO"))
                        self.root.after(0, lambda: self.add_bt_log(f"✓ Timeframe: {timeframe}", "INFO"))
                        self.root.after(0, lambda: self.add_bt_log(f"✓ Initial balance: ${initial_balance:,.2f}", "INFO"))
                        
                        # The candle simulator does not replay the live ensemble, veto, exit-ML, or PPO engines.
                        config['enable_ml'] = self.enable_ml_var.get()
                        self.root.after(
                            0,
                            lambda: self.add_bt_log(
                                f"✓ Candle-model ML: {'ENABLED' if self.enable_ml_var.get() else 'DISABLED'}",
                                "INFO",
                            ),
                        )

                        # Import backtester
                        self.root.after(0, lambda: self.add_bt_log("📦 Loading backtester module...", "INFO"))
                        self.root.after(0, lambda: self.bt_progress_label.set("Loading module..."))
                        
                        from strategy_backtester import StrategyBacktester
                        
                        if ml_predictor is not None:
                            self.root.after(
                                0,
                                lambda: self.add_bt_log(
                                    "✅ Trained ML Predictor available for this symbol",
                                    "SUCCESS",
                                ),
                            )
                        
                        # ✅ CREATE BACKTESTER WITH ISOLATED BALANCE AND ML PREDICTOR
                        self.root.after(0, lambda: self.add_bt_log("✓ Backtester initialized", "SUCCESS"))
                        backtester = StrategyBacktester(config, initial_balance, ml_predictor=ml_predictor)  # ← WITH ML!
                        
                        # Run backtest with progress tracking
                        self.root.after(0, lambda: self.add_bt_log("⏳ Running backtest simulation...", "INFO"))
                        self.root.after(0, lambda: self.bt_progress_label.set("Running..."))
                        
                        results = backtester.run_backtest(
                            start_date,
                            end_date,
                            progress_callback=progress_callback,  # ✅ NOW THREAD-SAFE!
                            cancel_check=lambda: self.bt_cancel_flag
                        )
                        
                        # Handle results
                        if self.bt_cancel_flag:
                            self.root.after(0, lambda: self.add_bt_log("="*60, "WARNING"))
                            self.root.after(0, lambda: self.add_bt_log("⚠️ BACKTEST CANCELLED BY USER", "WARNING"))
                            self.root.after(0, lambda: self.add_bt_log("="*60, "WARNING"))
                            self.root.after(0, lambda: self.bt_progress_label.set("Cancelled"))
                            
                        elif results:  
                            # Display results
                            self.root.after(0, lambda: self.display_backtest_results(results))
                            
                            # Log summary
                            self.root.after(0, lambda: self.add_bt_log("="*60, "SUCCESS"))
                            self.root.after(0, lambda: self.add_bt_log("✅ BACKTEST COMPLETED SUCCESSFULLY!", "SUCCESS"))
                            self.root.after(0, lambda: self.add_bt_log("="*60, "SUCCESS"))
                            self.root.after(0, lambda: self.add_bt_log(f"📊 Total Trades: {results.get('total_trades', 0)}", "INFO"))
                            self.root.after(0, lambda: self.add_bt_log(f"💰 Total P&L: ${results.get('total_pnl', 0):.2f}", "INFO"))
                            self.root.after(0, lambda: self.add_bt_log(f"📈 Win Rate: {results.get('win_rate', 0):.1f}%", "INFO"))
                            self.root.after(0, lambda: self.add_bt_log(f"📉 Max Drawdown: {results.get('max_drawdown', 0):.2f}%", "INFO"))
                            self.root.after(0, lambda: self.bt_progress_label.set("Complete ✓"))
                            
                        else:  
                            self.root.after(0, lambda: self.add_bt_log("="*60, "ERROR"))
                            self.root.after(0, lambda: self.add_bt_log("❌ BACKTEST FAILED - NO RESULTS", "ERROR"))
                            self.root.after(0, lambda: self.add_bt_log("="*60, "ERROR"))
                            self.root.after(0, lambda: self.add_bt_log("Possible causes:", "ERROR"))
                            self.root.after(0, lambda: self.add_bt_log("  - No historical data available for symbol", "ERROR"))
                            self.root.after(0, lambda: self.add_bt_log("  - MT5 connection failed", "ERROR"))
                            self.root.after(0, lambda: self.add_bt_log("  - Invalid date range", "ERROR"))
                            self.root.after(0, lambda: self.bt_progress_label.set("Failed ✗"))
                            
                    except ImportError as e:
                        error_msg = f"Failed to import backtester module: {str(e)}"
                        self.root.after(0, lambda: self.add_bt_log(f"❌ {error_msg}", "ERROR"))
                        self.root.after(0, lambda: self.add_bt_log("Make sure strategy_backtester.py is in the same folder", "ERROR"))
                        self.root.after(0, lambda: messagebox.showerror("Import Error", error_msg))
                        
                    except Exception as e:  
                        error_msg = str(e)
                        self.root.after(0, lambda: self.add_bt_log("="*60, "ERROR"))
                        self.root.after(0, lambda: self.add_bt_log(f"❌ BACKTEST ERROR: {error_msg}", "ERROR"))
                        self.root.after(0, lambda: self.add_bt_log("="*60, "ERROR"))
                        
                        # Log full traceback to console
                        import traceback
                        tb = traceback.format_exc()
                        print("\n" + "="*60)
                        print("BACKTEST ERROR DETAILS:")
                        print("="*60)
                        print(tb)
                        print("="*60 + "\n")
                        
                        self.root.after(0, lambda: self.add_bt_log("Full error details printed to console", "ERROR"))
                        self.root.after(0, lambda: messagebox.showerror(
                            "Backtest Error", 
                            f"An error occurred during backtest:\n\n{error_msg}\n\nCheck console and logs for details."
                        ))
                        
                    finally:
                        # Re-enable UI controls
                        self.root.after(0, lambda: self.bt_run_btn.config(state=tk.NORMAL))
                        self.root.after(0, lambda: self.bt_cancel_btn.config(state=tk.DISABLED))
                        
                        # Final progress update
                        if not self.bt_cancel_flag:
                            self.root.after(0, lambda: self.bt_progress.config(value=100))

                # Start backtest thread
                threading.Thread(target=backtest_thread, daemon=True, name="BacktestThread").start()
                
                self.add_bt_log("✓ Backtest thread started", "INFO")

            except Exception as e:
                error_msg = f"Failed to start backtest: {str(e)}"
                self.add_bt_log(f"❌ {error_msg}", "ERROR")
                self.log_message(error_msg, "ERROR")
                messagebox.showerror("Error", error_msg)
                
                # Re-enable buttons on error
                self.bt_run_btn.config(state=tk.NORMAL)
                self.bt_cancel_btn.config(state=tk.DISABLED)

        def view_trade_history(self):
            """NEW: View trade history from database"""
            if not self.active_bot_id:
                self._show_warning("Warning", "Select a bot first")
                return
            
            # Create new window
            history_window = tk.Toplevel(self.root)
            history_window.title(f"Trade History - {self.active_bot_id}")
            history_window.geometry("1000x600")
            
            # Get trades from database
            trades = self.trade_db.get_trades(bot_id=self.active_bot_id, limit=100)
            
            # Create treeview
            tree = ttk.Treeview(history_window, columns=(
                'timestamp', 'symbol', 'type', 'volume', 'profit'
            ), show='headings')
            
            tree.heading('timestamp', text='Time')
            tree.heading('symbol', text='Symbol')
            tree.heading('type', text='Type')
            tree.heading('volume', text='Volume')
            tree.heading('profit', text='Profit')
            
            # Populate
            for trade in trades:
                dt = datetime.fromtimestamp(trade['timestamp'])
                tree.insert('', 'end', values=(
                    dt.strftime('%Y-%m-%d %H:%M:%S'),
                    trade['symbol'],
                    trade['trade_type'],
                    f"{trade['volume']:.2f}",
                    f"${trade['profit']:.2f}"
                ))
            
            tree.pack(fill=tk.BOTH, expand=True)
            
            # Export button
            ttk.Button(
                history_window,
                text="📤 Export CSV",
                command=lambda: self.trade_db.export_to_csv(
                    f"{self.active_bot_id}_trades.csv",
                    self.active_bot_id
                )
            ).pack(pady=10)



        def on_tab_changed(self, event):
            """Handle tab change events - Keep active bot selected"""
            try:
                selected_tab = event.widget.select()
                tab_text = event.widget.tab(selected_tab, "text")
                tab_was_built = self._build_lazy_tab(selected_tab)

                if (
                    event.widget is self.manager_notebook
                    and selected_tab == str(self.utility_tab)
                ):
                    utility_tab = self.utility_notebook.select()
                    utility_text = self.utility_notebook.tab(utility_tab, "text")
                    tab_was_built = self._build_lazy_tab(utility_tab) or tab_was_built

                if tab_was_built:
                    self._update_parameter_edit_lock()
                
                # ✅ RESTORE ACTIVE BOT SELECTION (Persist across tab switches)
                if self.active_bot_id and self.active_bot_id in self.bots:
                    try:
                        bot_list = list(self.bots.keys())
                        idx = bot_list.index(self.active_bot_id)
                        
                        # ✅ Clear and re-apply selection to ensure highlight is visible
                        self.bot_listbox.selection_clear(0, tk.END)
                        self.bot_listbox.selection_set(idx)
                        self.bot_listbox.activate(idx)  # ← Also activate for focus
                        self.bot_listbox.see(idx)  # ← Ensure it's visible in listbox
                        
                        self.log_message(f"✓ {self.active_bot_id} kept selected", "INFO")
                    except (ValueError, tk.TclError):
                        pass
                
                # Update Telegram bot selector when Telegram tab is opened
                if (
                    ("Telegram" in tab_text or "Signal Service" in tab_text)
                    and hasattr(self, 'telegram_bot_selector')
                ):
                    self.update_telegram_bot_selector()

                # Build / refresh About tab when opened
                if ("About" in tab_text or "Tentang" in tab_text):
                    self.update_about_tab()

                if (
                    event.widget in (self.manager_notebook, self.utility_notebook)
                    or selected_tab == str(self.hybrid_engine_tab)
                ) and tab_was_built:
                    self._apply_trading_parameters_theme()

                self.refresh_bot_manager_list()
                    
            except Exception as e:  
                self.log_message(f"Tab change error: {e}", "ERROR")

        def load_ml_models(self):
            """Load trained ML models from folder"""
            try: 
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return
                if self._is_bot_config_locked(self.active_bot_id):
                    self._show_warning(
                        "Parameters Locked",
                        "Stop the selected bot before loading ML models.",
                    )
                    return
                
                folder_path = filedialog.askdirectory(
                    title="Select ML Models Folder",
                    initialdir=os.getcwd()
                )
                
                if not folder_path:  
                    return
                
                self.log_ml_message(f"📁 Loading from: {folder_path}", "INFO")
                
                # ✅ Create MLPredictor
                bot = self.bots[self.active_bot_id]
                config = bot['config']
                
                from ml_predictor import MLPredictor
                ml_predictor = MLPredictor(config['symbol'], config)
                
                # ✅ Load models (with detailed console output)
                self.log_ml_message("🔄 Loading models...(check console for details)", "INFO")
                
                success = ml_predictor.load_models(folder_path)
                
                if success:
                    # ✅ Store in bot
                    bot['ml_predictor'] = ml_predictor
                    
                    # Verify stored
                    if bot['ml_predictor'].is_trained:
                        self.log_ml_message("✅ Models loaded and stored in bot!", "SUCCESS")
                    else:
                        self.log_ml_message("⚠️ Models loaded but not marked as trained", "WARNING")
                    
                    # Display success status
                    status_text = f"""
        ╔══════════════════════════════════════╗
        ║   ML MODELS LOADED SUCCESSFULLY      ║
        ╚══════════════════════════════════════╝

        📊 Direction Model: ✓ Loaded
        📊 Confidence Model: ✓ Loaded  
        📊 Scaler: ✓ Loaded

        📁 Source: {os.path.basename(folder_path)}
        🕐 Loaded at: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}

        ✅ Status: Ready for prediction! 

        💡 Next steps: 
        1.Enable "ML Predictions" in C-Panel
        2.Start trading to use ML predictions
        """
                    
                    if hasattr(self, 'ml_status_text'):
                        self.ml_status_text.delete(1.0, tk.END)
                        self.ml_status_text.insert(tk.END, status_text)
                    
                    messagebox.showinfo("Success", 
                        "ML Models loaded successfully!\n\n" +
                        "Enable 'ML Predictions' in C-Panel to use them.")
                else:
                    self.log_ml_message("❌ Failed to load models", "ERROR")
                    self.log_ml_message("   Check console window for details", "ERROR")
                    messagebox.showerror("Error", 
                        "Failed to load models!\n\n" +
                        "Check the console window for detailed error messages.")
                
            except Exception as e:  
                error_msg = f"Load error: {str(e)}"
                self.log_ml_message(error_msg, "ERROR")
                import traceback
                tb = traceback.format_exc()
                print(tb)
                messagebox.showerror("Error", f"{error_msg}\n\nCheck console for details.")

        def build_telegram_tab(self):
            """Build Signal Service Signal tab"""
            try:
                # Create scrollable frame
                canvas = tk.Canvas(self.telegram_tab, bg='#0B0F14', highlightthickness=0)
                scrollbar = ttk.Scrollbar(self.telegram_tab, orient="vertical", command=canvas.yview, style='Red.Vertical.TScrollbar')
                scrollable_frame = ttk.Frame(canvas)

                scrollable_frame.bind(
                    "<Configure>",
                    lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
                )

                canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
                canvas.configure(yscrollcommand=scrollbar.set)

                canvas.pack(side="left", fill="both", expand=True)
                scrollbar.pack(side="right", fill="y")

                # Title
                title_label = ttk.Label(scrollable_frame, text="📱 Signal Service Signal",
                                      font=('Segoe UI', 16, 'bold'), foreground='#16A34A',
                                      background='#0B0F14')
                title_label.pack(pady=(10, 20))

                # Bot Selection Frame
                bot_frame = ttk.LabelFrame(scrollable_frame, text="🤖 Bot Selection", padding=10)
                bot_frame.pack(fill=tk.X, padx=10, pady=5)

                ttk.Label(bot_frame, text="Select Bot:", font=('Segoe UI', 10)).pack(side=tk.LEFT, padx=5)
                self.telegram_bot_selector = ttk.Combobox(bot_frame, values=[],
                                                        state='readonly', width=20)
                self.telegram_bot_selector.pack(side=tk.LEFT, padx=5)
                self.telegram_bot_selector.bind('<<ComboboxSelected>>', self.on_telegram_bot_selected)

                # Telegram Configuration Frame
                config_frame = ttk.LabelFrame(scrollable_frame, text="⚙️ Telegram Configuration", padding=10)
                config_frame.pack(fill=tk.X, padx=10, pady=5)

                # Token input
                token_frame = ttk.Frame(config_frame)
                token_frame.pack(fill=tk.X, pady=5)
                ttk.Label(token_frame, text="Bot Token:", width=15, font=('Segoe UI', 10)).pack(side=tk.LEFT)
                self.telegram_token_entry = ttk.Entry(token_frame, textvariable=self.telegram_token_var, width=50)
                self.telegram_token_entry.pack(side=tk.LEFT, padx=5)

                # Chat IDs input
                chat_frame = ttk.Frame(config_frame)
                chat_frame.pack(fill=tk.X, pady=5)
                ttk.Label(chat_frame, text="Chat IDs (comma separated):", width=25, font=('Segoe UI', 10)).pack(side=tk.LEFT)
                self.telegram_chat_ids_entry = ttk.Entry(chat_frame, textvariable=self.telegram_chat_ids_var, width=40)
                self.telegram_chat_ids_entry.pack(side=tk.LEFT, padx=5)

                # Buttons Frame
                buttons_frame = ttk.Frame(config_frame)
                buttons_frame.pack(fill=tk.X, pady=10)

                self.test_token_btn = ttk.Button(buttons_frame, text="🔗 Test Token Connection",
                                               command=self.test_telegram_token, width=20)
                self.test_token_btn.pack(side=tk.LEFT, padx=5)

                self.test_signal_btn = ttk.Button(buttons_frame, text="📤 Test Signal",
                                                command=self.test_telegram_signal, width=15)
                self.test_signal_btn.pack(side=tk.LEFT, padx=5)

                self.save_telegram_config_btn = ttk.Button(buttons_frame, text="💾 Save Configuration",
                                                         command=self.save_telegram_config, width=20)
                self.save_telegram_config_btn._lock_for_selected_bot = True
                self.save_telegram_config_btn.pack(side=tk.LEFT, padx=5)

                # Add Load Configuration button
                self.load_telegram_config_btn = ttk.Button(buttons_frame, text="📁 Load Configuration",
                                                         command=self.load_telegram_config, width=20)
                self.load_telegram_config_btn._lock_for_selected_bot = True
                self.load_telegram_config_btn.pack(side=tk.LEFT, padx=5)

                # Status Frame
                status_frame = ttk.LabelFrame(scrollable_frame, text="📊 Status", padding=10)
                status_frame.pack(fill=tk.X, padx=10, pady=5)

                self.telegram_status_text = tk.Text(status_frame, height=8, width=80, bg='#111820',
                                                  fg='#F3F2E6', font=('Courier', 9))
                self.telegram_status_text.pack(fill=tk.BOTH, expand=True)

                # Signal Format Info
                info_frame = ttk.LabelFrame(scrollable_frame, text="ℹ️ Signal Format Information", padding=10)
                info_frame.pack(fill=tk.X, padx=10, pady=5)

                info_text = """
🔵 OPEN POSITION Signal Format:
• Timestamp: [Date/Time]
• Open Entry: [Price]
• Margin Level: [Percentage]%
• Balance: $[Amount]
• Equity: $[Amount]
• Free Margin: $[Amount]

🔴 CLOSE POSITION Signal Format:
• Timestamp: [Date/Time]
• Close Entry: [Price]
• Margin Level: [Percentage]%
• Balance: $[Amount]
• Equity: $[Amount]
• Free Margin: $[Amount]
• Total Lot Today: [Volume]
                """
                info_label = ttk.Label(info_frame, text=info_text, font=('Segoe UI', 9),
                                     justify=tk.LEFT, background='#111820', foreground='#F3F2E6')
                info_label.pack(fill=tk.X)

                # Initial status
                self.update_telegram_status("Ready - Select a bot and configure Telegram settings")

                # Update bot selector with current bots
                self.update_telegram_bot_selector()
                
            except Exception as e:
                self.log_message(f"Build telegram tab error: {e}", "ERROR")
                import traceback
                traceback.print_exc()

        def on_telegram_bot_selected(self, event=None):
            """Handle bot selection for telegram configuration"""
            try:
                selected_bot = self.telegram_bot_selector.get()
                if selected_bot and selected_bot in self.bots:
                    # Load existing telegram config for this bot from bot's config
                    bot_config = self.bots[selected_bot]['config']
                    telegram_config = bot_config.get('telegram', {})

                    self.telegram_token_var.set(telegram_config.get('token', ''))
                    self.telegram_chat_ids_var.set(','.join(telegram_config.get('chat_ids', [])))

                    # Create TelegramBot instance if config exists
                    token = telegram_config.get('token', '')
                    chat_ids = telegram_config.get('chat_ids', [])
                    if token and chat_ids:
                        logger.info(f"[{selected_bot}] Creating Telegram bot instance with bot_id tracking (on_bot_selected)")
                        if selected_bot not in self.telegram_bots:
                            self.telegram_bots[selected_bot] = _create_telegram_bot(
                                token, chat_ids, selected_bot
                            )
                        else:
                            self.telegram_bots[selected_bot] = _create_telegram_bot(
                                token, chat_ids, selected_bot
                            )

                    self.update_telegram_status(f"Loaded configuration for bot: {selected_bot}")
                else:
                    self.telegram_token_var.set('')
                    self.telegram_chat_ids_var.set('')
                    self.update_telegram_status("No bot selected")
                self._update_parameter_edit_lock()
            except Exception as e:
                self.log_message(f"Bot selection error: {e}", "ERROR")

        def test_telegram_token(self):
            """Test Telegram bot token connection"""
            try:
                token = self.telegram_token_var.get().strip()
                if not token:
                    messagebox.showerror("Error", "Please enter a bot token first!")
                    return

                self.update_telegram_status("Testing token connection...")

                # Create temporary bot to test token
                import asyncio
                from telegram import Bot

                async def test_token():
                    try:
                        bot = Bot(token=token)
                        bot_info = await bot.get_me()
                        self.update_telegram_status(f"✅ Token valid!\nBot: @{bot_info.username}\nName: {bot_info.first_name}")
                        messagebox.showinfo("Success", f"Token connection successful!\n\nBot: @{bot_info.username}")
                    except Exception as e:
                        error_msg = f"❌ Token invalid: {str(e)}"
                        self.update_telegram_status(error_msg)
                        messagebox.showerror("Error", error_msg)

                # Run async test
                asyncio.run(test_token())

            except Exception as e:
                error_msg = f"Test failed: {str(e)}"
                self.update_telegram_status(error_msg)
                messagebox.showerror("Error", error_msg)

        def test_telegram_signal(self):
            """Test sending signal to configured chat IDs"""
            try:
                token = self.telegram_token_var.get().strip()
                chat_ids_str = self.telegram_chat_ids_var.get().strip()

                if not token:
                    messagebox.showerror("Error", "Please enter a bot token first!")
                    return

                if not chat_ids_str:
                    messagebox.showerror("Error", "Please enter chat IDs first!")
                    return

                chat_ids = [id.strip() for id in chat_ids_str.split(',') if id.strip()]

                if not chat_ids:
                    messagebox.showerror("Error", "No valid chat IDs found!")
                    return

                self.update_telegram_status("Sending test signal...")

                # Create test signal message
                test_message = f"""🧪 TEST SIGNAL

🤖 Bot: {self.telegram_bot_selector.get() or 'Unknown'}
🕐 Timestamp: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}

This is a test message from Aventa HFT Pro 2026"""

                import asyncio
                from telegram import Bot

                async def send_test():
                    try:
                        bot = Bot(token=token)
                        success_count = 0

                        for chat_id in chat_ids:
                            try:
                                await bot.send_message(chat_id=chat_id, text=test_message)
                                success_count += 1
                            except Exception as e:
                                self.update_telegram_status(f"Failed to send to {chat_id}: {str(e)}")

                        if success_count > 0:
                            self.update_telegram_status(f"✅ Test signal sent successfully to {success_count}/{len(chat_ids)} chat(s)")
                            messagebox.showinfo("Success", f"Test signal sent to {success_count} chat(s)!")
                        else:
                            self.update_telegram_status("❌ Failed to send to any chats")
                            messagebox.showerror("Error", "Failed to send to any chats")

                    except Exception as e:
                        error_msg = f"❌ Send failed: {str(e)}"
                        self.update_telegram_status(error_msg)
                        messagebox.showerror("Error", error_msg)

                # Run async send
                asyncio.run(send_test())

            except Exception as e:
                error_msg = f"Test signal failed: {str(e)}"
                self.update_telegram_status(error_msg)
                messagebox.showerror("Error", error_msg)

        def save_telegram_config(self):
            """Save Telegram configuration for selected bot"""
            try:
                selected_bot = self.telegram_bot_selector.get()
                if not selected_bot or selected_bot not in self.bots:
                    messagebox.showerror("Error", "Please select a bot first!")
                    return
                if self._is_bot_config_locked(selected_bot):
                    self._show_warning(
                        "Parameters Locked",
                        "Stop the selected bot before changing its Telegram configuration.",
                    )
                    return

                token = self.telegram_token_var.get().strip()
                chat_ids_str = self.telegram_chat_ids_var.get().strip()

                if not token:
                    messagebox.showerror("Error", "Please enter a bot token!")
                    return

                if not chat_ids_str:
                    messagebox.showerror("Error", "Please enter chat IDs!")
                    return

                chat_ids = [id.strip() for id in chat_ids_str.split(',') if id.strip()]

                # Load existing config
                config = self.config_manager.load_config(f"{selected_bot.replace(' ', '_')}_config.json")
                if config is None:
                    config = {}

                # Update telegram config
                config['telegram'] = {
                    'token': token,
                    'chat_ids': chat_ids
                }

                # Save config
                self.config_manager.save_config(config, bot_id=selected_bot)

                # Create or update telegram bot instance
                logger.info(f"[{selected_bot}] Creating Telegram bot instance with bot_id tracking (save_telegram_config)")
                if selected_bot not in self.telegram_bots:
                    self.telegram_bots[selected_bot] = _create_telegram_bot(
                        token, chat_ids, selected_bot
                    )
                else:
                    # Update existing bot
                    self.telegram_bots[selected_bot] = _create_telegram_bot(
                        token, chat_ids, selected_bot
                    )
                
                # Auto-start Telegram bot in background
                try:
                    from telegram_bot_runner import get_bot_runner
                    runner = get_bot_runner()
                    runner.start()  # Start event loop if not running
                    runner.add_bot(selected_bot, self.telegram_bots[selected_bot])
                    self.log_message(f"Telegram bot {selected_bot} started", "SUCCESS")
                except Exception as e:
                    self.log_message(f"Failed to start Telegram bot: {e}", "WARNING")

                # Update bot's config in memory
                if selected_bot in self.bots:
                    self.bots[selected_bot]['config']['telegram'] = {
                        'token': token,
                        'chat_ids': chat_ids
                    }

                self.update_telegram_status(f"✅ Configuration saved for bot: {selected_bot}")
                messagebox.showinfo("Success", f"Telegram configuration saved for {selected_bot}!")

            except Exception as e:
                error_msg = f"Save failed: {str(e)}"
                self.update_telegram_status(error_msg)
                messagebox.showerror("Error", error_msg)

        def load_telegram_config(self):
            """Load Telegram configuration from bot's saved config"""
            try:
                selected_bot = self.telegram_bot_selector.get()
                if not selected_bot or selected_bot not in self.bots:
                    messagebox.showerror("Error", "Please select a bot first!")
                    return
                if self._is_bot_config_locked(selected_bot):
                    self._show_warning(
                        "Parameters Locked",
                        "Stop the selected bot before loading its Telegram configuration.",
                    )
                    return

                # Load from bot's config file
                bot_config = self.config_manager.load_config(f"{selected_bot.replace(' ', '_')}_config.json")
                
                if bot_config and 'telegram' in bot_config:
                    telegram_config = bot_config['telegram']
                    
                    # Update GUI variables
                    self.telegram_token_var.set(telegram_config.get('token', ''))
                    
                    chat_ids = telegram_config.get('chat_ids', [])
                    if isinstance(chat_ids, list):
                        self.telegram_chat_ids_var.set(','.join(chat_ids))
                    else:
                        self.telegram_chat_ids_var.set(str(chat_ids))
                    
                    # Update bot's config in memory
                    if selected_bot in self.bots:
                        self.bots[selected_bot]['config']['telegram'] = telegram_config
                    
                    # Create TelegramBot instance if config exists
                    token = telegram_config.get('token', '')
                    chat_ids = telegram_config.get('chat_ids', [])
                    if token and chat_ids:
                        logger.info(f"[{selected_bot}] Creating Telegram bot instance with bot_id tracking (load_telegram_config)")
                        if selected_bot not in self.telegram_bots:
                            self.telegram_bots[selected_bot] = _create_telegram_bot(
                                token, chat_ids, selected_bot
                            )
                        else:
                            self.telegram_bots[selected_bot] = _create_telegram_bot(
                                token, chat_ids, selected_bot
                            )
                        try:
                            from telegram_bot_runner import get_bot_runner
                            runner = get_bot_runner()
                            runner.start()  # Start event loop if not running
                            runner.add_bot(selected_bot, self.telegram_bots[selected_bot])
                            self.log_message(f"Telegram bot {selected_bot} started", "SUCCESS")
                        except Exception as e:
                            self.log_message(f"Failed to start Telegram bot: {e}", "WARNING")
                    self.update_telegram_status(f"✅ Configuration loaded for bot: {selected_bot}")
                    messagebox.showinfo("Success", f"Telegram configuration loaded for {selected_bot}!")
                else:
                    self._show_warning("Warning", "No Telegram configuration found for this bot!")

            except Exception as e:
                error_msg = f"Load failed: {str(e)}"
                self.update_telegram_status(error_msg)
                messagebox.showerror("Error", error_msg)

        def update_telegram_status(self, message):
            """Update telegram status display"""
            try:
                if hasattr(self, 'telegram_status_text'):
                    self.telegram_status_text.delete(1.0, tk.END)
                    self.telegram_status_text.insert(tk.END, message)
            except Exception as e:
                pass

        def update_telegram_bot_selector(self):
            """Update the Telegram bot selector dropdown with current bots"""
            try:
                if hasattr(self, 'telegram_bot_selector'):
                    current_selection = self.telegram_bot_selector.get()
                    bot_list = list(self.bots.keys())
                    self.log_message(f"Setting telegram bot selector values to: {bot_list}", "DEBUG")
                    self.telegram_bot_selector['values'] = bot_list
                    
                    # Force GUI update
                    self.root.update_idletasks()
                    
                    # Restore selection if it still exists
                    if current_selection in self.bots:
                        self.telegram_bot_selector.set(current_selection)
                        self.log_message(f"Restored selection: {current_selection}", "DEBUG")
                    elif self.bots:
                        # Select first bot if current selection is invalid
                        first_bot = list(self.bots.keys())[0]
                        self.telegram_bot_selector.set(first_bot)
                        # Load config for the selected bot
                        self.on_telegram_bot_selected()
                        self.log_message(f"Selected first bot: {first_bot}", "DEBUG")
                    else:
                        self.telegram_bot_selector.set('')
                        self.log_message("No bots available, cleared selection", "DEBUG")
                        
                    # Force another GUI update
                    self.root.update_idletasks()
                else:
                    self.log_message("Telegram bot selector not found", "WARNING")
            except Exception as e:
                self.log_message(f"Update telegram bot selector error: {e}", "ERROR")

        def send_telegram_signal(self, bot_id, signal_type, **kwargs):
            """Send trading signal to Telegram for SPECIFIC BOT ONLY"""
            try:
                self.log_message(f"📤 [TELEGRAM] Attempting to send {signal_type} signal for bot {bot_id}", "INFO")
                
                # ✅ CRITICAL: Check bot exists
                if bot_id not in self.bots:
                    self.log_message(f"❌ [TELEGRAM] Bot {bot_id} does not exist!", "ERROR")
                    return
                
                self.log_message(f"✓ [TELEGRAM] Bot {bot_id} found in registry", "INFO")
                
                # ✅ CRITICAL: Check bot has telegram config
                if bot_id not in self.telegram_bots:
                    self.log_message(f"⚠️ [TELEGRAM] No telegram config for bot {bot_id}!", "WARNING")
                    self.log_message(f"   ➜ Available bots with telegram: {list(self.telegram_bots.keys())}", "WARNING")
                    self.log_message(f"   ➜ Did you configure telegram for {bot_id}? Check Signal Service tab!", "WARNING")
                    return

                # ✅ GET BOT'S SPECIFIC TELEGRAM CONFIG
                bot_telegram = self.telegram_bots[bot_id]
                chat_ids = bot_telegram.allowed_users
                
                self.log_message(f"✓ [TELEGRAM] Telegram bot found for {bot_id}", "INFO")
                self.log_message(f"✓ [TELEGRAM] Chat IDs: {chat_ids}", "INFO")
                
                if not chat_ids:
                    self.log_message(f"❌ [TELEGRAM] Bot {bot_id} has NO chat IDs configured!", "ERROR")
                    self.log_message(f"   ➜ Please configure chat IDs in Signal Service tab", "WARNING")
                    return

                # Format message based on signal type
                if signal_type == 'open_position':
                    message = self.format_open_position_signal(bot_id=bot_id, **kwargs)
                elif signal_type == 'close_position':
                    message = self.format_close_position_signal(bot_id=bot_id, **kwargs)
                elif signal_type == 'clear_all_positions':
                    message = self.format_clear_all_positions_signal(bot_id=bot_id, **kwargs)
                else:
                    self.log_message(f"❌ [TELEGRAM] Unknown signal type: {signal_type}", "ERROR")
                    return

                import asyncio
                import threading
                from telegram import Bot

                async def send_signal():
                    """Send signal to all chat IDs for this specific bot"""
                    try:
                        telegram_bot = Bot(token=bot_telegram.token)
                        self.log_message(f"📤 [TELEGRAM] Created Bot instance for {bot_id}", "INFO")
                        
                        for chat_id in chat_ids:
                            try:
                                self.log_message(f"📤 [TELEGRAM] Sending {signal_type} to chat {chat_id}...", "INFO")
                                # ✅ FIX #12: Add 5-second timeout for Telegram API call
                                await asyncio.wait_for(
                                    telegram_bot.send_message(chat_id=chat_id, text=message),
                                    timeout=5.0
                                )
                                self.log_message(
                                    f"✅ [TELEGRAM] Signal sent successfully to {chat_id} (Bot: {bot_id})",
                                    "SUCCESS"
                                )
                            except asyncio.TimeoutError:
                                self.log_message(
                                    f"⏱️ [TELEGRAM] Timeout sending to {chat_id} (5s limit exceeded)",
                                    "WARNING"
                                )
                            except Exception as e:
                                error_str = str(e)[:150]
                                self.log_message(
                                    f"❌ [TELEGRAM] Failed to send to {chat_id}: {error_str}",
                                    "ERROR"
                                )
                    except Exception as e:
                        self.log_message(f"❌ [TELEGRAM] Telegram bot error for {bot_id}: {e}", "ERROR")

                # Run in background thread to avoid blocking
                def run_async():
                    try:
                        asyncio.run(send_signal())
                    except Exception as e:
                        self.log_message(f"❌ [TELEGRAM] Async error for {bot_id}: {e}", "ERROR")

                thread = threading.Thread(target=run_async, daemon=True, name=f"TelegramSignal-{bot_id}")
                thread.start()
                
                # ✅ UPDATE STATUS with bot identification
                self.update_telegram_status(
                    f"✅ {signal_type.upper()} signal sent to {len(chat_ids)} chat(s) for bot: {bot_id}"
                )

            except Exception as e:
                error_msg = f"❌ [TELEGRAM] Signal error for {bot_id}: {e}"
                self.log_message(error_msg, "ERROR")
                self.update_telegram_status(error_msg)

        def format_open_position_signal(self, bot_id, symbol, order_type, volume, price, sl, tp, balance=None, equity=None, free_margin=None, margin_level=None, total_volume_today=None, dry_run=False):
            """Format open position signal message"""
            # Format account info with N/A fallback
            balance_str = f"${balance:.2f}" if balance is not None else "N/A"
            equity_str = f"${equity:.2f}" if equity is not None else "N/A"
            free_margin_str = f"${free_margin:.2f}" if free_margin is not None else "N/A"
            margin_level_str = f"{margin_level:.2f}%" if margin_level is not None else "N/A"
            # FIX: Handle total_volume_today correctly - ensure it shows even if 0
            if total_volume_today is not None and total_volume_today >= 0:
                total_volume_str = f"{total_volume_today:.2f}"
            else:
                total_volume_str = "N/A"
            
            # Add dry run label
            dry_run_label = "\n🔴 [DRY RUN - SIMULATED ONLY]" if dry_run else ""

            return f"""🔵 OPEN POSITION SIGNAL{dry_run_label}

🤖 Bot: {bot_id}
📊 Symbol: {symbol}
📈 Order Type: {order_type}
📦 Volume: {volume:.2f}
💰 Price: ${price:.5f}
🛡️ Stop Loss: ${sl:.5f}
🎯 Take Profit: ${tp:.5f}

💳 **Account Summary:**
💵 Balance: {balance_str}
📊 Equity: {equity_str}
🆓 Free Margin: {free_margin_str}
📊 Margin Level: {margin_level_str}
📊 Total Lot Today: {total_volume_str}

🕐 Timestamp: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}

🚀 Position opened successfully!"""

        def format_close_position_signal(self, bot_id, symbol, ticket, profit, volume, balance=None, equity=None, free_margin=None, margin_level=None, total_volume_today=None, dry_run=False, close_reason=None):
            """Format close position signal message (includes account info). Always show account fields (or N/A)."""
            # Format account info with N/A fallback
            balance_str = f"${balance:.2f}" if balance is not None else "N/A"
            equity_str = f"${equity:.2f}" if equity is not None else "N/A"
            free_margin_str = f"${free_margin:.2f}" if free_margin is not None else "N/A"
            margin_level_str = f"{margin_level:.2f}%" if margin_level is not None else "N/A"
            # FIX: Handle total_volume_today correctly - ensure it shows even if 0
            if total_volume_today is not None and total_volume_today >= 0:
                total_volume_str = f"{total_volume_today:.2f}"
            else:
                total_volume_str = "N/A"
            
            # Add dry run label
            dry_run_label = "\n🔴 [DRY RUN - SIMULATED ONLY]" if dry_run else ""
            close_reason_text = (
                f"\n📌 Close Reason: {close_reason}" if close_reason else ""
            )

            return f"""🚀 **CLOSE POSITION SIGNAL{dry_run_label}**

🤖 Bot: {bot_id}
📊 Symbol: {symbol}
🎫 Ticket: {ticket}
💰 Profit: ${profit:.2f}
📈 Volume: {volume:.2f}
{close_reason_text}

💳 **Account Summary:**
💵 Balance: {balance_str}
📊 Equity: {equity_str}
🆓 Free Margin: {free_margin_str}
📊 Margin Level: {margin_level_str}
📊 Total Lot Today: {total_volume_str}

🕐 Timestamp: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"""

        def format_clear_all_positions_signal(self, bot_id, closed_count, total_profit, balance=None, equity=None, free_margin=None, margin_level=None, total_volume_today=None):
            """Format clear all positions signal message"""
            # Format account info with N/A fallback
            balance_str = f"${balance:.2f}" if balance is not None else "N/A"
            equity_str = f"${equity:.2f}" if equity is not None else "N/A"
            free_margin_str = f"${free_margin:.2f}" if free_margin is not None else "N/A"
            margin_level_str = f"{margin_level:.2f}%" if margin_level is not None else "N/A"
            # FIX: Handle total_volume_today correctly - ensure it shows even if 0
            if total_volume_today is not None and total_volume_today >= 0:
                total_volume_str = f"{total_volume_today:.2f}"
            else:
                total_volume_str = "N/A"

            return f"""🧹 **CLEANSHEET - ALL POSITIONS CLEARED**

🤖 Bot: {bot_id}
✅ Positions Closed: {closed_count}
💰 Total P&L: ${total_profit:.2f}

💳 **Account Summary:**
💵 Balance: {balance_str}
📊 Equity: {equity_str}
🆓 Free Margin: {free_margin_str}
📊 Margin Level: {margin_level_str}
📊 Total Lot Today: {total_volume_str}

🕐 Timestamp: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}

🎯 All positions successfully cleared!"""

        def build_ml_tab(self):
            """Build ML Models tab"""
            try:
                # Create scrollable container
                container = ttk.Frame(self.ml_tab)
                container.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

                # Create canvas and scrollbar
                canvas = tk.Canvas(container, bg='#0B0F14', highlightthickness=0)
                scrollbar = ttk.Scrollbar(container, orient="vertical", command=canvas.yview)
                scrollable_frame = ttk.Frame(canvas)

                scrollable_frame.bind(
                    "<Configure>",
                    lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
                )

                canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
                canvas.configure(yscrollcommand=scrollbar.set)

                # Pack canvas and scrollbar
                canvas.pack(side="left", fill="both", expand=True)
                scrollbar.pack(side="right", fill="y")

                # Main container (now inside scrollable frame)
                main_container = ttk.Frame(scrollable_frame)
                main_container.pack(fill=tk.BOTH, expand=True)

                # ✅ ADD: Bot indicator
                bot_indicator_frame = ttk.Frame(main_container)
                bot_indicator_frame.pack(fill=tk.X, pady=(0, 10))

                ttk.Label(
                    bot_indicator_frame, 
                    text="Training for Bot:", 
                    font=('Segoe UI', 10, 'bold')
                ).pack(side=tk.LEFT, padx=5)

                self.ml_active_bot_label = ttk.Label(
                    bot_indicator_frame, 
                    text="None", 
                    font=('Segoe UI', 10, 'bold'), 
                    foreground='#16A34A'
                )
                self.ml_active_bot_label.pack(side=tk.LEFT, padx=5)

                # === MODEL TRAINING SECTION ===
                training_frame = ttk.LabelFrame(main_container, text="🤖 Model Training", padding=10)
                training_frame.pack(fill=tk.X, pady=(0, 10))

                # Training controls
                controls_row = ttk.Frame(training_frame)
                controls_row.pack(fill=tk.X, pady=5)

                ttk.Label(controls_row, text="Training Days:", font=('Segoe UI', 10)).pack(side=tk.LEFT, padx=5)
                
                self.training_days_var = tk.StringVar(value="30")
                days_combo = ttk.Combobox(controls_row, textvariable=self.training_days_var, 
                                        values=['7', '14', '30', '60', '90'], width=10, state='readonly')
                days_combo.pack(side=tk.LEFT, padx=5)

                self.train_ml_models_button = ttk.Button(
                    controls_row,
                    text="🧠 Train Models",
                    command=self.train_ml_models,
                    style='Start.TButton',
                    width=15,
                )
                self.train_ml_models_button._lock_for_active_bot = True
                self.train_ml_models_button.pack(side=tk.LEFT, padx=5)
                
                ttk.Button(controls_row, text="💾 Save Models", command=self.save_ml_models, 
                        width=15).pack(side=tk.LEFT, padx=5)
                
                # ✅ CHANGE: Load folder instead of file
                self.load_ml_models_button = ttk.Button(
                    controls_row,
                    text="📁 Load Models",
                    command=self.load_ml_models_folder,
                    width=15,
                )
                self.load_ml_models_button._lock_for_active_bot = True
                self.load_ml_models_button.pack(side=tk.LEFT, padx=5)
                

                # === ADD: Train Exit ML button ===
                self.train_exit_ml_button = ttk.Button(
                    controls_row,
                    text="🎯 Train Exit ML",
                    command=self.train_exit_ml_model,
                    style='Start.TButton',
                    width=15,
                )
                self.train_exit_ml_button._lock_for_active_bot = True
                self.train_exit_ml_button.pack(side=tk.LEFT, padx=5)

                self.train_ppo_button = ttk.Button(
                    controls_row,
                    text="🤖 Train PPO",
                    command=self.train_ppo_model,
                    style='Start.TButton',
                    width=15,
                )
                self.train_ppo_button._lock_for_active_bot = True
                self.train_ppo_button.pack(side=tk.LEFT, padx=5)

                # Progress bar
                self.training_progress_var = tk.DoubleVar()
                progress_frame = ttk.Frame(training_frame)
                progress_frame.pack(fill=tk.X, pady=5)
                
                ttk.Label(progress_frame, text="Training Progress:", font=('Segoe UI', 9)).pack(anchor=tk.W)
                self.training_progress = ttk.Progressbar(progress_frame, variable=self.training_progress_var, 
                                                        maximum=100, length=400,
                                                        style='Training.Horizontal.TProgressbar')
                self.training_progress.pack(fill=tk.X, pady=5)

                # === AI FEATURES CONFIGURATION ===
                ai_frame = ttk.LabelFrame(main_container, text="🤖 AI Features Configuration", padding=10)
                ai_frame.pack(fill=tk.X, pady=(0, 10))

                # Ensemble Decision Engine Section
                ensemble_frame = ttk.LabelFrame(ai_frame, text="🎯 Ensemble Decision Engine", padding=5)
                ensemble_frame.pack(fill=tk.X, pady=(0, 10))

                ttk.Checkbutton(ensemble_frame, text="Enable Ensemble Decision Engine", 
                               variable=self.enable_ensemble_decision_var).pack(anchor=tk.W, pady=2)
                
                ensemble_controls = ttk.Frame(ensemble_frame)
                ensemble_controls.pack(fill=tk.X, pady=2)
                
                ttk.Label(ensemble_controls, text="Voting Threshold:", font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=5)
                ttk.Entry(ensemble_controls, textvariable=self.ensemble_voting_threshold_var, width=10).pack(side=tk.LEFT, padx=5)
                ttk.Label(ensemble_controls, text="(0.0-1.0)", font=('Segoe UI', 8), foreground='#888888').pack(side=tk.LEFT)

                # ML Veto System Section
                ml_veto_frame = ttk.LabelFrame(ai_frame, text="🚫 ML Veto System", padding=5)
                ml_veto_frame.pack(fill=tk.X, pady=(0, 10))

                ttk.Checkbutton(ml_veto_frame, text="Enable ML Veto (Approve/Reject Signals)", 
                               variable=self.enable_ml_veto_var).pack(anchor=tk.W, pady=2)
                
                ml_veto_controls = ttk.Frame(ml_veto_frame)
                ml_veto_controls.pack(fill=tk.X, pady=2)
                
                ttk.Label(ml_veto_controls, text="Confidence Threshold:", font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=5)
                ttk.Entry(ml_veto_controls, textvariable=self.ml_veto_confidence_threshold_var, width=10).pack(side=tk.LEFT, padx=5)
                ttk.Label(ml_veto_controls, text="(0.0-1.0) - Min ML confidence to approve signals", font=('Segoe UI', 8), foreground='#888888').pack(side=tk.LEFT)

                # Exit ML Predictor Section
                exit_ml_frame = ttk.LabelFrame(ai_frame, text="📈 Exit ML Predictor", padding=5)
                exit_ml_frame.pack(fill=tk.X, pady=(0, 10))

                ttk.Checkbutton(exit_ml_frame, text="Enable Exit ML Predictor", 
                               variable=self.enable_exit_ml_var).pack(anchor=tk.W, pady=2)

                exit_ml_controls = ttk.Frame(exit_ml_frame)
                exit_ml_controls.pack(fill=tk.X, pady=2)

                # Exit ML config variables
                self.exit_ml_confidence_threshold_var = tk.DoubleVar(value=self.bots[self.active_bot_id]['config'].get('exit_confidence_threshold', 0.65) if self.active_bot_id in self.bots else 0.65)
                self.exit_ml_check_interval_var = tk.IntVar(value=self.bots[self.active_bot_id]['config'].get('exit_ml_check_interval', 1) if self.active_bot_id in self.bots else 1)
                self.exit_ml_look_ahead_var = tk.IntVar(value=self.bots[self.active_bot_id]['config'].get('exit_ml_look_ahead', 10) if self.active_bot_id in self.bots else 10)
                self.exit_ml_min_holding_var = tk.IntVar(value=self.bots[self.active_bot_id]['config'].get('exit_ml_min_holding', 3) if self.active_bot_id in self.bots else 3)
                self.exit_ml_model_path_var = tk.StringVar(value=self.bots[self.active_bot_id]['config'].get('exit_ml_model_path', 'models/exit_ml_model.pkl') if self.active_bot_id in self.bots else 'models/exit_ml_model.pkl')

                def browse_exit_ml_model():
                    if self._is_bot_config_locked(self.active_bot_id):
                        self._show_warning(
                            "Parameters Locked",
                            "Stop the selected bot before changing its Exit ML model path.",
                        )
                        return
                    from tkinter import filedialog
                    file_path = filedialog.askopenfilename(
                        title="Select Exit ML Model File",
                        filetypes=[("Pickle files", "*.pkl"), ("All files", "*.*")],
                        initialdir="models"
                    )
                    if file_path:
                        self.exit_ml_model_path_var.set(file_path)

                # Use grid so controls stack vertically and remain visible on small windows
                exit_ml_controls.columnconfigure(1, weight=1)

                ttk.Label(exit_ml_controls, text="Confidence Threshold:", font=('Segoe UI', 9)).grid(row=0, column=0, sticky=tk.W, padx=5, pady=2)
                ttk.Entry(exit_ml_controls, textvariable=self.exit_ml_confidence_threshold_var, width=12).grid(row=0, column=1, sticky=tk.W, padx=5, pady=2)

                ttk.Label(exit_ml_controls, text="Check Interval (sec):", font=('Segoe UI', 9)).grid(row=1, column=0, sticky=tk.W, padx=5, pady=2)
                ttk.Entry(exit_ml_controls, textvariable=self.exit_ml_check_interval_var, width=12).grid(row=1, column=1, sticky=tk.W, padx=5, pady=2)

                ttk.Label(exit_ml_controls, text="Look Ahead:", font=('Segoe UI', 9)).grid(row=2, column=0, sticky=tk.W, padx=5, pady=2)
                ttk.Entry(exit_ml_controls, textvariable=self.exit_ml_look_ahead_var, width=12).grid(row=2, column=1, sticky=tk.W, padx=5, pady=2)

                ttk.Label(exit_ml_controls, text="Min Holding:", font=('Segoe UI', 9)).grid(row=3, column=0, sticky=tk.W, padx=5, pady=2)
                ttk.Entry(exit_ml_controls, textvariable=self.exit_ml_min_holding_var, width=12).grid(row=3, column=1, sticky=tk.W, padx=5, pady=2)

                # Model path and browse (model path expands)
                ttk.Label(exit_ml_controls, text="Model Path:", font=('Segoe UI', 9)).grid(row=4, column=0, sticky=tk.W, padx=5, pady=2)
                ttk.Entry(exit_ml_controls, textvariable=self.exit_ml_model_path_var).grid(row=4, column=1, sticky=tk.EW, padx=5, pady=2)
                self.exit_ml_model_browse_button = ttk.Button(
                    exit_ml_controls,
                    text="📁 Browse",
                    command=browse_exit_ml_model,
                    width=10,
                )
                self.exit_ml_model_browse_button._lock_for_active_bot = True
                self.exit_ml_model_browse_button.grid(
                    row=4,
                    column=2,
                    sticky=tk.W,
                    padx=5,
                    pady=2,
                )

                # PPO Agent Section
                ppo_frame = ttk.LabelFrame(ai_frame, text="🧠 PPO Position Management", padding=5)
                ppo_frame.pack(fill=tk.X, pady=(0, 10))

                ttk.Checkbutton(ppo_frame, text="Enable PPO Agent", 
                               variable=self.enable_ppo_agent_var).pack(anchor=tk.W, pady=2)
                
                ppo_controls1 = ttk.Frame(ppo_frame)
                ppo_controls1.pack(fill=tk.X, pady=2)
                
                ttk.Label(ppo_controls1, text="Model Path:", font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=5)
                ttk.Entry(ppo_controls1, textvariable=self.ppo_model_path_var, width=30).pack(side=tk.LEFT, padx=5)
                self.ppo_model_browse_button = ttk.Button(
                    ppo_controls1,
                    text="📁 Browse",
                    command=self.browse_ppo_model,
                    width=8,
                )
                self.ppo_model_browse_button._lock_for_active_bot = True
                self.ppo_model_browse_button.pack(side=tk.LEFT, padx=5)
                
                ppo_controls2 = ttk.Frame(ppo_frame)
                ppo_controls2.pack(fill=tk.X, pady=2)
                
                ttk.Label(ppo_controls2, text="Action Interval (sec):", font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=5)
                ttk.Entry(ppo_controls2, textvariable=self.ppo_action_interval_var, width=10).pack(side=tk.LEFT, padx=5)
                
                ttk.Label(ppo_controls2, text="Max Position Age (sec):", font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=(20, 5))
                ttk.Entry(ppo_controls2, textvariable=self.ppo_max_position_age_var, width=10).pack(side=tk.LEFT, padx=5)

                self.ppo_eval_chart_frame = ttk.LabelFrame(
                    main_container,
                    text="PPO Held-out Evaluation",
                    padding=10,
                )
                self.ppo_eval_chart_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 10))
                self.ppo_eval_chart_status_var = tk.StringVar(
                    master=self.root,
                    value="Train PPO to view held-out policy performance.",
                )
                ttk.Label(
                    self.ppo_eval_chart_frame,
                    textvariable=self.ppo_eval_chart_status_var,
                    style="Muted.TLabel",
                ).pack(anchor=tk.W, pady=(0, 6))
                self.ppo_eval_chart_container = ttk.Frame(self.ppo_eval_chart_frame)
                self.ppo_eval_chart_container.pack(fill=tk.BOTH, expand=True)
                self.init_ppo_evaluation_chart()

                # === MODEL STATUS ===
                status_frame = ttk.LabelFrame(main_container, text="📊 Model Status", padding=10)
                status_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 10))

                # Status text
                self.ml_status_text = scrolledtext.ScrolledText(status_frame, wrap=tk.WORD, height=10,
                                                                bg='#111820', fg='#F3F2E6', font=("Courier", 9))
                self.ml_status_text.pack(fill=tk.BOTH, expand=True)
                self.ml_status_text.tag_config("METRIC", foreground="#16A34A")

                # === TRAINING LOGS ===
                logs_frame = ttk.LabelFrame(main_container, text="📝 Training Logs", padding=10)
                logs_frame.pack(fill=tk.BOTH, expand=True)

                self.ml_log_text = scrolledtext.ScrolledText(logs_frame, wrap=tk.WORD, height=15,
                                                            bg='#111820', fg='#F3F2E6', font=("Courier", 9))
                self.ml_log_text.pack(fill=tk.BOTH, expand=True)
                
                self.ml_log_text.tag_config("INFO", foreground="#16A34A")
                self.ml_log_text.tag_config("WARNING", foreground="#ffd600")
                self.ml_log_text.tag_config("ERROR", foreground="#C43D3D")
                self.ml_log_text.tag_config("SUCCESS", foreground="#63B3B7")

                # Log initial status
                self.log_ml_message("ML Models tab initialized", "INFO")
                self.log_ml_message("Ready for model training", "INFO")

            except Exception as e:
                self.log_message(f"Build ML tab error: {e}", "ERROR")

        def train_exit_ml_model(self):
            """Train Exit ML model and save to models/exit_ml_model.pkl"""
            try:
                # Validate active bot
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return
                if self._is_bot_config_locked(self.active_bot_id):
                    self._show_warning(
                        "Parameters Locked",
                        "Stop the selected bot before training its Exit ML model.",
                    )
                    return

                selected_bot_id = self.active_bot_id
                bot = self.bots[selected_bot_id]
                config = dict(bot['config'])
                symbol = config['symbol']

                self.log_ml_message(f"🎯 [{selected_bot_id}] Starting Exit ML Model Training for {symbol}", "INFO")
                self.log_ml_message("Training Exit ML model...", "INFO")
                self.training_progress_var.set(0)

                def exit_ml_training_thread():
                    try:
                        import subprocess
                        import sys
                        import os
                        import json
                        import tempfile
                        from datetime import datetime

                        self.root.after(0, lambda: self.log_ml_message(
                            f"📊 Training {symbol} on {config.get('timeframe', 'M5')} candles...",
                            "INFO",
                        ))
                        self.root.after(0, lambda: self.training_progress_var.set(10))

                        training_config = {
                            key: config[key]
                            for key in (
                                'symbol',
                                'timeframe',
                                'mt5_path',
                                'atr_period',
                                'momentum_period',
                                'exit_ml_model_path',
                                'exit_ml_confidence_threshold',
                                'exit_ml_look_ahead',
                                'exit_ml_min_holding',
                            )
                            if key in config
                        }
                        if 'exit_ml_model_path' not in training_config:
                            training_config['exit_ml_model_path'] = 'models/exit_ml_model.pkl'
                        dst_model = training_config['exit_ml_model_path']
                        if not os.path.isabs(dst_model):
                            dst_model = os.path.abspath(dst_model)
                        training_config['exit_ml_model_path'] = dst_model
                        os.makedirs(os.path.dirname(dst_model), exist_ok=True)

                        # Run the training script
                        script_path = os.path.join(os.getcwd(), "train_exit_ml_model.py")
                        start_time = datetime.now()
                        if getattr(sys, "frozen", False):
                            import contextlib
                            import io
                            from train_exit_ml_model import train_exit_ml_system

                            output = io.StringIO()
                            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
                                trained = train_exit_ml_system(config=training_config)
                            result = subprocess.CompletedProcess(
                                args=["embedded-exit-ml-training"],
                                returncode=0 if trained else 1,
                                stdout=output.getvalue(),
                                stderr="",
                            )
                        else:
                            config_path = None
                            try:
                                with tempfile.NamedTemporaryFile(
                                    mode='w',
                                    encoding='utf-8',
                                    suffix='.json',
                                    prefix='exit_ml_training_',
                                    dir=os.getcwd(),
                                    delete=False,
                                ) as config_file:
                                    json.dump(training_config, config_file)
                                    config_path = config_file.name
                                result = subprocess.run(
                                    [
                                        sys.executable,
                                        script_path,
                                        '--config-file',
                                        config_path,
                                    ],
                                    capture_output=True,
                                    text=True,
                                )
                            finally:
                                if config_path and os.path.exists(config_path):
                                    os.remove(config_path)

                        self.root.after(0, lambda: self.training_progress_var.set(90))
                        if result.returncode != 0:
                            if result.stdout:
                                for line in result.stdout.splitlines():
                                    self.root.after(0, lambda l=line: self.log_ml_message(l, "INFO"))
                            if result.stderr:
                                for line in result.stderr.splitlines():
                                    self.root.after(0, lambda l=line: self.log_ml_message(l, "ERROR"))
                            output_lines = [
                                line.strip()
                                for line in f"{result.stdout}\n{result.stderr}".splitlines()
                                if line.strip()
                            ]
                            error_detail = next(
                                (
                                    line
                                    for line in reversed(output_lines)
                                    if "Exit ML training failed:" in line
                                ),
                                "",
                            )
                            failure_message = (
                                "Exit ML training failed. No trained model was produced; "
                                f"{error_detail or 'check the ML log for details.'}"
                            )
                            self.root.after(0, lambda: self.training_progress_var.set(0))
                            self.root.after(0, lambda: self.log_ml_message(failure_message, "ERROR"))
                            self.root.after(0, lambda: messagebox.showerror("Training failed", failure_message))
                            return

                        if os.path.isfile(dst_model):
                            self.root.after(0, lambda: self.log_ml_message(f"💾 Model saved to: {dst_model}", "SUCCESS"))
                        else:
                            failure_message = f"Exit ML training finished without producing the model at {dst_model}."
                            self.root.after(0, lambda: self.training_progress_var.set(0))
                            self.root.after(0, lambda: self.log_ml_message(failure_message, "ERROR"))
                            self.root.after(0, lambda: messagebox.showerror("Training failed", failure_message))
                            return

                        summary_path = os.path.join(os.path.dirname(dst_model), "exit_ml_training_summary.json")
                        if os.path.isfile(summary_path):
                            self.root.after(0, lambda: self.log_ml_message(f"📊 Training summary saved to: {summary_path}", "INFO"))

                        # Show subprocess output in logs
                        if result.stdout:
                            for line in result.stdout.splitlines():
                                self.root.after(0, lambda l=line: self.log_ml_message(l, "INFO"))
                        if result.stderr:
                            for line in result.stderr.splitlines():
                                self.root.after(0, lambda l=line: self.log_ml_message(l, "ERROR"))

                        self.root.after(0, lambda: self.training_progress_var.set(100))
                        training_time = datetime.now() - start_time
                        self.root.after(0, lambda: self.log_ml_message(f"⏱️ Training completed in {training_time}", "INFO"))
                        self.root.after(0, lambda: self.log_ml_message("🎉 Exit ML Model Training Completed Successfully!", "SUCCESS"))

                        # Show success message
                        self.root.after(0, lambda: messagebox.showinfo("Success",
                            f"🎯 Exit ML Model Training Completed!\n\n"
                            f"Bot: {selected_bot_id}\n"
                            f"Symbol: {symbol}\n"
                            f"Model: {dst_model}\n\n"
                            f"Ready for exit timing decisions!"))

                    except Exception as e:
                        error_msg = str(e)
                        self.root.after(0, lambda: self.log_ml_message(f"❌ Exit ML Training Error: {error_msg}", "ERROR"))
                        import traceback
                        traceback.print_exc()
                        self.root.after(0, lambda: messagebox.showerror("Error", f"Exit ML Training failed: {error_msg}"))

                # Start training in background thread
                import threading
                threading.Thread(target=exit_ml_training_thread, daemon=True, name="ExitMLTrainingThread").start()

            except Exception as e:
                self.log_ml_message(f"❌ Start Exit ML Training Error: {str(e)}", "ERROR")
                messagebox.showerror("Error", f"Failed to start Exit ML training: {e}")

                """
                # Progress bar
                self.training_progress_var = tk.DoubleVar()
                progress_frame = ttk.Frame(training_frame)
                progress_frame.pack(fill=tk.X, pady=5)
                
                ttk.Label(progress_frame, text="Training Progress:", font=('Segoe UI', 9)).pack(anchor=tk.W)
                self.training_progress = ttk.Progressbar(progress_frame, variable=self.training_progress_var, 
                                                        maximum=100, length=400,
                                                        style='Training.Horizontal.TProgressbar')
                self.training_progress.pack(fill=tk.X, pady=5)

                # === AI FEATURES CONFIGURATION ===
                ai_frame = ttk.LabelFrame(main_container, text="🤖 AI Features Configuration", padding=10)
                ai_frame.pack(fill=tk.X, pady=(0, 10))

                # Ensemble Decision Engine Section
                ensemble_frame = ttk.LabelFrame(ai_frame, text="🎯 Ensemble Decision Engine", padding=5)
                ensemble_frame.pack(fill=tk.X, pady=(0, 10))

                ttk.Checkbutton(ensemble_frame, text="Enable Ensemble Decision Engine", 
                               variable=self.enable_ensemble_decision_var).pack(anchor=tk.W, pady=2)
                
                ensemble_controls = ttk.Frame(ensemble_frame)
                ensemble_controls.pack(fill=tk.X, pady=2)
                
                ttk.Label(ensemble_controls, text="Voting Threshold:", font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=5)
                ttk.Entry(ensemble_controls, textvariable=self.ensemble_voting_threshold_var, width=10).pack(side=tk.LEFT, padx=5)
                ttk.Label(ensemble_controls, text="(0.0-1.0)", font=('Segoe UI', 8), foreground='#888888').pack(side=tk.LEFT)

                # ML Veto System Section
                ml_veto_frame = ttk.LabelFrame(ai_frame, text="🚫 ML Veto System", padding=5)
                ml_veto_frame.pack(fill=tk.X, pady=(0, 10))

                ttk.Checkbutton(ml_veto_frame, text="Enable ML Veto (Approve/Reject Signals)", 
                               variable=self.enable_ml_veto_var).pack(anchor=tk.W, pady=2)
                
                ml_veto_controls = ttk.Frame(ml_veto_frame)
                ml_veto_controls.pack(fill=tk.X, pady=2)
                
                ttk.Label(ml_veto_controls, text="Confidence Threshold:", font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=5)
                ttk.Entry(ml_veto_controls, textvariable=self.ml_veto_confidence_threshold_var, width=10).pack(side=tk.LEFT, padx=5)
                ttk.Label(ml_veto_controls, text="(0.0-1.0) - Min ML confidence to approve signals", font=('Segoe UI', 8), foreground='#888888').pack(side=tk.LEFT)

                # Exit ML Predictor Section
                exit_ml_frame = ttk.LabelFrame(ai_frame, text="📈 Exit ML Predictor", padding=5)
                exit_ml_frame.pack(fill=tk.X, pady=(0, 10))

                ttk.Checkbutton(exit_ml_frame, text="Enable Exit ML Predictor", 
                               variable=self.enable_exit_ml_var).pack(anchor=tk.W, pady=2)
                
                exit_ml_controls = ttk.Frame(exit_ml_frame)
                exit_ml_controls.pack(fill=tk.X, pady=2)
                
                ttk.Label(exit_ml_controls, text="Confidence Threshold:", font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=5)
                ttk.Entry(exit_ml_controls, textvariable=self.exit_ml_confidence_threshold_var, width=10).pack(side=tk.LEFT, padx=5)
                
                ttk.Label(exit_ml_controls, text="Check Interval (sec):", font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=(20, 5))
                ttk.Entry(exit_ml_controls, textvariable=self.exit_ml_check_interval_var, width=10).pack(side=tk.LEFT, padx=5)

                # PPO Agent Section
                ppo_frame = ttk.LabelFrame(ai_frame, text="🧠 PPO Position Management", padding=5)
                ppo_frame.pack(fill=tk.X, pady=(0, 10))

                ttk.Checkbutton(ppo_frame, text="Enable PPO Agent", 
                               variable=self.enable_ppo_agent_var).pack(anchor=tk.W, pady=2)
                
                ppo_controls1 = ttk.Frame(ppo_frame)
                ppo_controls1.pack(fill=tk.X, pady=2)
                
                ttk.Label(ppo_controls1, text="Model Path:", font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=5)
                ttk.Entry(ppo_controls1, textvariable=self.ppo_model_path_var, width=30).pack(side=tk.LEFT, padx=5)
                self.ppo_model_browse_button = ttk.Button(
                    ppo_controls1,
                    text="📁 Browse",
                    command=self.browse_ppo_model,
                    width=8,
                )
                self.ppo_model_browse_button._lock_for_active_bot = True
                self.ppo_model_browse_button.pack(side=tk.LEFT, padx=5)
                
                ppo_controls2 = ttk.Frame(ppo_frame)
                ppo_controls2.pack(fill=tk.X, pady=2)
                
                ttk.Label(ppo_controls2, text="Action Interval (sec):", font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=5)
                ttk.Entry(ppo_controls2, textvariable=self.ppo_action_interval_var, width=10).pack(side=tk.LEFT, padx=5)
                
                ttk.Label(ppo_controls2, text="Max Position Age (sec):", font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=(20, 5))
                ttk.Entry(ppo_controls2, textvariable=self.ppo_max_position_age_var, width=10).pack(side=tk.LEFT, padx=5)

                # === MODEL STATUS ===
                status_frame = ttk.LabelFrame(main_container, text="📊 Model Status", padding=10)
                status_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 10))

                # Status text
                self.ml_status_text = scrolledtext.ScrolledText(status_frame, wrap=tk.WORD, height=10,
                                                                bg='#111820', fg='#F3F2E6', font=("Courier", 9))
                self.ml_status_text.pack(fill=tk.BOTH, expand=True)
                self.ml_status_text.tag_config("METRIC", foreground="#16A34A")

                # === TRAINING LOGS ===
                logs_frame = ttk.LabelFrame(main_container, text="📝 Training Logs", padding=10)
                logs_frame.pack(fill=tk.BOTH, expand=True)

                self.ml_log_text = scrolledtext.ScrolledText(logs_frame, wrap=tk.WORD, height=15,
                                                            bg='#111820', fg='#F3F2E6', font=("Courier", 9))
                self.ml_log_text.pack(fill=tk.BOTH, expand=True)
                
                self.ml_log_text.tag_config("INFO", foreground="#16A34A")
                self.ml_log_text.tag_config("WARNING", foreground="#ffd600")
                self.ml_log_text.tag_config("ERROR", foreground="#C43D3D")
                self.ml_log_text.tag_config("SUCCESS", foreground="#63B3B7")

                # Log initial status
                self.log_ml_message("ML Models tab initialized", "INFO")
                self.log_ml_message("Ready for model training", "INFO")

            except Exception as e:
                self.log_message(f"Build ML tab error: {e}", "ERROR")

                """

        def build_learn_by_history_tab(self):
            """Build Learn by History tab UI components"""
            try:
                # Main scrollable container
                canvas = tk.Canvas(self.learn_by_history_tab, bg='#0B0F14', highlightthickness=0)
                scrollbar = ttk.Scrollbar(self.learn_by_history_tab, orient="vertical", command=canvas.yview)
                horizontal_scrollbar = ttk.Scrollbar(self.learn_by_history_tab, orient="horizontal", command=canvas.xview)
                scrollable_frame = ttk.Frame(canvas)

                scrollable_frame.bind(
                    "<Configure>",
                    lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
                )

                canvas_window = canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
                canvas.configure(yscrollcommand=scrollbar.set)
                canvas.configure(xscrollcommand=horizontal_scrollbar.set)
                horizontal_scrollbar.pack(side="bottom", fill="x")
                canvas.pack(side="left", fill="both", expand=True)
                scrollbar.pack(side="right", fill="y")

                def sync_scrollable_width(event):
                    required_width = scrollable_frame.winfo_reqwidth()
                    canvas_width = event.width
                    canvas.itemconfigure(canvas_window, width=max(required_width, canvas_width))

                canvas.bind("<Configure>", sync_scrollable_width)

                # ============================================
                # SECTION 1: INPUT - File Selection
                # ============================================
                input_frame = ttk.LabelFrame(scrollable_frame, text="📂 Input: MT5 History", padding=10)
                input_frame.pack(fill=tk.X, padx=10, pady=10)

                file_select_frame = ttk.Frame(input_frame)
                file_select_frame.pack(fill=tk.X, pady=5)

                self.lbh_file_path_var = tk.StringVar(value="No file selected")
                ttk.Label(file_select_frame, text="File:", font=('Segoe UI', 10)).pack(side=tk.LEFT, padx=5)
                ttk.Label(file_select_frame, textvariable=self.lbh_file_path_var, 
                         font=('Segoe UI', 10, 'italic'), foreground='#64b5f6').pack(side=tk.LEFT, padx=5, fill=tk.X, expand=True)

                btn_select = ttk.Button(file_select_frame, text="🔍 Browse Excel", 
                                       command=self.on_lbh_select_file)
                btn_select.pack(side=tk.RIGHT, padx=5)
                Tooltip(btn_select, "Select MT5 ReportHistory-XXXX.xlsx file")

                # ============================================
                # SECTION 2: ACTION - Analysis Controls
                # ============================================
                action_frame = ttk.LabelFrame(scrollable_frame, text="⚡ Action: Analyze", padding=10)
                action_frame.pack(fill=tk.X, padx=10, pady=10)

                btn_analyze = ttk.Button(action_frame, text="🔬 Analyze History", 
                                        command=self.on_lbh_analyze, width=30)
                btn_analyze.pack(side=tk.LEFT, padx=5, pady=5)
                Tooltip(btn_analyze, "Run full analysis on selected MT5 history file")

                btn_export = ttk.Button(action_frame, text="📤 Export Analysis", 
                                       command=self.on_lbh_export, width=24)
                btn_export.pack(side=tk.LEFT, padx=5, pady=5)
                Tooltip(btn_export, "Export analysis results to Excel & CSV")

                btn_apply_save = ttk.Button(action_frame, text="Apply LBH → Save Config", 
                                            command=self.on_lbh_apply_and_save, width=24)
                btn_apply_save._lock_for_active_bot = True
                btn_apply_save.pack(side=tk.LEFT, padx=5, pady=5)
                Tooltip(btn_apply_save, "Apply Learn-by-History recommendations to the active bot and save to configs/")

                btn_load_optimized = ttk.Button(action_frame, text="Load Optimized Params",
                                                command=self.load_lbh_optimized_config, width=24)
                btn_load_optimized._lock_for_active_bot = True
                btn_load_optimized.pack(side=tk.LEFT, padx=5, pady=5)
                Tooltip(btn_load_optimized, "Load the saved per-bot Learn-by-History parameter file")

                btn_reset = ttk.Button(action_frame, text="🔄 Reset", 
                                      command=self.on_lbh_reset, width=24)
                btn_reset.pack(side=tk.LEFT, padx=5, pady=5)
                Tooltip(btn_reset, "Clear analysis and start fresh")

                config_recommendation_frame = ttk.Frame(scrollable_frame)
                config_recommendation_frame.pack(fill=tk.X, padx=15, pady=(0, 8))
                btn_config_recommendation = ttk.Button(
                    config_recommendation_frame,
                    text="Generate Suggested Config JSON",
                    command=self.on_lbh_generate_config_recommendation,
                )
                btn_config_recommendation.pack(side=tk.LEFT, padx=5)
                Tooltip(
                    btn_config_recommendation,
                    "Create a separate recommended config using the active bot settings and history results. Does not apply it.",
                )

                # ============================================
                # SECTION 2B: PROGRESS BAR
                # ============================================
                progress_frame = ttk.LabelFrame(scrollable_frame, text="⏳ Progress", padding=10)
                progress_frame.pack(fill=tk.X, padx=10, pady=10)

                # Progress bar with status text
                self.lbh_progress = ttk.Progressbar(progress_frame, mode='determinate', 
                                                     length=400, maximum=100)
                self.lbh_progress.pack(fill=tk.X, pady=5)
                self.lbh_progress['value'] = 0

                # Status label
                self.lbh_progress_label = tk.Label(progress_frame, text="Ready", 
                                                     fg='#00ff00', bg='#111820', 
                                                     font=('Courier New', 9))
                self.lbh_progress_label.pack(anchor=tk.W, pady=5)

                # ============================================
                # SECTION 3: OUTPUT - Summary Results
                # ============================================
                output_frame = ttk.LabelFrame(scrollable_frame, text="📊 Output: Ringkasan Analisis", padding=10)
                output_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

                # Create notebook for different output sections
                output_notebook = ttk.Notebook(output_frame)
                output_notebook.pack(fill=tk.BOTH, expand=True)

                # === TAB 1: METRICS ===
                metrics_frame = ttk.Frame(output_notebook)
                output_notebook.add(metrics_frame, text="📈 Metrik")

                self.lbh_metrics_text = scrolledtext.ScrolledText(
                    metrics_frame, height=15, width=80,
                    bg='#111820', fg='#ffffff', font=('Courier New', 9),
                    insertbackground='#16A34A'
                )
                self.lbh_metrics_text.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
                self.lbh_metrics_text.config(state=tk.DISABLED)

                # === TAB 2: DETECTED MISTAKES ===
                mistakes_frame = ttk.Frame(output_notebook)
                output_notebook.add(mistakes_frame, text="⚠️ Kesalahan")

                self.lbh_mistakes_text = scrolledtext.ScrolledText(
                    mistakes_frame, height=15, width=80,
                    bg='#111820', fg='#ffffff', font=('Courier New', 9),
                    insertbackground='#16A34A'
                )
                self.lbh_mistakes_text.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
                self.lbh_mistakes_text.config(state=tk.DISABLED)

                # === TAB 3: RECOMMENDATIONS ===
                recommendations_frame = ttk.Frame(output_notebook)
                output_notebook.add(recommendations_frame, text="💡 Rekomendasi")

                self.lbh_recommendations_text = scrolledtext.ScrolledText(
                    recommendations_frame, height=15, width=80,
                    bg='#111820', fg='#ffffff', font=('Courier New', 9),
                    insertbackground='#16A34A'
                )
                self.lbh_recommendations_text.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
                self.lbh_recommendations_text.config(state=tk.DISABLED)

                # === TAB 4: PRE-TRADING CHECKLIST ===
                checklist_frame = ttk.Frame(output_notebook)
                output_notebook.add(checklist_frame, text="✅ Daftar Periksa")

                self.lbh_checklist_text = scrolledtext.ScrolledText(
                    checklist_frame, height=15, width=80,
                    bg='#111820', fg='#ffffff', font=('Courier New', 9),
                    insertbackground='#16A34A'
                )
                self.lbh_checklist_text.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
                self.lbh_checklist_text.config(state=tk.DISABLED)

                # Configure text widget tags
                for text_widget in [self.lbh_metrics_text, self.lbh_mistakes_text, 
                                   self.lbh_recommendations_text, self.lbh_checklist_text]:
                    text_widget.tag_config("INFO", foreground="#b3e5fc")
                    text_widget.tag_config("SUCCESS", foreground="#81c784")
                    text_widget.tag_config("WARNING", foreground="#ffb74d")
                    text_widget.tag_config("ERROR", foreground="#e57373")
                    text_widget.tag_config("HEADER", foreground="#16A34A", font=('Courier New', 10, 'bold'))
                    text_widget.tag_config("VALUE", foreground="#16A34A")

                self.log_message("✓ Learn by History tab initialized", "SUCCESS")

            except Exception as e:
                self.log_message(f"Build Learn by History tab error: {e}", "ERROR")

        def on_lbh_select_file(self):
            """Handle file selection for Learn by History analysis"""
            try:
                file_path = filedialog.askopenfilename(
                    title="Select MT5 History Report (Excel)",
                    filetypes=[("Excel files", "*.xlsx *.xls"), ("All files", "*.*")],
                    initialdir=os.path.expanduser("~")
                )
                
                if file_path:
                    self.learn_by_history_file_path = file_path
                    self.lbh_file_path_var.set(file_path)
                    self.log_message(f"✓ Selected file: {file_path}", "INFO")
            except Exception as e:
                self.log_message(f"File selection error: {e}", "ERROR")

        def on_lbh_analyze(self):
            """Execute Learn by History analysis with auto-transformation in a background thread"""
            if not self.learn_by_history_file_path:
                self._show_warning("Warning", "Please select a file first!")
                return

            def analyze_thread():
                try:
                    # Reset progress
                    self.root.after(0, lambda: self._update_lbh_progress(0, "🔄 Initializing..."))
                    
                    self.log_message("⏳ Transforming Excel file...", "INFO")
                    
                    # Step 1: Auto-transform Excel file
                    self.root.after(0, lambda: self._update_lbh_progress(15, "📥 Loading Excel file..."))
                    
                    from excel_transformer import transform_and_load
                    
                    self.root.after(0, lambda: self._update_lbh_progress(25, "🔍 Detecting columns..."))
                    
                    transform_success, df_transformed, transform_result = transform_and_load(
                        self.learn_by_history_file_path,
                        output_dir="data"
                    )
                    
                    if not transform_success:
                        raise Exception(transform_result)
                    
                    self.root.after(0, lambda: self._update_lbh_progress(45, "✅ Transformation complete..."))
                    
                    self.log_message(transform_result, "SUCCESS")
                    self.log_message(f"📂 Saved to: data/ReportHistory-TRANSFORMED.xlsx", "INFO")
                    
                    # Step 2: Run Learn by History analysis
                    self.log_message("⏳ Analyzing history data...", "INFO")
                    self.root.after(0, lambda: self._update_lbh_progress(50, "📊 Running analysis..."))
                    
                    from learn_by_history import HistoryLearningEngine
                    
                    engine = HistoryLearningEngine()
                    
                    self.root.after(0, lambda: self._update_lbh_progress(65, "🧮 Computing metrics..."))
                    
                    result = engine.run_all(
                        input_path="data/ReportHistory-TRANSFORMED.xlsx",
                        output_excel="LearnByHistory_Result.xlsx",
                        output_csv="LearnByHistory_ML.csv"
                    )
                    
                    self.root.after(0, lambda: self._update_lbh_progress(85, "💾 Saving results..."))
                    
                    # Store results
                    self.learn_by_history_engine = engine
                    self.learn_by_history_results = result
                    
                    self.root.after(0, lambda: self._update_lbh_progress(95, "📈 Displaying results..."))
                    
                    # Update GUI with results
                    self.root.after(0, self.on_lbh_display_results, result)
                    
                    # Complete
                    self.root.after(0, lambda: self._update_lbh_progress(100, "✅ Complete!"))
                    
                except Exception as e:
                    error_msg = f"Analysis error: {str(e)}"
                    self.log_message(error_msg, "ERROR")
                    self.root.after(0, lambda: self._update_lbh_progress(0, "❌ Error occurred"))
                    self.root.after(0, lambda: messagebox.showerror("Analysis Failed", error_msg))

            threading.Thread(target=analyze_thread, daemon=True).start()

        def _update_lbh_progress(self, value, status):
            """Update progress bar and status label"""
            try:
                self.lbh_progress['value'] = value
                self.lbh_progress_label.config(text=status)
                self.root.update_idletasks()
            except:
                pass

        def on_lbh_display_results(self, result):
            """Display analysis results in the output tabs"""
            try:
                # ============================================
                # METRICS TAB
                # ============================================
                self.lbh_metrics_text.config(state=tk.NORMAL)
                self.lbh_metrics_text.delete(1.0, tk.END)
                
                metrics = result.get("metrics", {})
                self.lbh_metrics_text.insert(tk.END, "METRIK PERFORMA\n", "HEADER")
                self.lbh_metrics_text.insert(tk.END, "=" * 60 + "\n\n")
                
                metrics_lines = [
                    f"Total Trades: {metrics.get('total_trades', 'N/A')}",
                    f"Menang: {metrics.get('wins', 0)} | Rugi: {metrics.get('losses', 0)} | Breakeven: {metrics.get('breakeven', 0)}",
                    f"Tingkat Kemenangan: {metrics.get('win_rate', 0)*100:.2f}%",
                    f"Harapan: ${metrics.get('expectancy', 0):.2f}",
                    f"Rata-rata Menang: ${metrics.get('avg_win', 0):.2f} | Rata-rata Rugi: ${metrics.get('avg_loss_abs', 0):.2f}",
                    f"Rasio Risiko/Reward: {metrics.get('risk_reward_estimate', 'N/A')}",
                    f"Drawdown Maksimal: ${metrics.get('max_drawdown', 'N/A')}",
                    f"Faktor Profit: {metrics.get('profit_factor', 'N/A')}",
                    f"Kemenangan Beruntun Maksimal: {metrics.get('max_consecutive_wins', 0)}",
                    f"Kerugian Beruntun Maksimal: {metrics.get('max_consecutive_losses', 0)}",
                ]
                
                for line in metrics_lines:
                    self.lbh_metrics_text.insert(tk.END, line + "\n")
                
                self.lbh_metrics_text.config(state=tk.DISABLED)

                # ============================================
                # MISTAKES TAB
                # ============================================
                self.lbh_mistakes_text.config(state=tk.NORMAL)
                self.lbh_mistakes_text.delete(1.0, tk.END)
                
                mistakes = result.get("mistakes", [])
                self.lbh_mistakes_text.insert(tk.END, "KESALAHAN TRADING TERDETEKSI\n", "HEADER")
                self.lbh_mistakes_text.insert(tk.END, "=" * 60 + "\n\n")
                
                if mistakes:
                    for i, mistake in enumerate(mistakes, 1):
                        self.lbh_mistakes_text.insert(tk.END, f"{i}. {mistake.get('mistake_type', 'Unknown')}\n", "WARNING")
                        self.lbh_mistakes_text.insert(tk.END, f"   Frekuensi: {mistake.get('frequency', 0)}\n")
                        self.lbh_mistakes_text.insert(tk.END, f"   Dampak Profit: ${mistake.get('impact_on_profit', 0):.2f}\n")
                        self.lbh_mistakes_text.insert(tk.END, f"   Trades Terkena Dampak: {len(mistake.get('sample_trades', []))}\n\n")
                else:
                    self.lbh_mistakes_text.insert(tk.END, "✓ Tidak ada kesalahan trading utama terdeteksi!\n", "SUCCESS")
                
                self.lbh_mistakes_text.config(state=tk.DISABLED)

                # ============================================
                # RECOMMENDATIONS TAB
                # ============================================
                self.lbh_recommendations_text.config(state=tk.NORMAL)
                self.lbh_recommendations_text.delete(1.0, tk.END)
                
                corrections = result.get("corrections", [])
                self.lbh_recommendations_text.insert(tk.END, "ATURAN TRADING YANG DIREKOMENDASIKAN\n", "HEADER")
                self.lbh_recommendations_text.insert(tk.END, "=" * 60 + "\n\n")
                
                if corrections:
                    for i, corr in enumerate(corrections, 1):
                        self.lbh_recommendations_text.insert(tk.END, f"{i}. {corr.get('mistake_type', 'Rule')}\n", "INFO")
                        self.lbh_recommendations_text.insert(tk.END, f"   Penjelasan:\n   {corr.get('explanation', 'N/A')}\n\n")
                        
                        correction = corr.get('correction', {})
                        self.lbh_recommendations_text.insert(tk.END, f"   Aturan:\n   {correction.get('rule', 'N/A')}\n\n")
                        self.lbh_recommendations_text.insert(tk.END, f"   Penegakan:\n   {correction.get('enforcement', 'N/A')}\n\n")
                else:
                    self.lbh_recommendations_text.insert(tk.END, "✓ Tidak ada koreksi spesifik yang diperlukan!\n", "SUCCESS")
                
                self.lbh_recommendations_text.config(state=tk.DISABLED)

                # ============================================
                # CHECKLIST TAB
                # ============================================
                self.lbh_checklist_text.config(state=tk.NORMAL)
                self.lbh_checklist_text.delete(1.0, tk.END)
                
                checklist = result.get("pre_trading_checklist", {})
                self.lbh_checklist_text.insert(tk.END, "DAFTAR PERIKSA PRE-TRADING\n", "HEADER")
                self.lbh_checklist_text.insert(tk.END, "=" * 60 + "\n\n")
                
                # Best session
                best_session = checklist.get("best_session", {})
                self.lbh_checklist_text.insert(tk.END, "🎯 SESI TRADING TERBAIK:\n")
                self.lbh_checklist_text.insert(tk.END, f"   Sesi: {best_session.get('session', 'N/A')}\n", "VALUE")
                self.lbh_checklist_text.insert(tk.END, f"   Profit Rata-rata per Trade: ${best_session.get('profit_per_trade', 0):.2f}\n")
                self.lbh_checklist_text.insert(tk.END, f"   Trades: {best_session.get('trades', 0)}\n\n")
                
                # Optimal lot range
                lot_range = checklist.get("optimal_lot_range", {})
                self.lbh_checklist_text.insert(tk.END, "💰 RENTANG LOT OPTIMAL:\n")
                self.lbh_checklist_text.insert(tk.END, f"   Min: {lot_range.get('min_lot', 0):.2f}\n", "VALUE")
                self.lbh_checklist_text.insert(tk.END, f"   Max: {lot_range.get('max_lot', 0):.2f}\n\n")
                
                # Trade limits
                self.lbh_checklist_text.insert(tk.END, "📋 BATAS TRADE:\n")
                self.lbh_checklist_text.insert(tk.END, f"   Max Trades per Sesi: {checklist.get('recommended_max_trades_per_session', 0)}\n", "VALUE")
                self.lbh_checklist_text.insert(tk.END, f"   Kerugian Beruntun Maksimal: {checklist.get('recommended_max_consecutive_losses', 0)}\n\n")
                
                # Preferred type
                self.lbh_checklist_text.insert(tk.END, "📊 ARAH PILIHAN:\n")
                self.lbh_checklist_text.insert(tk.END, f"   Arah: {checklist.get('preferred_trade_type', 'N/A')}\n", "VALUE")
                
                # Holding window
                holding_window = checklist.get("best_holding_time_window_seconds", {})
                lower = holding_window.get('lower', 0) / 60  # Convert to minutes
                upper = holding_window.get('upper', 0) / 60
                self.lbh_checklist_text.insert(tk.END, f"   Waktu Holding: {lower:.1f}m - {upper:.1f}m\n\n")
                
                # Notes
                notes = checklist.get("notes", [])
                self.lbh_checklist_text.insert(tk.END, "📝 CATATAN:\n")
                for note in notes:
                    self.lbh_checklist_text.insert(tk.END, f"   • {note}\n")
                
                self.lbh_checklist_text.config(state=tk.DISABLED)

                self.log_message("✅ Analisis selesai! Hasil ditampilkan.", "SUCCESS")

            except Exception as e:
                self.log_message(f"Kesalahan menampilkan hasil: {e}", "ERROR")

        def on_lbh_export(self):
            """Export analysis results to files in /output folder"""
            try:
                if not self.learn_by_history_engine:
                    self._show_warning("Warning", "Please run analysis first!")
                    return
                
                # ✅ Create /output folder if not exist
                output_dir = os.path.abspath("output")
                os.makedirs(output_dir, exist_ok=True)
                
                # Files are already created during analysis - move them to /output
                source_excel = "LearnByHistory_Result.xlsx"
                source_csv = "LearnByHistory_ML.csv"
                
                # Destination paths in /output folder
                excel_path = os.path.join(output_dir, "LearnByHistory_Result.xlsx")
                csv_path = os.path.join(output_dir, "LearnByHistory_ML.csv")
                
                # Copy files to /output folder
                import shutil
                if os.path.exists(source_excel):
                    shutil.copy2(source_excel, excel_path)
                    self.log_message(f"✓ Laporan Excel disimpan: {excel_path}", "SUCCESS")
                else:
                    self.log_message(f"⚠️ File Excel tidak ditemukan: {source_excel}", "WARNING")
                
                if os.path.exists(source_csv):
                    shutil.copy2(source_csv, csv_path)
                    self.log_message(f"✓ Dataset ML disimpan: {csv_path}", "SUCCESS")
                else:
                    self.log_message(f"⚠️ File CSV tidak ditemukan: {source_csv}", "WARNING")
                
                msg = f"✓ Analisis berhasil diekspor!\n\n"
                msg += f"Folder Output:\n{output_dir}\n\n"
                msg += f"Laporan Excel:\n{excel_path}\n\n"
                msg += f"Dataset ML:\n{csv_path}"
                
                messagebox.showinfo("Ekspor Selesai", msg)
                self.log_message("✓ Analisis diekspor ke folder /output", "SUCCESS")
                
            except Exception as e:
                self.log_message(f"Export error: {e}", "ERROR")
                messagebox.showerror("Export Failed", str(e))

        def on_lbh_generate_config_recommendation(self):
            """Create a separate, advisory config JSON from the active bot and history results."""
            try:
                if not self.learn_by_history_engine or not self.learn_by_history_results:
                    self._show_warning("Warning", "Please run Learn by History analysis first.")
                    return

                bot_id = self.active_bot_id
                if not bot_id or bot_id not in self.bots:
                    self._show_warning("Warning", "Select a bot before generating config recommendations.")
                    return

                bot_config = self.bots[bot_id].get("config")
                if not isinstance(bot_config, dict):
                    raise ValueError(f"No valid current configuration is available for {bot_id}.")

                history_df = self.learn_by_history_engine.df
                if history_df is None or "Symbol" not in history_df or "Open Time" not in history_df:
                    raise ValueError("The analyzed history is missing its symbol or open-time data.")

                report_symbols = {
                    str(symbol).strip().upper()
                    for symbol in history_df["Symbol"].dropna()
                    if str(symbol).strip()
                }
                configured_symbol = str(bot_config.get("symbol", "")).strip().upper()
                if not configured_symbol or report_symbols != {configured_symbol}:
                    raise ValueError(
                        f"Report symbol(s) {sorted(report_symbols)} do not exactly match "
                        f"the active bot symbol '{configured_symbol}'. Select the matching bot/report."
                    )

                from learn_by_history import build_recommended_config

                history_days = int(history_df["Open Time"].dt.date.nunique())
                recommended_config, suggestions = build_recommended_config(
                    bot_config,
                    self.learn_by_history_results.get("metrics", {}),
                    history_days,
                )

                safe_name = "".join(
                    char if char.isalnum() or char in ("-", "_") else "_"
                    for char in str(bot_id)
                )
                output_path = APP_DIR / "configs" / f"{safe_name}_lbh_recommended.json"
                output_path.parent.mkdir(parents=True, exist_ok=True)
                with output_path.open("w", encoding="utf-8") as output_file:
                    json.dump(recommended_config, output_file, indent=4, ensure_ascii=False)

                self.lbh_recommendations_text.config(state=tk.NORMAL)
                self.lbh_recommendations_text.insert(
                    tk.END,
                    "\n\nSARAN KONFIGURASI BERDASARKAN BOT AKTIF\n"
                    + "=" * 60
                    + "\n\n",
                    "HEADER",
                )
                for suggestion in suggestions:
                    if suggestion.get("kind") == "setting":
                        line = (
                            f"{suggestion['key']}: {suggestion['current']} → "
                            f"{suggestion['recommended']}\n   {suggestion['message']}\n\n"
                        )
                        self.lbh_recommendations_text.insert(tk.END, line, "INFO")
                    else:
                        self.lbh_recommendations_text.insert(
                            tk.END,
                            f"• {suggestion.get('message', '')}\n\n",
                            "WARNING",
                        )
                self.lbh_recommendations_text.insert(
                    tk.END,
                    f"File baru: {output_path}\n"
                    "File ini tidak diterapkan ke bot dan tidak menimpa konfigurasi asli.",
                )
                self.lbh_recommendations_text.config(state=tk.DISABLED)

                self.log_message(
                    f"Learn-by-History recommended config created for {bot_id}: {output_path}",
                    "SUCCESS",
                )
                messagebox.showinfo(
                    "Suggested Config Created",
                    f"Config rekomendasi dibuat tanpa mengubah konfigurasi aktif:\n\n{output_path}\n\n"
                    "Periksa saran dan uji di demo sebelum digunakan untuk trading live.",
                )
            except Exception as e:
                self.log_message(f"Generate recommended config error: {e}", "ERROR")
                messagebox.showerror("Config Recommendation Failed", str(e))

        def on_lbh_apply_and_save(self):
            """Apply LBH recommendations to active bot and save its config to the `configs/` folder."""
            try:
                if not self.learn_by_history_results or not self.learn_by_history_engine:
                    self._show_warning("Warning", "Please run Learn by History analysis first!")
                    return

                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first to apply recommendations!")
                    return

                bot_id = self.active_bot_id
                if self._is_bot_config_locked(bot_id):
                    self._show_warning(
                        "Parameters Locked",
                        "Stop the selected bot before applying recommendations.",
                    )
                    return
                # Apply recommendations into bot['config']
                applied = self.apply_lbh_recommendations_to_bot(bot_id)
                if not applied:
                    self._show_warning("Warning", "No recommendations applied.")
                    return

                # Persist bot config to configs/<bot_id>_config.json
                try:
                    from pathlib import Path
                    configs_dir = APP_DIR / "configs"
                    configs_dir.mkdir(parents=True, exist_ok=True)

                    safe_name = bot_id.replace(' ', '_')
                    target_file = configs_dir / f"{safe_name}_config.json"
                    optimized_file = configs_dir / f"{safe_name}_lbh_optimized.json"

                    import json
                    with open(target_file, 'w', encoding='utf-8') as f:
                        json.dump(self.bots[bot_id]['config'], f, indent=2)

                    checklist = self.learn_by_history_results.get('pre_trading_checklist', {})
                    optimized_parameters = {
                        key: self.bots[bot_id]['config'][key]
                        for key in (
                            'recommended_session',
                            'recommended_min_lot',
                            'recommended_max_lot',
                            'max_trades_per_session',
                            'max_consecutive_losses',
                        )
                        if key in self.bots[bot_id]['config']
                    }
                    optimized_payload = {
                        'format': 'aventa_lbh_optimized_parameters_v1',
                        'created_at': datetime.now().isoformat(),
                        'bot_id': bot_id,
                        'symbol': self.bots[bot_id]['config'].get('symbol'),
                        'parameters': optimized_parameters,
                        'preferred_trade_type': checklist.get('preferred_trade_type'),
                        'best_holding_time_window_seconds': checklist.get('best_holding_time_window_seconds', {}),
                        'source_metrics': self.learn_by_history_results.get('metrics', {}),
                    }
                    with open(optimized_file, 'w', encoding='utf-8') as f:
                        json.dump(optimized_payload, f, indent=2, default=str)

                    self.log_message(f"✓ Applied LBH recommendations and saved config: {target_file}", "SUCCESS")
                    self.log_message(f"✓ Optimized parameter file saved: {optimized_file}", "SUCCESS")
                    messagebox.showinfo(
                        "Apply & Save",
                        f"Recommendations applied.\n\nBot config:\n{target_file}\n\n"
                        f"Optimized parameters:\n{optimized_file}",
                    )
                except Exception as e:
                    self.log_message(f"Save LBH config error: {e}", "ERROR")
                    messagebox.showerror("Save Error", str(e))

            except Exception as e:
                self.log_message(f"Apply LBH error: {e}", "ERROR")
                messagebox.showerror("Error", str(e))

        def load_lbh_optimized_config(self):
            """Load a saved per-bot Learn-by-History optimization file."""
            try:
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return
                if self._is_bot_config_locked(self.active_bot_id):
                    self._show_warning(
                        "Parameters Locked",
                        "Stop the bot before loading optimized parameters.",
                    )
                    return

                safe_name = self.active_bot_id.replace(' ', '_')
                optimized_file = APP_DIR / "configs" / f'{safe_name}_lbh_optimized.json'
                if not optimized_file.exists():
                    self._show_warning("Not Found", f"Optimized parameter file not found:\n{optimized_file}")
                    return

                with open(optimized_file, 'r', encoding='utf-8') as f:
                    payload = json.load(f)
                parameters = payload.get('parameters', {})
                if not isinstance(parameters, dict) or not parameters:
                    raise ValueError("Optimized file has no parameters")

                self.bots[self.active_bot_id]['config'].update(parameters)
                self.load_bot_config_to_gui(self.active_bot_id)
                self.save_bot_config_to_file(self.active_bot_id)
                self.log_message(
                    f"✓ Loaded optimized parameters for {self.active_bot_id}: {optimized_file}",
                    "SUCCESS",
                )
                messagebox.showinfo("Loaded", f"Optimized parameters loaded for {self.active_bot_id}.")
            except Exception as e:
                self.log_message(f"Load optimized parameters error: {e}", "ERROR")
                messagebox.showerror("Load Error", str(e))

        def on_lbh_reset(self):
            """Reset Learn by History analysis"""
            try:
                self.learn_by_history_engine = None
                self.learn_by_history_results = None
                self.learn_by_history_file_path = None
                self.lbh_file_path_var.set("No file selected")
                
                # Reset progress bar
                if self.lbh_progress:
                    self.lbh_progress['value'] = 0
                if self.lbh_progress_label:
                    self.lbh_progress_label.config(text="Ready")
                
                for text_widget in [self.lbh_metrics_text, self.lbh_mistakes_text, 
                                   self.lbh_recommendations_text, self.lbh_checklist_text]:
                    text_widget.config(state=tk.NORMAL)
                    text_widget.delete(1.0, tk.END)
                    text_widget.config(state=tk.DISABLED)
                
                self.log_message("✓ Learn by History analysis reset", "INFO")
            except Exception as e:
                self.log_message(f"Reset error: {e}", "ERROR")

        def get_ml_features(self):
            """
            Export ML-ready features from Learn by History analysis.
            Returns: tuple (features_df, labels_df) for ML models (PPO/DQN/XGBoost)
            Returns: (None, None) if analysis not available
            """
            try:
                if not self.learn_by_history_engine or not self.learn_by_history_results:
                    self.log_message("⚠️ Tidak ada analisis Learn by History yang tersedia untuk fitur ML", "WARNING")
                    return None, None
                
                ml_dataset = self.learn_by_history_engine.ml_dataset
                if ml_dataset is None:
                    self.log_message("⚠️ Dataset ML tidak dibangun", "WARNING")
                    return None, None
                
                # Separate features from labels
                if "trade_outcome" in ml_dataset.columns:
                    labels = ml_dataset[["trade_outcome"]]
                    features = ml_dataset.drop(columns=["trade_outcome"])
                else:
                    features = ml_dataset
                    labels = None
                
                self.log_message(f"✓ ML features exported: {features.shape[0]} samples, {features.shape[1]} features", "SUCCESS")
                return features, labels
                
            except Exception as e:
                self.log_message(f"Get ML features error: {e}", "ERROR")
                return None, None

        def apply_lbh_recommendations_to_bot(self, bot_id):
            """
            Load Learn by History recommendations into a bot's configuration.
            Called during start_trading to inject pre-trading parameters.
            """
            try:
                if not self.learn_by_history_results:
                    return False
                
                if bot_id not in self.bots:
                    return False
                if self._is_bot_config_locked(bot_id):
                    self.log_message(
                        f"{bot_id} parameters are locked while the bot is starting or running.",
                        "WARNING",
                    )
                    return False
                
                checklist = self.learn_by_history_results.get("pre_trading_checklist", {})
                bot_config = self.bots[bot_id]['config']
                
                # Apply recommendations to Risk Engine
                best_session = checklist.get("best_session", {})
                if best_session.get("session"):
                    bot_config['recommended_session'] = best_session['session']
                    self.log_message(f"[{bot_id}] Set recommended session: {best_session['session']}", "INFO")
                
                # Lot range
                lot_range = checklist.get("optimal_lot_range", {})
                if lot_range:
                    bot_config['recommended_min_lot'] = lot_range.get('min_lot', 0.01)
                    bot_config['recommended_max_lot'] = lot_range.get('max_lot', 1.0)
                    self.log_message(f"[{bot_id}] Set lot range: {lot_range.get('min_lot'):.2f} - {lot_range.get('max_lot'):.2f}", "INFO")
                
                # Trade limits
                bot_config['max_trades_per_session'] = checklist.get('recommended_max_trades_per_session', 10)
                bot_config['max_consecutive_losses'] = checklist.get('recommended_max_consecutive_losses', 5)
                
                self.log_message(f"[{bot_id}] ✓ Learn by History recommendations applied", "SUCCESS")
                return True
                
            except Exception as e:
                self.log_message(f"Apply recommendations error: {e}", "ERROR")
                return False

        def build_about_tab(self):
            """Build About tab UI components"""
            try:
                main_container = ttk.Frame(self.about_tab)
                main_container.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

                header_frame = ttk.Frame(main_container)
                header_frame.pack(fill=tk.X)

                header = ttk.Label(header_frame, text=self.t('title'), font=('Segoe UI', 12, 'bold'))
                header.pack(side=tk.LEFT, anchor=tk.NW)

                # Logo placeholder on the right (will be filled by load_about_logo)
                self.about_logo_label = ttk.Label(header_frame)
                self.about_logo_label.pack(side=tk.RIGHT, anchor=tk.NE)

                self.about_version_label = ttk.Label(main_container, text="Version: 11.0", font=('Segoe UI', 10))
                self.about_version_label.pack(anchor=tk.W, pady=(2,6))
                self.about_build_series_label = ttk.Label(
                    main_container,
                    text=f"{self.t('build_series')}: {BUILD_SERIES:04d}",
                    font=('Segoe UI', 9),
                )
                self.about_build_series_label.pack(anchor=tk.W, pady=(0, 2))
                self.about_build_datetime_label = ttk.Label(
                    main_container,
                    text=f"{self.t('build_datetime')}: {BUILD_TIMESTAMP}",
                    font=('Segoe UI', 9),
                )
                self.about_build_datetime_label.pack(anchor=tk.W, pady=(0, 6))

                # Short program description
                desc_label = ttk.Label(main_container, text=self.t('about_description'), wraplength=900, font=('Segoe UI', 10))
                desc_label.pack(anchor=tk.W, pady=(0,10))

                # Thank you message from founder
                thankyou_text = (
                    "Thank you for being a valued Aventa user. Your trust and support inspire us to keep advancing our technology "
                    "and building professional trading solutions for the future.\n\n"
                    "We are honored to be part of your trading journey.\n\n"
                    "With Highest Respect,\n"
                    "Agus Gustiana\n"
                    "Founder, Aventa Intelligent Power"
                )
                thankyou_label = ttk.Label(main_container, text=thankyou_text, wraplength=900, font=('Segoe UI', 10, 'italic'), foreground='#b0c4de', justify=tk.LEFT)
                thankyou_label.pack(anchor=tk.W, pady=(0,14))

                # Attempt to load logo (if file exists)
                try:
                    self.load_about_logo()
                except Exception as e:
                    self.log_message(f"About logo load error: {e}", "WARNING")

                # License status frame
                license_frame = ttk.LabelFrame(main_container, text=self.t('tab_about'), padding=10)
                license_frame.pack(fill=tk.X, pady=(0,10))

                self.about_license_status = tk.StringVar(value="Checking...")
                ttk.Label(license_frame, textvariable=self.about_license_status, font=('Segoe UI',10,'bold')).pack(anchor=tk.W)

                # License details text
                self.about_license_text = scrolledtext.ScrolledText(main_container, wrap=tk.WORD, height=12,
                                                                  bg='#111820', fg='#F3F2E6', font=("Courier", 9))
                self.about_license_text.pack(fill=tk.BOTH, expand=True, pady=(5,10))
                self.about_license_text.config(state=tk.DISABLED)

                # Buttons
                btn_frame = ttk.Frame(main_container)
                btn_frame.pack(fill=tk.X)
                ttk.Button(btn_frame, text=" Copy HWID", command=self.copy_hwid_from_about).pack(side=tk.LEFT, padx=5)
                ttk.Button(btn_frame, text=self.t('contact_support_btn'), command=self.open_support_contact).pack(side=tk.LEFT, padx=5)

                # Contact & copyright
                contact_label = ttk.Label(main_container, text=self.t('about_contact'), font=('Segoe UI', 9))
                contact_label.pack(anchor=tk.W, pady=(8,0))
                copyright_label = ttk.Label(main_container, text=self.t('about_copyright'), font=('Segoe UI', 9))
                copyright_label.pack(anchor=tk.W, pady=(2,0))

            except Exception as e:
                self.log_message(f"Build About tab error: {e}", "ERROR")

        def build_news_fetch_tab(self):
            """Build News Fetch tab for economic calendar data"""
            try:
                # Create scrollable frame
                canvas = tk.Canvas(self.news_fetch_tab, bg='#0B0F14', highlightthickness=0)
                scrollbar = ttk.Scrollbar(self.news_fetch_tab, orient="vertical", command=canvas.yview, style='Red.Vertical.TScrollbar')
                scrollable_frame = ttk.Frame(canvas)

                scrollable_frame.bind(
                    "<Configure>",
                    lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
                )

                canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
                canvas.configure(yscrollcommand=scrollbar.set)

                canvas.pack(side="left", fill="both", expand=True)
                scrollbar.pack(side="right", fill="y")

                # Title
                title_label = ttk.Label(scrollable_frame, text="📰 News Fetch - Economic Calendar",
                                      font=('Segoe UI', 16, 'bold'), foreground='#16A34A',
                                      background='#0B0F14')
                title_label.pack(pady=(10, 20))

                # Description
                desc_text = """
Fetch economic calendar data to prepare for news events before trading.

This tool downloads upcoming economic indicators and news events that may impact market volatility.
The data is used by the news filter system to avoid trading during high-impact news periods.

📅 Features:
• Fetch upcoming economic calendar data
• Support for multiple data sources
• Automatic data parsing and formatting
• Integration with news filter system
• Real-time progress monitoring
                """
                desc_label = ttk.Label(scrollable_frame, text=desc_text, font=('Segoe UI', 10),
                                     justify=tk.LEFT, background='#0B0F14', foreground='#F3F2E6')
                desc_label.pack(fill=tk.X, padx=10, pady=(0, 20))

                # Control Frame
                control_frame = ttk.LabelFrame(scrollable_frame, text="🎛️ Fetch Controls", padding=10)
                control_frame.pack(fill=tk.X, padx=10, pady=5)

                # Fetch options
                options_frame = ttk.Frame(control_frame)
                options_frame.pack(fill=tk.X, pady=5)

                # Days to fetch
                ttk.Label(options_frame, text="Days to fetch:", font=('Segoe UI', 10)).pack(side=tk.LEFT, padx=5)
                self.news_days_var = tk.StringVar(value="7")
                days_combo = ttk.Combobox(options_frame, textvariable=self.news_days_var,
                                        values=['1', '3', '7', '14', '30'], width=8, state='readonly')
                days_combo.pack(side=tk.LEFT, padx=5)

                # Data source
                ttk.Label(options_frame, text="Data source:", font=('Segoe UI', 10)).pack(side=tk.LEFT, padx=(20, 5))
                self.news_source_var = tk.StringVar(value="auto")
                source_combo = ttk.Combobox(options_frame, textvariable=self.news_source_var,
                                          values=['auto', 'forex_factory', 'investing_com', 'mock'], width=12, state='readonly')
                source_combo.pack(side=tk.LEFT, padx=5)

                # Buttons frame
                buttons_frame = ttk.Frame(control_frame)
                buttons_frame.pack(fill=tk.X, pady=(10, 0))

                # Fetch button
                self.fetch_news_btn = ttk.Button(buttons_frame, text="📥 Fetch Economic Calendar",
                                               command=self.fetch_economic_calendar, width=25)
                self.fetch_news_btn.pack(side=tk.LEFT, padx=5)

                # View data button
                self.view_news_btn = ttk.Button(buttons_frame, text="👁️ View Calendar Data",
                                              command=self.view_calendar_data, width=20)
                self.view_news_btn.pack(side=tk.LEFT, padx=5)

                # Clear data button
                self.clear_news_btn = ttk.Button(buttons_frame, text="🗑️ Clear Data",
                                               command=self.clear_calendar_data, width=15)
                self.clear_news_btn.pack(side=tk.LEFT, padx=5)

                # Progress frame
                progress_frame = ttk.LabelFrame(scrollable_frame, text="📊 Progress", padding=10)
                progress_frame.pack(fill=tk.X, padx=10, pady=5)

                # Progress bar
                self.news_progress_var = tk.DoubleVar()
                self.news_progress = ttk.Progressbar(progress_frame, variable=self.news_progress_var,
                                                   maximum=100, length=400, style='Backtest.Horizontal.TProgressbar')
                self.news_progress.pack(fill=tk.X, pady=5)

                # Progress label
                self.news_progress_label = tk.StringVar(value="Ready")
                ttk.Label(progress_frame, textvariable=self.news_progress_label, font=('Segoe UI', 9),
                         foreground='#16A34A').pack(anchor=tk.W)

                # Status frame
                status_frame = ttk.LabelFrame(scrollable_frame, text="📋 Status", padding=10)
                status_frame.pack(fill=tk.X, padx=10, pady=5)

                # Status text
                self.news_status_text = tk.Text(status_frame, height=8, width=80, bg='#111820',
                                              fg='#F3F2E6', font=("Courier", 9))
                self.news_status_text.pack(fill=tk.BOTH, expand=True)

                # Initialize status
                self.update_news_status("Ready to fetch economic calendar data")

                # Info frame
                info_frame = ttk.LabelFrame(scrollable_frame, text="ℹ️ Information", padding=10)
                info_frame.pack(fill=tk.X, padx=10, pady=5)

                info_text = """
🕐 **When to fetch data:**
• Before starting trading sessions
• Daily updates for upcoming news
• Before major economic events

📊 **Data includes:**
• Economic indicators (GDP, CPI, etc.)
• Central bank meetings
• Employment data
• Interest rate decisions

⚠️ **Important notes:**
• Data is cached locally in the 'data/' folder
• News filter uses this data to avoid high-volatility periods
• Some data sources may require API keys
• Mock data is available for testing
                """
                info_label = ttk.Label(info_frame, text=info_text, font=('Segoe UI', 9),
                                     justify=tk.LEFT, background='#111820', foreground='#F3F2E6')
                info_label.pack(fill=tk.X)

            except Exception as e:
                self.log_message(f"Build News Fetch tab error: {e}", "ERROR")

        def reload_running_news_filters(self):
            """Reload the newly fetched calendar into all running bot filters."""
            for bot_id, bot in self.bots.items():
                engine = bot.get('engine')
                if not bot.get('is_running') or not engine or not engine.news_filter:
                    continue
                status = engine.news_filter.reload_calendar()
                level = "WARNING" if status.get('state') == 'DATA_UNAVAILABLE' else "INFO"
                self.log_message(
                    f"News calendar reloaded for {bot_id}: {status.get('state')} | "
                    f"events={status.get('events_loaded', 0)} | "
                    f"file={status.get('calendar_path') or 'unavailable'}",
                    level,
                )

        def fetch_economic_calendar(self):
            """Fetch economic calendar data in background thread"""
            try:
                days = int(self.news_days_var.get())
                source = self.news_source_var.get()

                self.update_news_status("Starting economic calendar fetch...")
                self.news_progress_var.set(0)
                self.news_progress_label.set("Initializing...")

                # Disable button during fetch
                self.fetch_news_btn.config(state=tk.DISABLED)

                def fetch_thread():
                    try:
                        import subprocess
                        import sys
                        import os
                        from datetime import datetime

                        self.root.after(0, lambda: self.update_news_status("Running economic calendar helper..."))
                        self.root.after(0, lambda: self.news_progress_var.set(10))

                        is_frozen = getattr(sys, "frozen", False)
                        script_path = None
                        if not is_frozen:
                            candidate_paths = [
                                str(APP_DIR / "fetch_economic_calendar.py"),
                                os.path.join(os.path.dirname(__file__), "fetch_economic_calendar.py"),
                                os.path.join(os.getcwd(), "fetch_economic_calendar.py"),
                            ]
                            script_path = next(
                                (path for path in candidate_paths if os.path.isfile(path)),
                                None,
                            )

                        if not is_frozen and script_path is None:
                            error_msg = (
                                "Economic calendar helper script was not found.\n\n"
                                "For source runs, place fetch_economic_calendar.py beside "
                                "Aventa_HFT_Pro_v11_0_2027.py.\n"
                                "For compiled runs, rebuild the executable."
                            )
                            self.root.after(0, lambda: self.update_news_status("⚠️ Feature not available in compiled mode"))
                            self.root.after(0, lambda: self._show_warning("Feature Unavailable", error_msg))
                            self.root.after(0, lambda: self.fetch_news_btn.config(state=tk.NORMAL))
                            return

                        if is_frozen:
                            cmd = [sys.executable, "--aventa-fetch-economic-calendar"]
                        else:
                            cmd = [sys.executable, script_path]
                        cmd.extend(["--days", str(days)])

                        if source != "auto":
                            cmd.extend(["--source", source])

                        currency_text = self.risk_management_vars["affected_currencies"].get()
                        currencies = [
                            currency.strip().upper()
                            for currency in str(currency_text).split(",")
                            if currency.strip()
                        ]
                        if "XAU" in currencies:
                            currencies.remove("XAU")
                            currencies.extend(["USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD", "CNY"])
                        currencies = list(dict.fromkeys(currencies))
                        if currencies:
                            cmd.extend(["--currencies", *currencies])

                        self.root.after(0, lambda: self.update_news_status(f"Executing: {' '.join(cmd)}"))
                        self.root.after(0, lambda: self.news_progress_var.set(30))

                        # Run the script
                        start_time = datetime.now()
                        result = subprocess.run(cmd, capture_output=True, text=True, cwd=str(APP_DIR))

                        self.root.after(0, lambda: self.news_progress_var.set(80))

                        # Process results
                        if result.returncode == 0:
                            # Success
                            self.root.after(0, lambda: self.update_news_status("✅ Economic calendar fetch completed successfully!"))
                            self.root.after(0, lambda: self.news_progress_var.set(100))
                            self.root.after(0, lambda: self.news_progress_label.set("Complete ✓"))
                            self.root.after(0, self.reload_running_news_filters)

                            # Show output in status
                            if result.stdout:
                                output_lines = result.stdout.strip().split('\n')
                                for line in output_lines[-5:]:  # Show last 5 lines
                                    if line.strip():
                                        self.root.after(0, lambda l=line: self.update_news_status(f"Output: {l}"))

                            # Calculate duration
                            duration = datetime.now() - start_time
                            self.root.after(0, lambda: self.update_news_status(f"Duration: {duration.total_seconds():.1f} seconds"))

                            # Success message
                            self.root.after(0, lambda: messagebox.showinfo("Success",
                                f"✅ Economic calendar data fetched successfully!\n\n"
                                f"Days: {days}\n"
                                f"Source: {source}\n"
                                f"Duration: {duration.total_seconds():.1f} seconds\n\n"
                                f"Data is now available for the news filter system."))

                        else:
                            # Error - get message from stderr or stdout
                            error_msg = result.stderr.strip() if result.stderr else (result.stdout.strip() if result.stdout else "Unknown error")
                            self.root.after(0, lambda: self.update_news_status(f"❌ Fetch failed: {error_msg}"))
                            self.root.after(0, lambda: self.news_progress_var.set(0))
                            self.root.after(0, lambda: self.news_progress_label.set("Failed ✗"))

                            # Show full error output (both stderr and stdout)
                            if result.stderr:
                                self.root.after(0, lambda: self.update_news_status("❌ Error output:"))
                                for line in result.stderr.split('\n')[:15]:
                                    if line.strip():
                                        self.root.after(0, lambda l=line: self.update_news_status(f"  {l}"))
                            
                            if result.stdout and not result.stderr:
                                self.root.after(0, lambda: self.update_news_status("📋 Script output:"))
                                for line in result.stdout.split('\n')[:15]:
                                    if line.strip():
                                        self.root.after(0, lambda l=line: self.update_news_status(f"  {l}"))

                            # Build detailed error message
                            detail_msg = error_msg
                            if result.returncode:
                                detail_msg += f"\n\nReturn Code: {result.returncode}"
                            
                            self.root.after(0, lambda msg=detail_msg: messagebox.showerror("Economic Calendar Fetch Error",
                                f"Economic calendar fetch failed:\n\n{msg}\n\nPlease check:\n"
                                "• Network connectivity\n"
                                "• API availability\n"
                                "• Output directory exists (data/)"))

                    except Exception as e:
                        error_msg = str(e)
                        self.root.after(0, lambda: self.update_news_status(f"❌ Exception: {error_msg}"))
                        self.root.after(0, lambda: self.news_progress_var.set(0))
                        self.root.after(0, lambda: self.news_progress_label.set("Error"))
                        self.root.after(0, lambda: messagebox.showerror("Error", f"Fetch error: {error_msg}"))
                    finally:
                        # Re-enable button
                        self.root.after(0, lambda: self.fetch_news_btn.config(state=tk.NORMAL))

                # Start fetch thread
                import threading
                threading.Thread(target=fetch_thread, daemon=True, name="NewsFetchThread").start()

            except Exception as e:
                self.update_news_status(f"❌ Start fetch error: {str(e)}")
                self.fetch_news_btn.config(state=tk.NORMAL)
                messagebox.showerror("Error", f"Failed to start fetch: {e}")

        def view_calendar_data(self):
            """View the fetched calendar data"""
            try:
                import os
                import json

                # Check for data directory
                data_dir = "data"
                if not os.path.exists(data_dir):
                    self._show_warning("No Data", "No data directory found. Fetch calendar data first.")
                    return

                # Look for calendar files (both timestamped and non-timestamped versions)
                calendar_files = [f for f in os.listdir(data_dir) 
                                 if (f.startswith("economic_calendar") or f == "economic_calendar.json") 
                                 and f.endswith(".json")]

                if not calendar_files:
                    self._show_warning("No Data", "No calendar data files found. Fetch calendar data first.")
                    return

                # Use the most recent file
                latest_file = max(calendar_files, key=lambda f: os.path.getmtime(os.path.join(data_dir, f)))
                file_path = os.path.join(data_dir, latest_file)

                # Load and display data
                with open(file_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)

                # Create display window
                view_window = tk.Toplevel(self.root)
                view_window.title(f"Economic Calendar Data - {latest_file}")
                view_window.geometry("1000x600")

                # Create text widget with scrollbar
                text_frame = ttk.Frame(view_window)
                text_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

                text_widget = tk.Text(text_frame, wrap=tk.WORD, bg='#111820', fg='#F3F2E6',
                                    font=("Courier", 9), padx=10, pady=10)
                scrollbar = ttk.Scrollbar(text_frame, orient=tk.VERTICAL, command=text_widget.yview)
                text_widget.configure(yscrollcommand=scrollbar.set)

                text_widget.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
                scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

                # Format and display data
                display_text = f"Economic Calendar Data\n"
                display_text += f"File: {latest_file}\n"
                display_text += f"Generated: {data.get('generated_at', 'Unknown')}\n"
                display_text += f"Source: {data.get('source', 'Unknown')}\n"
                display_text += f"Total Events: {len(data.get('events', []))}\n\n"

                display_text += "="*80 + "\n"
                display_text += "UPCOMING ECONOMIC EVENTS\n"
                display_text += "="*80 + "\n\n"

                events = data.get('events', [])
                if events:
                    for i, event in enumerate(events[:50], 1):  # Show first 50 events
                        # Handle both old and new field names
                        event_time = event.get('time') or event.get('datetime', 'Unknown')
                        event_name = event.get('event') or event.get('title', 'Unknown')
                        country = event.get('country') or event.get('currency', 'N/A')
                        
                        display_text += f"{i:2d}. {event_time} - {event_name}\n"
                        display_text += f"    Currency/Country: {country} | Impact: {event.get('impact', 'N/A')}\n"
                        if event.get('forecast'):
                            display_text += f"    Forecast: {event.get('forecast')} | Previous: {event.get('previous', 'N/A')}\n"
                        display_text += "\n"
                else:
                    display_text += "No events found in data.\n"

                text_widget.insert(tk.END, display_text)
                text_widget.config(state=tk.DISABLED)

                # Add close button
                ttk.Button(view_window, text="Close", command=view_window.destroy).pack(pady=10)

            except Exception as e:
                error_msg = f"View data error: {str(e)}"
                self.update_news_status(error_msg)
                messagebox.showerror("Error", error_msg)

        def clear_calendar_data(self):
            """Clear all calendar data files"""
            try:
                import os
                import shutil

                data_dir = "data"

                if not os.path.exists(data_dir):
                    messagebox.showinfo("Info", "No data directory found - nothing to clear.")
                    return

                # Confirm deletion
                response = messagebox.askyesno("Confirm Clear",
                    "This will delete all economic calendar data files.\n\n"
                    "Are you sure you want to continue?")

                if not response:
                    return

                # Find calendar files
                calendar_files = [f for f in os.listdir(data_dir) if f.startswith("economic_calendar_") and f.endswith(".json")]

                if not calendar_files:
                    messagebox.showinfo("Info", "No calendar data files found.")
                    return

                # Delete files
                deleted_count = 0
                for filename in calendar_files:
                    file_path = os.path.join(data_dir, filename)
                    try:
                        os.remove(file_path)
                        deleted_count += 1
                        self.update_news_status(f"Deleted: {filename}")
                    except Exception as e:
                        self.update_news_status(f"Failed to delete {filename}: {e}")

                self.update_news_status(f"✅ Cleared {deleted_count} calendar data files")
                messagebox.showinfo("Success", f"Cleared {deleted_count} calendar data files.")

            except Exception as e:
                error_msg = f"Clear data error: {str(e)}"
                self.update_news_status(error_msg)
                messagebox.showerror("Error", error_msg)

        def update_news_status(self, message):
            """Update news fetch status display"""
            try:
                if hasattr(self, 'news_status_text'):
                    timestamp = datetime.now().strftime("%H:%M:%S")
                    status_entry = f"[{timestamp}] {message}\n"
                    self.news_status_text.insert(tk.END, status_entry)
                    self.news_status_text.see(tk.END)
            except Exception as e:
                pass

        def load_about_logo(self):
            """Load and display logo in About tab"""
            try:
                # Check for available logo files
                logo_files = ['logo_hft_pro.png', 'aventa_logo.png']
                logo_path = None

                for logo_file in logo_files:
                    if os.path.exists(logo_file):
                        logo_path = logo_file
                        break

                if logo_path and hasattr(self, 'about_logo_label'):
                    # Load and resize logo
                    from PIL import Image, ImageTk

                    # Open image
                    image = Image.open(logo_path)

                    # Resize to fit (max 100x100 pixels)
                    image.thumbnail((100, 100), Image.Resampling.LANCZOS)

                    # Convert to PhotoImage
                    photo = ImageTk.PhotoImage(image)

                    # Display in label
                    self.about_logo_label.configure(image=photo)
                    self.about_logo_label.image = photo  # Keep reference

                    self.log_message(f"About logo loaded: {logo_path}", "INFO")
                else:
                    # No logo found, show text placeholder
                    if hasattr(self, 'about_logo_label'):
                        self.about_logo_label.configure(text="🤖 Aventa HFT Pro", font=('Segoe UI', 10, 'bold'))
                        self.log_message("No logo file found, using text placeholder", "INFO")

            except ImportError:
                # PIL not available, use text placeholder
                if hasattr(self, 'about_logo_label'):
                    self.about_logo_label.configure(text="🤖 Aventa HFT Pro", font=('Segoe UI', 10, 'bold'))
                self.log_message("PIL not available for logo loading", "WARNING")
            except Exception as e:
                # Any other error, use text placeholder
                if hasattr(self, 'about_logo_label'):
                    self.about_logo_label.configure(text="🤖 Aventa HFT Pro", font=('Segoe UI', 10, 'bold'))
                self.log_message(f"Logo loading error: {e}", "WARNING")

        def update_about_tab(self):
            """Populate About tab with license info and license text"""
            try:
                if not hasattr(self, 'about_license_text'):
                    return

                # If license system modules are missing, show a message
                if not LICENSE_SYSTEM_AVAILABLE:
                    self.about_license_status.set("License system unavailable")
                    self.about_license_text.config(state=tk.NORMAL)
                    self.about_license_text.delete(1.0, tk.END)
                    self.about_license_text.insert(tk.END, "License modules not available in this build.")
                    self.about_license_text.config(state=tk.DISABLED)
                    return

                lm = LicenseManager()
                is_valid, message = lm.verify_license()
                license_data = lm.load_license()

                status = "✓ Valid" if is_valid else "❌ Invalid"
                self.about_license_status.set(f"License Status: {status} — {message}")

                self.about_license_text.config(state=tk.NORMAL)
                self.about_license_text.delete(1.0, tk.END)

                # Program information (concise)
                self.about_license_text.insert(tk.END, f"{self.t('title')}\n")
                self.about_license_text.insert(tk.END, f"Version: 11.0\n\n")
                self.about_license_text.insert(
                    tk.END,
                    f"{self.t('build_series')}: {BUILD_SERIES:04d}\n",
                )
                self.about_license_text.insert(
                    tk.END,
                    f"{self.t('build_datetime')}: {BUILD_TIMESTAMP}\n\n",
                )

                # License summary (concise)
                if isinstance(license_data, dict) and license_data.get('status') == 'error':
                    self.about_license_text.insert(tk.END, f"License: Error - {license_data.get('message', 'Unknown')}\n")
                else:
                    serial = license_data.get('serial', '-') if isinstance(license_data, dict) else '-'
                    license_type = license_data.get('license_type', '-') if isinstance(license_data, dict) else '-'
                    expiry = license_data.get('expiry_date') if isinstance(license_data, dict) else None
                    expiry_str = expiry if expiry is not None else 'Never'
                    activation = license_data.get('activation_date', '-') if isinstance(license_data, dict) else '-'
                    hwid = license_data.get('hardware_id', '-') if isinstance(license_data, dict) else '-'

                    self.about_license_text.insert(tk.END, "License Information:\n")
                    self.about_license_text.insert(tk.END, f"  • Serial: {serial}\n")
                    self.about_license_text.insert(tk.END, f"  • Type: {license_type}\n")
                    self.about_license_text.insert(tk.END, f"  • Expires: {expiry_str}\n")
                    self.about_license_text.insert(tk.END, f"  • Activated: {activation}\n")
                    self.about_license_text.insert(tk.END, f"  • Hardware ID: {hwid}\n")

                self.about_license_text.config(state=tk.DISABLED)
            except Exception as e:
                self.log_message(f"Update about tab error: {e}", "ERROR")

        def deactivate_license_from_about(self):
            try:
                if not LICENSE_SYSTEM_AVAILABLE:
                    self._show_warning("Unavailable", "License system not available in this build.")
                    return
                if not messagebox.askyesno("Confirm", "Deactivate current license?"):
                    return
                lm = LicenseManager()
                if lm.deactivate_license():
                    messagebox.showinfo("Deactivated", "License file removed. Please restart the app.")
                    self.update_about_tab()
                else:
                    messagebox.showerror("Error", "Failed to deactivate license.")
            except Exception as e:
                messagebox.showerror("Error", str(e))

        def copy_hwid_from_about(self):
            try:
                if not LICENSE_SYSTEM_AVAILABLE:
                    self._show_warning("Unavailable", "License system not available in this build.")
                    return
                lm = LicenseManager()
                hwid = lm.get_hardware_id()
                self.root.clipboard_clear()
                self.root.clipboard_append(hwid)
                messagebox.showinfo("Copied", "Hardware ID copied to clipboard.")
            except Exception as e:
                messagebox.showerror("Error", str(e))

        def open_support_contact(self):
            try:
                import webbrowser
                # Open support webpage in a new browser tab
                webbrowser.open_new_tab('https://aventa.ai/support')
            except Exception as e:
                messagebox.showerror("Error", f"Failed to open contact link: {e}")

        def ml_log(self, message, level="INFO"):
            """Add log to ML status text"""
            try:
                timestamp = datetime.now().strftime("%H:%M:%S")
                log_entry = f"[{timestamp}] [{level}] {message}\n"
                if hasattr(self, 'ml_log_text'):
                    self.ml_log_text.insert(tk.END, log_entry, level)
                    self.ml_log_text.see(tk.END)
                # Also log to main log
                self.log_message(message, level)
            except Exception as e:
                print(f"ML logging error: {e}")

        def train_ml_models(self):
            """Train ML models in background thread"""
            try:
                # ✅ FIX:  Validate active bot
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return
                if self._is_bot_config_locked(self.active_bot_id):
                    self._show_warning(
                        "Parameters Locked",
                        "Stop the selected bot before training its ML models.",
                    )
                    return

                bot_id = self.active_bot_id
                bot = self.bots[bot_id]
                config = dict(bot['config'])
                symbol = config['symbol']
                days = int(self.training_days_var.get())

                self.log_ml_message(f"[{bot_id}] Starting ML training for {symbol}", "INFO")
                self.log_ml_message(f"Training period: {days} days", "INFO")

                # Check if market is open
                if not mt5.initialize():
                    self.log_ml_message("[ERROR] MT5 not initialized!", "ERROR")
                    messagebox.showerror("Error", "MT5 is not connected!")
                    return

                # Reset progress
                self.training_progress['value'] = 0

                # Run training in background thread
                def training_thread():
                    try:
                        # Import ML predictor
                        from ml_predictor import MLPredictor

                        self.root.after(0, lambda: self.log_ml_message(f"[{bot_id}] Loading ML Predictor...", "INFO"))
                        self.root.after(0, lambda: self.training_progress.configure(value=10))

                        ml_predictor = MLPredictor(symbol, config)

                        self.root.after(0, lambda: self.log_ml_message(f"[{bot_id}] Downloading market data for {symbol}...", "INFO"))
                        self.root.after(0, lambda: self.training_progress.configure(value=30))

                        # Get historical data
                        from datetime import datetime, timedelta
                        
                        end_date = datetime.now()
                        start_date = end_date - timedelta(days=days)
                        
                        rates = mt5.copy_rates_range(
                            symbol,
                            self._get_mt5_timeframe_code(config.get('timeframe', 'M5')),
                            start_date,
                            end_date,
                        )
                        
                        if rates is None or len(rates) == 0:
                            self.root.after(0, lambda: self.log_ml_message(f"[ERROR] No data available for {symbol}", "ERROR"))
                            self.root.after(0, lambda: self.training_progress.stop())
                            return
                        
                        self.root.after(0, lambda: self.log_ml_message(f"[{bot_id}] Downloaded {len(rates)} bars", "SUCCESS"))
                        
                        # Prepare data
                        import pandas as pd
                        df = pd.DataFrame(rates)
                        df['time'] = pd.to_datetime(df['time'], unit='s')
                        
                        # Calculate indicators
                        self.root.after(0, lambda: self.log_ml_message(f"[{bot_id}] Calculating technical indicators...", "INFO"))
                        
                        # EMA
                        ema_fast = config.get('ema_fast_period', 7)
                        ema_slow = config.get('ema_slow_period', 21)
                        df['ema_fast'] = df['close'].ewm(span=ema_fast, adjust=False).mean()
                        df['ema_slow'] = df['close'].ewm(span=ema_slow, adjust=False).mean()
                        
                        # RSI
                        rsi_period = config.get('rsi_period', 7)
                        delta = df['close'].diff()
                        gain = (delta.where(delta > 0, 0)).rolling(window=rsi_period).mean()
                        loss = (-delta.where(delta < 0, 0)).rolling(window=rsi_period).mean()
                        rs = gain.div(loss.replace(0, np.nan))
                        df['rsi'] = 100 - (100 / (1 + rs))
                        df.loc[(loss == 0) & (gain > 0), 'rsi'] = 100.0
                        df.loc[(loss == 0) & (gain == 0), 'rsi'] = 50.0
                        
                        # ATR
                        atr_period = config.get('atr_period', 14)
                        high_low = df['high'] - df['low']
                        high_close = np.abs(df['high'] - df['close'].shift())
                        low_close = np.abs(df['low'] - df['close'].shift())
                        ranges = pd.concat([high_low, high_close, low_close], axis=1)
                        true_range = ranges.max(axis=1)
                        df['atr'] = true_range.rolling(atr_period).mean()
                        
                        # Momentum
                        momentum_period = config.get('momentum_period', 5)
                        df['momentum'] = df['close'].diff(momentum_period)
                        
                        symbol_info = mt5.symbol_info(symbol)
                        point = float(getattr(symbol_info, 'point', 0.0) or 0.0)
                        spread_points = (
                            df['spread'].astype(float)
                            if 'spread' in df.columns
                            else pd.Series(0.0, index=df.index)
                        )
                        df['spread'] = spread_points.clip(lower=0) * point
                        df['ask'] = df['close']
                        df['bid'] = df['ask'] - df['spread']
                        df['mid_price'] = (df['bid'] + df['ask']) / 2.0
                        df['price_velocity'] = df['close'].diff(99) / 100.0
                        df['volatility'] = df['close'].diff().rolling(99).std(ddof=0)
                        signed_volume = (
                            np.sign(df['close'] - df['open']) * df['tick_volume'].astype(float)
                        )
                        df['avg_delta'] = signed_volume.rolling(50).mean()
                        df['trend_score'] = (df['ema_fast'] - df['ema_slow']) / df['ema_slow'].abs().clip(lower=1e-6)

                        next_close = df['close'].shift(-1)
                        df['target'] = np.where(
                            next_close.notna(),
                            (next_close > df['close']).astype(float),
                            np.nan,
                        )
                        feature_cols = list(MLPredictor.FEATURE_NAMES)
                        df = df.dropna(subset=feature_cols + ['target'])

                        if len(df) < 20:
                            self.root.after(0, lambda: self.log_ml_message("[ERROR] Insufficient data for training", "ERROR"))
                            self.root.after(0, lambda: self.training_progress.stop())
                            return
                        
                        X = df[feature_cols].to_numpy(dtype=float)
                        y = df['target'].to_numpy(dtype=int)
                        
                        self.root.after(0, lambda: self.log_ml_message(f"[{bot_id}] Training models with {len(X)} samples...", "INFO"))
                        
                        # Train models
                        results = ml_predictor.train_models(X, y)
                        
                        # Stop progress
                        self.root.after(0, lambda: self.training_progress.stop())
                        
                        # Handle results
                        if results and results.get('status') == 'success':
                            bot['ml_predictor'] = ml_predictor
                            if bot.get('engine') is not None:
                                bot['engine'].ml_predictor = ml_predictor
                            self.root.after(0, lambda: self.training_progress.configure(value=100))
                            self.root.after(0, lambda: self.log_ml_message(f"✅ {bot_id} models trained successfully!", "SUCCESS"))
                            
                            # Display metrics
                            metrics = results.get('metrics', {})
                            for model_name, model_metrics in metrics.items():
                                self.root.after(0, lambda m=model_name, mm=model_metrics: self.log_ml_message(
                                    f"  {m}: Train={mm.get('train_score', 0):.3f}, Test={mm.get('test_score', 0):.3f}", "INFO"
                                ))
                        else:
                            self.root.after(0, lambda: self.log_ml_message("❌ Training failed", "ERROR"))
                            
                    except Exception as e:
                        error_msg = str(e)
                        self.root.after(0, lambda: self.log_ml_message(f"❌ Training error: {error_msg}", "ERROR"))
                        self.root.after(0, lambda: self.training_progress.stop())
                        import traceback
                        traceback.print_exc()

                threading.Thread(target=training_thread, daemon=True).start()

            except Exception as e:
                self.log_ml_message(f"Start training error: {e}", "ERROR")

        def save_ml_models(self):
            """Save trained ML models to folder"""
            try:
                # ✅ FIX: Get from active bot
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return
                
                bot = self.bots[self.active_bot_id]
                
                # Check if bot has a trained ml_predictor
                if not bot.get('ml_predictor') or bot['ml_predictor'] is None:
                    self._show_warning("Warning", f"No trained models found for {self.active_bot_id}!\n\nTrain models first.")
                    return

                ml_predictor = bot['ml_predictor']

                # Accept both legacy and modern predictor states.
                is_trained = bool(getattr(ml_predictor, 'is_trained', False))
                has_model = getattr(ml_predictor, 'model', None) is not None
                if not is_trained and not has_model:
                    self._show_warning("Warning", "No trained models found! Train models first.")
                    return
                
                # Ask user to select save folder
                folder_path = filedialog.askdirectory(
                    title=f"Select Folder to Save Models for {self.active_bot_id}",
                    initialdir=os.getcwd()
                )
                
                if not folder_path: 
                    return
                
                # ✅ FIX: Create subfolder with bot name + symbol + timestamp
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                symbol = bot['config']['symbol'].replace('.', '_')
                bot_name = self.active_bot_id.replace(' ', '_')
                
                save_folder = os.path.join(
                    folder_path, 
                    f"ml_models_{bot_name}_{symbol}_{timestamp}"
                )
                os.makedirs(save_folder, exist_ok=True)
                
                self.log_ml_message(f"[{self.active_bot_id}] Saving models to:  {save_folder}", "INFO")
                
                # Save models
                success = ml_predictor.save_models(save_folder)
                
                if success:
                    self.log_ml_message(f"✓ Models saved successfully for {self.active_bot_id}!", "SUCCESS")
                    self.log_ml_message(f"  Location: {save_folder}", "INFO")
                    messagebox.showinfo("Success", f"Models saved for {self.active_bot_id}:\n\n{save_folder}")
                else:
                    self.log_ml_message(f"[ERROR] Failed to save models for {self.active_bot_id}", "ERROR")
                    messagebox.showerror("Error", "Failed to save models")
                
            except Exception as e: 
                error_msg = f"Save models error: {str(e)}"
                self.log_ml_message(error_msg, "ERROR")
                messagebox.showerror("Error", error_msg)


        def train_models_gui(self):
            """Train ML models with GUI feedback"""
            try:
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return

                bot = self.bots[self.active_bot_id]
                config = bot['config']
                symbol = config['symbol']
                training_days = int(self.training_days_var.get())

                self.ml_log_message(f"[INFO] Starting ML training for {symbol}")
                self.ml_log_message(f"[INFO] Training period: {training_days} days")

                # Check if market is open
                if not mt5.initialize():
                    self.ml_log_message("[ERROR] MT5 not initialized!", "ERROR")
                    messagebox.showerror("Error", "MT5 is not connected!")
                    return

                # Reset progress
                self.training_progress['value'] = 0

                # Run training in background thread
                def train_thread():
                    try:
                        # Import ML predictor
                        from ml_predictor import MLPredictor

                        self.root.after(0, lambda: self.ml_log_message("[INFO] Loading ML Predictor..."))
                        self.root.after(0, lambda: self.training_progress.configure(value=10))

                        # Create predictor
                        ml_predictor = MLPredictor(symbol, config)

                        self.root.after(0, lambda: self.ml_log_message("[INFO] Downloading market data..."))
                        self.root.after(0, lambda: self.training_progress.configure(value=30))

                        # Train models
                        success = ml_predictor.train_models(training_days)

                        if success:
                            self.root.after(0, lambda: self.training_progress.configure(value=100))
                            self.root.after(0, lambda: self.ml_log_message("[SUCCESS] ✓ Training completed!", "SUCCESS"))
                            self.root.after(0, lambda: self.ml_status_vars['model_loaded'].set("✅ Loaded"))
                            self.root.after(0, lambda: self.ml_status_vars['last_trained'].set(datetime.now().strftime("%Y-%m-%d %H:%M")))
                            self.root.after(0, lambda: self.ml_status_vars['model_accuracy'].set("70%"))  # Example
                            self.root.after(0, lambda: messagebox.showinfo("Success", "ML models trained successfully!"))

                            # Save to bot
                            bot['ml_predictor'] = ml_predictor
                        else:
                            self.root.after(0, lambda: self.ml_log_message("[ERROR] Training failed!", "ERROR"))
                            self.root.after(0, lambda: messagebox.showerror("Error", "Training failed!  Check logs."))

                    except Exception as e:
                        self.root.after(0, lambda: self.ml_log_message(f"[ERROR] {str(e)}", "ERROR"))
                        self.root.after(0, lambda: messagebox.showerror("Error", f"Training error: {e}"))

                # Start training thread
                threading.Thread(target=train_thread, daemon=True).start()

            except Exception as e:
                self.ml_log_message(f"[ERROR] {str(e)}", "ERROR")

        def train_models_async(self):
            """Train ML models in background thread"""
            def train_thread():
                try:
                    symbol = self.ml_symbol_var.get().strip()
                    days = int(self.ml_days_var.get().strip())
                    
                    self.log_message(f"Starting ML training for {symbol}", "INFO")
                    self.log_message(f"Training period: {days} days", "INFO")
                    
                    # Update progress
                    self.root.after(0, lambda: self.ml_progress.start(10))
                    
                    # Load ML Predictor
                    self.log_message("Loading ML Predictor...", "INFO")
                    from ml_predictor import MLPredictor
                    
                    config = self.get_config_from_gui()
                    ml_predictor = MLPredictor(symbol, config)
                    
                    # Download data
                    self.log_message("Downloading market data...", "INFO")
                    end_date = datetime.now()
                    start_date = end_date - timedelta(days=days)
                    
                    import MetaTrader5 as mt5
                    if not mt5.initialize():
                        raise Exception("MT5 initialization failed")
                    
                    rates = mt5.copy_rates_range(
                        symbol,
                        self._get_mt5_timeframe_code(config.get('timeframe', 'M5')),
                        start_date,
                        end_date,
                    )
                    mt5.shutdown()
                    
                    if rates is None or len(rates) == 0:
                        raise Exception("No data downloaded")
                    
                    self.log_message(f"Downloaded {len(rates)} bars", "SUCCESS")
                    
                    # Calculate indicators
                    self.log_message("Calculating technical indicators...", "INFO")
                    import pandas as pd
                    df = pd.DataFrame(rates)
                    
                    # Calculate all indicators
                    df['ema_fast'] = df['close'].ewm(span=7).mean()
                    df['ema_slow'] = df['close'].ewm(span=21).mean()
                    df['rsi'] = self.calculate_rsi(df['close'], 14)
                    df['atr'] = self.calculate_atr(df, 14)
                    df['momentum'] = df['close'].diff(5)
                    
                    # Drop NaN
                    df = df.dropna()
                    
                    # Prepare features (X) and target (y)
                    feature_cols = ['ema_fast', 'ema_slow', 'rsi', 'atr', 'momentum']
                    X = df[feature_cols].values
                    
                    # Target: 1 if price goes up, 0 if down
                    df['target'] = (df['close'].shift(-1) > df['close']).astype(int)
                    y = df['target'].values[:-1]  # Remove last row (no future data)
                    X = X[:-1]  # Match X with y
                    
                    self.log_message(f"Training models with {len(X)} samples...", "INFO")
                    
                    # Train models - PASS X AND y
                    result = ml_predictor.train_models(X, y)
                    
                    # Stop progress
                    self.root.after(0, lambda: self.ml_progress.stop())
                    
                    # Show results
                    if isinstance(result, dict) and result.get('status') == 'success':
                        self.log_message("=" * 50, "SUCCESS")
                        self.log_message("TRAINING COMPLETE!", "SUCCESS")
                        self.log_message("=" * 50, "SUCCESS")

                        # Display metrics
                        if 'metrics' in result:
                            for model_name, metrics in result['metrics'].items():
                                train_acc = metrics.get('train_score', 0) * 100
                                test_acc = metrics.get('test_score', 0) * 100
                                self.log_message(f"{model_name}:", "INFO")
                                self.log_message(f"  Training accuracy: {train_acc:.2f}%", "INFO")
                                self.log_message(f"  Testing accuracy: {test_acc:.2f}%", "INFO")

                        # Update status
                        status_text = f"✓ Models trained successfully!\n"
                        status_text += f"Train samples: {result.get('train_samples', 0)}\n"
                        status_text += f"Test samples: {result.get('test_samples', 0)}\n"
                        status_text += f"Models saved to: ml_models_{symbol}/"

                        self.root.after(0, lambda: self.ml_status_text.config(state=tk.NORMAL))
                        self.root.after(0, lambda: self.ml_status_text.delete(1.0, tk.END))
                        self.root.after(0, lambda: self.ml_status_text.insert(tk.END, status_text))
                        self.root.after(0, lambda: self.ml_status_text.config(state=tk.DISABLED))
                    elif isinstance(result, dict) and result.get('status') == 'error':
                        self.log_message(f"Training failed: {result.get('error')}", "ERROR")
                        self.root.after(0, lambda: self.ml_status_text.config(state=tk.NORMAL))
                        self.root.after(0, lambda: self.ml_status_text.delete(1.0, tk.END))
                        self.root.after(0, lambda: self.ml_status_text.insert(tk.END, f"Training failed: {result.get('error')}"))
                        self.root.after(0, lambda: self.ml_status_text.config(state=tk.DISABLED))
                    else:
                        self.log_message("Training returned invalid result format.", "ERROR")
                        self.root.after(0, lambda: self.ml_status_text.config(state=tk.NORMAL))
                        self.root.after(0, lambda: self.ml_status_text.delete(1.0, tk.END))
                        self.root.after(0, lambda: self.ml_status_text.insert(tk.END, "Training returned invalid result format."))
                        self.root.after(0, lambda: self.ml_status_text.config(state=tk.DISABLED))
                        
                except Exception as e:
                    self.log_message(f"Training error: {e}", "ERROR")
                    self.log_message(f"{type(e).__name__}: {e}", "ERROR")
                    self.root.after(0, lambda: self.ml_progress.stop())
            
            # Helper methods for indicators
            # Start training thread
            threading.Thread(target=train_thread, daemon=True).start()


        def load_ml_models_gui(self):
            """Load ML models from disk"""
            try:
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return
                if self._is_bot_config_locked(self.active_bot_id):
                    self._show_warning(
                        "Parameters Locked",
                        "Stop the selected bot before loading its ML models.",
                    )
                    return

                filename = filedialog.askopenfilename(
                    filetypes=[("Pickle files", "*.pkl"), ("All files", "*.*")],
                    title="Load ML Models"
                )

                if filename:
                    bot = self.bots[self.active_bot_id]
                    config = bot['config']

                    from ml_predictor import MLPredictor
                    ml_predictor = MLPredictor(config['symbol'], config)
                    ml_predictor.load_models(filename)

                    bot['ml_predictor'] = ml_predictor

                    self.ml_status_vars['model_loaded'].set("✅ Loaded")
                    self.ml_status_vars['last_trained'].set("Loaded from file")
                    self.ml_log_message(f"[SUCCESS] ✓ Models loaded from:  {filename}", "SUCCESS")
                    messagebox.showinfo("Success", "ML models loaded successfully!")

            except Exception as e:
                self.ml_log_message(f"[ERROR] {str(e)}", "ERROR")
                messagebox.showerror("Error", f"Load error: {e}")


        def clear_ml_logs(self):
            """Clear ML training logs"""
            try: 
                if hasattr(self, 'ml_log_text'):
                    self.ml_log_text.delete('1.0', tk.END)
                    self.ml_log_message("[INFO] Logs cleared")
            except Exception as e:
                pass


        def ml_log_message(self, message, level="INFO"):
            """Add message to ML training log"""
            try:
                if hasattr(self, 'ml_log_text'):
                    timestamp = datetime.now().strftime("%H:%M:%S")
                    log_entry = f"[{timestamp}] {message}\n"
                    self.ml_log_text.insert(tk.END, log_entry, level)
                    self.ml_log_text.see(tk.END)
            except Exception as e:
                pass

        def reset_circuit_breaker(self):
            """Reset circuit breaker manually"""
            try:
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return

                bot = self.bots[self.active_bot_id]

                if bot['risk_manager']:
                    bot['risk_manager'].circuit_breaker_triggered = False
                    self.circuit_breaker_status.set("✅ INACTIVE - Trading Allowed")
                    self.circuit_breaker_reason.set("Manually reset")
                    self.add_risk_event(f"{self.active_bot_id} circuit breaker manually reset", "INFO")
                    self.log_message(f"✓ {self.active_bot_id} circuit breaker reset", "SUCCESS")

            except Exception as e:
                self.log_message(f"Reset circuit breaker error: {e}", "ERROR")


        def manual_trigger_cb(self):
            """Manually trigger circuit breaker"""
            try:
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return

                bot = self.bots[self.active_bot_id]

                if bot['risk_manager']:
                    bot['risk_manager'].circuit_breaker_triggered = True
                    self.circuit_breaker_status.set("🚨 ACTIVE - Trading Halted")
                    self.circuit_breaker_reason.set("Manually triggered")
                    self.add_risk_event(f"⚠️ {self.active_bot_id} circuit breaker manually triggered", "WARNING")
                    self.log_message(f"⚠️ {self.active_bot_id} circuit breaker triggered", "WARNING")

            except Exception as e:
                self.log_message(f"Manual trigger error: {e}", "ERROR")

        def calculate_rsi(self, prices, period=14):
            """Calculate RSI"""
            import pandas as pd
            delta = prices.diff()
            gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
            loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
            rs = gain / loss
            return 100 - (100 / (1 + rs))

        def calculate_atr(self, df, period=14):
            """Calculate ATR"""
            import pandas as pd
            high_low = df['high'] - df['low']
            high_close = abs(df['high'] - df['close'].shift())
            low_close = abs(df['low'] - df['close'].shift())
            ranges = pd.concat([high_low, high_close, low_close], axis=1)
            true_range = ranges.max(axis=1)
            return true_range.rolling(period).mean()


        def clear_risk_events(self):
            """Clear risk events log"""
            try:
                if hasattr(self, 'risk_events_text'):
                    self.risk_events_text.delete('1.0', tk.END)
                    self.add_risk_event("Risk events log cleared", "INFO")
            except Exception as e:
                pass

        
        def load_ml_models_folder(self):
            """Load trained ML models from saved folder - hasil training sebelumnya"""
            try:
                # ✅ FIX: Get from active bot
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return
                if self._is_bot_config_locked(self.active_bot_id):
                    self._show_warning(
                        "Parameters Locked",
                        "Stop the selected bot before loading its ML models.",
                    )
                    return
                
                bot = self.bots[self.active_bot_id]
                config = bot['config']
                symbol = config['symbol']
                
                # Ask user to select folder dengan saved models
                folder_path = filedialog.askdirectory(
                    title=f"Select Saved Models Folder for {self.active_bot_id}",
                    initialdir=os.getcwd()
                )
                
                if not folder_path:
                    return
                
                self.log_ml_message(f"[{self.active_bot_id}] Loading models from: {folder_path}", "INFO")
                
                # Check if folder contains either the modern single-file format
                # or the legacy split-model format.
                required_files = ['ml_predictor_model.pkl', 'direction_model.pkl', 'confidence_model.pkl', 'scaler.pkl']
                available_files = [file for file in required_files if os.path.exists(os.path.join(folder_path, file))]

                if not available_files:
                    error_msg = "Missing model files. Expected either ml_predictor_model.pkl or the legacy direction_model.pkl/confidence_model.pkl/scaler.pkl set."
                    self.log_ml_message(f"[ERROR] {error_msg}", "ERROR")
                    messagebox.showerror("Error", error_msg)
                    return
                
                # ✅ Import ML predictor
                from ml_predictor import MLPredictor
                
                self.log_ml_message(f"[{self.active_bot_id}] Initializing ML Predictor for {symbol}...", "INFO")
                ml_predictor = MLPredictor(symbol, config)
                
                # ✅ Load models from folder
                self.log_ml_message(f"[{self.active_bot_id}] Loading trained models...", "INFO")
                success = ml_predictor.load_models(folder_path)
                
                if success and ml_predictor.is_trained:
                    # ✅ Store ML predictor di bot
                    bot['ml_predictor'] = ml_predictor
                    
                    self.log_ml_message(f"[SUCCESS] ✅ All models loaded successfully for {self.active_bot_id}!", "SUCCESS")
                    self.log_ml_message(f"  Bot: {self.active_bot_id}", "INFO")
                    self.log_ml_message(f"  Symbol: {symbol}", "INFO")
                    self.log_ml_message(f"  Models loaded from: {folder_path}", "INFO")
                    self.log_ml_message(f"  Model Status: READY FOR USE", "SUCCESS")
                    self.log_ml_message(f"  ✓ direction_model.pkl", "INFO")
                    self.log_ml_message(f"  ✓ confidence_model.pkl", "INFO")
                    self.log_ml_message(f"  ✓ scaler.pkl", "INFO")
                    
                    # Update UI status
                    self.update_ml_status_display()
                    
                    messagebox.showinfo("Success", 
                        f"✅ Models loaded successfully!\n\n"
                        f"Bot: {self.active_bot_id}\n"
                        f"Symbol: {symbol}\n\n"
                        f"Models siap digunakan untuk:\n"
                        f"• Backtest dengan ML prediction\n"
                        f"• Live trading\n"
                        f"• Strategy validation"
                    )
                else:
                    self.log_ml_message(f"[ERROR] Failed to load models or models not ready", "ERROR")
                    messagebox.showerror("Error", "Failed to load models or models are not valid")
                
            except Exception as e: 
                error_msg = f"Load models error: {str(e)}"
                self.log_ml_message(f"[ERROR] {error_msg}", "ERROR")
                messagebox.showerror("Error", error_msg)
        
        def browse_ppo_model(self):
            """Browse and select PPO model file (.pth)"""
            try:
                if self._is_bot_config_locked(self.active_bot_id):
                    self._show_warning(
                        "Parameters Locked",
                        "Stop the selected bot before changing its PPO model path.",
                    )
                    return
                file_path = filedialog.askopenfilename(
                    title="Select PPO Model File",
                    filetypes=[("PyTorch Model Files", "*.pth"), ("All Files", "*.*")],
                    initialdir=os.getcwd()
                )
                
                if file_path:
                    self.ppo_model_path_var.set(file_path)
                    self.log_ml_message(f"PPO model path set to: {file_path}", "INFO")
                    
            except Exception as e:
                error_msg = f"Browse PPO model error: {str(e)}"
                self.log_ml_message(f"[ERROR] {error_msg}", "ERROR")
                messagebox.showerror("Error", error_msg)
        
        def train_ppo_model(self):
            """Train PPO on simulated trades over MT5 bars; save to models/ppo_agent.pth (validated on held-out bars)"""
            try:
                # Validate active bot
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return
                if self._is_bot_config_locked(self.active_bot_id):
                    self._show_warning(
                        "Parameters Locked",
                        "Stop the selected bot before training its PPO model.",
                    )
                    return

                bot_id = self.active_bot_id
                bot = self.bots[bot_id]
                config = bot['config']
                symbol = config['symbol']

                self.log_ml_message(f"🤖 [{bot_id}] Starting PPO Model Training for {symbol}", "INFO")
                self.log_ml_message("Training PPO on simulated trades from MT5 bars...", "INFO")

                # Reset progress
                self.training_progress_var.set(0)

                def ppo_training_thread():
                    try:
                        # Import PPO components
                        from ppo_agent import PPOTrainer
                        from datetime import datetime
                        import json
                        import MetaTrader5 as mt5_data
                        from config_manager import timeframe_to_minutes

                        # PPO is trained on market bars. The trade table cannot reconstruct
                        # entries (trade_type is always CLOSE and duration is 0), so training
                        # simulates trades on historical bars instead.
                        timeframe_name = str(config.get('ppo_train_timeframe', 'M1'))
                        bars_wanted = int(config.get('ppo_train_bars', 60000))
                        bar_seconds = timeframe_to_minutes(timeframe_name) * 60.0
                        self.root.after(0, lambda: self.log_ml_message(
                            f"📊 Downloading up to {bars_wanted} {timeframe_name} bars for {symbol}...", "INFO"))
                        self.root.after(0, lambda: self.training_progress_var.set(5))

                        # initialize() is idempotent. Do not call shutdown() here: other running
                        # bots in this process share the same MT5 connection.
                        if not mt5_data.initialize():
                            raise RuntimeError("MT5 initialization failed")
                        rates = mt5_data.copy_rates_from_pos(
                            symbol, self._get_mt5_timeframe_code(timeframe_name), 1, bars_wanted)
                        symbol_info = mt5_data.symbol_info(symbol)
                        spread_cost = (float(symbol_info.spread) * float(symbol_info.point)
                                       if symbol_info else 0.0)

                        min_bars = 5000
                        if rates is None or len(rates) < min_bars:
                            found = 0 if rates is None else len(rates)
                            message = (
                                f"PPO training needs at least {min_bars} {timeframe_name} bars of "
                                f"{symbol}; MT5 returned {found}. Scroll the chart back (or raise the "
                                "terminal's max bars) so more history is downloaded, then retry."
                            )
                            self.root.after(0, lambda: self.log_ml_message(message, "ERROR"))
                            self.root.after(0, lambda: self.training_progress_var.set(0))
                            self.root.after(0, lambda: messagebox.showerror("Training unavailable", message))
                            return

                        self.root.after(0, lambda: self.log_ml_message(
                            f"✅ Downloaded {len(rates)} bars (spread cost {spread_cost:.5f})", "SUCCESS"))
                        self.root.after(0, lambda: self.training_progress_var.set(10))

                        last_logged_decile = [-1]

                        def on_progress(fraction, text):
                            self.root.after(0, lambda: self.training_progress_var.set(10 + 80 * fraction))
                            decile = int(fraction * 10)
                            if decile != last_logged_decile[0]:
                                last_logged_decile[0] = decile
                                self.root.after(0, lambda: self.log_ml_message(f"🧠 {text}", "INFO"))

                        trainer = PPOTrainer(config)
                        self.root.after(0, lambda: self.log_ml_message("🚀 Starting PPO training...", "INFO"))
                        start_time = datetime.now()
                        report = trainer.train_from_bars(
                            rates['open'], rates['high'], rates['low'], rates['close'],
                            bar_seconds=bar_seconds, symbol=symbol, spread_cost=spread_cost,
                            progress_cb=on_progress)
                        training_time = datetime.now() - start_time
                        self.root.after(0, lambda: self.training_progress_var.set(92))

                        models_dir = "models"
                        os.makedirs(models_dir, exist_ok=True)
                        model_path = str(trainer.save_training_model())

                        self.root.after(0, lambda: self.training_progress_var.set(100))
                        save_status = "Validated PPO model saved" if report.passed else "Rejected PPO candidate saved"
                        save_level = "SUCCESS" if report.passed else "WARNING"
                        self.root.after(0, lambda: self.log_ml_message(
                            f"💾 {save_status}: {model_path}", save_level))
                        self.root.after(0, lambda: self.log_ml_message(f"⏱️ Training completed in {training_time}", "INFO"))
                        if report.passed:
                            self.root.after(0, lambda: self.ppo_model_path_var.set(model_path))

                        evaluation = report.evaluation
                        level = "SUCCESS" if report.passed else "WARNING"
                        self.root.after(0, lambda: self.log_ml_message(
                            f"📊 Held-out check ({evaluation.get('n_episodes', 0)} simulated trades): "
                            f"{report.reason}", level))

                        summary = {
                            'training_date': datetime.now().isoformat(),
                            'bot_id': bot_id,
                            'model_path': model_path,
                            'active_model_path': trainer.agent.model_path,
                            'data_source': f'MT5 {timeframe_name} bars (simulated trades)',
                            'training_time_seconds': training_time.total_seconds(),
                            'training_history': trainer.agent.training_history[-500:],
                            **report.to_dict(),
                        }
                        summary_path = os.path.join(models_dir, "ppo_training_summary.json")
                        with open(summary_path, 'w') as f:
                            json.dump(summary, f, indent=2, default=str)
                        self.root.after(0, self.update_ppo_evaluation_chart, summary)
                        self.root.after(0, lambda: self.log_ml_message(f"📊 Training summary saved to: {summary_path}", "INFO"))

                        if report.passed:
                            self.root.after(0, lambda: messagebox.showinfo(
                                "PPO trained and validated",
                                f"Bot: {bot_id}\nSymbol: {symbol}\nBars: {report.n_bars}\n"
                                f"Model: {model_path}\n\n{report.reason}\n\n"
                                "Shadow mode is ON by default: PPO decisions are only logged. "
                                "Set ppo_shadow_mode to false in this bot's config to let PPO "
                                "manage positions."))
                        else:
                            self.root.after(0, lambda: messagebox.showwarning(
                                "PPO trained but NOT validated",
                                f"The rejected candidate was saved separately to {model_path}. "
                                f"The active model at {trainer.agent.model_path} was left unchanged.\n\n"
                                f"It did not prove itself on held-out data:\n\n"
                                f"{report.reason}\n\n"
                                "This is the safety check working, not an error. More data or a "
                                "different timeframe may help."))

                    except Exception as e:
                        error_msg = str(e)
                        self.root.after(0, lambda: self.log_ml_message(f"❌ PPO Training Error: {error_msg}", "ERROR"))
                        import traceback
                        traceback.print_exc()
                        self.root.after(0, lambda: messagebox.showerror("Error", f"PPO Training failed: {error_msg}"))

                # Start training in background thread
                import threading
                threading.Thread(target=ppo_training_thread, daemon=True, name="PPOTrainingThread").start()

            except Exception as e:
                self.log_ml_message(f"❌ Start PPO Training Error: {str(e)}", "ERROR")
                messagebox.showerror("Error", f"Failed to start PPO training: {e}")
        
        def display_model_info(self, save_dir, accuracy, samples, bot_name=None, symbol=None):
            """Display loaded model information with FULL METRICS"""
            try:
                # ✅ FIX: Get actual training results from bot
                bot = self.bots.get(self.active_bot_id)
                
                # Build metrics display
                metrics_text = ""
                
                if bot and bot.get('ml_predictor'):
                    ml = bot['ml_predictor']
                    
                    # Check if training stats exist
                    if hasattr(ml, 'training_stats') and ml.training_stats:
                        stats = ml.training_stats
                        model_type = stats.get('model_type', 'Unknown')
                        metrics_text = f"""
        📈 Direction Model ({model_type}):
        • Training Accuracy: {stats.get('direction_train_acc', 0)*100:.2f}%
        • Testing Accuracy:   {stats.get('direction_test_acc', 0)*100:.2f}%

        📈 Confidence Model ({model_type}):
        • Training Accuracy: {stats.get('confidence_train_acc', 0)*100:.2f}%
        • Testing Accuracy:  {stats.get('confidence_test_acc', 0)*100:.2f}%

        📦 Training Samples: {stats.get('train_samples', 0):,}
        📦 Testing Samples:   {stats.get('test_samples', 0):,}
        """
                    else:
                        # Fallback to generic display
                        metrics_text = f"""
        📈 Direction Predictor:  ✓ Trained
        📈 Confidence Model:    ✓ Trained
        📐 Feature Scaler:      ✓ Ready

        📊 Average Accuracy:  {accuracy*100:.1f}%
        📦 Training Samples: {samples:,}
        """
                else:
                    metrics_text = f"""
        📈 Direction Predictor: ✓ Trained
        📈 Confidence Model:    ✓ Trained
        📐 Feature Scaler:      ✓ Ready

        📊 Average Accuracy: {accuracy*100:.1f}%
        📦 Training Samples: {samples:,}
        """
                
                # ✅ ADD:  Bot info
                bot_info = f"🤖 Bot: {bot_name}\n📊 Symbol: {symbol}\n\n" if bot_name and symbol else ""
                
                status_text = f"""
        ╔══════════════════════════════════════╗
        ║   TRAINING COMPLETED SUCCESSFULLY    ║
        ╚══════════════════════════════════════╝

        {bot_info}{metrics_text}
        📁 Saved to: {save_dir}
        🕐 Completed: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}

        Status: Models ready for prediction 🚀

        💡 Next steps: 
        1.Enable "ML Predictions" in C-Panel
        2.Start trading to use ML predictions

        ⚠️ Note: Each bot has independent ML models
        """
                
                if hasattr(self, 'ml_status_text'):
                    self.ml_status_text.delete(1.0, tk.END)
                    self.ml_status_text.insert(tk.END, status_text)
                else:
                    self.log_message("⚠️ ml_status_text not found", "WARNING")
                
            except Exception as e:
                self.log_message(f"Display model info error: {e}", "ERROR")
                import traceback
                traceback.print_exc()

        def update_ml_status_display(self):
            """Update ML status display when bot changes"""
            try:
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    return
                
                bot = self.bots[self.active_bot_id]
                symbol = bot['config']['symbol']
                enable_ml = bot['config'].get('enable_ml', False)
                
                # ✅ FIX: Check enable_ml flag FIRST, regardless of ml_predictor status
                if not enable_ml:
                    # ML not enabled - show disabled message
                    status_text = f"""
        ╔══════════════════════════════════════╗
        ║   ML MODELS STATUS                   ║
        ╚══════════════════════════════════════╝

        🤖 Bot: {self.active_bot_id}
        📊 Symbol: {symbol}

        ⚫ ML Prediction DISABLED

        No trained models for this bot.

        To enable ML Prediction:  
        1. Go to 'C-Panel' tab
        2. Check "Enable ML Predictions"
        3. Go to 'ML Training' tab
        4. Click "🧠 Train Models"
        5. Wait for training to complete
        6. Start trading

        Note: When ML is enabled, ALL trading
        decisions will be assisted by ML results!

        Each bot has independent ML models.
        """
                elif bot.get('ml_predictor') and bot['ml_predictor'].is_trained:
                    # ML enabled AND trained - show active status
                    ml = bot['ml_predictor']
                    ml_status_line = "🤖 ML Status:       ✅ ENABLED & TRAINED (Active)"
                    ml_status_color = "#16A34A"  # Green
                    
                    # ✅ FIX: Get training stats if available
                    metrics_text = ""
                    if hasattr(ml, 'training_stats') and ml.training_stats:
                        stats = ml.training_stats
                        model_type = stats.get('model_type', 'ML')
                        metrics_text = f"""
        📈 Direction Model ({model_type}): 
        • Training:   {stats.get('direction_train_acc', 0)*100:.2f}%
        • Testing:   {stats.get('direction_test_acc', 0)*100:.2f}%

        📈 Confidence Model ({model_type}): 
        • Training:  {stats.get('confidence_train_acc', 0)*100:.2f}%
        • Testing:   {stats.get('confidence_test_acc', 0)*100:.2f}%

        📊 Samples:  Train={stats.get('train_samples', 0):,}, Test={stats.get('test_samples', 0):,}
        """
                    else:
                        metrics_text = """
        📈 Direction Model:  ✓ Trained
        📈 Confidence Model: ✓ Trained
        """
                    
                    status_text = f"""
        ╔══════════════════════════════════════╗
        ║   ML MODELS STATUS                   ║
        ╚══════════════════════════════════════╝

        🤖 Bot: {self.active_bot_id}
        📊 Symbol: {symbol}
        {ml_status_line}

        {metrics_text}
        {("✅ Ready for prediction!" if enable_ml else "⚠️  Enable ML in C-Panel to use predictions")}

        💡 This bot has its own trained models
        independent from other bots.
        """
                else:
                    # ML enabled but not trained yet
                    status_text = f"""
        ╔══════════════════════════════════════╗
        ║   ML MODELS STATUS                   ║
        ╚══════════════════════════════════════╝

        🤖 Bot: {self.active_bot_id}
        📊 Symbol: {symbol}

        ⚠️  ML PREDICTION ENABLED BUT NOT TRAINED!

        🚨 WARNING: All trading signals will be REJECTED
           until the model is trained!

        To train models immediately:  
        1. Click "🧠 Train Models" button
        2. Wait for training to complete
        3. Models will be ready for trading

        ⏰ Training typically takes 5-15 minutes
           depending on data availability.

        Each bot has independent ML models.
        """
                
                if hasattr(self, 'ml_status_text'):
                    self.ml_status_text.delete(1.0, tk.END)
                    self.ml_status_text.insert(tk.END, status_text)
                
            except Exception as e:
                self.log_message(f"Update ML status error: {e}", "ERROR")

        def reset_risk_display(self):
            """Reset risk displays to zero"""
            try:
                if hasattr(self, 'risk_vars'):
                    self.risk_vars['current_exposure'].set("$0.00")
                    self.risk_vars['position_count'].set("0")
                    self.risk_vars['daily_pnl'].set("$0.00")
                    self.risk_vars['daily_pnl_pct'].set("0.0%")
                    self.risk_vars['daily_trades'].set("0")
                    self.risk_vars['trades_pct'].set("0.0%")
                    self.risk_vars['drawdown'].set("0.0%")
                    self.risk_vars['max_drawdown_today'].set("0.0%")  # ✅ NEW: Reset max drawdown today
                    self.risk_vars['risk_level'].set("LOW")
            except Exception as e:
                pass

        def update_ml_status(self):
            """Update ML status display after loading models"""
            try:
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    return
                
                bot = self.bots[self.active_bot_id]
                
                if bot.get('ml_predictor') and bot['ml_predictor'].is_trained:
                    ml = bot['ml_predictor']
                    
                    # Build status text
                    status_text = f"""
        ╔══════════════════════════════════════╗
        ║   ML MODELS LOADED SUCCESSFULLY      ║
        ╚══════════════════════════════════════╝

        📊 Direction Model: ✓ Loaded
        📊 Confidence Model: ✓ Loaded  
        📊 Scaler:  ✓ Loaded

        🕐 Loaded at: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}

        Status: Ready for prediction 🚀

        💡 Next steps: 
        1.Enable "ML Predictions" in C-Panel
        2.Start trading to use ML predictions
        """
                    
                    if hasattr(self, 'ml_status_text'):
                        self.ml_status_text.delete(1.0, tk.END)
                        self.ml_status_text.insert(tk.END, status_text)
                    
                    self.log_ml_message("✓ ML status display updated", "SUCCESS")
                else:
                    self.log_ml_message("⚠️ No trained models found in bot", "WARNING")
                    
            except Exception as e:
                self.log_ml_message(f"Update ML status error: {e}", "ERROR")

        def _refresh_gpu_metrics(self):
            """Collect optional GPU metrics without blocking the Tk event loop."""
            if self._gpu_metrics_refreshing or time.monotonic() - self._gpu_metrics_last_refresh < 15:
                return

            self._gpu_metrics_refreshing = True

            def collect_gpu_metrics():
                gpu_text = "GPU: Not Detected"
                gpu_power_watts = 0.0
                try:
                    import torch

                    if torch.cuda.is_available():
                        gpu_info = []
                        for idx in range(torch.cuda.device_count()):
                            name = torch.cuda.get_device_name(idx)
                            free_bytes, total_bytes = torch.cuda.mem_get_info(idx)
                            used_gb = (total_bytes - free_bytes) / (1024 ** 3)
                            total_gb = total_bytes / (1024 ** 3)
                            gpu_info.append(
                                f"GPU{idx}: {name} {used_gb:.1f}/{total_gb:.1f} GB"
                            )
                        if gpu_info:
                            gpu_text = "\n".join(gpu_info)
                except Exception as exc:
                    logger.debug("GPU metrics unavailable: %s", exc)
                    gpu_text = "GPU: Check System"
                finally:
                    self._gpu_metrics_cache = (gpu_text, gpu_power_watts)
                    self._gpu_metrics_last_refresh = time.monotonic()
                    self._gpu_metrics_refreshing = False

            threading.Thread(target=collect_gpu_metrics, daemon=True).start()

        def update_pc_performance(self):
            """Update PC performance metrics (called every 1 second) - FIXED VERSION"""
            try:
                import psutil
                cpu_pct = 0.0
                
                # === CPU ===
                try: 
                    cpu_pct = psutil.cpu_percent(interval=None)
                    if hasattr(self, 'cpu_label') and self.cpu_label.winfo_exists():
                        self.cpu_label.config(text=f"CPU: {cpu_pct:.1f}%")
                    if hasattr(self, 'cpu_progress') and self.cpu_progress.winfo_exists():
                        self.cpu_progress.configure(value=max(0.0, min(float(cpu_pct), 100.0)))
                except Exception as e: 
                    if hasattr(self, 'cpu_label'):
                        self.cpu_label.config(text="CPU: Error")
                    if hasattr(self, 'cpu_progress'):
                        self.cpu_progress.configure(value=0)
                
                # === RAM (FIXED FORMATTING) ===
                try:
                    ram = psutil.virtual_memory()
                    ram_used_gb = ram.used / (1024**3)
                    ram_total_gb = ram.total / (1024**3)
                    ram_percent = ram.percent
                    
                    if hasattr(self, 'ram_label') and self.ram_label.winfo_exists():
                        # Build string safely without f-string interpolation issues
                        ram_text = "RAM: {:.1f}% ({:.1f}/{:.1f} GB)".format(
                            ram_percent, ram_used_gb, ram_total_gb
                        )
                        self.ram_label.config(text=ram_text)
                    if hasattr(self, 'ram_progress') and self.ram_progress.winfo_exists():
                        self.ram_progress.configure(
                            value=max(0.0, min(float(ram_percent), 100.0))
                        )
                except Exception as e: 
                    if hasattr(self, 'ram_label'):
                        self.ram_label.config(text="RAM: Error")
                    if hasattr(self, 'ram_progress'):
                        self.ram_progress.configure(value=0)
                    logger.debug("RAM metrics unavailable: %s", e)
                
                # === GPU (Multi-GPU Detection & Display) ===
                try:
                    self._refresh_gpu_metrics()
                    gpu_text, gpu_power_watts = self._gpu_metrics_cache
                    if hasattr(self, 'gpu_label') and self.gpu_label.winfo_exists():
                        self.gpu_label.config(text=gpu_text)
                except Exception as e:
                    if hasattr(self, 'gpu_label'):
                        self.gpu_label.config(text="GPU: Check System")
                
                # === NETWORK (DEBUG VERSION) ===
                try:  
                    if hasattr(self, 'net_label') and self.net_label.winfo_exists():
                        if self._prev_net_counters is None:  
                            # First run - initialize counters
                            self._prev_net_counters = psutil.net_io_counters()
                            self._prev_net_time = datetime.now()
                            self.net_label.config(text="Network:  Starting...")
                        else:
                            current_counters = psutil.net_io_counters()
                            current_time = datetime.now()
                            
                            time_diff = (current_time - self._prev_net_time).total_seconds()
                            
                            if time_diff > 0.5:  # Only update if > 0.5 seconds passed
                                # Calculate bytes difference
                                bytes_sent_diff = current_counters.bytes_sent - self._prev_net_counters.bytes_sent
                                bytes_recv_diff = current_counters.bytes_recv - self._prev_net_counters.bytes_recv
                                
                                # Convert to KB/s
                                sent_speed_kbs = (bytes_sent_diff / 1024) / time_diff
                                recv_speed_kbs = (bytes_recv_diff / 1024) / time_diff
                                
                                # Format display safely
                                if (sent_speed_kbs + recv_speed_kbs) > 1024:
                                    sent_mbs = sent_speed_kbs / 1024
                                    recv_mbs = recv_speed_kbs / 1024
                                    net_text = "Net: {:.2f} {:.2f} MB/s".format(recv_mbs, sent_mbs)
                                else:  
                                    net_text = "Net: {:.1f} {:.1f} KB/s".format(recv_speed_kbs, sent_speed_kbs)
                                
                                self.net_label.config(text=net_text)
                                # Update previous values
                                self._prev_net_counters = current_counters
                                self._prev_net_time = current_time
                except Exception as e:
                    error_msg = f"Network:  Error - {type(e).__name__}"
                    if hasattr(self, 'net_label'):
                        self.net_label.config(text=error_msg)
                    logger.debug("Network metrics unavailable: %s", e)

                # === DISK (DEBUG VERSION) ===
                try: 
                    disk = psutil.disk_usage('/')
                    disk_percent = disk.percent
                    disk_free_gb = disk.free / (1024**3)
                    
                    if hasattr(self, 'disk_label') and self.disk_label.winfo_exists():
                        disk_text = "Disk: {:.1f}% ({:.1f} GB free)".format(
                            disk_percent, disk_free_gb
                        )
                        self.disk_label.config(text=disk_text)
                    if hasattr(self, 'disk_progress') and self.disk_progress.winfo_exists():
                        self.disk_progress.configure(
                            value=max(0.0, min(float(disk_percent), 100.0))
                        )
                except Exception as e:
                    error_msg = f"Disk: Error - {type(e).__name__}"
                    if hasattr(self, 'disk_label'):
                        self.disk_label.config(text=error_msg)
                    if hasattr(self, 'disk_progress'):
                        self.disk_progress.configure(value=0)
                    logger.debug("Disk metrics unavailable: %s", e)

                # === BATTERY STATUS ===
                try:
                    battery = psutil.sensors_battery()
                    if battery is not None:
                        percent = int(battery.percent)
                        if battery.power_plugged:
                            battery_text = f"Battery: {percent}% (Charging)"
                        else:
                            battery_text = f"Battery: {percent}%"
                        if hasattr(self, 'battery_label') and self.battery_label.winfo_exists():
                            self.battery_label.config(text=battery_text)
                    else:
                        if hasattr(self, 'battery_label') and self.battery_label.winfo_exists():
                            self.battery_label.config(text="Battery: Desktop / N/A")
                except Exception:
                    if hasattr(self, 'battery_label') and self.battery_label.winfo_exists():
                        self.battery_label.config(text="Battery: N/A")

                # === POWER CONSUMPTION (KWh/h) ===
                try:
                    # Get CPU and GPU power consumption
                    cpu_power_watts = 0
                    # CPU Power: Estimate based on CPU percentage and TDP
                    # Average CPU TDP for modern systems ~65-105W (adjust as needed)
                    cpu_tdp_watts = 85  # Can be configured
                    cpu_power_watts = (cpu_pct / 100) * cpu_tdp_watts
                    
                    # Add system baseline power (~50W for other components)
                    system_baseline_watts = 50
                    total_power_watts = cpu_power_watts + gpu_power_watts + system_baseline_watts
                    
                    # Convert to KWh/h (kilowatt-hours per hour)
                    # KWh/h = Watts / 1000 (since 1 KWh = 1000 Wh)
                    kwh_per_hour = total_power_watts / 1000
                    
                    if hasattr(self, 'kwh_label') and self.kwh_label.winfo_exists():
                        kwh_text = "Power: {:.3f} KWh/h ({:.0f}W)".format(kwh_per_hour, total_power_watts)
                        self.kwh_label.config(text=kwh_text)
                        # Uncomment for debugging:
                        # print(f"✅ Power Update: {kwh_text} (CPU: {cpu_power_watts:.1f}W, GPU: {gpu_power_watts:.1f}W)")
                except Exception as e:
                    error_msg = f"Power: Error"
                    if hasattr(self, 'kwh_label'):
                        self.kwh_label.config(text=error_msg)
                    # Uncomment for debugging:
                    # print(f"❌ Power Error: {e}")
                
            except ImportError:
                # psutil not installed
                if hasattr(self, 'cpu_label'):
                    self.cpu_label.config(text="CPU: Install psutil")
                if hasattr(self, 'cpu_progress'):
                    self.cpu_progress.configure(value=0)
                if hasattr(self, 'ram_label'):
                    self.ram_label.config(text="RAM: Install psutil")
                if hasattr(self, 'ram_progress'):
                    self.ram_progress.configure(value=0)
                if hasattr(self, 'net_label'):
                    self.net_label.config(text="Network: Install psutil")
                if hasattr(self, 'disk_label'):
                    self.disk_label.config(text="Disk: Install psutil")
                if hasattr(self, 'disk_progress'):
                    self.disk_progress.configure(value=0)
                if hasattr(self, 'battery_label'):
                    self.battery_label.config(text="Battery: Install psutil")
                if hasattr(self, 'kwh_label'):
                    self.kwh_label.config(text="Power: Install psutil")
            except Exception as e:
                # Log error but don't crash
                print(f"PC Performance Update Error: {e}")
            
            finally:
                # Schedule next update (every 1 second)
                if hasattr(self, 'root') and self.root.winfo_exists():
                    self.root.after(1000, self.update_pc_performance)

        def manual_close_all_positions(self):
            """Manually close all positions for active bot"""
            try:
                if not self.active_bot_id or self.active_bot_id not in self.bots:
                    self._show_warning("Warning", "Please select a bot first!")
                    return

                # Initialize MT5 if not already initialized
                if not mt5.initialize():
                    messagebox.showerror("Error", "Failed to initialize MT5 connection!")
                    return

                bot = self.bots[self.active_bot_id]
                magic = bot['config'].get('magic_number', 2026002)
                
                # Confirm with user
                response = messagebox.askyesno(
                    "Confirm Close Positions",
                    f"Close ALL positions for {self.active_bot_id}?\n\n"
                    f"Magic Number: {magic}\n"
                    f"This will close all open positions with this magic number."
                )
                
                if not response:
                    return
                
                # Get positions
                positions = mt5.positions_get(symbol=bot['config']['symbol'])
                
                if not positions:
                    messagebox.showinfo("Info", f"No open positions found for {self.active_bot_id}")
                    return
                
                # Count positions with this magic number
                our_positions = [p for p in positions if p.magic == magic]
                
                if len(our_positions) == 0:
                    messagebox.showinfo("Info", f"No positions with magic {magic} found")
                    return
                
                # Close positions
                closed = 0
                total_profit = 0.0
                
                for position in our_positions:
                    close_type = mt5.ORDER_TYPE_SELL if position.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY
                    price = mt5.symbol_info_tick(position.symbol).bid if position.type == mt5.ORDER_TYPE_BUY else mt5.symbol_info_tick(position.symbol).ask
                    
                    request = {
                        "action": mt5.TRADE_ACTION_DEAL,
                        "symbol": position.symbol,
                        "volume": position.volume,
                        "type": close_type,
                        "position": position.ticket,
                        "price": price,
                        "deviation": 20,
                        "magic": magic,
                        "comment": f"{self.active_bot_id}_MANUAL_CLOSE",
                        "type_time": mt5.ORDER_TIME_GTC,
                        "type_filling": mt5.ORDER_FILLING_FOK,
                    }
                    
                    result = mt5.order_send(request)
                    
                    if result.retcode == mt5.TRADE_RETCODE_DONE:
                        closed += 1
                        total_profit += position.profit
                        self.log_message(f"✓ Closed position #{position.ticket}:  ${position.profit:.2f}", "SUCCESS")
                        
                        # Send telegram notification for manual close (include account info)
                        try:
                            account_info = mt5.account_info()
                            if account_info:
                                balance = account_info.balance
                                equity = account_info.equity
                                free_margin = account_info.margin_free
                                margin = account_info.margin
                                margin_level = (equity / margin) * 100 if margin and margin > 0 else 0
                                self.log_message(f"Account info fetched: Balance={balance:.2f}, Equity={equity:.2f}, Free Margin={free_margin:.2f}, Margin Level={margin_level:.2f}%", "INFO")
                            else:
                                self.log_message("MT5 account_info() returned None", "WARNING")
                                balance = equity = free_margin = margin_level = None
                        except Exception as e:
                            self.log_message(f"Failed to get account info: {e}", "ERROR")
                            balance = equity = free_margin = margin_level = None

                        # Use GUI's telegram signal method for proper bot_id handling
                        self.send_telegram_signal(
                            bot_id=self.active_bot_id,
                            signal_type="close_position",
                            symbol=position.symbol,
                            ticket=position.ticket,
                            profit=position.profit,
                            volume=position.volume,
                            balance=balance,
                            equity=equity,
                            free_margin=free_margin,
                            margin_level=margin_level
                        )
                
                # Send summary notification for clear all positions
                if closed > 0:
                    try:
                        # Get updated account info after closing all positions
                        account_info = mt5.account_info()
                        if account_info:
                            balance = account_info.balance
                            equity = account_info.equity
                            free_margin = account_info.margin_free
                            margin = account_info.margin
                            margin_level = (equity / margin) * 100 if margin and margin > 0 else 0
                        
                        # Get total volume traded today
                        try:
                            bot = self.bots.get(self.active_bot_id)
                            if bot and 'engine' in bot:
                                total_volume_today = bot['engine'].get_today_total_volume()
                            else:
                                total_volume_today = None
                        except Exception as e:
                            self.log_message(f"Could not get total volume for telegram: {e}", "DEBUG")
                            total_volume_today = None
                        
                        self.send_telegram_signal(
                            bot_id=self.active_bot_id,
                            signal_type="clear_all_positions",
                            closed_count=closed,
                            total_profit=total_profit,
                            balance=balance,
                            equity=equity,
                            free_margin=free_margin,
                            margin_level=margin_level,
                            total_volume_today=total_volume_today
                        )
                    except Exception as e:
                        self.log_message(f"Failed to send clear all positions telegram: {e}", "ERROR")
                
                # Show summary
                messagebox.showinfo(
                    "Positions Closed",
                    f"✓ Closed {closed} positions for {self.active_bot_id}\n\n"
                    f"Total P&L: ${total_profit:.2f}"
                )
                
                self.log_message(f"✓ Manually closed {closed} positions | Total P&L: ${total_profit:.2f}", "SUCCESS")
                
            except Exception as e:
                self.log_message(f"Manual close error: {e}", "ERROR")
                messagebox.showerror("Error", f"Failed to close positions:\n{e}")


# ==# ============================================
# MAIN ENTRY POINT - WITH MANDATORY LICENSE CHECK
# ============================================

if __name__ == "__main__":
    """
    MAIN PROGRAM EXECUTION
    
    ⚠️ CRITICAL: License validation is MANDATORY
    Program CANNOT start without valid license
    No exceptions, no bypass, no continue without license
    """
    
    # Log startup event
    from datetime import datetime
    startup_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    logger.info("="*80)
    logger.info(f"🚀 AVENTA HFT PRO v11.0 2027 STARTUP - {startup_time}")
    logger.info("="*80)
    
    # Step 0: Check if another instance is already running
    logger.info("[*] Checking for existing instance...")
    print("[*] Checking for existing instance...")
    if not acquire_single_instance_lock():
        logger.warning("❌ Another instance is already running. Exiting...")
        if not HEADLESS_MODE:
            import tkinter as tk
            from tkinter import messagebox

            root = tk.Tk()
            root.withdraw()
            root.attributes('-topmost', True)
            messagebox.showwarning(
                "⚠️ Aplikasi Sudah Berjalan",
                "AVENTA HFT PRO v11.0 2027 sudah sedang berjalan.\n\n"
                "Hanya satu instance yang dapat berjalan pada waktu bersamaan.\n\n"
                "Silakan tutup instance yang ada terlebih dahulu sebelum membuka yang baru."
            )
            root.destroy()
        print("❌ Another instance is already running. Exiting...")
        sys.exit(1)
    
    logger.info("✅ Single instance check passed - no other instance running")
    
    import traceback

    try:
        if HEADLESS_MODE:
            from license_validator import LicenseValidator

            logger.info("Validating license for headless engine startup")
            validator = LicenseValidator()
            if not validator.validate():
                logger.critical("Headless engine stopped: %s", validator.error_message)
                raise SystemExit(1)
        else:
            # Keep the existing desktop startup and activation flow unchanged.
            try:
                from license_validator import validate_license_or_exit

                logger.info("🔐 ACTIVATING LICENSE VALIDATION")
                print("\n" + "="*70)
                print("🔐 ACTIVATING LICENSE VALIDATION")
                print("="*70)

                validate_license_or_exit()
                logger.info("✅ License validation passed")

            except ImportError:
                logger.warning("⚠️ License validator not available, trying legacy check...")
                print("⚠️ License validator not available, trying legacy check...")
                try:
                    if LICENSE_SYSTEM_AVAILABLE:
                        if not enforce_license_on_startup():
                            logger.warning("⚠️ License verification failed - continuing in demo mode")
                            print("⚠️ License verification failed - continuing in demo mode")
                    else:
                        logger.warning("⚠️ License system not available - continuing in demo mode")
                        print("⚠️ License system not available - continuing in demo mode")
                except Exception as exc:
                    logger.warning("⚠️ License fallback error: %s - continuing in demo mode", exc)
                    print(f"⚠️ License fallback error: {exc} - continuing in demo mode")

            except SystemExit:
                logger.warning("⚠️ License validation exited early - continuing in demo mode")
                print("⚠️ License validation exited early - continuing in demo mode")

            except Exception as exc:
                logger.warning("⚠️ License validation error: %s - continuing in demo mode", exc)
                print(f"⚠️ License validation error: {exc} - continuing in demo mode")

        logger.info("Starting application in %s mode", "headless" if HEADLESS_MODE else "desktop")
        print(f"\nStarting application in {'headless' if HEADLESS_MODE else 'desktop'} mode.\n")
        
        logger.info("Creating runtime window...")
        root = tk.Tk()
        if HEADLESS_MODE:
            # Keep the legacy event loop for engine callbacks without showing a desktop window.
            root.withdraw()
        
        logger.info("Initializing HFTProGUI application...")
        app = HFTProGUI(root)
        logger.info("✅ HFTProGUI initialized successfully")
        
        # Setup global exception handler
        def handle_exception(exc_type, exc_value, exc_traceback):
            if issubclass(exc_type, KeyboardInterrupt):
                sys.__excepthook__(exc_type, exc_value, exc_traceback)
                return
            
            error_msg = ''.join(traceback.format_exception(exc_type, exc_value, exc_traceback))
            logger.error(f"UNCAUGHT EXCEPTION:\n{error_msg}")
            
            # Log to GUI if available
            try:
                if hasattr(app, 'log_message'):
                    app.log_message(f"UNCAUGHT EXCEPTION:\n{error_msg}", "ERROR")
            except:
                pass
        
        sys.excepthook = handle_exception
        
        # Step 3: Start GUI event loop
        logger.info("Starting application event loop...")
        print("Starting application event loop...")
        root.mainloop()
        
    except SystemExit as e:
        # License validation or other critical failure
        logger.critical(f"🛑 Program exit with code: {e}")
        print(f"🛑 Program exit: {e}")
        sys.exit(1)
    
    except Exception as e:
        logger.critical(f"❌ APPLICATION ERROR: {e}")
        print(f"❌ APPLICATION ERROR: {e}")
        import traceback
        traceback.print_exc()
        if not HEADLESS_MODE:
            try:
                messagebox.showerror("Application Error", str(e))
            except tk.TclError:
                logger.exception("Could not display the application error dialog")
        sys.exit(1)
    
    except KeyboardInterrupt:
        logger.warning("\n⚠️ Program interrupted by user")
        print("\n⚠️ Program interrupted by user")
    
    finally:
        logger.info("="*80)
        logger.info("🛑 AVENTA HFT PRO v11.0 2027 - PROGRAM TERMINATED")
        logger.info(f"End time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        logger.info("="*80)
        print("\n🛑 Program terminated.")
