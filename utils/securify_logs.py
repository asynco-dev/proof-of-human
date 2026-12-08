"""Security utilities for filtering sensitive data from logs."""

import re


def filter_sensitive_data(error_message: str) -> str:
    """Filter sensitive data from error messages.

    Removes bot tokens, API keys, and Telegram tokens while keeping
    error type, chat IDs, user IDs, and general info for debugging.

    Parameters:
        error_message (str): The error message to filter

    Returns:
        str: The filtered error message with sensitive data removed
    """
    if not error_message:
        return error_message

    result = error_message

    # Pattern 1: Remove token=... patterns (case insensitive)
    # Matches: token=..., Token=..., BOT_TOKEN=..., api_token=...
    result = re.sub(
        r'\b(token|bot_token|api_token|access_token|auth_token|secret)[=_][^\s\'"]*',
        r'\1=***REDACTED***',
        result,
        flags=re.IGNORECASE
    )

    # Pattern 2: Remove "Token:" style declarations
    # Matches: Token: ..., token: ..., BOT_TOKEN: ...
    result = re.sub(
        r'\b(token|bot_token|api_token|access_token|auth_token|secret)\s*:\s*[^\s\'"]*',
        r'\1: ***REDACTED***',
        result,
        flags=re.IGNORECASE
    )

    # Pattern 3: Remove bot_id:token patterns (common in logs)
    # Matches: 123456789:ABCABC... format (Telegram bot token format)
    # This keeps general text but removes actual token values
    result = re.sub(
        r'\b(\d{8,10}):[A-Za-z0-9_\-]{30,}\b',
        r'\1:***REDACTED***',
        result
    )

    # Pattern 4: Remove standalone Telegram-style tokens (40+ alphanumeric chars)
    # Telegram bot tokens are typically 45 chars: NNNNNNNNN:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA
    # We look for alphanumeric strings of 40+ characters that look like tokens
    result = re.sub(
        r'\b[A-Za-z0-9_\-]{40,}\b',
        '***TOKEN_REDACTED***',
        result
    )

    # Pattern 5: Remove token-like substrings in error descriptions
    # This catches tokens embedded in text like "Invalid token: ABC..."
    result = re.sub(
        r'(?i)(token|key|secret|api[_-]?key)[^\w]*(?:[:=]\s*)([^\s,]+)',
        r'\1=***REDACTED***',
        result
    )

    return result


def mask_tokens(text: str) -> str:
    """Mask token-like strings in text.

    Identifies and masks any token-like strings while keeping non-sensitive
    information visible. Uses multiple heuristics to detect tokens.

    Parameters:
        text (str): The text to mask

    Returns:
        str: The masked text with tokens replaced by ***REDACTED***
    """
    if not text:
        return text

    result = text

    # Pattern 1: Telegram bot token format - digits followed by colon and 30+ alphanumerics
    result = re.sub(
        r'\b\d{8,12}:[A-Za-z0-9_\-]{30,}\b',
        '***TELEGRAM_TOKEN***',
        result
    )

    # Pattern 2: Generic API token patterns (32+ hex chars or base64-like strings)
    # Common in many APIs
    result = re.sub(
        r'\b[A-Fa-f0-9]{32,64}\b',
        '***HASH_TOKEN***',
        result
    )

    # Pattern 3: Base64url encoded tokens (alphanumeric with underscores/hyphens, 40+ chars)
    result = re.sub(
        r'\b[A-Za-z0-9_\-]{40,}\b',
        '***TOKEN_REDACTED***',
        result
    )

    # Pattern 4: API key patterns - key=... or api_key=...
    result = re.sub(
        r'(?i)(api[_-]?key|secret[_-]?key|private[_-]?key)[=_][^\s\'"<>]+',
        r'\1=***REDACTED***',
        result
    )

    return result
