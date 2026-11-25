"""Compatibility layer for Aventa risk-history functionality.

This project can run without the original standalone history module, but the
trading engine imports helper functions from this module at runtime. Keep the
API intentionally small and defensive so the bot can continue to operate in a
fallback-safe mode with generated values instead of crashing.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Iterable, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo


def _as_list(values: Optional[Iterable[Any]]) -> List[Any]:
    if values is None:
        return []
    if isinstance(values, (str, bytes)):
        return [values]
    return list(values)


def _deal_position_id(deal: Any) -> Any:
    for attr in ('position_id', 'identifier', 'ticket'):
        if hasattr(deal, attr):
            value = getattr(deal, attr, None)
            if value is not None:
                return value
    return None


def _deal_cash(deal: Any) -> float:
    try:
        return float(getattr(deal, 'profit', 0.0) or 0.0) + \
            float(getattr(deal, 'commission', 0.0) or 0.0) + \
            float(getattr(deal, 'swap', 0.0) or 0.0) + \
            float(getattr(deal, 'fee', 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def owned_deal_cashflow(
    deals: Optional[Sequence[Any]],
    magic: Optional[int],
    symbol: Optional[str],
    known_position_ids: Optional[Iterable[Any]] = None,
) -> float:
    """Sum deal cashflows for a bot's Magic Number and symbol."""
    if magic is None or symbol is None:
        return 0.0

    deal_list = _as_list(deals)
    owned_ids = set(_as_list(known_position_ids))
    for deal in deal_list:
        if (
            getattr(deal, 'symbol', None) == symbol
            and getattr(deal, 'magic', None) == magic
        ):
            position_id = _deal_position_id(deal)
            if position_id is not None:
                owned_ids.add(position_id)

    return sum(
        _deal_cash(deal)
        for deal in deal_list
        if getattr(deal, 'symbol', None) == symbol
        and (
            getattr(deal, 'magic', None) == magic
            or _deal_position_id(deal) in owned_ids
        )
    )


def server_day_window(server_time, timezone_name: Optional[str]) -> Tuple[datetime, datetime]:
    """Return the local day start and server timestamp for the supplied broker time."""
    if timezone_name is None or str(timezone_name).strip() == '':
        raise ValueError("broker timezone is required")
    tz = ZoneInfo(str(timezone_name))
    if isinstance(server_time, datetime):
        server_now = server_time.astimezone(timezone.utc)
    else:
        try:
            server_now = datetime.fromtimestamp(float(server_time), tz=timezone.utc)
        except (TypeError, ValueError, OverflowError):
            server_now = datetime.now(timezone.utc)
    local_now = server_now.astimezone(tz)
    day_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    return day_start.astimezone(timezone.utc), server_now


def net_daily_loss(realized_pnl: float, floating_pnl: float) -> float:
    """Compute the combined daily loss from realized and floating PnL."""
    total = float(realized_pnl or 0.0) + float(floating_pnl or 0.0)
    return max(0.0, -total)


def closed_volume_today(
    deals: Optional[Sequence[Any]],
    magic: Optional[int] = None,
    symbol: Optional[str] = None,
    day_start_epoch: Optional[float] = None,
    now_epoch: Optional[float] = None,
    owner_position_ids: Optional[Iterable[Any]] = None,
    entry_in: Any = None,
    entry_out: Any = None,
    entry_out_by: Any = None,
    entry_inout: Any = None,
    type_buy: Any = None,
    type_sell: Any = None,
    **_: Any,
) -> float:
    """Sum closed volume for positions matching the configured bot and symbol.

    This compatibility helper is intentionally tolerant of both the legacy and newer
    call contracts used across the app. A newer caller may pass owner_position_ids,
    entry_out and entry_out_by explicitly, while older callers just pass the core
    deal list and time filters.
    """
    total = 0.0
    owned_ids = set(_as_list(owner_position_ids)) if owner_position_ids is not None else None
    close_types = tuple(value for value in (entry_out, entry_out_by) if value is not None)

    for deal in _as_list(deals):
        if symbol is not None and getattr(deal, 'symbol', None) not in (None, symbol):
            continue
        position_id = _deal_position_id(deal)
        is_owned_position = owned_ids is not None and position_id in owned_ids
        if (
            magic is not None
            and getattr(deal, 'magic', None) not in (None, magic)
            and not is_owned_position
        ):
            continue
        if owned_ids is not None:
            if position_id is not None and position_id not in owned_ids:
                continue
        if close_types:
            deal_entry = getattr(deal, 'entry', None)
            if deal_entry not in close_types:
                continue
        deal_time = getattr(deal, 'time', None)
        try:
            deal_epoch = float(deal_time)
        except (TypeError, ValueError):
            try:
                deal_epoch = float(getattr(deal, 'time_msc')) / 1000.0
            except (TypeError, ValueError, AttributeError):
                deal_epoch = None
        if day_start_epoch is not None and deal_epoch is not None and deal_epoch < float(day_start_epoch):
            continue
        if now_epoch is not None and deal_epoch is not None and deal_epoch > float(now_epoch):
            continue
        try:
            volume = float(getattr(deal, 'volume', 0.0) or 0.0)
        except (TypeError, ValueError):
            volume = 0.0
        total += abs(volume)
    return float(total)


def reconstruct_owned_history(
    deals: Optional[Sequence[Any]],
    magic: Optional[int] = None,
    symbol: Optional[str] = None,
    open_positions: Optional[Sequence[Any]] = None,
    day_start_epoch: Optional[float] = None,
    now_epoch: Optional[float] = None,
    entry_in: Any = None,
    entry_out: Any = None,
    entry_out_by: Any = None,
    entry_inout: Any = None,
    type_buy: Any = None,
    type_sell: Any = None,
    audit_start_epoch: Optional[float] = None,
) -> dict:
    """Reconstruct the bot's own realized history and validate open-position reconciliation."""
    if deals is None:
        return {
            'complete': False,
            'reason': 'deal history unavailable',
            'daily_realized_pnl': 0.0,
            'loss_streak': 0,
            'closed_cycles': [],
            'owner_position_ids': set(),
            'closed_trades': 0,
            'closed_volume': 0.0,
            'day_start_epoch': float(day_start_epoch) if day_start_epoch is not None else 0.0,
            'now_epoch': float(now_epoch) if now_epoch is not None else 0.0,
            'audit_start_epoch': float(audit_start_epoch) if audit_start_epoch is not None else 0.0,
        }

    deal_list = _as_list(deals)
    owned_ids = set()
    open_expected_ids = set()
    open_position_lookup = {}

    for position in _as_list(open_positions):
        pid = _deal_position_id(position)
        if pid is None:
            continue
        if getattr(position, 'magic', None) == magic and getattr(position, 'symbol', None) == symbol:
            owned_ids.add(pid)
            open_expected_ids.add(pid)
            open_position_lookup[pid] = float(getattr(position, 'volume', 0.0) or 0.0)

    for deal in deal_list:
        pid = _deal_position_id(deal)
        if pid is None:
            continue
        if getattr(deal, 'magic', None) == magic and getattr(deal, 'symbol', None) == symbol and getattr(deal, 'entry', None) in (entry_in, entry_inout):
            owned_ids.add(pid)

    records = defaultdict(lambda: {
        'pnl': 0.0,
        'entry_seen': False,
        'entry_volume': 0.0,
        'close_volume': 0.0,
        'close_events': 0,
        'close_time': None,
        'position_ids': set(),
    })

    for deal in deal_list:
        pid = _deal_position_id(deal)
        if pid is None or pid not in owned_ids:
            continue
        deal_entry = getattr(deal, 'entry', None)
        volume = float(getattr(deal, 'volume', 0.0) or 0.0)
        data = records[pid]
        data['pnl'] += _deal_cash(deal)
        data['position_ids'].add(pid)
        if deal_entry in (entry_in, entry_inout):
            data['entry_seen'] = True
            data['entry_volume'] += abs(volume)
        elif deal_entry in (entry_out, entry_out_by):
            data['close_volume'] += abs(volume)
            data['close_events'] += 1
            deal_time = getattr(deal, 'time', None)
            try:
                close_time = float(deal_time)
            except (TypeError, ValueError):
                time_msc = getattr(deal, 'time_msc', None)
                try:
                    close_time = float(time_msc) / 1000.0
                except (TypeError, ValueError):
                    close_time = None
            if close_time is not None:
                previous_close_time = data['close_time']
                data['close_time'] = (
                    close_time if previous_close_time is None
                    else max(previous_close_time, close_time)
                )

    complete = True
    reason = 'history reconciled'
    entry_ids = {pid for pid, data in records.items() if data['entry_seen']}

    for pid in sorted(open_expected_ids):
        if pid not in entry_ids:
            complete = False
            reason = f'open position {pid} has no matching entry deal'
            break

    closed_cycles = []
    loss_streak = 0
    daily_realized_pnl = 0.0
    for pid in sorted(records):
        data = records[pid]
        if not data['entry_seen']:
            continue
        if data['close_events'] > 0:
            daily_realized_pnl += float(data['pnl'])
        remaining_volume = open_position_lookup.get(pid, 0.0)
        if remaining_volume <= 0 and data['close_events'] > 0:
            closed_cycles.append({
                'position_id': pid,
                'pnl': float(data['pnl']),
                'close_time': data['close_time'],
            })

    closed_cycles.sort(
        key=lambda cycle: (
            cycle['close_time'] is None,
            cycle['close_time'] if cycle['close_time'] is not None else 0.0,
        )
    )

    if open_expected_ids and not complete:
        return {
            'complete': False,
            'reason': reason,
            'daily_realized_pnl': float(daily_realized_pnl),
            'loss_streak': 0,
            'closed_cycles': closed_cycles,
            'owner_position_ids': set(owned_ids),
            'closed_trades': len(closed_cycles),
            'closed_volume': sum(float(item['pnl']) for item in closed_cycles),
            'day_start_epoch': float(day_start_epoch) if day_start_epoch is not None else 0.0,
            'now_epoch': float(now_epoch) if now_epoch is not None else 0.0,
            'audit_start_epoch': float(audit_start_epoch) if audit_start_epoch is not None else 0.0,
        }

    for cycle in closed_cycles:
        if cycle['pnl'] < 0:
            loss_streak += 1
        else:
            loss_streak = 0

    if not complete and not open_expected_ids:
        reason = 'unreconciled manual history'

    return {
        'complete': complete,
        'reason': reason,
        'daily_realized_pnl': float(daily_realized_pnl),
        'loss_streak': int(loss_streak),
        'closed_cycles': closed_cycles,
        'owner_position_ids': set(owned_ids),
        'closed_trades': len(closed_cycles),
        'closed_volume': sum(abs(float(item['pnl'])) for item in closed_cycles),
        'day_start_epoch': float(day_start_epoch) if day_start_epoch is not None else 0.0,
        'now_epoch': float(now_epoch) if now_epoch is not None else 0.0,
        'audit_start_epoch': float(audit_start_epoch) if audit_start_epoch is not None else 0.0,
    }


__all__ = [
    'server_day_window',
    'net_daily_loss',
    'closed_volume_today',
    'reconstruct_owned_history',
]
