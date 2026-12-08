"""Credential redaction shared by console output and owner notifications."""

import os
import re
from urllib.parse import quote


_REDACTED = "***REDACTED***"
_CREDENTIAL_FIELD = re.compile(
    r"""(?ix)
    (?P<field>
        \b(?:[\w-]* (?: token | secret ) | (?: api | secret | private | access )[_-]?key | key)\b
        ['"]? \s* [:=] \s*
    )
    (?P<value> "[^"\r\n]*" | '[^'\r\n]*' | [^\s,'";<>&]+ )
    """
)
_BEARER_TOKEN = re.compile(r"(?i)(\bbearer\s+)[A-Za-z0-9._~+/-]+=*")
_TELEGRAM_URL_TOKEN = re.compile(
    r"""(?i)(https?://api\.telegram\.org/(?:file/)?bot)[^/\s?#'"<>]+"""
)
_TELEGRAM_TOKEN = re.compile(
    r"(?i)(?<![A-Za-z0-9_-])\d+(?::|%3a)[A-Za-z0-9_-]{30,}"
)
_LONG_TOKEN = re.compile(r"\b[A-Za-z0-9_-]{40,}\b")


def filter_sensitive_data(error_message: str) -> str:
    """Redact recognizable credentials while retaining surrounding error details."""
    if not error_message:
        return error_message

    token = os.getenv("BOT_TOKEN", "").strip()
    if token:
        encoded_token = quote(token, safe="")
        for value in (encoded_token, encoded_token.replace("%3A", "%3a"), token):
            error_message = error_message.replace(value, _REDACTED)

    error_message = _TELEGRAM_URL_TOKEN.sub(r"\1" + _REDACTED, error_message)
    error_message = _TELEGRAM_TOKEN.sub(_REDACTED, error_message)
    error_message = _BEARER_TOKEN.sub(r"\1" + _REDACTED, error_message)
    error_message = _CREDENTIAL_FIELD.sub(r"\g<field>" + _REDACTED, error_message)
    return _LONG_TOKEN.sub(_REDACTED, error_message)


def mask_tokens(text: str) -> str:
    """Redact credentials and standalone hexadecimal tokens."""
    if not text:
        return text

    return re.sub(r"\b[A-Fa-f0-9]{32,64}\b", _REDACTED, filter_sensitive_data(text))
