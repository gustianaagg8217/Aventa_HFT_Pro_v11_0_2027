from datetime import datetime, timedelta, timezone

from generate_build_info import generate_build_info


def test_build_info_increments_series_and_records_local_timestamp(tmp_path):
    first_time = datetime(
        2026,
        11,
        21,
        11,
        30,
        45,
        tzinfo=timezone(timedelta(hours=7)),
    )
    second_time = first_time.replace(minute=31)

    first_series, first_timestamp = generate_build_info(tmp_path, first_time)
    second_series, second_timestamp = generate_build_info(tmp_path, second_time)

    assert first_series == 1
    assert first_timestamp == "2026-11-21 11:30:45+07:00"
    assert second_series == 2
    assert second_timestamp == "2026-11-21 11:31:45+07:00"
    assert (tmp_path / ".build_number").read_text(encoding="ascii").strip() == "2"
    assert "BUILD_SERIES = 2" in (tmp_path / "build_info.py").read_text(
        encoding="utf-8"
    )
