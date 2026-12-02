"""Fail-closed licence gate for desktop startup.

Kept free of tkinter/MT5 imports so the policy can be unit-tested. The rule is simple:
unless a licence check *positively* succeeds, the program exits. A missing module, an
unexpected exception, or a validator that calls ``sys.exit`` never results in a running app.
"""

from __future__ import annotations

from typing import Callable


def enforce_desktop_license(
    validate_or_exit: Callable[[], object],
    legacy_enforce: Callable[[], bool] | None,
    logger,
) -> None:
    """Return only if a licence is valid; otherwise raise ``SystemExit(1)``.

    validate_or_exit: primary validator (may import lazily). It exits on its own when the
        licence is invalid; that ``SystemExit`` is deliberately NOT caught here.
    legacy_enforce: fallback used only when the primary validator module cannot be imported;
        ``None`` when the licence system is not available at all.
    """
    try:
        validate_or_exit()
        logger.info("License validation passed")
        return
    except SystemExit:
        raise
    except ImportError as exc:
        logger.warning("License validator unavailable (%s); trying legacy check", exc)
    except Exception as exc:
        logger.critical("License validation error: %s - refusing to start", exc)
        raise SystemExit(1) from exc

    if legacy_enforce is None:
        logger.critical("License system not available - refusing to start")
        raise SystemExit(1)
    try:
        ok = bool(legacy_enforce())
    except SystemExit:
        raise
    except Exception as exc:
        logger.critical("License fallback error: %s - refusing to start", exc)
        raise SystemExit(1) from exc
    if not ok:
        logger.critical("License verification failed - refusing to start")
        raise SystemExit(1)
    logger.info("License validation passed (legacy check)")
