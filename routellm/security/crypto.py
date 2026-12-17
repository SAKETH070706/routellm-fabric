"""AES-256-GCM text encryption and key-ring management (BLUEPRINT §7.1 T9, §7.5, I6)."""

from __future__ import annotations

import base64
import binascii
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ENVELOPE_VERSION = 0x01
_ENVELOPE_VERSION_BYTE = bytes((ENVELOPE_VERSION,))
_NONCE_LEN = 12
_TAG_LEN = 16
MIN_ENVELOPE_LEN = 1 + _NONCE_LEN + _TAG_LEN
AES256_KEY_LEN = 32

_VALID_FIELDS: frozenset[str] = frozenset({"prompt", "response"})
_TRUTHY_ENV: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_FALSY_ENV: frozenset[str] = frozenset({"0", "false", "no", "off", ""})

ENV_TEXT_ENCRYPTION_ENABLED = "ROUTELLM_TEXT_ENCRYPTION_ENABLED"
ENV_ENC_KEYS = "ROUTELLM_ENC_KEYS"
ENV_ACTIVE_ENC_KEY_ID = "ROUTELLM_ACTIVE_ENC_KEY_ID"


class CryptoError(RuntimeError):
    """Base error for AES-256-GCM encryption, decryption, and key configuration."""


class CryptoConfigError(CryptoError, ValueError):
    """Raised when encryption key-ring configuration is invalid."""


class EncryptionUnavailableError(CryptoError):
    """Raised when encryption is required but disabled or no active key is available."""


class DecryptionError(CryptoError):
    """Raised when ciphertext envelope validation or AES-GCM authentication fails."""


@dataclass(frozen=True, slots=True)
class EncryptedPair:
    """Encrypted prompt/response payload paired with the pinned key ID."""

    prompt_enc: bytes | None
    response_enc: bytes | None
    enc_key_id: str | None


def _validate_non_empty_id(value: str, *, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise CryptoConfigError(f"{name} must be a non-empty string without outer whitespace")
    if any(ord(ch) < 32 for ch in value):
        raise CryptoConfigError(f"{name} must not contain control characters")
    return value


def _validate_field(field: str) -> Literal["prompt", "response"]:
    if field not in _VALID_FIELDS:
        raise CryptoConfigError("field must be 'prompt' or 'response'")
    return field  # type: ignore[return-value]


def _decode_strict_key_b64(raw_b64: str) -> bytes:
    if not isinstance(raw_b64, str) or not raw_b64 or any(ch.isspace() for ch in raw_b64):
        raise CryptoConfigError("Encryption key must be a non-empty compact base64 string")
    try:
        if "-" in raw_b64 or "_" in raw_b64:
            if "+" in raw_b64 or "/" in raw_b64:
                raise CryptoConfigError("Mixed base64 alphabets are not allowed")
            decoded = base64.b64decode(raw_b64.encode("ascii"), altchars=b"-_", validate=True)
        else:
            decoded = base64.b64decode(raw_b64.encode("ascii"), validate=True)
    except (binascii.Error, UnicodeEncodeError, ValueError):
        raise CryptoConfigError("Invalid base64 encoding for encryption key") from None

    if len(decoded) != AES256_KEY_LEN:
        raise CryptoConfigError("AES-256 encryption key must decode to exactly 32 bytes")
    return decoded


def _reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    obj: dict[str, object] = {}
    for key, value in pairs:
        if key in obj:
            raise CryptoConfigError("Duplicate encryption key_id")
        obj[key] = value
    return obj


def _parse_keys_spec(raw_spec: str) -> dict[str, bytes]:
    stripped = raw_spec.strip()
    if not stripped:
        return {}

    parsed: dict[str, bytes] = {}
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped, object_pairs_hook=_reject_duplicate_json_keys)
        except json.JSONDecodeError:
            raise CryptoConfigError("Invalid JSON in encryption key configuration") from None
        if not isinstance(obj, dict):
            raise CryptoConfigError("JSON encryption key configuration must be an object")
        for key_id, b64_val in obj.items():
            kid = _validate_non_empty_id(key_id, name="key_id")
            if not isinstance(b64_val, str):
                raise CryptoConfigError("Encryption key value must be a base64 string")
            if kid in parsed:
                raise CryptoConfigError("Duplicate encryption key_id")
            parsed[kid] = _decode_strict_key_b64(b64_val)
        return parsed

    for item in stripped.split(","):
        entry = item.strip()
        if not entry:
            raise CryptoConfigError("Empty entry in encryption key list")
        if entry.count(":") != 1:
            raise CryptoConfigError("Encryption key entry must have 'key_id:base64' format")
        raw_kid, raw_b64 = entry.split(":", 1)
        kid = _validate_non_empty_id(raw_kid, name="key_id")
        if kid in parsed:
            raise CryptoConfigError("Duplicate encryption key_id")
        parsed[kid] = _decode_strict_key_b64(raw_b64)
    return parsed


def _length_prefix_utf8(value: str) -> bytes:
    encoded = value.encode("utf-8")
    return len(encoded).to_bytes(4, "big") + encoded


def _build_aad(
    *,
    tenant_id: str,
    request_id: str,
    field: Literal["prompt", "response"],
    key_id: str,
    version: int,
) -> bytes:
    return b"".join(
        (
            b"routellm-aad",
            bytes((version,)),
            _length_prefix_utf8(tenant_id),
            _length_prefix_utf8(request_id),
            _length_prefix_utf8(field),
            _length_prefix_utf8(key_id),
        )
    )


class KeyRing:
    """Validated AES-256 key ring supporting key rotation and disabled mode."""

    def __init__(
        self,
        keys: Mapping[str, bytes] | None = None,
        *,
        active_key_id: str | None = None,
        enabled: bool = True,
    ) -> None:
        if not isinstance(enabled, bool):
            raise CryptoConfigError("enabled must be a boolean")

        validated: dict[str, bytes] = {}
        if keys is not None:
            for raw_kid, raw_key in keys.items():
                kid = _validate_non_empty_id(raw_kid, name="key_id")
                if not isinstance(raw_key, bytes) or len(raw_key) != AES256_KEY_LEN:
                    raise CryptoConfigError("Every AES-256 key must be exactly 32 bytes")
                validated[kid] = raw_key

        resolved_active: str | None = None
        if active_key_id is not None:
            resolved_active = _validate_non_empty_id(active_key_id, name="active_key_id")

        if enabled:
            if not validated:
                raise CryptoConfigError("At least one encryption key is required when enabled")
            if resolved_active is None:
                raise CryptoConfigError("active_key_id is required when encryption is enabled")
            if resolved_active not in validated:
                raise CryptoConfigError("active_key_id must reference a configured key")
        elif resolved_active is not None and resolved_active not in validated:
            raise CryptoConfigError("active_key_id must reference a configured key")

        self._enabled = enabled
        self._keys = validated
        self._active_key_id = resolved_active

    @property
    def enabled(self) -> bool:
        """Whether text encryption is enabled."""
        return self._enabled

    @property
    def active_key_id(self) -> str | None:
        """Active key ID used for new encryptions, or None if disabled/unset."""
        return self._active_key_id

    @property
    def key_ids(self) -> tuple[str, ...]:
        """Configured key IDs available for decryption."""
        return tuple(self._keys.keys())

    def get_key(self, key_id: str) -> bytes | None:
        """Return the 32-byte key for key_id, or None if unknown."""
        return self._keys.get(key_id)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> KeyRing:
        """Construct a validated KeyRing from an environment mapping."""
        env = os.environ if environ is None else environ
        raw_enabled = env.get(ENV_TEXT_ENCRYPTION_ENABLED, "false").strip().lower()
        if raw_enabled in _TRUTHY_ENV:
            enabled = True
        elif raw_enabled in _FALSY_ENV:
            enabled = False
        else:
            raise CryptoConfigError(
                f"{ENV_TEXT_ENCRYPTION_ENABLED} must be a boolean string"
            )

        raw_keys = env.get(ENV_ENC_KEYS, "")
        keys = _parse_keys_spec(raw_keys)

        raw_active = env.get(ENV_ACTIVE_ENC_KEY_ID)
        active_key_id = raw_active.strip() if raw_active and raw_active.strip() else None

        return cls(keys, active_key_id=active_key_id, enabled=enabled)


class TextCipher:
    """AES-256-GCM cipher binding prompt/response payloads to request context via AAD."""

    def __init__(self, keyring: KeyRing) -> None:
        self._keyring = keyring

    @property
    def keyring(self) -> KeyRing:
        """Underlying validated key ring."""
        return self._keyring

    def encrypt(
        self,
        plaintext: str,
        *,
        tenant_id: str,
        request_id: str,
        field: Literal["prompt", "response"],
        key_id: str | None = None,
    ) -> tuple[bytes, str]:
        """Encrypt UTF-8 plaintext with AES-256-GCM and return (envelope_bytes, key_id)."""
        if not self._keyring.enabled:
            raise EncryptionUnavailableError("Text encryption is disabled")
        if not isinstance(plaintext, str):
            raise CryptoConfigError("plaintext must be a str")

        tid = _validate_non_empty_id(tenant_id, name="tenant_id")
        rid = _validate_non_empty_id(request_id, name="request_id")
        validated_field = _validate_field(field)

        target_kid = (
            _validate_non_empty_id(key_id, name="key_id")
            if key_id is not None
            else self._keyring.active_key_id
        )
        if target_kid is None:
            raise EncryptionUnavailableError("No active encryption key configured")

        key = self._keyring.get_key(target_kid)
        if key is None:
            raise EncryptionUnavailableError("Requested encryption key_id is not available")

        nonce = os.urandom(_NONCE_LEN)
        aad = _build_aad(
            tenant_id=tid,
            request_id=rid,
            field=validated_field,
            key_id=target_kid,
            version=ENVELOPE_VERSION,
        )
        try:
            ct_and_tag = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad)
        except Exception:
            raise CryptoError("AES-GCM encryption failed") from None

        return _ENVELOPE_VERSION_BYTE + nonce + ct_and_tag, target_kid

    def decrypt(
        self,
        blob: bytes,
        *,
        tenant_id: str,
        request_id: str,
        field: Literal["prompt", "response"],
        key_id: str,
    ) -> str:
        """Decrypt and authenticate an envelope produced by encrypt()."""
        if not isinstance(blob, bytes) or len(blob) < MIN_ENVELOPE_LEN:
            raise DecryptionError("Malformed or truncated ciphertext envelope")
        if blob[0] != ENVELOPE_VERSION:
            raise DecryptionError("Unsupported ciphertext envelope version")

        tid = _validate_non_empty_id(tenant_id, name="tenant_id")
        rid = _validate_non_empty_id(request_id, name="request_id")
        validated_field = _validate_field(field)
        kid = _validate_non_empty_id(key_id, name="key_id")

        key = self._keyring.get_key(kid)
        if key is None:
            raise DecryptionError("Unknown encryption key_id")

        nonce = blob[1 : 1 + _NONCE_LEN]
        ct_and_tag = blob[1 + _NONCE_LEN :]
        aad = _build_aad(
            tenant_id=tid,
            request_id=rid,
            field=validated_field,
            key_id=kid,
            version=ENVELOPE_VERSION,
        )
        try:
            plaintext_bytes = AESGCM(key).decrypt(nonce, ct_and_tag, aad)
        except Exception:
            raise DecryptionError("AES-GCM authentication or decryption failed") from None

        try:
            return plaintext_bytes.decode("utf-8")
        except UnicodeDecodeError:
            raise DecryptionError("Decrypted payload is not valid UTF-8") from None

    def encrypt_pair(
        self,
        prompt: str | None,
        response: str | None,
        *,
        tenant_id: str,
        request_id: str,
        retain_text: bool,
    ) -> EncryptedPair:
        """Encrypt optional prompt/response pair using a single pinned key_id."""
        if not isinstance(retain_text, bool):
            raise CryptoConfigError("retain_text must be a boolean")
        if not retain_text:
            return EncryptedPair(prompt_enc=None, response_enc=None, enc_key_id=None)

        if not self._keyring.enabled:
            raise EncryptionUnavailableError(
                "Text retention requested while encryption is disabled"
            )
        pinned_kid = self._keyring.active_key_id
        if pinned_kid is None or self._keyring.get_key(pinned_kid) is None:
            raise EncryptionUnavailableError(
                "Text retention requested without an available active key"
            )

        prompt_enc: bytes | None = None
        response_enc: bytes | None = None
        if prompt is not None:
            prompt_enc, _ = self.encrypt(
                prompt,
                tenant_id=tenant_id,
                request_id=request_id,
                field="prompt",
                key_id=pinned_kid,
            )
        if response is not None:
            response_enc, _ = self.encrypt(
                response,
                tenant_id=tenant_id,
                request_id=request_id,
                field="response",
                key_id=pinned_kid,
            )

        enc_key_id = pinned_kid if (prompt_enc is not None or response_enc is not None) else None
        return EncryptedPair(
            prompt_enc=prompt_enc,
            response_enc=response_enc,
            enc_key_id=enc_key_id,
        )
