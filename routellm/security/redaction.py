"""Unified secret/PII redaction and Python logging filter (BLUEPRINT §7.1 T11, I6)."""

from __future__ import annotations

import logging
import re
import sys
import traceback
from collections.abc import Mapping
from typing import Any

REDACTED = "[REDACTED]"

_SAFE_META_KEYS: frozenset[str] = frozenset(
    {
        "enc_key_id",
        "est_input_tokens",
        "input_tokens",
        "max_output_tokens",
        "output_tokens",
        "prompt_sha256",
        "token_count",
        "tokens",
    }
)

_SENSITIVE_TOKENS: frozenset[str] = frozenset(
    {
        "apikey",
        "auth",
        "authorization",
        "canary",
        "cookie",
        "credential",
        "credentials",
        "jwt",
        "passwd",
        "password",
        "prompt",
        "response",
        "secret",
        "secrets",
        "token",
    }
)

_SENSITIVE_EXACT_OR_COMPOUND: frozenset[str] = frozenset(
    {
        "access_token",
        "api_key",
        "key_hash",
        "messages",
        "password_hash",
        "private_key",
        "raw_key",
        "refresh_token",
    }
)

_CAMEL_BOUNDARY_1_RE = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_BOUNDARY_2_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_KEY_TOKEN_SPLIT_RE = re.compile(r"[_\-.]+")

_URL_CRED_RE = re.compile(r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://)([^\s/@:]+:[^\s/@]+@)")
_SECRET_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\brtk_[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\brlf_[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgsk_[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{16,}\b", re.IGNORECASE),
    re.compile(r"\bBasic\s+[A-Za-z0-9+/=]{8,}\b", re.IGNORECASE),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bCANARY_[A-Za-z0-9_-]{12,}\b"),
    re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?"
        r"(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)"
    ),
)

_STANDARD_LOG_RECORD_ATTRS: frozenset[str] = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "message",
        "module",
        "msecs",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)


def is_sensitive_key(key: str) -> bool:
    """Return True if a key name indicates secret, credential, or prompt/response data."""
    stripped = key.strip()
    exact_lower = stripped.lower()
    if exact_lower in _SAFE_META_KEYS:
        return False
    if exact_lower in _SENSITIVE_EXACT_OR_COMPOUND:
        return True

    # Normalize camelCase and PascalCase boundaries before lowercasing.
    camel_split = _CAMEL_BOUNDARY_2_RE.sub(r"\1_\2", stripped)
    camel_split = _CAMEL_BOUNDARY_1_RE.sub(r"\1_\2", camel_split)
    normalized = camel_split.lower()

    if normalized in _SENSITIVE_EXACT_OR_COMPOUND:
        return True
    tokens = [tok for tok in _KEY_TOKEN_SPLIT_RE.split(normalized) if tok]
    joined_underscored = "_".join(tokens)
    if any(compound in joined_underscored for compound in ("api_key", "private_key")):
        return True

    return any(tok in _SENSITIVE_TOKENS for tok in tokens)


def redact_secret_strings(text: str) -> str:
    """Redact known secret tokens, credentials, PEM keys, and URL passwords in text."""
    redacted = _URL_CRED_RE.sub(rf"\1{REDACTED}@", text)
    for pattern in _SECRET_VALUE_PATTERNS:
        redacted = pattern.sub(REDACTED, redacted)
    return redacted


def sanitize_value(
    val: Any,
    *,
    preserve_tuples: bool = False,
    non_str_key_error: type[Exception] | None = None,
) -> Any:
    """Recursively sanitize dicts, sequences, and strings without mutating inputs."""
    if isinstance(val, str):
        return redact_secret_strings(val)
    if isinstance(val, tuple):
        items = [
            sanitize_value(
                item,
                preserve_tuples=preserve_tuples,
                non_str_key_error=non_str_key_error,
            )
            for item in val
        ]
        return tuple(items) if preserve_tuples else items
    if isinstance(val, list):
        return [
            sanitize_value(
                item,
                preserve_tuples=preserve_tuples,
                non_str_key_error=non_str_key_error,
            )
            for item in val
        ]
    if isinstance(val, Mapping):
        cleaned: dict[str, Any] = {}
        for k, v in val.items():
            if not isinstance(k, str):
                if non_str_key_error is not None:
                    raise non_str_key_error("Audit payload keys must be strings")
                cleaned_key = redact_secret_strings(str(k))
                cleaned[cleaned_key] = sanitize_value(
                    v,
                    preserve_tuples=preserve_tuples,
                    non_str_key_error=non_str_key_error,
                )
            else:
                cleaned[k] = (
                    REDACTED
                    if is_sensitive_key(k)
                    else sanitize_value(
                        v,
                        preserve_tuples=preserve_tuples,
                        non_str_key_error=non_str_key_error,
                    )
                )
        return cleaned
    if isinstance(val, Exception):
        return redact_secret_strings(str(val))
    return val


def _format_and_redact_exc_info(exc_info: Any) -> str | None:
    if exc_info is True:
        exc_type, exc_val, exc_tb = sys.exc_info()
    elif isinstance(exc_info, tuple) and len(exc_info) == 3:
        exc_type, exc_val, exc_tb = exc_info
    elif isinstance(exc_info, BaseException):
        exc_type, exc_val, exc_tb = type(exc_info), exc_info, exc_info.__traceback__
    else:
        return None

    if exc_type is None or exc_val is None:
        return None
    formatted = "".join(traceback.format_exception(exc_type, exc_val, exc_tb)).rstrip("\n")
    return redact_secret_strings(formatted)


class SecretRedactingFilter(logging.Filter):
    """Logging filter that redacts secrets, sensitive keys, and tracebacks."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.args:
            if isinstance(record.args, Mapping):
                sanitized_args: Any = sanitize_value(record.args, preserve_tuples=True)
            elif isinstance(record.args, tuple):
                sanitized_args = tuple(
                    sanitize_value(arg, preserve_tuples=True) for arg in record.args
                )
            elif isinstance(record.args, list):
                sanitized_args = [
                    sanitize_value(arg, preserve_tuples=True) for arg in record.args
                ]
            else:
                sanitized_args = sanitize_value(record.args, preserve_tuples=True)

            if (
                record.name == "uvicorn.access"
                and isinstance(sanitized_args, tuple)
                and len(sanitized_args) == 5
            ):
                if isinstance(record.msg, str):
                    record.msg = redact_secret_strings(record.msg)
                record.args = sanitized_args
            else:
                try:
                    if isinstance(record.msg, str):
                        base_msg = record.msg
                    elif isinstance(record.msg, (Mapping, list, tuple)):
                        base_msg = str(sanitize_value(record.msg, preserve_tuples=True))
                    else:
                        base_msg = str(record.msg)
                    formatted = base_msg % sanitized_args
                except (TypeError, ValueError, KeyError):
                    if isinstance(record.msg, str):
                        safe_msg = redact_secret_strings(record.msg)
                    elif isinstance(record.msg, (Mapping, list, tuple)):
                        safe_msg = str(sanitize_value(record.msg, preserve_tuples=True))
                    else:
                        safe_msg = redact_secret_strings(str(record.msg))
                    formatted = f"{safe_msg} [args={REDACTED}]"

                record.msg = redact_secret_strings(formatted)
                record.args = None
        else:
            if isinstance(record.msg, str):
                record.msg = redact_secret_strings(record.msg)
            elif isinstance(record.msg, (Mapping, list, tuple)):
                record.msg = sanitize_value(record.msg, preserve_tuples=True)
            elif record.msg is not None:
                record.msg = redact_secret_strings(str(record.msg))
            record.args = None

        if isinstance(record.stack_info, str):
            record.stack_info = redact_secret_strings(record.stack_info)

        if isinstance(record.exc_text, str):
            record.exc_text = redact_secret_strings(record.exc_text)

        if record.exc_info:
            redacted_tb = _format_and_redact_exc_info(record.exc_info)
            if redacted_tb is not None:
                record.exc_text = redacted_tb
            record.exc_info = None

        for attr_name in list(record.__dict__.keys()):
            if attr_name in _STANDARD_LOG_RECORD_ATTRS:
                continue
            if is_sensitive_key(attr_name):
                record.__dict__[attr_name] = REDACTED
            else:
                record.__dict__[attr_name] = sanitize_value(
                    record.__dict__[attr_name],
                    preserve_tuples=True,
                )

        return True


def _attach_filter_if_missing(target: logging.Filterer, flt: SecretRedactingFilter) -> None:
    if not any(isinstance(existing, SecretRedactingFilter) for existing in target.filters):
        target.addFilter(flt)


def install_log_redaction(
    logger: logging.Logger | None = None,
) -> SecretRedactingFilter:
    """Idempotently attach SecretRedactingFilter to loggers and their handlers."""
    flt = SecretRedactingFilter()
    target = logger if logger is not None else logging.getLogger()
    _attach_filter_if_missing(target, flt)
    for handler in target.handlers:
        _attach_filter_if_missing(handler, flt)

    if logger is None:
        for maybe_logger in list(logging.root.manager.loggerDict.values()):
            if isinstance(maybe_logger, logging.Logger):
                for handler in maybe_logger.handlers:
                    _attach_filter_if_missing(handler, flt)

    return flt
