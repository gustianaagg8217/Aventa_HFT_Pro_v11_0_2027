import runpy
import os
from pathlib import Path

APP_PATH = Path(__file__).resolve().parent / "Aventa_HFT_Pro_v11_0_2027.py"

if __name__ == "__main__":
    os.chdir(APP_PATH.parent)
    runpy.run_path(str(APP_PATH), run_name="__main__")
