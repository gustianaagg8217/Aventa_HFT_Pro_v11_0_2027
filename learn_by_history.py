"""
Learn by History module for Aventa_HFT_Pro_2026_v10_1

HistoryLearningEngine:
- Loads MT5 Excel history reports (ReportHistory-XXXX.xlsx)
- Validates, cleans and normalizes trades
- Classifies trades (result, direction, session, holding type)
- Computes performance metrics
- Detects common trading mistakes and quantifies their impact
- Generates rule-based corrective suggestions
- Produces human-readable pre-trading recommendations
- Exports ML-ready datasets to Excel and CSV

Usage example:
    engine = HistoryLearningEngine()
    engine.run_all(
        input_path="ReportHistory-2026-01-01.xlsx",
        output_excel="LearnByHistory_Result.xlsx",
        output_csv="learn_by_history_ml.csv"
    )

No hard-coded paths. Configurable thresholds available through the `config` argument.
"""

from __future__ import annotations
from copy import deepcopy
import pandas as pd
import numpy as np
import logging
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple
from dataclasses import dataclass, asdict
import math

# Logger setup
logger = logging.getLogger("HistoryLearningEngine")
if not logger.handlers:
    ch = logging.StreamHandler()
    formatter = logging.Formatter("[%(levelname)s] %(message)s")
    ch.setFormatter(formatter)
    logger.addHandler(ch)
logger.setLevel(logging.INFO)


def build_recommended_config(
    current_config: Dict[str, Any],
    metrics: Dict[str, Any],
    history_days: int,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Create a non-destructive, conservative config recommendation from history."""
    recommended_config = deepcopy(current_config)
    suggestions: List[Dict[str, Any]] = []

    total_trades = int(metrics.get("total_trades") or 0)
    if total_trades < 30:
        suggestions.append({
            "kind": "warning",
            "message": (
                f"Only {total_trades} trades are available; at least 30 are required "
                "before suggesting configuration changes."
            ),
        })
        return recommended_config, suggestions

    expectancy = metrics.get("expectancy")
    profit_factor = metrics.get("profit_factor")
    negative_performance = (
        isinstance(expectancy, (int, float))
        and expectancy < 0
    ) or (
        isinstance(profit_factor, (int, float))
        and profit_factor < 1
    )

    if negative_performance:
        changes = (
            ("dry_run_enabled", True,
             "The report has negative expectancy or profit factor below 1; keep the next run in simulation."),
            ("use_risk_per_trade", True,
             "Enable the configured per-trade risk limit without increasing its percentage."),
            ("use_consecutive_loss_protection", True,
             "Enable the configured consecutive-loss guard."),
            ("use_floating_loss_protection", True,
             "Enable the existing floating/daily loss protection."),
            ("use_total_open_risk_protection", True,
             "Enable the existing cap on combined open risk."),
        )
        for key, proposed_value, reason in changes:
            current_value = recommended_config.get(key, False)
            if bool(current_value) != proposed_value:
                recommended_config[key] = proposed_value
                suggestions.append({
                    "kind": "setting",
                    "key": key,
                    "current": current_value,
                    "recommended": proposed_value,
                    "message": reason,
                })

    if isinstance(expectancy, (int, float)) and expectancy < 0:
        daily_loss_budget = current_config.get("max_daily_loss")
        if isinstance(daily_loss_budget, (int, float)) and daily_loss_budget > 0:
            suggested_daily_trades = max(
                1,
                int(daily_loss_budget / abs(expectancy)),
            )
            current_daily_trades = current_config.get("max_daily_trades")
            if (
                isinstance(current_daily_trades, (int, float))
                and current_daily_trades > suggested_daily_trades
            ):
                recommended_config["max_daily_trades"] = suggested_daily_trades
                suggestions.append({
                    "kind": "setting",
                    "key": "max_daily_trades",
                    "current": current_daily_trades,
                    "recommended": suggested_daily_trades,
                    "message": (
                        f"Estimated from the configured daily loss budget ({daily_loss_budget:.2f}) "
                        f"divided by the observed loss expectancy ({expectancy:.2f} per trade). "
                        "This is a provisional cap, not a guarantee of limiting losses."
                    ),
                })

    max_consecutive_losses = metrics.get("max_consecutive_losses")
    current_loss_limit = current_config.get("max_consecutive_loss")
    if (
        isinstance(max_consecutive_losses, (int, float))
        and max_consecutive_losses > 0
        and isinstance(current_loss_limit, (int, float))
        and current_loss_limit > max(1, int(max_consecutive_losses * 0.5))
    ):
        suggested_loss_limit = max(1, int(max_consecutive_losses * 0.5))
        recommended_config["max_consecutive_loss"] = suggested_loss_limit
        suggestions.append({
            "kind": "setting",
            "key": "max_consecutive_loss",
            "current": current_loss_limit,
            "recommended": suggested_loss_limit,
            "message": (
                f"Set the loss-streak guard to half the longest losing streak observed "
                f"({int(max_consecutive_losses)} trades)."
            ),
        })

    average_win = metrics.get("avg_win")
    average_loss = metrics.get("avg_loss_abs")
    if (
        isinstance(average_win, (int, float))
        and isinstance(average_loss, (int, float))
        and average_win > 0
        and average_loss >= average_win * 2
    ):
        suggestions.append({
            "kind": "warning",
            "message": (
                f"Average loss ({average_loss:.2f}) is at least twice the average win "
                f"({average_win:.2f}). Review stop/target execution; this report cannot "
                "reliably optimize SL/TP because it does not contain those fields."
            ),
        })

    max_drawdown = metrics.get("max_drawdown")
    configured_daily_loss = current_config.get("max_daily_loss")
    if (
        isinstance(max_drawdown, (int, float))
        and isinstance(configured_daily_loss, (int, float))
        and configured_daily_loss > 0
        and abs(max_drawdown) > configured_daily_loss
    ):
        suggestions.append({
            "kind": "warning",
            "message": (
                f"Reported drawdown ({abs(max_drawdown):.2f}) exceeds configured "
                f"max_daily_loss ({configured_daily_loss:.2f}). Verify that the report "
                "belongs to this bot and that the limit was active; the report does not "
                "identify a bot magic number."
            ),
        })

    if history_days <= 1:
        suggestions.append({
            "kind": "warning",
            "message": (
                "The report covers only one trading day. Entry, indicator, TP/SL, and "
                "lot-size parameters are therefore left unchanged; validate safeguards "
                "over a longer period and in demo before live use."
            ),
        })

    if not suggestions:
        suggestions.append({
            "kind": "info",
            "message": (
                "No configuration changes were indicated by these summary metrics. "
                "This is not evidence that the strategy is profitable."
            ),
        })

    return recommended_config, suggestions


DEFAULT_MANDATORY_COLUMNS = [
    "Ticket",
    "Open Time",
    "Close Time",
    "Type",
    "Volume",
    "Symbol",
    "Open Price",
    "Close Price",
    "Profit",
    "Commission",
    "Swap",
]


@dataclass
class MistakeRecord:
    mistake_type: str
    frequency: int
    impact_on_profit: float
    sample_trades: List[int]


class HistoryLearningEngine:
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        """
        Initialize the engine with optional configuration.

        Config keys (all optional, shown with defaults):
        - sessions: dict with labels -> (start_hour, end_hour) UTC-local interpretation
        - scalping_seconds: 300 (5 minutes)
        - intraday_seconds: 86400 (24 hours)
        - min_rr_threshold: 1.2
        - overtrading_threshold_multiplier: 3 (times median trades per session to flag)
        - revenge_time_seconds: 3600 (1 hour) - trade after a loss within this window considered revenge candidate
        - rr_warning_threshold: 1.0 (R:R below this triggers flag)
        - sl_close_pct: 0.001 (0.1%) treat as SL too close (relative to price)
        - min_trades_for_stats: 10
        """
        self.config = {
            "sessions": {
                "Asia": (0, 8),     # 00:00 - 08:00
                "London": (7, 16),  # 07:00 - 16:00
                "NewYork": (13, 22) # 13:00 - 22:00
            },
            "scalping_seconds": 300,
            "intraday_seconds": 86400,
            "min_rr_threshold": 1.2,
            "overtrading_threshold_multiplier": 3,
            "revenge_time_seconds": 3600,
            "rr_warning_threshold": 1.0,
            "sl_close_pct": 0.0005,
            "min_trades_for_stats": 10,
        }
        if config:
            self.config.update(config)

        # Internal state
        self.df: Optional[pd.DataFrame] = None
        self.metrics: Dict[str, Any] = {}
        self.mistakes: List[MistakeRecord] = []
        self.recommendations: List[str] = []
        self.ml_dataset: Optional[pd.DataFrame] = None

    # ----------------------------
    # STEP 1: LOAD & VALIDATE
    # ----------------------------
    def load_excel(self, path: str, sheet_name: Optional[str] = 0) -> pd.DataFrame:
        """
        Load Excel file into pandas DataFrame.
        """
        path_obj = Path(path)
        if not path_obj.exists():
            logger.error("Input file does not exist: %s", path)
            raise FileNotFoundError(path)

        logger.info("Loading Excel file: %s", path)
        df = pd.read_excel(path_obj, sheet_name=sheet_name, engine="openpyxl")
        self.df = df.copy()
        return self.df

    def validate_and_prepare(self) -> None:
        """
        Validate mandatory columns, handle missing/malformed rows, convert time columns.
        Mutates self.df.
        """
        if self.df is None:
            raise RuntimeError("No data loaded. Call load_excel() first.")

        df = self.df

        # Normalize column names trimming spaces
        df.columns = [c.strip() if isinstance(c, str) else c for c in df.columns]

        # Check mandatory columns
        missing = [c for c in DEFAULT_MANDATORY_COLUMNS if c not in df.columns]
        if missing:
            logger.error("Missing mandatory columns: %s", missing)
            raise ValueError(f"Missing mandatory columns: {missing}")

        # Drop completely empty rows
        initial_count = len(df)
        df = df.dropna(how="all")
        logger.info("Dropped %d empty rows", initial_count - len(df))

        # Convert times
        for tcol in ["Open Time", "Close Time"]:
            # Some MT5 exports have times as strings like '2026.01.01 12:34'
            df[tcol] = pd.to_datetime(df[tcol], errors="coerce")
        # Remove rows with invalid times
        invalid_times = df["Open Time"].isna() | df["Close Time"].isna()
        if invalid_times.any():
            logger.warning("Removing %d rows with invalid open/close times", invalid_times.sum())
            df = df.loc[~invalid_times].copy()

        # Coerce numeric columns
        numeric_cols = ["Volume", "Open Price", "Close Price", "Stop Loss", "Take Profit", "Profit", "Commission", "Swap", "Balance", "Equity"]
        for col in numeric_cols:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")

        # Ensure Type values are upper-case normalized
        df["Type"] = df["Type"].astype(str).str.upper().str.strip()

        # Assign back
        self.df = df.reset_index(drop=True)
        logger.info("Validation complete. %d trades available.", len(self.df))

    # ----------------------------
    # STEP 2: CLEANING & NORMALIZATION
    # ----------------------------
    def clean_and_normalize(self) -> None:
        """
        Remove invalid trades and add normalized columns: net_profit, trade_duration_seconds, lot_size, price_move
        """
        if self.df is None:
            raise RuntimeError("No data loaded. Call load_excel() first.")
        df = self.df

        # Remove invalid trades
        invalid_volume = (df["Volume"].isna()) | (df["Volume"] <= 0)
        invalid_prices = (df["Open Price"].isna()) | (df["Close Price"].isna()) | (df["Open Price"] == 0)
        invalid = invalid_volume | invalid_prices
        if invalid.any():
            logger.warning("Removing %d invalid trades (zero volume or missing/zero prices)", invalid.sum())
            df = df.loc[~invalid].copy()

        # Net profit includes commission and swap already usually included in Profit, but we'll calculate canonical_net_profit
        # canonical_net_profit = Profit + Commission + Swap if Profit excludes them, otherwise this will double count.
        # To be safe, create both:
        df["canonical_net_profit"] = df["Profit"].fillna(0) + df.get("Commission", 0).fillna(0) + df.get("Swap", 0).fillna(0)

        # Trade duration
        df["trade_duration_seconds"] = (df["Close Time"] - df["Open Time"]).dt.total_seconds().fillna(0).astype(float)

        # Lot size
        df["lot_size"] = df["Volume"].astype(float)

        # Price movement (absolute and signed)
        df["price_move"] = df["Close Price"] - df["Open Price"]
        df["price_move_pct"] = df["price_move"] / df["Open Price"].replace(0, np.nan)

        # Risk (distance to SL) and potential reward (distance to TP) when available
        df["sl_distance"] = np.nan
        df["tp_distance"] = np.nan
        if "Stop Loss" in df.columns:
            df["sl_distance"] = (df["Open Price"] - df["Stop Loss"]).abs()
        if "Take Profit" in df.columns:
            df["tp_distance"] = (df["Take Profit"] - df["Open Price"]).abs()

        # R:R estimate where distances available (if sl_distance = 0 or NA, set NA)
        df["rr_estimated"] = np.where(
            (df["sl_distance"].notna()) & (df["sl_distance"] > 0) & (df["tp_distance"].notna()),
            df["tp_distance"] / df["sl_distance"],
            np.nan
        )

        # Save back
        self.df = df.reset_index(drop=True)
        logger.info("Cleaning & normalization complete. %d trades remain.", len(self.df))

    # ----------------------------
    # STEP 3: TRADE CLASSIFICATION
    # ----------------------------
    def classify_trades(self) -> None:
        """
        Classify each trade: Result (WIN/LOSS/BREAKEVEN), Direction (BUY/SELL), Session, Holding type
        """
        if self.df is None:
            raise RuntimeError("No data loaded. Call load_excel() first.")
        df = self.df

        # Result
        df["result"] = np.where(df["canonical_net_profit"] > 0, "WIN",
                                np.where(df["canonical_net_profit"] < 0, "LOSS", "BREAKEVEN"))

        # Direction (ensure BUY/SELL)
        df["direction"] = df["Type"].str.upper().map(lambda s: "BUY" if "BUY" in s else ("SELL" if "SELL" in s else "UNKNOWN"))

        # Session based on open hour (assumes times in same timezone or UTC)
        def session_label(ts):
            if pd.isna(ts):
                return "Unknown"
            hour = int(ts.hour)
            for label, (start, end) in self.config["sessions"].items():
                # handle wrap-around
                if start <= end:
                    if start <= hour < end:
                        return label
                else:
                    if hour >= start or hour < end:
                        return label
            return "Other"

        df["session"] = df["Open Time"].apply(session_label)

        # Holding type
        def holding_type(seconds: float) -> str:
            if seconds < self.config["scalping_seconds"]:
                return "Scalping"
            if seconds <= self.config["intraday_seconds"]:
                return "Intraday"
            return "Swing"

        df["holding_type"] = df["trade_duration_seconds"].apply(lambda s: holding_type(float(s if not np.isnan(s) else 0)))

        # R:R realized: realized price movement relative to risk to SL if SL present
        def realized_rr(row):
            if pd.isna(row.get("sl_distance")) or row.get("sl_distance") == 0:
                return np.nan
            # reward achieved = price_move in direction of trade
            direction = row.get("direction")
            price_move = row.get("price_move")
            reward = price_move if direction == "BUY" else -price_move
            # risk distance positive
            risk = row.get("sl_distance")
            return reward / risk if risk and (not np.isnan(risk)) else np.nan

        df["rr_realized"] = df.apply(realized_rr, axis=1)

        self.df = df.reset_index(drop=True)
        logger.info("Classification complete.")

    # ----------------------------
    # STEP 4: PERFORMANCE METRICS
    # ----------------------------
    def compute_performance_metrics(self) -> Dict[str, Any]:
        """
        Compute comprehensive performance metrics and store in self.metrics
        """
        if self.df is None:
            raise RuntimeError("No data loaded. Call load_excel() first.")
        df = self.df

        total = len(df)
        wins = df[df["result"] == "WIN"]
        losses = df[df["result"] == "LOSS"]
        breakeven = df[df["result"] == "BREAKEVEN"]

        win_rate = len(wins) / total if total > 0 else np.nan
        loss_rate = len(losses) / total if total > 0 else np.nan
        avg_win = wins["canonical_net_profit"].mean() if not wins.empty else 0.0
        avg_loss = losses["canonical_net_profit"].mean() if not losses.empty else 0.0  # negative value
        avg_loss_abs = abs(avg_loss) if avg_loss != 0 else 0.0
        risk_reward = (avg_win / avg_loss_abs) if avg_loss_abs > 0 else np.nan

        expectancy = win_rate * avg_win - loss_rate * avg_loss_abs

        # Profit factor = gross profit / gross loss
        gross_profit = wins["canonical_net_profit"].sum() if not wins.empty else 0.0
        gross_loss = abs(losses["canonical_net_profit"].sum()) if not losses.empty else 0.0
        profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else np.inf

        # Max drawdown from equity/balance if available else from cumulative profit
        max_drawdown = np.nan
        if "Balance" in df.columns and df["Balance"].notna().any():
            # Assume rows are chronological; if not, sort by Close Time
            bal = df.sort_values("Close Time")["Balance"].ffill().dropna()
            cummax = bal.cummax()
            drawdown = (bal - cummax)
            max_drawdown = drawdown.min() if not drawdown.empty else np.nan
        else:
            # cumulative profit
            cum = df["canonical_net_profit"].cumsum()
            cummax = cum.cummax()
            drawdown = cum - cummax
            max_drawdown = drawdown.min() if not drawdown.empty else np.nan

        # Consecutive wins & losses
        seq = []
        last = None
        count = 0
        for res in df["result"]:
            if res == last:
                count += 1
            else:
                if last is not None:
                    seq.append((last, count))
                last = res
                count = 1
        if last is not None:
            seq.append((last, count))
        max_consec_wins = max((c for r, c in seq if r == "WIN"), default=0)
        max_consec_losses = max((c for r, c in seq if r == "LOSS"), default=0)

        # Save metrics
        self.metrics = {
            "total_trades": int(total),
            "wins": int(len(wins)),
            "losses": int(len(losses)),
            "breakeven": int(len(breakeven)),
            "win_rate": float(win_rate) if not math.isnan(win_rate) else None,
            "loss_rate": float(loss_rate) if not math.isnan(loss_rate) else None,
            "avg_win": float(avg_win),
            "avg_loss": float(avg_loss),
            "avg_loss_abs": float(avg_loss_abs),
            "risk_reward_estimate": float(risk_reward) if not (risk_reward is None or np.isnan(risk_reward)) else None,
            "expectancy": float(expectancy),
            "max_drawdown": float(max_drawdown) if not (max_drawdown is None or np.isnan(max_drawdown)) else None,
            "profit_factor": float(profit_factor) if not (profit_factor is None or np.isnan(profit_factor)) else None,
            "max_consecutive_wins": int(max_consec_wins),
            "max_consecutive_losses": int(max_consec_losses),
        }
        logger.info("Performance metrics computed: %s", {k: self.metrics[k] for k in ("total_trades", "win_rate", "avg_win", "avg_loss_abs")})
        return self.metrics

    # ----------------------------
    # STEP 5: ERROR & MISTAKE DETECTION
    # ----------------------------
    def detect_mistakes(self) -> List[MistakeRecord]:
        """
        Detect common trading mistakes and quantify frequency/impact.
        Returns list of MistakeRecord dataclasses.
        """
        if self.df is None:
            raise RuntimeError("No data loaded. Call load_excel() first.")
        df = self.df.copy()
        mistakes: List[MistakeRecord] = []

        total_trades = len(df)

        # Overtrading: session trades >> median trades per session
        trades_per_session = df.groupby("session").size()
        median_per_session = trades_per_session.median() if not trades_per_session.empty else 0
        overtrade_threshold = median_per_session * self.config["overtrading_threshold_multiplier"]
        overtrade_sessions = trades_per_session[trades_per_session > overtrade_threshold]
        if not overtrade_sessions.empty:
            affected = df[df["session"].isin(overtrade_sessions.index)]
            freq = len(affected)
            impact = affected["canonical_net_profit"].sum()
            mistakes.append(MistakeRecord("Overtrading", int(freq), float(impact), affected["Ticket"].tolist()))
            logger.info("Detected Overtrading in sessions: %s", list(overtrade_sessions.index))

        # Revenge trading: trade after loss with bigger lot within revenge_time_seconds
        revenge_window = pd.Timedelta(seconds=self.config["revenge_time_seconds"])
        df_sorted = df.sort_values("Open Time").reset_index(drop=True)
        revenge_flags = []
        for i in range(1, len(df_sorted)):
            prev = df_sorted.loc[i - 1]
            cur = df_sorted.loc[i]
            time_diff = cur["Open Time"] - prev["Close Time"]
            if (prev["canonical_net_profit"] < 0) and (cur["lot_size"] > prev["lot_size"]) and (time_diff <= revenge_window):
                revenge_flags.append(i)
        if revenge_flags:
            affected = df_sorted.loc[revenge_flags]
            mistakes.append(MistakeRecord("Revenge Trading", int(len(affected)), float(affected["canonical_net_profit"].sum()), affected["Ticket"].tolist()))
            logger.info("Detected %d revenge trades", len(affected))

        # Poor R:R: realized R:R < min_rr_threshold on losses or generally
        rr_bad = df[(df["rr_realized"].notna()) & (df["rr_realized"] < self.config["min_rr_threshold"])]
        if not rr_bad.empty:
            mistakes.append(MistakeRecord("Poor R:R", int(len(rr_bad)), float(rr_bad["canonical_net_profit"].sum()), rr_bad["Ticket"].tolist()))
            logger.info("Detected %d trades with poor R:R", len(rr_bad))

        # Holding losers too long: losing trades with duration > median duration of winners * factor
        if not df[df["result"] == "WIN"].empty:
            median_winner_duration = df[df["result"] == "WIN"]["trade_duration_seconds"].median()
            long_loser_factor = 3
            long_losers = df[(df["result"] == "LOSS") & (df["trade_duration_seconds"] > (median_winner_duration * long_loser_factor))]
            if not long_losers.empty:
                mistakes.append(MistakeRecord("Holding losers too long", int(len(long_losers)), float(long_losers["canonical_net_profit"].sum()), long_losers["Ticket"].tolist()))
                logger.info("Detected %d long-held losing trades", len(long_losers))

        # Cutting winners too early: winners with duration << median winner duration and small profit
        winners = df[df["result"] == "WIN"]
        if not winners.empty:
            median_win_duration = winners["trade_duration_seconds"].median()
            short_winners = winners[(winners["trade_duration_seconds"] < (median_win_duration * 0.5)) & (winners["canonical_net_profit"] < (winners["canonical_net_profit"].quantile(0.25)))]
            if not short_winners.empty:
                mistakes.append(MistakeRecord("Cutting winners too early", int(len(short_winners)), float(short_winners["canonical_net_profit"].sum()), short_winners["Ticket"].tolist()))
                logger.info("Detected %d possibly-cut winners", len(short_winners))

        # SL too close: SL distance relative to price smaller than threshold
        if "sl_distance" in df.columns:
            sl_close = df[(df["sl_distance"].notna()) & (df["sl_distance"] / df["Open Price"].abs() < self.config["sl_close_pct"])]
            if not sl_close.empty:
                mistakes.append(MistakeRecord("SL too close", int(len(sl_close)), float(sl_close["canonical_net_profit"].sum()), sl_close["Ticket"].tolist()))
                logger.info("Detected %d trades with very close SL", len(sl_close))

        # Poor R:R flagged losses (loss > average win)
        avg_win = self.metrics.get("avg_win", 0)
        poor_rr_losses = df[(df["canonical_net_profit"] < 0) & (abs(df["canonical_net_profit"]) > (avg_win if avg_win > 0 else np.inf))]
        if not poor_rr_losses.empty:
            mistakes.append(MistakeRecord("Poor R:R realized (loss > avg_win)", int(len(poor_rr_losses)), float(poor_rr_losses["canonical_net_profit"].sum()), poor_rr_losses["Ticket"].tolist()))
            logger.info("Detected %d losses larger than average win", len(poor_rr_losses))

        # Overtrading by total per day
        df["open_date"] = df["Open Time"].dt.date
        trades_per_day = df.groupby("open_date").size()
        median_per_day = trades_per_day.median() if not trades_per_day.empty else 0
        overtrade_days = trades_per_day[trades_per_day > (median_per_day * self.config["overtrading_threshold_multiplier"])]
        if not overtrade_days.empty:
            affected = df[df["open_date"].isin(overtrade_days.index)]
            mistakes.append(MistakeRecord("Daily Overtrading", int(len(affected)), float(affected["canonical_net_profit"].sum()), affected["Ticket"].tolist()))
            logger.info("Detected overtrading on %d days", len(overtrade_days))

        # Save
        self.mistakes = mistakes
        return mistakes

    # ----------------------------
    # STEP 6: WHAT SHOULD HAVE BEEN DONE
    # ----------------------------
    def generate_corrections(self) -> List[Dict[str, Any]]:
        """
        For each mistake record, produce human-readable explanation and rule-based correction logic.
        Returns list of dicts with keys: mistake_type, explanation, correction_rule
        """
        corrections: List[Dict[str, Any]] = []

        for m in self.mistakes:
            if m.mistake_type == "Overtrading" or m.mistake_type == "Daily Overtrading":
                explanation = f"Too many trades in short time increases transaction costs and degrades decision quality ({m.frequency} trades)."
                correction = {
                    "rule": "Max trades per session = median_session_trades * 1.5 (or a configured cap).",
                    "example": "If median session trades = 4 -> cap = 6",
                    "enforcement": "Block new trades when current_session_trades >= cap; pause trading for X minutes after cap hit."
                }
            elif m.mistake_type == "Revenge Trading":
                explanation = "Taking larger trades immediately after a loss often increases drawdown risk and is emotionally driven."
                correction = {
                    "rule": f"After a loss, do not increase lot size for the next {int(self.config['revenge_time_seconds']/60)} minutes. Prefer flat or reduced sizing.",
                    "example": "After any loss -> wait 30-60 minutes or skip next N trades",
                    "enforcement": "Enforce max lot multiplier after loss (e.g., <=1.0x previous lot) for a cooldown period."
                }
            elif m.mistake_type == "Poor R:R":
                explanation = "Trades entered with low expected reward relative to risk reduce expectancy."
                correction = {
                    "rule": f"Filter out trades where estimated or planned R:R < {self.config['min_rr_threshold']}.",
                    "example": "If R:R estimated = 0.8 -> skip trade",
                    "enforcement": "Reject trade orders where rr_estimated < threshold unless overridden with high-confidence signal."
                }
            elif m.mistake_type == "Holding losers too long":
                explanation = "Letting losers run beyond reasonable thresholds increases loss size."
                correction = {
                    "rule": "If trade is losing and duration > median_win_duration * 3 -> consider manual close or hard stop.",
                    "example": "If losing after 3x typical winner duration -> close or reduce position.",
                    "enforcement": "Auto-timer to review/close losing trades based on duration and loss size."
                }
            elif m.mistake_type == "Cutting winners too early":
                explanation = "Closing small winners prematurely caps gains and lowers expectancy."
                correction = {
                    "rule": "Scale out winners instead of flat close; use trailing stops or target hold time > 50% median winner duration.",
                    "example": "If winner would profit > median profit by holding longer -> take partial profit and trail SL.",
                    "enforcement": "Partial close at first target followed by trailing stop for the rest."
                }
            elif m.mistake_type == "SL too close":
                explanation = "Stop Loss very close to entry may trigger frequent noise-stops."
                correction = {
                    "rule": f"Enforce minimum SL distance of {self.config['sl_close_pct']*100:.3f}% of price (or use volatility measure).",
                    "example": "If price=1.2000 and sl_close_pct=0.0005 -> min SL distance=0.0006 -> set SL accordingly.",
                    "enforcement": "Reject orders where |open - SL|/open < sl_close_pct unless high-confidence reason."
                }
            elif m.mistake_type == "Poor R:R realized (loss > avg_win)":
                explanation = "Losses larger than average winning amount undermine risk management."
                correction = {
                    "rule": "Cap position size so that worst-case loss does not exceed target percentage of equity and is comparable to expected win sizes.",
                    "example": "If avg win = $100 -> ensure max loss per trade < $200",
                    "enforcement": "Position sizing logic that references avg_win and current equity."
                }
            else:
                explanation = "General suboptimal behavior detected."
                correction = {
                    "rule": "Review trade entry logic and risk management parameters.",
                    "example": "",
                    "enforcement": ""
                }

            corrections.append({
                "mistake_type": m.mistake_type,
                "frequency": m.frequency,
                "impact_on_profit": m.impact_on_profit,
                "explanation": explanation,
                "correction": correction
            })

        self.recommendations = [f"{c['mistake_type']}: {c['explanation']}" for c in corrections]
        return corrections

    # ----------------------------
    # STEP 7: STRATEGY & PRE-TRADING RECOMMENDATION
    # ----------------------------
    def generate_pre_trading_checklist(self) -> Dict[str, Any]:
        """
        Based on history, generate pre-trading checklist and recommendations.
        """
        if self.df is None:
            raise RuntimeError("No data loaded. Call load_excel() first.")
        df = self.df

        # Best trading session by profitability per trade
        by_session = df.groupby("session")["canonical_net_profit"].agg(["sum", "count", "mean"]).reset_index()
        if not by_session.empty:
            by_session["pp_trade"] = by_session["sum"] / by_session["count"].replace(0, np.nan)
            best_session_row = by_session.sort_values("pp_trade", ascending=False).iloc[0].to_dict()
            best_session = {
                "session": best_session_row["session"],
                "profit_per_trade": float(best_session_row["pp_trade"]),
                "trades": int(best_session_row["count"])
            }
        else:
            best_session = {"session": None}

        # Optimal lot sizing range: use percentiles of lot_size for profitable trades
        profitable_lots = df[df["canonical_net_profit"] > 0]["lot_size"]
        if not profitable_lots.empty:
            opt_lot_min, opt_lot_max = float(profitable_lots.quantile(0.10)), float(profitable_lots.quantile(0.90))
        else:
            # fallback to general distribution
            opt_lot_min, opt_lot_max = float(df["lot_size"].quantile(0.10)), float(df["lot_size"].quantile(0.90))

        # Max trades per session recommendation
        trades_per_session = df.groupby("session").size()
        recommended_max_trades_per_session = int(max(1, trades_per_session.median() * 1.5)) if not trades_per_session.empty else 5

        # Max allowed consecutive loss based on historic worst drawdown and avg loss
        max_consec_losses = self.metrics.get("max_consecutive_losses", 0)
        recommended_max_consec_loss = max(1, int(max_consec_losses * 0.8))  # conservative

        # Preferred trade type bias
        dir_profit = df.groupby("direction")["canonical_net_profit"].sum().to_dict()
        preferred_type = max(dir_profit.items(), key=lambda kv: kv[1])[0] if dir_profit else None

        # Best holding time window (percentiles of winning trade durations)
        win_durations = df[df["result"] == "WIN"]["trade_duration_seconds"]
        if not win_durations.empty:
            lower = float(win_durations.quantile(0.25))
            upper = float(win_durations.quantile(0.75))
        else:
            lower, upper = 0.0, float(df["trade_duration_seconds"].median() if not df.empty else 0.0)

        checklist = {
            "best_session": best_session,
            "optimal_lot_range": {"min_lot": opt_lot_min, "max_lot": opt_lot_max},
            "recommended_max_trades_per_session": recommended_max_trades_per_session,
            "recommended_max_consecutive_losses": recommended_max_consec_loss,
            "preferred_trade_type": preferred_type,
            "best_holding_time_window_seconds": {"lower": lower, "upper": upper},
            "notes": [
                "Use rule-based filters (R:R threshold, SL minimum) before opening live trades.",
                "Apply cooldown after consecutive losses as detected in corrections."
            ]
        }
        logger.info("Generated pre-trading checklist.")
        return checklist

    # ----------------------------
    # STEP 8: ML INTEGRATION OUTPUT
    # ----------------------------
    def build_ml_dataset(self) -> pd.DataFrame:
        """
        Build ML-ready dataset with selected features and label trade_outcome (1=win, 0=loss)
        """
        if self.df is None:
            raise RuntimeError("No data loaded. Call load_excel() first.")
        df = self.df.copy().sort_values("Open Time").reset_index(drop=True)

        # Features:
        # trade_duration, lot_size, session (one-hot later), direction, rr_estimated, rr_realized, previous_trade_result, consecutive_loss_count
        df["trade_outcome"] = df["result"].map({"WIN": 1, "LOSS": 0, "BREAKEVEN": 0})
        df["previous_trade_result"] = df["result"].shift(1).map({"WIN": 1, "LOSS": 0, "BREAKEVEN": 0})
        df["previous_trade_result"] = df["previous_trade_result"].fillna(-1)  # -1 for no previous

        # consecutive_loss_count
        cons_loss = []
        count = 0
        for r in df["result"]:
            if r == "LOSS":
                count += 1
            else:
                count = 0
            cons_loss.append(count)
        df["consecutive_loss_count"] = cons_loss

        # R:R ratio: prefer rr_estimated then rr_realized
        df["rr_ratio"] = df["rr_estimated"].fillna(df["rr_realized"])

        features = df[[
            "trade_duration_seconds",
            "lot_size",
            "session",
            "direction",
            "rr_ratio",
            "previous_trade_result",
            "consecutive_loss_count",
            "trade_outcome"
        ]].copy()

        # Simple encoding for session and direction using pandas get_dummies
        features = pd.get_dummies(features, columns=["session", "direction"], dummy_na=False)

        # Fill NaNs in numeric with sentinel or median
        numeric_cols = ["trade_duration_seconds", "lot_size", "rr_ratio", "previous_trade_result", "consecutive_loss_count"]
        for col in numeric_cols:
            if col in features.columns:
                features[col] = features[col].fillna(features[col].median() if not features[col].isna().all() else 0)

        self.ml_dataset = features
        logger.info("ML dataset built with %d rows and %d features.", len(features), features.shape[1])
        return features

    # ----------------------------
    # EXPORTS
    # ----------------------------
    def export_results(self,
                       output_excel: str = "LearnByHistory_Result.xlsx",
                       output_csv: str = "learn_by_history_ml.csv",
                       include_full_report: bool = True) -> Tuple[str, str]:
        """
        Export ML dataset and a report to Excel/CSV.
        - output_excel will contain multiple sheets: summary, mistakes, corrections, ml_dataset (optionally)
        - output_csv is the ML dataset CSV
        Returns tuple (output_excel_path, output_csv_path)
        """
        if self.df is None or self.ml_dataset is None:
            raise RuntimeError("Data or ML dataset missing. Run build_ml_dataset() first.")

        out_excel_path = Path(output_excel)
        out_csv_path = Path(output_csv)

        # Prepare summary
        summary = pd.DataFrame([self.metrics])

        # Mistakes table
        mistakes_df = pd.DataFrame([asdict(m) for m in self.mistakes]) if self.mistakes else pd.DataFrame(columns=["mistake_type", "frequency", "impact_on_profit", "sample_trades"])

        # Corrections
        corrections = self.generate_corrections()
        corrections_df = pd.json_normalize(corrections) if corrections else pd.DataFrame()

        # Save to Excel with sheets
        with pd.ExcelWriter(out_excel_path, engine="openpyxl") as writer:
            summary.to_excel(writer, sheet_name="Summary", index=False)
            mistakes_df.to_excel(writer, sheet_name="Mistakes", index=False)
            corrections_df.to_excel(writer, sheet_name="Corrections", index=False)
            # Full trade data (optionally)
            if include_full_report:
                self.df.to_excel(writer, sheet_name="Trades_Full", index=False)
            # ML dataset
            self.ml_dataset.to_excel(writer, sheet_name="ML_Dataset", index=False)

        # Save ML CSV
        self.ml_dataset.to_csv(out_csv_path, index=False)

        logger.info("Exported results to %s and %s", str(out_excel_path), str(out_csv_path))
        return (str(out_excel_path), str(out_csv_path))

    # ----------------------------
    # Orchestration
    # ----------------------------
    def run_all(self,
                input_path: str,
                output_excel: str = "LearnByHistory_Result.xlsx",
                output_csv: str = "learn_by_history_ml.csv",
                sheet_name: Optional[str] = 0) -> Dict[str, Any]:
        """
        High-level orchestration that runs all steps end-to-end.
        Returns a dict with summary, metrics, mistakes, corrections, checklist and paths to saved files.
        """
        logger.info("Starting LearnByHistory pipeline for %s", input_path)
        # Step 1
        self.load_excel(input_path, sheet_name=sheet_name)
        self.validate_and_prepare()

        # Step 2
        self.clean_and_normalize()

        # Step 3
        self.classify_trades()

        # Step 4
        self.compute_performance_metrics()

        # Step 5
        self.detect_mistakes()

        # Step 6
        corrections = self.generate_corrections()

        # Step 7
        checklist = self.generate_pre_trading_checklist()

        # Step 8
        self.build_ml_dataset()
        excel_path, csv_path = self.export_results(output_excel=output_excel, output_csv=output_csv)

        result = {
            "metrics": self.metrics,
            "mistakes": [asdict(m) for m in self.mistakes],
            "corrections": corrections,
            "pre_trading_checklist": checklist,
            "exported_files": {"excel": excel_path, "csv": csv_path}
        }
        logger.info("LearnByHistory pipeline finished.")
        return result


# Example helper function (not executed on import)
def example_usage():
    engine = HistoryLearningEngine()
    res = engine.run_all(
        input_path="ReportHistory-XXXX.xlsx",
        output_excel="LearnByHistory_Result.xlsx",
        output_csv="learn_by_history_ml.csv"
    )
    print("Summary metrics:", res["metrics"])
    print("Pre-trading checklist:", res["pre_trading_checklist"])
    print("Saved results at:", res["exported_files"])


if __name__ == "__main__":
    # When run directly, do nothing except show usage (avoid accidental runs)
    logger.info("Module loaded. Use HistoryLearningEngine() from your trading system.")