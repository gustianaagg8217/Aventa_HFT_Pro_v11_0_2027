from types import SimpleNamespace

from aventa_risk_history import owned_deal_cashflow


def test_owned_deal_cashflow_filters_by_magic_symbol_and_known_positions():
    deals = [
        SimpleNamespace(
            position_id=101,
            magic=7,
            symbol="BTCUSD",
            profit=12.0,
            commission=-1.0,
            swap=-0.5,
            fee=0.0,
        ),
        SimpleNamespace(
            position_id=101,
            magic=0,
            symbol="BTCUSD",
            profit=3.0,
            commission=-0.25,
            swap=0.0,
            fee=0.0,
        ),
        SimpleNamespace(
            position_id=202,
            magic=8,
            symbol="BTCUSD",
            profit=100.0,
            commission=0.0,
            swap=0.0,
            fee=0.0,
        ),
        SimpleNamespace(
            position_id=303,
            magic=7,
            symbol="ETHUSD",
            profit=200.0,
            commission=0.0,
            swap=0.0,
            fee=0.0,
        ),
        SimpleNamespace(
            position_id=404,
            magic=0,
            symbol="BTCUSD",
            profit=-2.0,
            commission=0.0,
            swap=0.0,
            fee=0.0,
        ),
    ]

    assert owned_deal_cashflow(
        deals,
        magic=7,
        symbol="BTCUSD",
        known_position_ids={404},
    ) == 11.25
