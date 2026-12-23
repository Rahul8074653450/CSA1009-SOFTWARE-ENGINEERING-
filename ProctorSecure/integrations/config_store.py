"""Secure environment configuration, .env management, and CSRF helpers."""

import os
import re
import secrets
from pathlib import Path
from typing import Dict, Iterable, Tuple

from flask import request, session

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = BASE_DIR / ".env"

SECRET_KEYS = frozenset({
    "PROCTORSECURE_SECRET_KEY",
    "JIRA_API_TOKEN",
    "GITHUB_TOKEN",
})

ALLOWED_ENV_KEYS = frozenset({
    "PROCTORSECURE_SECRET_KEY",
    "PROCTORSECURE_DB_PATH",
    "PROCTORSECURE_DATA_DIR",
    "FLASK_HOST",
    "FLASK_PORT",
    "FLASK_DEBUG",
    "JIRA_BASE_URL",
    "JIRA_EMAIL",
    "JIRA_API_TOKEN",
    "JIRA_PROJECT_KEY",
    "GITHUB_USERNAME",
    "GITHUB_OWNER",
    "GITHUB_REPO",
    "GITHUB_BRANCH",
    "GITHUB_SUBMISSIONS_OWNER",
    "GITHUB_SUBMISSIONS_REPO",
    "GITHUB_SUBMISSIONS_PATH",
    "GITHUB_TOKEN",
})


def load_env_file(env_path: Path = ENV_PATH) -> None:
    """Load key=value pairs from .env into os.environ without overriding explicit env vars."""
    if not env_path.exists():
        return

    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return

    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and (
            (value.startswith('"') and value.endswith('"'))
            or (value.startswith("'") and value.endswith("'"))
        ):
            value = value[1:-1]
        if key in ALLOWED_ENV_KEYS and key not in os.environ:
            os.environ[key] = value


def _format_env_value(value: str) -> str:
    clean = value.replace("\r", "").replace("\n", "").strip()
    if any(ch in clean for ch in (" ", "#", '"', "'", "\t")):
        escaped = clean.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return clean


def update_env_values(updates: Dict[str, str], env_path: Path = ENV_PATH) -> None:
    """Safely update allowed keys in .env and os.environ while preserving unrelated entries."""
    existing_lines = []
    if env_path.exists():
        try:
            existing_lines = env_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            existing_lines = []

    sanitized_updates: Dict[str, str] = {}
    for key, value in updates.items():
        if key not in ALLOWED_ENV_KEYS:
            raise ValueError(f"Unsupported configuration key: {key}")
        sanitized_updates[key] = (value or "").replace("\r", "").replace("\n", "").strip()

    seen = set()
    new_lines = []
    for raw_line in existing_lines:
        stripped = raw_line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k = stripped.split("=", 1)[0].strip()
            if k in sanitized_updates:
                new_lines.append(f"{k}={_format_env_value(sanitized_updates[k])}")
                seen.add(k)
                continue
        new_lines.append(raw_line)

    for key, val in sanitized_updates.items():
        if key not in seen:
            new_lines.append(f"{key}={_format_env_value(val)}")

    env_path.write_text("\n".join(new_lines).rstrip() + "\n", encoding="utf-8")

    for key, val in sanitized_updates.items():
        if val:
            os.environ[key] = val
        elif key in os.environ:
            del os.environ[key]


def get_env_value(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


def mask_secret_status(key: str) -> dict:
    """Return non-sensitive metadata about whether a secret is set."""
    val = get_env_value(key)
    return {
        "configured": bool(val),
        "hint": "Configured (hidden)" if val else "Not configured",
    }


def sanitize_error_message(message: str, secrets_to_redact: Iterable[str] = ()) -> str:
    """Ensure no secret token or credential leaks into UI messages or DB logs."""
    cleaned = str(message or "")
    for key in SECRET_KEYS:
        secret_val = get_env_value(key)
        if secret_val:
            cleaned = cleaned.replace(secret_val, "[REDACTED]")
    for extra in secrets_to_redact:
        if extra:
            cleaned = cleaned.replace(extra, "[REDACTED]")
    cleaned = re.sub(r"Basic\s+[A-Za-z0-9+/=]+", "Basic [REDACTED]", cleaned)
    cleaned = re.sub(r"Bearer\s+[A-Za-z0-9_\-\.]+", "Bearer [REDACTED]", cleaned)
    return cleaned[:500]


def get_or_create_csrf_token() -> str:
    token = session.get("se_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["se_csrf_token"] = token
    return token


def verify_csrf_request() -> Tuple[bool, str]:
    """Validate CSRF token from form field or X-CSRF-Token header."""
    expected = session.get("se_csrf_token")
    if not expected:
        return False, "Session security token missing. Please reload the page and try again."

    provided = (
        request.headers.get("X-CSRF-Token")
        or request.form.get("csrf_token")
        or ""
    )
    if not provided or not secrets.compare_digest(expected, provided):
        return False, "Invalid or expired security (CSRF) token. Please reload the page."
    return True, ""
