"""Offline unit tests for M5.4b AES-256-GCM crypto and unified log redaction."""

from __future__ import annotations

import base64
import copy
import io
import logging
import os
import uuid

import pytest

from routellm.security import (
    AES256_KEY_LEN,
    ENVELOPE_VERSION,
    MIN_ENVELOPE_LEN,
    REDACTED,
    CryptoConfigError,
    DecryptionError,
    EncryptedPair,
    EncryptionUnavailableError,
    KeyRing,
    SecretRedactingFilter,
    TextCipher,
    install_log_redaction,
    is_sensitive_key,
    redact_secret_strings,
    sanitize_payload,
    sanitize_value,
)


def _make_b64_key(seed: bytes | None = None) -> tuple[bytes, str]:
    raw = seed if seed is not None else os.urandom(AES256_KEY_LEN)
    return raw, base64.b64encode(raw).decode("ascii")


def _make_cipher(
    *,
    key_id: str = "k1",
    enabled: bool = True,
) -> tuple[TextCipher, bytes]:
    raw, b64 = _make_b64_key(b"\x11" * AES256_KEY_LEN)
    ring = KeyRing({key_id: raw}, active_key_id=key_id, enabled=enabled)
    return TextCipher(ring), raw


class TestKeyRingAndConfig:
    """Tests for KeyRing validation, env parsing, and fail-closed config."""

    def test_from_env_json_and_csv_deterministic(self) -> None:
        raw1, b64_1 = _make_b64_key(b"\x01" * 32)
        raw2, b64_2 = _make_b64_key(b"\x02" * 32)

        json_ring = KeyRing.from_env(
            {
                "ROUTELLM_TEXT_ENCRYPTION_ENABLED": "true",
                "ROUTELLM_ENC_KEYS": f'{{"k1": "{b64_1}", "k2": "{b64_2}"}}',
                "ROUTELLM_ACTIVE_ENC_KEY_ID": "k2",
            }
        )
        assert json_ring.enabled is True
        assert json_ring.active_key_id == "k2"
        assert json_ring.get_key("k1") == raw1
        assert json_ring.get_key("k2") == raw2

        csv_ring = KeyRing.from_env(
            {
                "ROUTELLM_TEXT_ENCRYPTION_ENABLED": "1",
                "ROUTELLM_ENC_KEYS": f"k1:{b64_1}, k2:{b64_2}",
                "ROUTELLM_ACTIVE_ENC_KEY_ID": "k1",
            }
        )
        assert csv_ring.enabled is True
        assert csv_ring.active_key_id == "k1"
        assert csv_ring.get_key("k1") == raw1
        assert csv_ring.get_key("k2") == raw2

    def test_urlsafe_base64_accepted(self) -> None:
        raw = bytes(range(32))
        b64_url = base64.urlsafe_b64encode(raw).decode("ascii")
        ring = KeyRing.from_env(
            {
                "ROUTELLM_TEXT_ENCRYPTION_ENABLED": "true",
                "ROUTELLM_ENC_KEYS": f"k1:{b64_url}",
                "ROUTELLM_ACTIVE_ENC_KEY_ID": "k1",
            }
        )
        assert ring.get_key("k1") == raw

    @pytest.mark.parametrize("bad_len", [0, 16, 31, 33, 64])
    def test_invalid_key_size_rejected(self, bad_len: int) -> None:
        bad_b64 = base64.b64encode(b"x" * bad_len).decode("ascii")
        with pytest.raises(CryptoConfigError):
            KeyRing.from_env(
                {
                    "ROUTELLM_TEXT_ENCRYPTION_ENABLED": "true",
                    "ROUTELLM_ENC_KEYS": f"k1:{bad_b64}",
                    "ROUTELLM_ACTIVE_ENC_KEY_ID": "k1",
                }
            )
        with pytest.raises(CryptoConfigError):
            KeyRing({"k1": b"x" * bad_len}, active_key_id="k1", enabled=True)

    @pytest.mark.parametrize(
        "bad_b64",
        [
            "not-base64!!!",
            "AAAA",
            "A" * 43,  # invalid padding
            "AAAA AAAA",  # whitespace inside key
        ],
    )
    def test_invalid_base64_rejected_without_leaking_key(self, bad_b64: str) -> None:
        with pytest.raises(CryptoConfigError) as exc_info:
            KeyRing.from_env(
                {
                    "ROUTELLM_TEXT_ENCRYPTION_ENABLED": "true",
                    "ROUTELLM_ENC_KEYS": f"k1:{bad_b64}",
                    "ROUTELLM_ACTIVE_ENC_KEY_ID": "k1",
                }
            )
        assert bad_b64 not in str(exc_info.value)

    def test_missing_configuration_fails_closed(self) -> None:
        with pytest.raises(CryptoConfigError):
            KeyRing.from_env({"ROUTELLM_TEXT_ENCRYPTION_ENABLED": "true"})

        _, b64_1 = _make_b64_key(b"\x03" * 32)
        with pytest.raises(CryptoConfigError):
            KeyRing.from_env(
                {
                    "ROUTELLM_TEXT_ENCRYPTION_ENABLED": "true",
                    "ROUTELLM_ENC_KEYS": f"k1:{b64_1}",
                }
            )

        with pytest.raises(CryptoConfigError):
            KeyRing.from_env(
                {
                    "ROUTELLM_TEXT_ENCRYPTION_ENABLED": "true",
                    "ROUTELLM_ENC_KEYS": f"k1:{b64_1}",
                    "ROUTELLM_ACTIVE_ENC_KEY_ID": "missing",
                }
            )

    def test_disabled_mode_allows_empty_config(self) -> None:
        ring = KeyRing.from_env({})
        assert ring.enabled is False
        assert ring.active_key_id is None
        assert ring.key_ids == ()


class TestTextCipherAES256GCM:
    """Tests for AES-256-GCM encryption, AAD binding, tampering, and rotation."""

    def test_utf8_round_trip(self) -> None:
        cipher, _ = _make_cipher()
        plaintext = "Hello 🌍 नमस्ते — café \n\t JSON: {\"a\": 1}"
        blob, kid = cipher.encrypt(
            plaintext,
            tenant_id="tenant-a",
            request_id="req-1",
            field="prompt",
        )
        assert kid == "k1"
        assert blob[0] == ENVELOPE_VERSION
        assert len(blob) >= MIN_ENVELOPE_LEN
        assert (
            cipher.decrypt(
                blob,
                tenant_id="tenant-a",
                request_id="req-1",
                field="prompt",
                key_id=kid,
            )
            == plaintext
        )

    def test_empty_string_exact_min_envelope(self) -> None:
        cipher, _ = _make_cipher()
        blob, kid = cipher.encrypt(
            "",
            tenant_id="t1",
            request_id="r1",
            field="response",
        )
        assert len(blob) == MIN_ENVELOPE_LEN
        assert (
            cipher.decrypt(
                blob,
                tenant_id="t1",
                request_id="r1",
                field="response",
                key_id=kid,
            )
            == ""
        )

    def test_large_payload_round_trip(self) -> None:
        cipher, _ = _make_cipher()
        plaintext = "A" * 65_536
        blob, kid = cipher.encrypt(
            plaintext,
            tenant_id="t1",
            request_id="r-large",
            field="prompt",
        )
        assert (
            cipher.decrypt(
                blob,
                tenant_id="t1",
                request_id="r-large",
                field="prompt",
                key_id=kid,
            )
            == plaintext
        )

    def test_fresh_nonce_uniqueness(self) -> None:
        cipher, _ = _make_cipher()
        blobs = [
            cipher.encrypt(
                "identical plaintext",
                tenant_id="t1",
                request_id="r1",
                field="prompt",
            )[0]
            for _ in range(32)
        ]
        nonces = {b[1:13] for b in blobs}
        assert len(nonces) == 32
        assert len(set(blobs)) == 32

    def test_wrong_key_and_unknown_key_id(self) -> None:
        cipher_1, _ = _make_cipher(key_id="k1")
        blob, kid = cipher_1.encrypt(
            "secret prompt",
            tenant_id="t1",
            request_id="r1",
            field="prompt",
        )

        # Unknown key_id
        with pytest.raises(DecryptionError):
            cipher_1.decrypt(
                blob,
                tenant_id="t1",
                request_id="r1",
                field="prompt",
                key_id="unknown-k",
            )

        # Same key_id name, different 32-byte key material
        other_ring = KeyRing({"k1": b"\x22" * AES256_KEY_LEN}, active_key_id="k1")
        cipher_2 = TextCipher(other_ring)
        with pytest.raises(DecryptionError) as exc_info:
            cipher_2.decrypt(
                blob,
                tenant_id="t1",
                request_id="r1",
                field="prompt",
                key_id=kid,
            )
        assert "secret prompt" not in str(exc_info.value)

    def test_malformed_truncated_and_unsupported_version(self) -> None:
        cipher, _ = _make_cipher()
        blob, kid = cipher.encrypt(
            "hello world",
            tenant_id="t1",
            request_id="r1",
            field="prompt",
        )

        for bad_blob in (b"", b"\x01" * 10, blob[: MIN_ENVELOPE_LEN - 1]):
            with pytest.raises(DecryptionError):
                cipher.decrypt(
                    bad_blob,
                    tenant_id="t1",
                    request_id="r1",
                    field="prompt",
                    key_id=kid,
                )

        # Unsupported version byte
        bad_ver = b"\x02" + blob[1:]
        with pytest.raises(DecryptionError):
            cipher.decrypt(
                bad_ver,
                tenant_id="t1",
                request_id="r1",
                field="prompt",
                key_id=kid,
            )

        # Truncated ciphertext
        with pytest.raises(DecryptionError):
            cipher.decrypt(
                blob[:-1],
                tenant_id="t1",
                request_id="r1",
                field="prompt",
                key_id=kid,
            )

    def test_tampered_nonce_ciphertext_and_tag(self) -> None:
        cipher, _ = _make_cipher()
        blob, kid = cipher.encrypt(
            "sensitive prompt",
            tenant_id="t1",
            request_id="r1",
            field="prompt",
        )

        # Tamper nonce (bytes 1..12)
        tampered_nonce = bytearray(blob)
        tampered_nonce[3] ^= 0xFF
        with pytest.raises(DecryptionError):
            cipher.decrypt(
                bytes(tampered_nonce),
                tenant_id="t1",
                request_id="r1",
                field="prompt",
                key_id=kid,
            )

        # Tamper ciphertext body (byte 13)
        tampered_ct = bytearray(blob)
        tampered_ct[13] ^= 0x01
        with pytest.raises(DecryptionError):
            cipher.decrypt(
                bytes(tampered_ct),
                tenant_id="t1",
                request_id="r1",
                field="prompt",
                key_id=kid,
            )

        # Tamper authentication tag (last byte)
        tampered_tag = bytearray(blob)
        tampered_tag[-1] ^= 0x80
        with pytest.raises(DecryptionError):
            cipher.decrypt(
                bytes(tampered_tag),
                tenant_id="t1",
                request_id="r1",
                field="prompt",
                key_id=kid,
            )

    def test_aad_binding_mismatch_and_collision_resistance(self) -> None:
        ring = KeyRing(
            {"k1": b"\x11" * 32, "k2": b"\x11" * 32},
            active_key_id="k1",
        )
        cipher = TextCipher(ring)
        blob, kid = cipher.encrypt(
            "aad bound",
            tenant_id="a|b",
            request_id="c",
            field="prompt",
        )

        # Wrong tenant_id
        with pytest.raises(DecryptionError):
            cipher.decrypt(blob, tenant_id="other", request_id="c", field="prompt", key_id=kid)

        # Wrong request_id
        with pytest.raises(DecryptionError):
            cipher.decrypt(blob, tenant_id="a|b", request_id="other", field="prompt", key_id=kid)

        # Wrong field
        with pytest.raises(DecryptionError):
            cipher.decrypt(blob, tenant_id="a|b", request_id="c", field="response", key_id=kid)

        # Wrong key_id (even with identical raw key bytes!)
        with pytest.raises(DecryptionError):
            cipher.decrypt(blob, tenant_id="a|b", request_id="c", field="prompt", key_id="k2")

        # Ambiguous delimiter collision attempt: ("a|b", "c") vs ("a", "b|c")
        with pytest.raises(DecryptionError):
            cipher.decrypt(blob, tenant_id="a", request_id="b|c", field="prompt", key_id=kid)

    def test_key_rotation_decrypts_old_and_encrypts_with_new(self) -> None:
        k1 = b"\x11" * 32
        k2 = b"\x22" * 32
        old_cipher = TextCipher(KeyRing({"k1": k1}, active_key_id="k1"))
        old_blob, old_kid = old_cipher.encrypt(
            "before rotation",
            tenant_id="t1",
            request_id="r1",
            field="prompt",
        )
        assert old_kid == "k1"

        rotated_cipher = TextCipher(KeyRing({"k1": k1, "k2": k2}, active_key_id="k2"))
        assert (
            rotated_cipher.decrypt(
                old_blob,
                tenant_id="t1",
                request_id="r1",
                field="prompt",
                key_id="k1",
            )
            == "before rotation"
        )

        new_blob, new_kid = rotated_cipher.encrypt(
            "after rotation",
            tenant_id="t1",
            request_id="r2",
            field="response",
        )
        assert new_kid == "k2"
        assert (
            rotated_cipher.decrypt(
                new_blob,
                tenant_id="t1",
                request_id="r2",
                field="response",
                key_id="k2",
            )
            == "after rotation"
        )

    def test_encrypt_pair_retain_text_false_and_true(self) -> None:
        disabled_cipher = TextCipher(KeyRing.from_env({}))
        pair = disabled_cipher.encrypt_pair(
            "raw prompt",
            "raw response",
            tenant_id="t1",
            request_id="r1",
            retain_text=False,
        )
        assert pair == EncryptedPair(prompt_enc=None, response_enc=None, enc_key_id=None)

        with pytest.raises(EncryptionUnavailableError):
            disabled_cipher.encrypt_pair(
                "raw prompt",
                "raw response",
                tenant_id="t1",
                request_id="r1",
                retain_text=True,
            )

        enabled_cipher, _ = _make_cipher(key_id="k-active")
        ok_pair = enabled_cipher.encrypt_pair(
            "raw prompt",
            None,
            tenant_id="t1",
            request_id="r2",
            retain_text=True,
        )
        assert ok_pair.enc_key_id == "k-active"
        assert ok_pair.prompt_enc is not None
        assert ok_pair.response_enc is None
        assert (
            enabled_cipher.decrypt(
                ok_pair.prompt_enc,
                tenant_id="t1",
                request_id="r2",
                field="prompt",
                key_id="k-active",
            )
            == "raw prompt"
        )


class TestUnifiedRedactionAndLoggingFilter:
    """Tests for key/value sanitization, logging filter, tracebacks, and propagation."""

    @pytest.mark.parametrize(
        "sensitive_key",
        [
            "clientSecret",
            "refreshToken",
            "apiKey",
            "privateKey",
            "accessToken",
            "authorizationHeader",
            "password",
            "secret_value",
            "APIKey",
            "UserPrompt",
            "RawResponse",
            "x-api-key",
            "auth.token",
        ],
    )
    def test_sensitive_keys_across_naming_styles(self, sensitive_key: str) -> None:
        assert is_sensitive_key(sensitive_key) is True

    @pytest.mark.parametrize(
        "safe_key",
        [
            "prompt_sha256",
            "est_input_tokens",
            "enc_key_id",
            "token_count",
            "input_tokens",
            "output_tokens",
        ],
    )
    def test_safe_metadata_keys_preserved_exact_only(self, safe_key: str) -> None:
        assert is_sensitive_key(safe_key) is False
        assert is_sensitive_key(f"{safe_key}_secret") is True
        assert is_sensitive_key(f"custom_{safe_key}_token") is True
        if safe_key in {"prompt_sha256", "token_count"}:
            assert is_sensitive_key(f"custom_{safe_key}") is True

    def test_nested_dicts_and_lists_non_mutating(self) -> None:
        original = {
            "prompt_sha256": "abc123",
            "token_count": 12,
            "clientSecret": "super-secret",
            "nested": [
                {
                    "apiKey": "sk-" + "1234567890abcdef1234567890",
                    "note": "using Bearer abcdefghijklmnop12345",
                    "enc_key_id": "k1",
                },
                "https://alice:hunter2@db.internal:5432/routellm",
            ],
        }
        snapshot = copy.deepcopy(original)
        cleaned = sanitize_value(original)

        assert original == snapshot
        assert cleaned["prompt_sha256"] == "abc123"
        assert cleaned["token_count"] == 12
        assert cleaned["clientSecret"] == REDACTED
        assert cleaned["nested"][0]["apiKey"] == REDACTED
        assert cleaned["nested"][0]["note"] == f"using {REDACTED}"
        assert cleaned["nested"][0]["enc_key_id"] == "k1"
        assert cleaned["nested"][1] == f"https://{REDACTED}@db.internal:5432/routellm"

    @pytest.mark.parametrize(
        "raw_text",
        [
            "openai sk-proj-1234567890abcdef12345678",
            "groq gsk_1234567890abcdef123456",
            "google AIzaSyDummyKey123456789012345",
            "github ghp_1234567890abcdef1234567890abcd",
            "aws AKIAIOSFODNN7EXAMPLE",
            "routellm rlf_1234567890abcdef1234",
            "token rtk_1234567890abcdef",
            "canary CANARY_1234567890abcdef",
            "auth Bearer secret_token_1234567890",
            "auth Basic dXNlcjpwYXNzd29yZA==",
            "jwt " + ".".join(["eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiIxMjM0In0", "sig12345678"]),
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----",
            "postgres://appuser:topsecret@localhost:5432/appdb",
        ],
    )
    def test_provider_and_credential_patterns_redacted(self, raw_text: str) -> None:
        out = redact_secret_strings(raw_text)
        assert out != raw_text
        assert REDACTED in out
        assert "topsecret" not in out
        assert "MIIEowIBAAKCAQEA" not in out
        assert "AKIAIOSFODNN7EXAMPLE" not in out

    def test_logging_filter_args_extra_tracebacks_and_propagation(self) -> None:
        parent_name = f"routellm.test.{uuid.uuid4().hex[:8]}"
        parent_logger = logging.getLogger(parent_name)
        child_logger = logging.getLogger(f"{parent_name}.child")
        parent_logger.setLevel(logging.DEBUG)
        parent_logger.propagate = False

        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(
            logging.Formatter(
                "%(levelname)s %(message)s secret=%(clientSecret)s safe=%(token_count)s"
            )
        )
        parent_logger.addHandler(handler)

        # Install multiple times; ensure idempotent non-duplicate filters.
        install_log_redaction(parent_logger)
        install_log_redaction(parent_logger)
        install_log_redaction(parent_logger)
        assert sum(isinstance(f, SecretRedactingFilter) for f in parent_logger.filters) == 1
        assert sum(isinstance(f, SecretRedactingFilter) for f in handler.filters) == 1

        # Tuple args + extra fields via child logger propagation
        child_logger.info(
            "tuple count=%d key=%s url=%s",
            3,
            "sk-1234567890abcdef1234567890",
            "https://user:pass123@example.com/path",
            extra={"clientSecret": "my-secret", "token_count": 7},
        )

        # Dict args formatting
        child_logger.info(
            "dict apiKey=%(apiKey)s enc=%(enc_key_id)s",
            {"apiKey": "raw-api-key", "enc_key_id": "k1"},
            extra={"clientSecret": "ok", "token_count": 9},
        )

        # Exception traceback redaction
        try:
            raise RuntimeError("Upstream failed with Bearer verysecretbearertoken123")
        except RuntimeError:
            child_logger.exception(
                "request failed",
                extra={"clientSecret": "val", "token_count": 1},
            )

        output = stream.getvalue()
        assert "sk-1234567890abcdef1234567890" not in output
        assert "pass123" not in output
        assert "my-secret" not in output
        assert "raw-api-key" not in output
        assert "verysecretbearertoken123" not in output
        assert "safe=7" in output
        assert "enc=k1" in output
        assert REDACTED in output

    def test_ledger_sanitize_payload_camelcase_regression(self) -> None:
        cleaned = sanitize_payload(
            {
                "clientSecret": "top-secret",
                "refreshToken": "rt-val",
                "apiKey": "ak-val",
                "privateKey": "pk-val",
                "prompt_sha256": "deadbeef",
                "token_count": 100,
                "nested": [{"authorizationHeader": "Bearer abcdefghijklmnop"}],
            }
        )
        assert cleaned["clientSecret"] == REDACTED
        assert cleaned["refreshToken"] == REDACTED
        assert cleaned["apiKey"] == REDACTED
        assert cleaned["privateKey"] == REDACTED
        assert cleaned["prompt_sha256"] == "deadbeef"
        assert cleaned["token_count"] == 100
        assert cleaned["nested"][0]["authorizationHeader"] == REDACTED

    def test_logging_interpolation_bypass_and_error_handling(self) -> None:
        logger_name = f"routellm.test.interp.{uuid.uuid4().hex[:8]}"
        root = logging.getLogger(logger_name)
        child = logging.getLogger(f"{logger_name}.child")
        root.setLevel(logging.DEBUG)
        root.propagate = False

        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        root.addHandler(handler)
        install_log_redaction(root)

        # Split-token Bearer and Basic credentials
        child.info("Bearer %s", "very_long_bearer_token_123")
        child.info("Basic %s", "dXNlcjpwYXNzd29yZA==")
        # Credential-bearing URL with %s placeholder (must not raise TypeError)
        child.info("https://admin:%s@db.internal/app", "hunter2")
        # Mapping-based formatting with sensitive keys
        child.info(
            "secret=%(clientSecret)s safe=%(enc_key_id)s",
            {"clientSecret": "my-map-secret", "enc_key_id": "k1"},
        )
        # Invalid formatting args must not raise or leak raw arg values
        child.info("bad count=%d secret=%s", "not-an-int", "sk-1234567890abcdef1234567890")
        # stack_info containing credentials must be redacted
        record = child.makeRecord(
            child.name,
            logging.WARNING,
            __file__,
            1,
            "stack check",
            (),
            None,
            sinfo="Stack frame: token=Bearer stack_secret_token_123456",
        )
        child.handle(record)

        output = stream.getvalue()
        assert "very_long_bearer_token_123" not in output
        assert "dXNlcjpwYXNzd29yZA==" not in output
        assert "hunter2" not in output
        assert "my-map-secret" not in output
        assert "not-an-int" not in output
        assert "sk-1234567890abcdef1234567890" not in output
        assert "stack_secret_token_123456" not in output
        assert f"https://{REDACTED}@db.internal/app" in output
        assert "safe=k1" in output
        assert output.count(REDACTED) >= 6

    def test_logging_mapping_msg_with_invalid_args_sanitized(self) -> None:
        logger_name = f"routellm.test.mapfallback.{uuid.uuid4().hex[:8]}"
        test_logger = logging.getLogger(logger_name)
        test_logger.setLevel(logging.DEBUG)
        test_logger.propagate = False

        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        test_logger.addHandler(handler)
        install_log_redaction(test_logger)

        test_logger.error(
            {
                "clientSecret": "secret-1",
                "api_key": "secret-2",
                "password": "secret-3",
                "accessToken": "secret-4",
                "enc_key_id": "k1",
            },
            "raw-positional-arg-secret",
        )

        output = stream.getvalue()
        assert "secret-1" not in output
        assert "secret-2" not in output
        assert "secret-3" not in output
        assert "secret-4" not in output
        assert "raw-positional-arg-secret" not in output
        assert "enc_key_id" in output
        assert "'k1'" in output
        assert f"[args={REDACTED}]" in output
        assert output.count(REDACTED) >= 5


class TestAdversarialConfigAndInputValidation:
    """Tests for duplicate JSON keys and strict input type validation."""

    def test_duplicate_json_key_ids_rejected_without_leaking_key(self) -> None:
        _, b64_1 = _make_b64_key(b"\x01" * 32)
        _, b64_2 = _make_b64_key(b"\x02" * 32)
        with pytest.raises(CryptoConfigError) as exc_info:
            KeyRing.from_env(
                {
                    "ROUTELLM_TEXT_ENCRYPTION_ENABLED": "true",
                    "ROUTELLM_ENC_KEYS": f'{{"k1": "{b64_1}", "k1": "{b64_2}"}}',
                    "ROUTELLM_ACTIVE_ENC_KEY_ID": "k1",
                }
            )
        assert b64_1 not in str(exc_info.value)
        assert b64_2 not in str(exc_info.value)

    @pytest.mark.parametrize("bad_retain", [1, 0, "true", None])
    def test_retain_text_requires_genuine_bool(self, bad_retain: object) -> None:
        cipher, _ = _make_cipher()
        with pytest.raises(CryptoConfigError):
            cipher.encrypt_pair(
                "hello",
                "world",
                tenant_id="t1",
                request_id="r1",
                retain_text=bad_retain,  # type: ignore[arg-type]
            )

    @pytest.mark.parametrize("bad_plaintext", [b"bytes-not-str", 123, ["list"]])
    def test_plaintext_must_be_str(self, bad_plaintext: object) -> None:
        cipher, _ = _make_cipher()
        with pytest.raises(CryptoConfigError):
            cipher.encrypt(
                bad_plaintext,  # type: ignore[arg-type]
                tenant_id="t1",
                request_id="r1",
                field="prompt",
            )
        with pytest.raises(CryptoConfigError):
            cipher.encrypt_pair(
                bad_plaintext,  # type: ignore[arg-type]
                None,
                tenant_id="t1",
                request_id="r1",
                retain_text=True,
            )
