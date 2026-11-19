"""
Telegram Bot Runner
Runs Telegram bots in background asyncio loop
"""

import asyncio
import threading
import logging
from typing import Dict, Optional

logger = logging.getLogger(__name__)


class TelegramBotRunner:
    """Manages running multiple telegram bots asynchronously"""
    
    def __init__(self):
        self.bots: Dict[str, dict] = {}  # bot_id -> {'bot': TelegramBot, 'task': Task}
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.thread: Optional[threading.Thread] = None
        self.running = False
        self._loop_ready = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._loop_start_error: Optional[BaseException] = None
    
    def start(self):
        """Start the async event loop in a background thread"""
        with self._lifecycle_lock:
            if not self.running:
                self.running = True
                self._loop_ready.clear()
                self._loop_start_error = None
                self.thread = threading.Thread(
                    target=self._run_loop,
                    daemon=True,
                    name="TelegramBotRunner",
                )
                self.thread.start()

        if not self._loop_ready.wait(timeout=5.0):
            with self._lifecycle_lock:
                self.running = False
            if self._loop_start_error is not None:
                raise RuntimeError("Telegram event loop failed to start") from self._loop_start_error
            raise RuntimeError("Timed out waiting for the Telegram event loop to start")

        if self._loop_start_error is not None:
            raise RuntimeError("Telegram event loop failed to start") from self._loop_start_error
        if self.loop is None or not self.loop.is_running():
            raise RuntimeError("Telegram event loop is not running")

        logger.info("Telegram Bot Runner: Event loop started in background thread")
    
    def stop(self):
        """Stop all bots and the event loop"""
        if not self.running:
            return
        
        with self._lifecycle_lock:
            self.running = False
        
        # Stop all bots before stopping the loop so shutdown coroutines can finish.
        if self.loop and self.loop.is_running():
            future = asyncio.run_coroutine_threadsafe(self._stop_all_bots(), self.loop)
            try:
                future.result(timeout=5.0)
            except Exception as e:
                logger.error(f"Failed to stop all Telegram bots cleanly: {e}")
            finally:
                if self.loop.is_running():
                    self.loop.call_soon_threadsafe(self.loop.stop)
        
        # Wait for thread
        if self.thread:
            self.thread.join(timeout=5.0)
        
        logger.info("Telegram Bot Runner: Stopped")
    
    def add_bot(self, bot_id: str, telegram_bot):
        """Add and start a telegram bot
        
        Args:
            bot_id: Unique identifier for this bot
            telegram_bot: TelegramBot instance
        """
        if not self.running:
            logger.warning("Bot runner not started, starting now...")
            self.start()
        if self.loop is None or not self.loop.is_running():
            raise RuntimeError("Telegram event loop is not running")
        
        if bot_id in self.bots:
            logger.warning(f"Bot {bot_id} already registered, stopping old instance...")
            self.remove_bot(bot_id)
        
        # Schedule bot start in event loop
        coroutine = self._start_bot(bot_id, telegram_bot)
        try:
            future = asyncio.run_coroutine_threadsafe(coroutine, self.loop)
        except Exception:
            coroutine.close()
            raise
        
        try:
            future.result(timeout=5.0)
        except Exception as e:
            logger.error(f"Failed to start bot {bot_id}: {e}")
            raise RuntimeError(f"Failed to start Telegram bot {bot_id}") from e
        
        logger.info(f"Bot {bot_id} added and started")
        return True
    
    def remove_bot(self, bot_id: str):
        """Remove and stop a telegram bot"""
        if bot_id not in self.bots:
            return
        
        # Schedule bot stop in event loop
        future = asyncio.run_coroutine_threadsafe(
            self._stop_bot(bot_id),
            self.loop
        )
        
        try:
            future.result(timeout=5.0)
        except Exception as e:
            logger.error(f"Failed to stop bot {bot_id}: {e}")
        
        logger.info(f"Bot {bot_id} removed")
    
    async def _start_bot(self, bot_id: str, telegram_bot):
        """Start a bot polling (async)"""
        initialized = False
        try:
            self.bots[bot_id] = {
                'bot': telegram_bot,
                'task': None
            }
            
            # Start bot with polling
            logger.info(f"Starting polling for bot {bot_id}")
            await telegram_bot.app.initialize()
            initialized = True
            await telegram_bot.app.start()
            logger.info(f"Bot {bot_id} initialized and started, listening for updates...")
            
            # Start polling
            await telegram_bot.app.updater.start_polling(
                allowed_updates=['message', 'callback_query'],
                drop_pending_updates=True
            )
            logger.info(f"Bot {bot_id} polling started successfully")
        
        except Exception as e:
            logger.error(f"Error in bot polling for {bot_id}: {e}")
            try:
                updater = telegram_bot.app.updater
                if updater is not None and updater.running:
                    await updater.stop()
                if telegram_bot.app.running:
                    await telegram_bot.app.stop()
                if initialized:
                    await telegram_bot.app.shutdown()
            except Exception:
                logger.exception("Failed to clean up partially started bot %s", bot_id)
            if bot_id in self.bots:
                del self.bots[bot_id]
            raise
    
    async def _stop_bot(self, bot_id: str):
        """Stop a bot polling (async)"""
        if bot_id not in self.bots:
            return
        
        bot_info = self.bots[bot_id]
        telegram_bot = bot_info['bot']
        
        try:
            logger.info(f"Stopping bot {bot_id}")
            updater = telegram_bot.app.updater
            if updater is not None and updater.running:
                await updater.stop()
            if telegram_bot.app.running:
                await telegram_bot.app.stop()
            await telegram_bot.app.shutdown()
        except Exception as e:
            logger.error(f"Error stopping bot {bot_id}: {e}")
            raise
        finally:
            del self.bots[bot_id]
    
    async def _stop_all_bots(self):
        """Stop all bots"""
        bot_ids = list(self.bots.keys())
        for bot_id in bot_ids:
            await self._stop_bot(bot_id)
    
    def _run_loop(self):
        """Run event loop in background thread"""
        loop = None
        try:
            loop = asyncio.new_event_loop()
            self.loop = loop
            asyncio.set_event_loop(loop)
            loop.call_soon(self._loop_ready.set)
            loop.run_forever()
        except Exception as e:
            self._loop_start_error = e
            self._loop_ready.set()
            logger.error(f"Event loop error: {e}")
        finally:
            if loop is not None:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
                loop.close()
            with self._lifecycle_lock:
                self.running = False
            logger.info("Event loop closed")


# Global singleton
_runner: Optional[TelegramBotRunner] = None


def get_bot_runner() -> TelegramBotRunner:
    """Get or create the global bot runner instance"""
    global _runner
    if _runner is None:
        _runner = TelegramBotRunner()
    return _runner

