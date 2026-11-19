from types import SimpleNamespace

from aventa_hft_core import _mid_price_from_tick


def test_mid_price_is_calculated_from_native_mt5_tick_bid_and_ask():
    tick = SimpleNamespace(bid=3784.50, ask=3784.60)

    assert not hasattr(tick, "mid_price")
    assert _mid_price_from_tick(tick) == 3784.55
