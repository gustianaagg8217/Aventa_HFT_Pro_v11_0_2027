import csv
from datetime import datetime

from backtest_trade_export import export_backtest_trades


def test_export_writes_csv_and_pdf_with_balance_summary(tmp_path):
    trades = [
        {
            "entry_time": datetime(2026, 11, 20, 10, 0),
            "exit_time": datetime(2026, 11, 20, 10, 5),
            "type": "BUY",
            "entry_price": 100.25,
            "exit_price": 101.25,
            "volume": 0.25,
            "profit": 25.0,
            "duration": "5 min",
            "reason": "Take Profit",
        },
        {
            "entry_time": datetime(2026, 11, 20, 11, 0),
            "exit_time": datetime(2026, 11, 20, 11, 10),
            "type": "SELL",
            "entry_price": 101.25,
            "exit_price": 101.65,
            "volume": 0.25,
            "profit": -10.0,
            "duration": "10 min",
            "reason": "Stop Loss",
        },
    ]

    csv_path, pdf_path = export_backtest_trades(
        trades,
        str(tmp_path / "trades_sample.csv"),
        initial_balance=1000,
        final_balance=1015,
        symbol="GOLD",
        timeframe="M5",
        start_date="2026-11-01",
        end_date="2026-11-20",
        account_number="12345",
        company="Test Broker",
    )

    assert csv_path.name == "trades_sample.csv"
    assert pdf_path.name == "trades_sample.pdf"
    assert csv_path.is_file()
    assert pdf_path.is_file()
    assert pdf_path.read_bytes().startswith(b"%PDF-")

    with csv_path.open(encoding="utf-8-sig", newline="") as csv_file:
        rows = list(csv.reader(csv_file))

    assert rows[0] == ["Initial Balance ($)", "1000.00"]
    assert rows[1] == ["Final Balance ($)", "1015.00"]
    assert rows[2] == ["Net P&L ($)", "15.00"]
    header_index = rows.index(
        [
            "#",
            "Entry Time",
            "Exit Time",
            "Type",
            "Entry Price",
            "Exit Price",
            "Volume",
            "Profit",
            "Balance Before",
            "Balance After",
            "Duration",
            "Reason",
            "Symbol",
            "Period",
            "Company",
        ]
    )
    assert rows[header_index + 1][8:10] == ["1000.00", "1025.00"]
    assert rows[header_index + 2][8:10] == ["1025.00", "1015.00"]
