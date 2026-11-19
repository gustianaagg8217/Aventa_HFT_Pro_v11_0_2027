"""
Excel Transformer Module for Aventa HFT Pro
Auto-transforms various Excel formats to the required structure for learn_by_history.py

This module can be imported and used by the GUI or other scripts.
"""

import pandas as pd
import logging
from pathlib import Path
from typing import Tuple, Optional, Dict

logger = logging.getLogger("ExcelTransformer")

# Column mappings for different Excel formats
COLUMN_MAPPINGS = {
    'Ticket': ['Position', 'Ticket', 'ticket', 'Order ID'],
    'Open Time': ['Time', 'Open Time', 'Entry Time'],
    'Close Time': ['Time.1', 'Close Time', 'Exit Time'],
    'Type': ['Type', 'Order Type', 'Direction'],
    'Volume': ['Volume', 'Lot', 'Size', 'Quantity'],
    'Symbol': ['Symbol', 'Instrument', 'Pair'],
    'Open Price': ['Price', 'Open Price', 'Entry Price'],
    'Close Price': ['Price.1', 'Close Price', 'Exit Price'],
    'Profit': ['Profit', 'P&L', 'pnl', 'Result'],
    'Commission': ['Commission', 'Fee', 'Spread'],
    'Swap': ['Swap', 'Interest'],
}

REQUIRED_COLUMNS = [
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


def auto_detect_column_mapping(df: pd.DataFrame) -> Dict[str, str]:
    """
    Auto-detect column mapping from DataFrame to required columns.
    Returns: dict mapping required_col -> actual_col_name
    """
    existing_cols = set(c.strip() if isinstance(c, str) else str(c) for c in df.columns)
    mapping = {}
    
    for required_col, candidates in COLUMN_MAPPINGS.items():
        found = None
        for candidate in candidates:
            # Try exact match first
            if candidate in existing_cols:
                found = candidate
                break
            # Try case-insensitive
            for col in existing_cols:
                if col.lower() == candidate.lower():
                    found = col
                    break
            if found:
                break
        
        if found:
            mapping[required_col] = found
            logger.info(f"✓ Detected {required_col:15} <- {found}")
        else:
            logger.warning(f"✗ Could not detect {required_col}")
    
    return mapping


def transform_excel(input_path: str, output_path: Optional[str] = None) -> Tuple[bool, pd.DataFrame, str]:
    """
    Transform Excel file to Aventa HFT Pro format.
    
    Args:
        input_path: Path to input Excel file
        output_path: Path to save transformed file (optional)
    
    Returns:
        (success: bool, dataframe: pd.DataFrame, message: str)
    """
    try:
        input_path = Path(input_path)
        
        # Load Excel file (skip rows 0-5 / header rows 1-6)
        logger.info(f"Loading: {input_path}")
        df = pd.read_excel(input_path, sheet_name=0, skiprows=6)
        
        logger.info(f"Loaded {len(df)} rows, {len(df.columns)} columns")
        
        # Detect column mapping
        mapping = auto_detect_column_mapping(df)
        
        if not mapping:
            msg = "Could not detect column mapping from your file"
            logger.error(msg)
            return False, None, msg
        
        # Check if all required columns were detected
        missing = [col for col in REQUIRED_COLUMNS if col not in mapping]
        if missing:
            msg = f"Missing required columns: {missing}"
            logger.error(msg)
            return False, None, msg
        
        # Transform: rename and select only required columns
        df_transformed = df.copy()
        rename_dict = {v: k for k, v in mapping.items()}
        df_transformed.rename(columns=rename_dict, inplace=True)
        df_transformed = df_transformed[REQUIRED_COLUMNS]
        
        # Convert data types
        df_transformed['Open Time'] = pd.to_datetime(df_transformed['Open Time'], errors='coerce')
        df_transformed['Close Time'] = pd.to_datetime(df_transformed['Close Time'], errors='coerce')
        
        numeric_cols = ['Ticket', 'Volume', 'Open Price', 'Close Price', 'Profit', 'Commission', 'Swap']
        for col in numeric_cols:
            df_transformed[col] = pd.to_numeric(df_transformed[col], errors='coerce')
        
        df_transformed['Type'] = df_transformed['Type'].astype(str).str.upper().str.strip()
        
        # Remove rows with invalid times
        initial_len = len(df_transformed)
        df_transformed = df_transformed.dropna(subset=['Open Time', 'Close Time'])
        removed = initial_len - len(df_transformed)
        if removed > 0:
            logger.warning(f"Removed {removed} rows with invalid times")
        
        # Save if output_path specified
        if output_path:
            output_path = Path(output_path)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            df_transformed.to_excel(output_path, index=False, sheet_name="History")
            logger.info(f"Saved to: {output_path}")
            msg = f"✓ Transformed and saved: {len(df_transformed)} rows"
        else:
            msg = f"✓ Transformed: {len(df_transformed)} rows"
        
        logger.info(msg)
        return True, df_transformed, msg
        
    except Exception as e:
        msg = f"Transformation error: {str(e)}"
        logger.error(msg)
        return False, None, msg


def transform_and_load(input_path: str, output_dir: str = "data") -> Tuple[bool, pd.DataFrame, str]:
    """
    Transform Excel file and save to standard location.
    
    Args:
        input_path: Path to input Excel file
        output_dir: Directory to save transformed file (default: "data")
    
    Returns:
        (success: bool, dataframe: pd.DataFrame, output_path: str)
    """
    output_path = Path(output_dir) / "ReportHistory-TRANSFORMED.xlsx"
    success, df, msg = transform_excel(input_path, str(output_path))
    
    if success:
        return True, df, str(output_path)
    else:
        return False, None, msg
