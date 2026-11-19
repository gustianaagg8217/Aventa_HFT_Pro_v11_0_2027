"""Train the Exit ML model from historical candles for one bot configuration."""

from __future__ import annotations

import argparse
import json
import logging
import math
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import numpy as np

from config_manager import ConfigManager, SUPPORTED_TIMEFRAMES, timeframe_to_minutes
from exit_ml_predictor import EXIT_FEATURE_NAMES, ExitMLPredictor

logger = logging.getLogger(__name__)


def build_exit_training_dataset(
    rates: Any,
    config: Dict[str, Any],
    look_ahead: Optional[int] = None,
    min_holding: Optional[int] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Create long/short samples from bars and label adverse future moves."""
    candles = np.asarray(rates)
    if candles.dtype.names is None or not {"high", "low", "close"}.issubset(candles.dtype.names):
        raise ValueError("MT5 candle data must contain high, low, and close fields.")

    high = np.asarray(candles["high"], dtype=np.float64)
    low = np.asarray(candles["low"], dtype=np.float64)
    close = np.asarray(candles["close"], dtype=np.float64)
    if len(close) == 0 or not (
        np.isfinite(high).all() and np.isfinite(low).all() and np.isfinite(close).all()
    ):
        raise ValueError("MT5 candle data is empty or contains non-finite prices.")
    if np.any(high < low):
        raise ValueError("MT5 candle data contains a high below its low.")

    atr_period = int(config.get("atr_period", 14))
    momentum_period = int(config.get("momentum_period", 5))
    look_ahead = int(look_ahead if look_ahead is not None else config.get("exit_ml_look_ahead", 10))
    min_holding = int(min_holding if min_holding is not None else config.get("exit_ml_min_holding", 3))
    timeframe = str(config.get("timeframe", "M5")).strip().upper()
    if atr_period < 1 or momentum_period < 1 or look_ahead < 1 or min_holding < 1:
        raise ValueError("ATR, momentum, look-ahead, and minimum-holding periods must be positive.")
    if timeframe not in SUPPORTED_TIMEFRAMES:
        raise ValueError(f"Unsupported bot timeframe: {timeframe}")
    timeframe_minutes = timeframe_to_minutes(timeframe)

    previous_close = np.roll(close, 1)
    previous_close[0] = close[0]
    true_range = np.maximum.reduce(
        (high - low, np.abs(high - previous_close), np.abs(low - previous_close))
    )
    atr = np.full(len(close), np.nan, dtype=np.float64)
    if len(close) > atr_period:
        atr[atr_period] = np.mean(true_range[1:atr_period + 1])
        for index in range(atr_period + 1, len(close)):
            atr[index] = (
                atr[index - 1] * (atr_period - 1) + true_range[index]
            ) / atr_period

    first_evaluation = max(atr_period, momentum_period, min_holding)
    evaluation_indices = np.arange(
        first_evaluation,
        len(close) - look_ahead,
        dtype=np.int64,
    )
    if evaluation_indices.size:
        valid = np.isfinite(atr[evaluation_indices]) & (atr[evaluation_indices] > 0)
        evaluation_indices = evaluation_indices[valid]
    if not evaluation_indices.size:
        raise ValueError("Not enough valid candles to create Exit ML training samples.")

    current_prices = close[evaluation_indices]
    current_atr = atr[evaluation_indices]
    candle_momentum = (
        close[evaluation_indices] - close[evaluation_indices - momentum_period]
    ) / current_atr
    low_windows = np.lib.stride_tricks.sliding_window_view(low[1:], look_ahead)
    high_windows = np.lib.stride_tricks.sliding_window_view(high[1:], look_ahead)
    future_lows = np.min(low_windows[evaluation_indices], axis=1)
    future_highs = np.max(high_windows[evaluation_indices], axis=1)
    feature_batches = []
    label_batches = []
    index_batches = []
    max_holding = max(min_holding, look_ahead)

    for holding_bars in range(min_holding, max_holding + 1):
        price_change_atr = (
            current_prices - close[evaluation_indices - holding_bars]
        ) / current_atr
        common_features = (
            np.full(current_atr.shape, holding_bars * timeframe_minutes),
            current_atr,
            candle_momentum,
        )
        long_features = np.column_stack((
            price_change_atr,
            np.abs(price_change_atr),
            common_features[0],
            common_features[1],
            common_features[2],
        ))
        short_features = np.column_stack((
            -price_change_atr,
            np.abs(price_change_atr),
            common_features[0],
            common_features[1],
            common_features[2],
        ))
        feature_batches.append(np.stack((long_features, short_features), axis=1).reshape(-1, 5))

        long_exits = future_lows <= current_prices - current_atr
        short_exits = future_highs >= current_prices + current_atr
        label_batches.append(np.stack((long_exits, short_exits), axis=1).reshape(-1).astype(np.int8))
        index_batches.append(np.repeat(evaluation_indices, 2))

    features = np.concatenate(feature_batches)
    labels = np.concatenate(label_batches)
    sample_indices = np.concatenate(index_batches)
    if features.shape[1] != len(EXIT_FEATURE_NAMES):
        raise RuntimeError("Internal Exit ML feature layout does not match the model.")
    return (
        features,
        labels,
        sample_indices,
    )


def _load_mt5_rates(config: Dict[str, Any], days: int):
    import MetaTrader5 as mt5

    symbol = str(config.get("symbol", "")).strip()
    timeframe = str(config.get("timeframe", "M5")).strip().upper()
    if not symbol:
        raise ValueError("The selected bot configuration has no trading symbol.")
    if timeframe not in SUPPORTED_TIMEFRAMES:
        raise ValueError(f"Unsupported bot timeframe: {timeframe}")
    if days < 1:
        raise ValueError("Training history days must be at least one.")

    timeframe_code = getattr(mt5, f"TIMEFRAME_{timeframe}", None)
    if timeframe_code is None:
        raise RuntimeError(f"MT5 does not expose TIMEFRAME_{timeframe}.")

    already_connected = mt5.terminal_info() is not None
    initialized_here = False
    try:
        if not already_connected:
            terminal_path = str(config.get("mt5_path", "")).strip()
            initialized = mt5.initialize(path=terminal_path) if terminal_path else mt5.initialize()
            if not initialized:
                raise RuntimeError(
                    f"MT5 initialization failed: {mt5.last_error()}. "
                    "Open MetaTrader 5 and verify the configured terminal path."
                )
            initialized_here = True

        if not mt5.symbol_select(symbol, True):
            raise RuntimeError(
                f"MT5 could not select symbol '{symbol}': {mt5.last_error()}."
            )

        look_ahead = int(config.get("exit_ml_look_ahead", 10))
        min_holding = int(config.get("exit_ml_min_holding", 3))
        atr_period = int(config.get("atr_period", 14))
        momentum_period = int(config.get("momentum_period", 5))
        bars_per_day = 24 * 60 / timeframe_to_minutes(timeframe)
        count = min(
            100000,
            math.ceil(days * bars_per_day)
            + atr_period + momentum_period + max(look_ahead, min_holding) + 2,
        )
        rates = mt5.copy_rates_from_pos(symbol, timeframe_code, 1, count)
        if rates is None or len(rates) == 0:
            raise RuntimeError(
                f"MT5 returned no historical candles for {symbol} {timeframe}: "
                f"{mt5.last_error()}."
            )
        logger.info("Loaded %d closed %s candles for %s.", len(rates), timeframe, symbol)
        return rates, initialized_here
    except Exception:
        if initialized_here:
            mt5.shutdown()
        raise


def train_exit_ml_system(
    config: Optional[Dict[str, Any]] = None,
    days: int = 30,
) -> bool:
    """Train and save an Exit ML model using the supplied bot configuration."""
    import MetaTrader5 as mt5

    if config is None:
        config = dict(ConfigManager.DEFAULT_CONFIG)
    else:
        config = dict(config)
    config.setdefault("symbol", ConfigManager.DEFAULT_CONFIG["symbol"])
    config.setdefault("timeframe", ConfigManager.DEFAULT_CONFIG["timeframe"])
    config.setdefault("exit_ml_model_path", "models/exit_ml_model.pkl")
    config.setdefault("exit_ml_confidence_threshold", 0.7)
    config.setdefault("exit_ml_look_ahead", 10)
    config.setdefault("exit_ml_min_holding", 3)

    model_path = Path(config["exit_ml_model_path"])
    if not model_path.is_absolute():
        model_path = Path.cwd() / model_path
    config["exit_ml_model_path"] = str(model_path)

    logger.info(
        "Training Exit ML for %s %s (look-ahead=%s, min-holding=%s bars).",
        config["symbol"],
        config["timeframe"],
        config["exit_ml_look_ahead"],
        config["exit_ml_min_holding"],
    )
    rates, initialized_here = _load_mt5_rates(config, int(days))
    try:
        features, labels, sample_indices = build_exit_training_dataset(rates, config)
        exit_predictor = ExitMLPredictor(config)
        exit_predictor.train(
            features,
            labels,
            sample_indices=sample_indices,
            purge_bars=int(config["exit_ml_look_ahead"]),
        )
        exit_predictor.save_model(str(model_path))
    finally:
        if initialized_here:
            mt5.shutdown()

    stats = exit_predictor.get_performance_stats()
    summary = {
        "training_date": datetime.now().isoformat(),
        "symbol": config["symbol"],
        "timeframe": config["timeframe"],
        "training_days": int(days),
        "model_path": str(model_path),
        "performance_stats": stats,
    }
    summary_path = model_path.parent / "exit_ml_training_summary.json"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    with summary_path.open("w", encoding="utf-8") as summary_file:
        json.dump(summary, summary_file, indent=2)
    logger.info(
        "Exit ML model saved to %s; %d samples, %d EXIT labels, validation balanced accuracy %.3f.",
        model_path,
        stats["samples"],
        stats["exit_samples"],
        stats["validation_balanced_accuracy"],
    )
    return True


def _read_config_file(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as config_file:
        config = json.load(config_file)
    if not isinstance(config, dict):
        raise ValueError("Training config file must contain a JSON object.")
    return config


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Train Exit ML from selected bot's MT5 candles.")
    parser.add_argument("--config-file", help="JSON file containing the selected bot's training settings.")
    parser.add_argument("--days", type=int, default=30, help="Number of days of closed candles to load.")
    arguments = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s.%(msecs)03d - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    try:
        config = _read_config_file(arguments.config_file) if arguments.config_file else None
        train_exit_ml_system(config=config, days=arguments.days)
        return 0
    except Exception as exc:
        logger.exception("Exit ML training failed: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
