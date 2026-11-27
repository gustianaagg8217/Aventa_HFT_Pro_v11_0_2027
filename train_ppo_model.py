"""Compatibility training helper for PPO model creation.

This file is intentionally lightweight so that the GUI can train a PPO model
without requiring a full reinforcement learning stack.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import pandas as pd


def collect_historical_trades(
    symbol: str = "GOLD",
    days: int = 30,
    trade_db: Optional[Any] = None,
    bot_id: Optional[str] = None,
) -> pd.DataFrame:
    """Load real, completed trades for one symbol and time period."""
    if days <= 0:
        raise ValueError("days must be greater than zero")

    owns_database = trade_db is None
    if owns_database:
        from trade_database import TradeDatabase

        trade_db = TradeDatabase()

    try:
        trades = trade_db.get_trades(
            bot_id=bot_id,
            start_date=datetime.now() - timedelta(days=days),
        )
    finally:
        if owns_database:
            trade_db.close()

    requested_symbol = str(symbol).strip().upper()
    matching_trades = [
        dict(trade)
        for trade in trades
        if str(trade.get("symbol", "")).strip().upper() == requested_symbol
        and (bot_id is None or str(trade.get("bot_id")) == str(bot_id))
    ]
    return pd.DataFrame(matching_trades)


def generate_synthetic_trades(num_trades: int = 1000, symbol: str = "GOLD") -> pd.DataFrame:
    """Build a minimal trade-like dataset for PPO training fallback."""
    import numpy as np

    rng = np.random.default_rng(42)
    rows: List[Dict[str, Any]] = []
    for idx in range(num_trades):
        price = 2000.0 + rng.normal(0, 10.0)
        signal_strength = float(rng.uniform(-1.0, 1.0))
        pnl = float(rng.normal(0.0, 2.5))
        risk = float(rng.uniform(0.0, 1.0))
        action = 1 if signal_strength > 0.25 and risk < 0.75 else 0
        if pnl < -1.0 and signal_strength < 0.15:
            action = -1
        rows.append(
            {
                "symbol": symbol,
                "trade_id": idx,
                "entry_price": round(float(price), 5),
                "signal_strength": signal_strength,
                "pnl": pnl,
                "risk_level": risk,
                "trade_action": action,
                "position_age": float(rng.uniform(1, 120)),
                "volatility": float(rng.uniform(0.1, 10.0)),
            }
        )
    return pd.DataFrame(rows)


def load_bars_csv(path: str) -> pd.DataFrame:
    """Read OHLC bars from CSV (comma/semicolon/tab; MT5 export headers like <OPEN> work too)."""
    frame = pd.read_csv(path, sep=None, engine="python")
    frame.columns = [str(c).strip().strip("<>").lower() for c in frame.columns]
    missing = [c for c in ("open", "high", "low", "close") if c not in frame.columns]
    if missing:
        raise ValueError(f"CSV is missing required columns: {', '.join(missing)}")
    frame = frame[["open", "high", "low", "close"]].apply(pd.to_numeric, errors="coerce").dropna()
    if frame.empty:
        raise ValueError("CSV contains no usable OHLC rows")
    return frame.reset_index(drop=True)


def main(argv: Optional[List[str]] = None) -> int:
    """Train and validate a PPO position manager from a CSV of bars (no MT5/GUI needed).

    Example:
        python train_ppo_model.py --csv XAUUSD_M1.csv --bar-seconds 60 --spread 0.25 \\
            --out models/ppo_agent.pth
    """
    import argparse
    import json

    from ppo_agent import PPOTrainer

    parser = argparse.ArgumentParser(description=main.__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--csv", required=True, help="CSV with open,high,low,close columns")
    parser.add_argument("--out", default="models/ppo_agent.pth")
    parser.add_argument("--symbol", default="")
    parser.add_argument("--bar-seconds", type=float, default=60.0, help="bar length (M1=60)")
    parser.add_argument("--spread", type=float, default=0.0, help="round-trip cost in price units")
    parser.add_argument("--timesteps", type=int, default=200_000)
    parser.add_argument("--max-age", type=float, default=3600.0, help="position age limit, seconds")
    parser.add_argument("--rr", type=float, default=3.0, help="risk:reward of simulated entries")
    parser.add_argument("--sl-atr", type=float, default=1.75, help="typical SL distance in ATR")
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args(argv)

    bars = load_bars_csv(args.csv)
    config = {
        "ppo_max_position_age": args.max_age,
        "risk_management_rr_ratio": args.rr,
        "ppo_train_sl_atr": args.sl_atr,
        "ppo_train_timesteps": args.timesteps,
    }
    trainer = PPOTrainer(config)
    report = trainer.train_from_bars(
        bars["open"], bars["high"], bars["low"], bars["close"],
        bar_seconds=args.bar_seconds, symbol=args.symbol, spread_cost=args.spread,
        seed=args.seed, progress_cb=lambda frac, text: print(f"[{frac:5.1%}] {text}", flush=True),
    )
    trainer.agent.save_model(args.out)
    print(json.dumps(report.to_dict(), indent=2, default=str))
    print(f"\nModel saved to {args.out}")
    print("VALIDATED" if report.passed else f"NOT VALIDATED: {report.reason}")
    return 0 if report.passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
