"""Export backtest trade history to CSV and PDF."""

import csv
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence, Tuple

from fpdf import FPDF


def _format_datetime(value: Any) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return str(value or "")


def _pdf_text(value: Any) -> str:
    return str(value).replace("\u2014", "-").encode("latin-1", "replace").decode("latin-1")


def export_backtest_trades(
    trades: Sequence[Mapping[str, Any]],
    selected_csv_path: str,
    *,
    initial_balance: float,
    final_balance: float,
    symbol: str,
    timeframe: str,
    start_date: str,
    end_date: str,
    account_number: str = "Unknown",
    company: str = "Unknown",
) -> Tuple[Path, Path]:
    """Write sibling CSV and PDF reports using the selected CSV path as their base."""
    base_path = Path(selected_csv_path).with_suffix("")
    csv_path = base_path.with_suffix(".csv")
    pdf_path = base_path.with_suffix(".pdf")
    total_pnl = float(final_balance) - float(initial_balance)

    with csv_path.open("w", newline="", encoding="utf-8-sig") as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow(["Initial Balance ($)", f"{initial_balance:.2f}"])
        writer.writerow(["Final Balance ($)", f"{final_balance:.2f}"])
        writer.writerow(["Net P&L ($)", f"{total_pnl:.2f}"])
        writer.writerow(["Symbol", symbol])
        writer.writerow(["Timeframe", timeframe])
        writer.writerow(["Start Date", start_date])
        writer.writerow(["End Date", end_date])
        writer.writerow(["Account", account_number])
        writer.writerow(["Company", company])
        writer.writerow([])

        headers = [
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
        writer.writerow(headers)
        running_balance = float(initial_balance)
        for index, trade in enumerate(trades, 1):
            profit = float(trade.get("profit", 0.0))
            balance_before = running_balance
            running_balance += profit
            writer.writerow(
                [
                    index,
                    _format_datetime(trade.get("entry_time")),
                    _format_datetime(trade.get("exit_time")),
                    trade.get("type", ""),
                    f"{float(trade.get('entry_price', 0.0)):.5f}",
                    f"{float(trade.get('exit_price', 0.0)):.5f}",
                    f"{float(trade.get('volume', 0.0)):.2f}",
                    f"{profit:.2f}",
                    f"{balance_before:.2f}",
                    f"{running_balance:.2f}",
                    trade.get("duration", ""),
                    trade.get("reason", ""),
                    symbol,
                    timeframe,
                    company,
                ]
            )

    pdf = FPDF(orientation="L", unit="mm", format="A4")
    pdf.set_auto_page_break(auto=True, margin=12)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(0, 10, text="Aventa HFT Backtest Trade Report", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=9)
    pdf.cell(
        0,
        7,
        text=_pdf_text(
            f"Symbol: {symbol} | Timeframe: {timeframe} | Period: {start_date} to {end_date}"
        ),
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.cell(
        0,
        7,
        text=_pdf_text(
            f"Initial Balance: ${initial_balance:,.2f} | Final Balance: ${final_balance:,.2f} "
            f"| Net P&L: ${total_pnl:,.2f} | Trades: {len(trades)}"
        ),
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.cell(
        0,
        7,
        text=_pdf_text(f"Account: {account_number} | Company: {company}"),
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.ln(3)

    columns = [
        ("#", 8),
        ("Entry Time", 28),
        ("Exit Time", 28),
        ("Type", 12),
        ("Entry Price", 21),
        ("Exit Price", 21),
        ("Volume", 15),
        ("Profit", 22),
        ("Duration", 18),
        ("Reason", 55),
    ]
    row_height = 8

    def write_header() -> None:
        pdf.set_font("Helvetica", "B", 8)
        for title, width in columns:
            pdf.cell(width, row_height, text=title, border=1, align="C")
        pdf.ln(row_height)
        pdf.set_font("Helvetica", size=7)

    write_header()
    for index, trade in enumerate(trades, 1):
        if pdf.get_y() + row_height > pdf.h - pdf.b_margin:
            pdf.add_page()
            write_header()
        values = [
            str(index),
            _format_datetime(trade.get("entry_time")),
            _format_datetime(trade.get("exit_time")),
            str(trade.get("type", "")),
            f"{float(trade.get('entry_price', 0.0)):.5f}",
            f"{float(trade.get('exit_price', 0.0)):.5f}",
            f"{float(trade.get('volume', 0.0)):.2f}",
            f"{float(trade.get('profit', 0.0)):.2f}",
            str(trade.get("duration", "")),
            str(trade.get("reason", ""))[:45],
        ]
        for (_, width), value in zip(columns, values):
            pdf.cell(width, row_height, text=_pdf_text(value), border=1)
        pdf.ln(row_height)

    pdf.output(str(pdf_path))
    return csv_path, pdf_path
