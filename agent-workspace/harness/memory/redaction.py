from __future__ import annotations

import json
import re

from harness.supervisor.redaction import redact_value


PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?"
    r"-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL,
)
WECHAT_ID_RE = re.compile(r"\bwxid_[A-Za-z0-9_-]{6,}\b")
CHINESE_SECRET_RE = re.compile(
    r"(密码|口令|密钥|令牌)\s*[=:：]\s*[^\s,;，；]+"
)
COOKIE_HEADER_RE = re.compile(
    r"(?i)\b(cookie|set-cookie)\s*:\s*[^\r\n]+"
)


def _replace(pattern, text, replacement):
    return pattern.sub(replacement, text)


def redact_memory_text(value):
    original = str(value or "")
    text = redact_value(original)
    text = PRIVATE_KEY_RE.sub("***", text)
    text = COOKIE_HEADER_RE.sub(
        lambda match: match.group(1) + ": ***",
        text,
    )
    text = _replace(
        CHINESE_SECRET_RE,
        text,
        lambda match: match.group(1) + "=***",
    )
    text = WECHAT_ID_RE.sub("wxid_***", text)
    return text, text != original


def redact_memory_value(value):
    redacted = redact_value(value)
    if isinstance(redacted, str):
        text, changed = redact_memory_text(redacted)
        return text, changed
    serialized = json.dumps(
        redacted,
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    cleaned, changed = redact_memory_text(serialized)
    if not changed:
        return redacted, False
    try:
        return json.loads(cleaned), True
    except Exception:
        return cleaned, True
