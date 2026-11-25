"""Generate build metadata consumed by the packaged application."""

from datetime import datetime
from pathlib import Path


def generate_build_info(root=None, now=None):
    root = Path(root) if root is not None else Path(__file__).resolve().parent
    counter_path = root / ".build_number"
    info_path = root / "build_info.py"

    try:
        previous_series = int(counter_path.read_text(encoding="ascii").strip())
    except FileNotFoundError:
        previous_series = 0
    except ValueError as exc:
        raise ValueError(f"Invalid build counter in {counter_path}") from exc
    if previous_series < 0:
        raise ValueError(f"Invalid build counter in {counter_path}")

    build_series = previous_series + 1
    build_time = now or datetime.now().astimezone()
    if build_time.tzinfo is None:
        build_time = build_time.astimezone()
    build_timestamp = build_time.isoformat(sep=" ", timespec="seconds")

    counter_temp = counter_path.with_name(counter_path.name + ".tmp")
    info_temp = info_path.with_name(info_path.name + ".tmp")
    counter_temp.write_text(f"{build_series}\n", encoding="ascii")
    info_temp.write_text(
        f"BUILD_SERIES = {build_series}\n"
        f"BUILD_TIMESTAMP = {build_timestamp!r}\n",
        encoding="utf-8",
    )
    counter_temp.replace(counter_path)
    info_temp.replace(info_path)
    return build_series, build_timestamp


if __name__ == "__main__":
    series, timestamp = generate_build_info()
    print(f"Build series {series:04d} | {timestamp}")
