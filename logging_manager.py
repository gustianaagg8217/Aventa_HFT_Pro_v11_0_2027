"""
Aventa HFT Pro 2026 - Comprehensive Logging System
Logs all events to file with timestamp, organized by date
"""

import logging
import logging.handlers
import os
from datetime import datetime
from pathlib import Path


class LoggingManager:
    """
    Centralized logging manager for all Aventa components
    Handles both console and file logging with timestamps
    """
    
    def __init__(self, log_dir: str = "logs"):
        """
        Initialize logging system
        
        Args:
            log_dir: Directory to store log files
        """
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(exist_ok=True)
        
        # Create daily log file
        self.today = datetime.now().strftime("%Y%m%d")
        self.log_file = self.log_dir / f"Aventa_HFT_Pro_{self.today}.log"
        
        # Setup loggers dictionary
        self.loggers = {}
        
    def get_logger(self, name: str, level: int = logging.INFO) -> logging.Logger:
        """
        Get or create logger for a module
        
        Args:
            name: Logger name (usually __name__)
            level: Logging level (default: INFO)
            
        Returns:
            Configured logger instance
        """
        if name in self.loggers:
            return self.loggers[name]
        
        logger = logging.getLogger(name)
        logger.setLevel(level)
        
        # Remove existing handlers to avoid duplicates
        logger.handlers.clear()
        
        # Create formatter with timestamp
        formatter = logging.Formatter(
            fmt='%(asctime)s | %(name)-30s | %(levelname)-8s | %(message)s',
            datefmt='%Y-%m-%d %H:%M:%S'
        )
        
        # ✅ FILE HANDLER - Rotating file handler (10MB per file, keep 10 files)
        try:
            file_handler = logging.handlers.RotatingFileHandler(
                filename=str(self.log_file),
                maxBytes=10 * 1024 * 1024,  # 10MB
                backupCount=10,  # Keep last 10 files
                encoding='utf-8'
            )
            file_handler.setLevel(level)
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)
        except Exception as e:
            print(f"❌ Failed to setup file handler: {e}")
        
        # ✅ CONSOLE HANDLER - For GUI and terminal output
        console_handler = logging.StreamHandler()
        console_handler.setLevel(level)
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)
        
        # Prevent propagation to root logger (avoid duplicates)
        logger.propagate = False
        
        self.loggers[name] = logger
        return logger
    
    def rotate_log_file_if_needed(self):
        """
        Check if date changed and rotate log file
        Called periodically to handle midnight transitions
        """
        today = datetime.now().strftime("%Y%m%d")
        
        if today != self.today:
            # Date changed, need to rotate to new file
            self.today = today
            self.log_file = self.log_dir / f"Aventa_HFT_Pro_{self.today}.log"
            
            # Re-configure all loggers with new file
            for logger in self.loggers.values():
                # Remove old file handlers
                for handler in logger.handlers[:]:
                    if isinstance(handler, logging.handlers.RotatingFileHandler):
                        handler.close()
                        logger.removeHandler(handler)
                
                # Add new file handler
                formatter = logging.Formatter(
                    fmt='%(asctime)s | %(name)-30s | %(levelname)-8s | %(message)s',
                    datefmt='%Y-%m-%d %H:%M:%S'
                )
                
                file_handler = logging.handlers.RotatingFileHandler(
                    filename=str(self.log_file),
                    maxBytes=10 * 1024 * 1024,
                    backupCount=10,
                    encoding='utf-8'
                )
                file_handler.setLevel(logging.INFO)
                file_handler.setFormatter(formatter)
                logger.addHandler(file_handler)
    
    def log_event(self, event_name: str, details: dict = None, level: str = "INFO"):
        """
        Log a structured event with details
        
        Args:
            event_name: Name of the event
            details: Dictionary of event details
            level: Log level (INFO, WARNING, ERROR, etc.)
        """
        logger = self.get_logger("events")
        
        message = f"[{event_name}]"
        if details:
            for key, value in details.items():
                message += f" | {key}={value}"
        
        level_func = getattr(logger, level.lower(), logger.info)
        level_func(message)
    
    def get_log_file_path(self) -> str:
        """Get current log file path"""
        return str(self.log_file)
    
    def get_log_files(self) -> list:
        """Get list of all log files"""
        return sorted(self.log_dir.glob("Aventa_HFT_Pro_*.log"))


# Global logging manager instance
_logging_manager = None


def init_logging(log_dir: str = "logs") -> LoggingManager:
    """
    Initialize global logging manager
    
    Args:
        log_dir: Directory to store log files
        
    Returns:
        LoggingManager instance
    """
    global _logging_manager
    _logging_manager = LoggingManager(log_dir)
    return _logging_manager


def get_logger(name: str, level: int = logging.INFO) -> logging.Logger:
    """
    Get logger from global manager
    
    Args:
        name: Logger name
        level: Logging level
        
    Returns:
        Logger instance
    """
    global _logging_manager
    if _logging_manager is None:
        _logging_manager = LoggingManager()
    return _logging_manager.get_logger(name, level)


def log_event(event_name: str, details: dict = None, level: str = "INFO"):
    """
    Log a structured event
    
    Args:
        event_name: Event name
        details: Event details dictionary
        level: Log level
    """
    global _logging_manager
    if _logging_manager is None:
        _logging_manager = LoggingManager()
    _logging_manager.log_event(event_name, details, level)


def rotate_log_file_if_needed():
    """Check and rotate log file if date changed"""
    global _logging_manager
    if _logging_manager:
        _logging_manager.rotate_log_file_if_needed()


def get_log_file_path() -> str:
    """Get current log file path"""
    global _logging_manager
    if _logging_manager:
        return _logging_manager.get_log_file_path()
    return "logs/Aventa_HFT_Pro.log"
