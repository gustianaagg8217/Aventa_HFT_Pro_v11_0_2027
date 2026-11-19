"""Ed25519 license tokens shared by the issuer and the application verifier."""

import base64
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


LICENSE_PUBLIC_KEY_B64 = "ej56Z72CLZd5hbWyipF-b7kBoLvQquvToFEw3JnNbpQ"
TOKEN_PREFIX = "AV2"
MAX_LICENSE_DAYS = 36500


class LicenseTokenError(ValueError):
    """Raised when a license token cannot be issued or decoded safely."""


def _encode_urlsafe(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _decode_urlsafe(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def default_private_key_path() -> Path:
    configured_path = os.environ.get("AVENTA_LICENSE_PRIVATE_KEY")
    if configured_path:
        return Path(configured_path).expanduser()

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "Aventa" / "LicenseIssuer" / "ed25519_private.pem"
    return Path.home() / "AppData" / "Local" / "Aventa" / "LicenseIssuer" / "ed25519_private.pem"


def generate_license_token(
    hardware_id: str,
    expiry_days: int,
    *,
    private_key_path: str | os.PathLike | None = None,
    issued_at: datetime | None = None,
) -> str:
    if not isinstance(hardware_id, str) or not re.fullmatch(r"[0-9A-F]{16}", hardware_id):
        raise LicenseTokenError("Hardware ID must contain exactly 16 uppercase hexadecimal characters")
    if hardware_id == "ERROR_HWID":
        raise LicenseTokenError("Hardware ID could not be generated")
    if isinstance(expiry_days, bool) or not isinstance(expiry_days, int):
        raise LicenseTokenError("License duration must be an integer")
    if expiry_days != -1 and not 1 <= expiry_days <= MAX_LICENSE_DAYS:
        raise LicenseTokenError(f"License duration must be -1 or between 1 and {MAX_LICENSE_DAYS} days")

    key_path = Path(private_key_path) if private_key_path else default_private_key_path()
    try:
        private_key_data = key_path.read_bytes()
    except OSError as exc:
        raise LicenseTokenError(
            f"Issuer private key is unavailable at '{key_path}'; only the internal license issuer may generate serials"
        ) from exc

    try:
        private_key = serialization.load_pem_private_key(private_key_data, password=None)
    except (TypeError, ValueError) as exc:
        raise LicenseTokenError(f"Issuer private key at '{key_path}' is not a valid unencrypted PEM key") from exc
    if not isinstance(private_key, Ed25519PrivateKey):
        raise LicenseTokenError("Issuer private key must use Ed25519")

    issued_at = issued_at or datetime.now(timezone.utc)
    if issued_at.tzinfo is None:
        raise LicenseTokenError("Issue time must include a timezone")
    issued_at = issued_at.astimezone(timezone.utc)
    expires_at = None if expiry_days == -1 else issued_at + timedelta(days=expiry_days)
    payload = {
        "version": 2,
        "hardware_id": hardware_id,
        "expiry_days": expiry_days,
        "issued_at": issued_at.isoformat(),
        "expires_at": expires_at.isoformat() if expires_at else None,
    }
    payload_bytes = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signature = private_key.sign(payload_bytes)
    return f"{TOKEN_PREFIX}.{_encode_urlsafe(payload_bytes)}.{_encode_urlsafe(signature)}"


def decode_license_token(
    token: str,
    *,
    public_key_b64: str = LICENSE_PUBLIC_KEY_B64,
) -> dict | None:
    if not isinstance(token, str):
        return None

    try:
        prefix, encoded_payload, encoded_signature = token.strip().split(".")
        if prefix != TOKEN_PREFIX:
            return None
        payload_bytes = _decode_urlsafe(encoded_payload)
        signature = _decode_urlsafe(encoded_signature)
        public_key = Ed25519PublicKey.from_public_bytes(_decode_urlsafe(public_key_b64))
        public_key.verify(signature, payload_bytes)
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError, InvalidSignature):
        return None

    if not isinstance(payload, dict) or payload.get("version") != 2:
        return None
    hardware_id = payload.get("hardware_id")
    expiry_days = payload.get("expiry_days")
    if not isinstance(hardware_id, str) or not re.fullmatch(r"[0-9A-F]{16}", hardware_id):
        return None
    if isinstance(expiry_days, bool) or not isinstance(expiry_days, int):
        return None
    if expiry_days != -1 and not 1 <= expiry_days <= MAX_LICENSE_DAYS:
        return None

    try:
        issued_at = datetime.fromisoformat(payload["issued_at"])
        if issued_at.tzinfo is None:
            return None
        expires_at_text = payload["expires_at"]
        if expiry_days == -1:
            if expires_at_text is not None:
                return None
        else:
            expires_at = datetime.fromisoformat(expires_at_text)
            if expires_at.tzinfo is None:
                return None
            expected_expiry = issued_at + timedelta(days=expiry_days)
            if expires_at != expected_expiry:
                return None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None

    return payload
