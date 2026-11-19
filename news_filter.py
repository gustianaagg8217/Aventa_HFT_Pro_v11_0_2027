"""
News Filter Module for Aventa HFT Pro 2026

Provides fundamental news analysis as a contextual risk filter.
News events are used to modulate trading behavior but do NOT generate signals.
"""

import json
import os
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple
from enum import Enum
import logging

logger = logging.getLogger(__name__)

class NewsState(Enum):
    """Current news market state"""
    NORMAL = "NORMAL"
    PRE_NEWS = "PRE_NEWS"
    POST_NEWS = "POST_NEWS"
    HIGH_IMPACT = "HIGH_IMPACT"
    DATA_UNAVAILABLE = "DATA_UNAVAILABLE"

class NewsEvent:
    """Represents a single economic news event"""
    def __init__(self, timestamp: float, currency: str, impact: str, title: str = ""):
        self.timestamp = timestamp
        self.currency = currency.upper()
        self.impact = impact.upper()  # HIGH, MEDIUM, LOW
        self.title = title

    def __repr__(self):
        return f"NewsEvent({datetime.fromtimestamp(self.timestamp)}, {self.currency}, {self.impact})"

class NewsFilter:
    """
    Fundamental news analysis layer for risk management.

    This filter provides contextual risk assessment based on economic news events.
    It modulates trading behavior but does not generate trading signals.
    """

    def __init__(self, config: Dict):
        """
        Initialize news filter with configuration.

        Args:
            config: Configuration dictionary containing news filter settings
        """
        self.config = config
        self.enabled = config.get('news_filter_enabled', False)
        self.news_data = []
        self.data_available = False
        self.data_error = None
        self.calendar_path = None
        self.last_update = 0
        self.current_state = NewsState.NORMAL
        self.current_event = None
        self.state_start_time = time.time()

        # Configuration parameters
        self.pre_news_minutes = config.get('pre_news_minutes', 30)
        self.post_news_minutes = config.get('post_news_minutes', 15)
        self.calendar_max_age_hours = float(config.get('news_calendar_max_age_hours', 72.0))
        self.affected_currencies = set(currency.upper() for currency in config.get('affected_currencies', ['USD', 'EUR', 'GBP', 'JPY', 'XAU']))

        # Load news data
        if self.enabled:
            self._load_news_data()

    def _load_news_data(self):
        """Load economic calendar data from file"""
        try:
            self.news_data = []
            self.data_available = False
            self.data_error = None
            # Look for news data file in various locations
            module_dir = os.path.dirname(os.path.abspath(__file__))
            data_dir = os.path.join(module_dir, 'data')
            possible_paths = [
                os.path.join(data_dir, 'economic_calendar.json'),
                os.path.join(module_dir, 'economic_calendar.json'),
                os.path.join(os.getcwd(), 'economic_calendar.json'),
            ]
            if os.path.isdir(data_dir):
                possible_paths.extend(
                    os.path.join(data_dir, filename)
                    for filename in os.listdir(data_dir)
                    if filename.startswith('economic_calendar_') and filename.endswith('.json')
                )

            candidates = []
            for path in dict.fromkeys(possible_paths):
                if not os.path.isfile(path):
                    continue
                try:
                    with open(path, 'r', encoding='utf-8') as f:
                        payload = json.load(f)
                    generated = payload.get('generated_at') if isinstance(payload, dict) else None
                    if generated:
                        generated = generated.replace('Z', '+00:00')
                        generated_at = datetime.fromisoformat(generated).timestamp()
                    else:
                        generated_at = os.path.getmtime(path)
                    candidates.append((generated_at, path, payload))
                except Exception as exc:
                    logger.warning(f"Skipping unreadable economic calendar {path}: {exc}")

            candidates.sort(key=lambda item: item[0], reverse=True)
            if candidates:
                generated_at, news_file, data = candidates[0]
                age_hours = max(0.0, (time.time() - generated_at) / 3600.0)
                if self.calendar_max_age_hours > 0 and age_hours > self.calendar_max_age_hours:
                    raise ValueError(
                        f"Newest calendar is stale ({age_hours:.1f}h > {self.calendar_max_age_hours:.1f}h)"
                    )
                self.calendar_path = news_file

                # Parse news events - support both old and new formats
                events_data = data if isinstance(data, list) else data.get('events', [])

                for event in events_data:
                    try:
                        # Handle different timestamp formats
                        timestamp = None
                        if 'timestamp' in event:
                            # Unix timestamp
                            timestamp = float(event['timestamp'])
                        elif 'time' in event:
                            # ISO8601 format
                            time_str = event['time'].replace('Z', '+00:00')
                            dt = datetime.fromisoformat(time_str)
                            timestamp = dt.timestamp()
                        else:
                            raise KeyError("No timestamp or time field found")

                        news_event = NewsEvent(
                            timestamp=timestamp,
                            currency=event.get('currency', event.get('symbol', '')),
                            impact=event.get('impact', 'MEDIUM'),
                            title=event.get('event', event.get('title', ''))
                        )
                        self.news_data.append(news_event)
                    except (KeyError, ValueError) as e:
                        logger.warning(f"Invalid news event data: {e} - Event: {event}")

                if not self.news_data:
                    raise ValueError(f"Calendar contains no valid events: {news_file}")
                self.data_available = True
                logger.info(f"Loaded {len(self.news_data)} news events from {news_file}")
            else:
                raise FileNotFoundError("No economic calendar file found")

        except Exception as e:
            self.data_error = str(e)
            self.data_available = False
            self.news_data = []
            logger.error(f"News filter enabled but calendar unavailable: {e}; entry will be blocked")

    def apply_config(self, config: Dict):
        """Apply live GUI changes and reload calendar data without restarting the engine."""
        self.config = config
        self.enabled = bool(config.get('news_filter_enabled', True))
        self.pre_news_minutes = int(config.get('pre_news_minutes', 30))
        self.post_news_minutes = int(config.get('post_news_minutes', 15))
        self.calendar_max_age_hours = float(config.get('news_calendar_max_age_hours', 72.0))
        self.affected_currencies = set(
            str(currency).upper()
            for currency in config.get('affected_currencies', ['USD', 'EUR', 'GBP', 'JPY', 'XAU'])
        )
        self.news_data = []
        self.data_available = False
        self.data_error = None
        self.calendar_path = None
        self.current_state = NewsState.NORMAL
        self.current_event = None
        self.state_start_time = time.time()
        if self.enabled:
            self._load_news_data()
        return self.get_status_info()

    def reload_calendar(self):
        """Reload the newest calendar after the GUI fetch operation completes."""
        if not self.enabled:
            return self.get_status_info()
        self._load_news_data()
        self.current_state = NewsState.NORMAL
        self.current_event = None
        self.state_start_time = time.time()
        return self.get_status_info()

    def _get_current_news_state(self, current_time: float) -> Tuple[NewsState, Optional[NewsEvent]]:
        """
        Determine current news state based on upcoming and recent events.

        Args:
            current_time: Current timestamp

        Returns:
            Tuple of (news_state, current_event)
        """
        if not self.enabled or not self.data_available or not self.news_data:
            return NewsState.NORMAL, None

        # Find relevant news events
        relevant_events = []
        for event in self.news_data:
            # Check if event affects our currencies
            if event.currency in self.affected_currencies:
                time_diff = event.timestamp - current_time

                # Event is upcoming or recent
                if -self.post_news_minutes * 60 <= time_diff <= self.pre_news_minutes * 60:
                    relevant_events.append((event, time_diff))

        if not relevant_events:
            return NewsState.NORMAL, None

        # Sort by time difference (closest first)
        relevant_events.sort(key=lambda x: abs(x[1]))

        # Get the most relevant event
        event, time_diff = relevant_events[0]

        # Determine state
        if event.impact == 'HIGH':
            if abs(time_diff) <= self.post_news_minutes * 60:
                return NewsState.HIGH_IMPACT, event
            elif time_diff > 0 and time_diff <= self.pre_news_minutes * 60:
                return NewsState.PRE_NEWS, event
            elif time_diff < 0 and -time_diff <= self.post_news_minutes * 60:
                return NewsState.POST_NEWS, event

        # For medium/low impact, only use PRE_NEWS and POST_NEWS
        if time_diff > 0 and time_diff <= self.pre_news_minutes * 60:
            return NewsState.PRE_NEWS, event
        elif time_diff < 0 and -time_diff <= self.post_news_minutes * 60:
            return NewsState.POST_NEWS, event

        return NewsState.NORMAL, None

    def update_state(self, current_time: Optional[float] = None) -> NewsState:
        """
        Update and return current news state.

        Args:
            current_time: Current timestamp (uses time.time() if None)

        Returns:
            Current news state
        """
        if not self.enabled:
            return NewsState.NORMAL

        current_time = current_time or time.time()
        new_state, new_event = self._get_current_news_state(current_time)

        # Log state changes
        if new_state != self.current_state or new_event != self.current_event:
            old_state = self.current_state
            self.current_state = new_state
            self.current_event = new_event
            self.state_start_time = current_time

            logger.info(f"📰 News state changed: {old_state.value} → {new_state.value}")
            if new_event:
                event_time = datetime.fromtimestamp(new_event.timestamp)
                logger.info(f"   Event: {new_event.currency} {new_event.impact} impact at {event_time}")
                logger.info(f"   Title: {new_event.title}")

        return self.current_state

    def should_allow_trading(self) -> Tuple[bool, str]:
        """
        Check if trading should be allowed based on current news state.

        Returns:
            Tuple of (allow_trading, reason)
        """
        if not self.enabled:
            return True, "News filter disabled"

        if not self.data_available or not self.news_data:
            return False, f"News filter enabled but calendar unavailable: {self.data_error or 'no valid events'}"

        state = self.update_state()

        if state == NewsState.HIGH_IMPACT:
            return False, "High impact news event active - trading disabled"
        elif state == NewsState.POST_NEWS:
            # Check if volatility has stabilized (simplified - could be enhanced)
            time_in_state = time.time() - self.state_start_time
            if time_in_state < self.post_news_minutes * 60 * 0.5:  # Require half the post-news period
                return False, f"Post-news volatility period - trading delayed ({time_in_state:.0f}s elapsed)"
        elif state == NewsState.PRE_NEWS:
            # Allow trading but with modifications
            pass

        return True, f"News state: {state.value}"

    def get_trading_modifiers(self) -> Dict:
        """
        Get trading behavior modifiers based on current news state.

        Returns:
            Dictionary with modifier settings
        """
        if not self.enabled:
            return {}

        state = self.update_state()
        modifiers = {}

        if state == NewsState.PRE_NEWS:
            # Reduce volume and increase ML confidence threshold
            modifiers['volume_multiplier'] = 0.5
            modifiers['ml_confidence_threshold'] = self.config.get('min_ml_confidence', 0.6) + 0.1
            modifiers['reason'] = "Pre-news caution: reduced volume, higher ML threshold"

        elif state == NewsState.POST_NEWS:
            # Slightly reduce volume until volatility stabilizes
            time_in_state = time.time() - self.state_start_time
            stabilization_progress = min(1.0, time_in_state / (self.post_news_minutes * 60 * 0.5))
            modifiers['volume_multiplier'] = 0.5 + (0.5 * stabilization_progress)
            modifiers['reason'] = f"Post-news stabilization: volume at {modifiers['volume_multiplier']:.1f}x"

        elif state == NewsState.HIGH_IMPACT:
            modifiers['volume_multiplier'] = 0.0  # Complete halt
            modifiers['reason'] = "High impact news: trading suspended"

        return modifiers

    def get_status_info(self) -> Dict:
        """
        Get current status information for logging/monitoring.

        Returns:
            Status dictionary
        """
        if not self.enabled:
            return {'enabled': False, 'state': 'DISABLED'}

        if not self.data_available or not self.news_data:
            return {
                'enabled': True,
                'state': NewsState.DATA_UNAVAILABLE.value,
                'events_loaded': len(self.news_data),
                'calendar_path': self.calendar_path,
                'reason': self.data_error or 'No valid calendar events',
            }

        state = self.update_state()
        info = {
            'enabled': True,
            'state': state.value,
            'state_duration': time.time() - self.state_start_time,
            'events_loaded': len(self.news_data),
            'calendar_path': self.calendar_path,
            'data_available': self.data_available,
        }

        if self.current_event:
            info.update({
                'current_event_currency': self.current_event.currency,
                'current_event_impact': self.current_event.impact,
                'current_event_time': self.current_event.timestamp,
                'current_event_title': self.current_event.title
            })

        return info

# Example economic calendar JSON formats:
"""
New format (from fetch_economic_calendar.py):
{
    "generated_at": "2026-02-01T10:00:00Z",
    "days_ahead": 7,
    "currencies": ["USD", "XAU"],
    "total_events": 6,
    "events": [
        {
            "time": "2026-02-05T08:30:00Z",  // ISO8601 UTC
            "currency": "USD",
            "impact": "HIGH",
            "event": "Non-Farm Payrolls"
        },
        {
            "time": "2026-02-05T14:00:00Z",
            "currency": "EUR",
            "impact": "HIGH",
            "event": "ECB Interest Rate Decision"
        }
    ]
}

Legacy format (still supported):
{
    "events": [
        {
            "timestamp": 1704067200,  // Unix timestamp
            "currency": "USD",
            "impact": "HIGH",
            "title": "Non-Farm Payrolls"
        }
    ]
}
"""