#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Economic calendar helper for Aventa HFT Pro v11.
"""

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


CALENDAR_URLS = (
    "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
)


def fetch_live_events(days_ahead, currencies):
    """Fetch live economic calendar events from the public weekly JSON feeds."""
    now = datetime.now(timezone.utc)
    end = now + timedelta(days=max(1, days_ahead))
    events = []

    for url in CALENDAR_URLS:
        request = Request(url, headers={"User-Agent": "Aventa-HFT/11.0"})
        try:
            with urlopen(request, timeout=20) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
            logger.warning("Failed to fetch %s: %s", url, exc)
            continue

        if not isinstance(payload, list):
            logger.warning("Unexpected live calendar payload from %s", url)
            continue

        for item in payload:
            currency = str(item.get("country", "")).upper()
            if currencies and currency not in currencies:
                continue

            date_text = str(item.get("date", "")).strip()
            if not date_text:
                continue
            try:
                event_time = datetime.fromisoformat(date_text.replace("Z", "+00:00"))
                if event_time.tzinfo is None:
                    event_time = event_time.replace(tzinfo=timezone.utc)
                event_utc = event_time.astimezone(timezone.utc)
            except ValueError:
                logger.warning("Skipping event with invalid date: %s", date_text)
                continue

            if now - timedelta(hours=1) <= event_utc <= end:
                raw_impact = str(item.get("impact", "Medium"))
                impact = raw_impact.upper()
                if impact not in ("LOW", "MEDIUM", "HIGH"):
                    impact = "MEDIUM"
                events.append({
                    "time": event_utc.isoformat().replace("+00:00", "Z"),
                    "currency": currency,
                    "impact": impact,
                    "event": str(item.get("title", "Economic Event")),
                    "forecast": item.get("forecast", ""),
                    "previous": item.get("previous", ""),
                })

    unique = {}
    for event in events:
        key = (
            event["time"],
            event["currency"],
            event["event"],
        )
        unique[key] = event

    return sorted(unique.values(), key=lambda item: item["time"])


def main():
    parser = argparse.ArgumentParser(description="Fetch economic calendar data")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--currencies", nargs="*", default=["USD", "XAU"])
    parser.add_argument(
        "--source",
        choices=["auto", "forex_factory", "investing_com", "mock"],
        default="auto",
    )
    parser.add_argument("--output")
    args = parser.parse_args()

    app_dir = os.path.dirname(
        os.path.abspath(
            sys.executable if getattr(sys, "frozen", False) else __file__
        )
    )
    data_dir = os.path.join(app_dir, "data")
    os.makedirs(data_dir, exist_ok=True)

    if args.output:
        output_path = args.output
        if not os.path.isabs(output_path):
            output_path = os.path.join(app_dir, output_path)
    else:
        timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        output_path = os.path.join(data_dir, f"economic_calendar_{timestamp}.json")

    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    currencies = [item.upper() for item in args.currencies]
    events = fetch_live_events(args.days, currencies)
    if not events:
        logger.error("No live economic calendar events were received")
        print("ERROR: No live economic calendar events were received.", file=sys.stderr)
        return 1
    payload = {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "days_ahead": args.days,
        "source": args.source,
        "currencies": currencies,
        "total_events": len(events),
        "events": events,
    }

    with open(output_path, "w", encoding="utf-8") as output_file:
        json.dump(payload, output_file, indent=2, ensure_ascii=False)

    logger.info("Saved %d economic calendar events to %s", len(events), output_path)
    print("SUCCESS: Economic calendar data saved successfully!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
