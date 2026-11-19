import pytest

from telegram_bot_runner import TelegramBotRunner


class FakeUpdater:
    def __init__(self, fail=False):
        self.fail = fail
        self.running = False

    async def start_polling(self, **kwargs):
        if self.fail:
            raise RuntimeError("polling failed")
        self.running = True

    async def stop(self):
        self.running = False


class FakeApplication:
    def __init__(self, fail_polling=False):
        self.updater = FakeUpdater(fail_polling)
        self.initialized = False
        self.started = False
        self.stopped = False
        self.shutdown_called = False

    async def initialize(self):
        self.initialized = True

    async def start(self):
        self.started = True

    async def stop(self):
        self.stopped = True

    @property
    def running(self):
        return self.started and not self.stopped

    async def shutdown(self):
        self.shutdown_called = True


class FakeTelegramBot:
    def __init__(self, fail_polling=False):
        self.app = FakeApplication(fail_polling)


def test_add_bot_waits_until_background_event_loop_is_ready():
    runner = TelegramBotRunner()
    bot = FakeTelegramBot()
    try:
        runner.start()
        assert runner.add_bot("Bot_1", bot)
        assert bot.app.initialized
        assert bot.app.started
        assert "Bot_1" in runner.bots
    finally:
        runner.stop()
        if runner.thread is not None:
            runner.thread.join(timeout=2)
    assert runner.thread is None or not runner.thread.is_alive()
    assert bot.app.updater.running is False
    assert bot.app.shutdown_called


def test_add_bot_surfaces_polling_startup_failure_and_closes_coroutine():
    runner = TelegramBotRunner()
    bot = FakeTelegramBot(fail_polling=True)
    try:
        runner.start()
        with pytest.raises(RuntimeError, match="Failed to start Telegram bot Bot_1"):
            runner.add_bot("Bot_1", bot)
        assert "Bot_1" not in runner.bots
        assert bot.app.shutdown_called
    finally:
        runner.stop()
        if runner.thread is not None:
            runner.thread.join(timeout=2)
    assert runner.thread is None or not runner.thread.is_alive()
