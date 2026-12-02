import logging

import pytest

from license_gate import enforce_desktop_license

LOG = logging.getLogger("test_license_gate")


def exits(*args):
    with pytest.raises(SystemExit) as info:
        enforce_desktop_license(*args, LOG)
    return info.value.code


def test_valid_primary_license_lets_the_app_start():
    calls = []
    enforce_desktop_license(lambda: calls.append("primary") or True, None, LOG)
    assert calls == ["primary"]


def test_primary_validator_exit_is_not_swallowed():
    """Regression: the old code caught SystemExit and continued in 'demo mode'."""
    def invalid():
        raise SystemExit(1)

    legacy_called = []
    assert exits(invalid, lambda: legacy_called.append(1) or True) == 1
    assert legacy_called == []          # an explicit rejection must not fall through to legacy


def test_unexpected_error_in_validator_fails_closed():
    def boom():
        raise RuntimeError("disk error")

    assert exits(boom, lambda: True) == 1


def test_missing_validator_module_without_legacy_system_fails_closed():
    def missing():
        raise ImportError("license_validator")

    assert exits(missing, None) == 1


def test_missing_validator_module_uses_legacy_check_only_if_it_succeeds():
    def missing():
        raise ImportError("license_validator")

    enforce_desktop_license(missing, lambda: True, LOG)          # legacy OK -> starts
    assert exits(missing, lambda: False) == 1                    # legacy refuses -> exits


def test_legacy_check_errors_fail_closed():
    def missing():
        raise ImportError("license_validator")

    def legacy_boom():
        raise ValueError("bad license file")

    assert exits(missing, legacy_boom) == 1


def test_legacy_exit_is_propagated():
    def missing():
        raise ImportError("license_validator")

    def legacy_exit():
        raise SystemExit(3)

    assert exits(missing, legacy_exit) == 3
