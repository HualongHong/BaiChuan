"""发往外部服务前的高置信度敏感信息脱敏。"""
from __future__ import annotations

import re

_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----.*?"
    r"-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    re.DOTALL,
)
_BEARER_RE = re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/=-]+")
_URL_CREDENTIALS_RE = re.compile(r"(https?://)([^/\s:@]+):([^/\s@]+)@")
_SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(api[_-]?key|app[_-]?secret|client[_-]?secret|tenant[_-]?access[_-]?token|"
    r"access[_-]?token|password|passwd|secret|token)"
    r"(\s*[:=]\s*)[\"']?([^\s\"',;}\]]+)[\"']?"
)
_COMMON_TOKEN_RE = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"sk-[A-Za-z0-9_-]{16,})\b"
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_CN_MOBILE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")


def redact_sensitive(text: str) -> str:
    """隐藏常见密钥、凭据和个人联系方式；不能替代人工审查。"""
    text = _PRIVATE_KEY_RE.sub("[REDACTED:PRIVATE_KEY]", text)
    text = _BEARER_RE.sub(lambda m: m.group(1) + "[REDACTED]", text)
    text = _URL_CREDENTIALS_RE.sub(r"\1[REDACTED]@", text)
    text = _SECRET_ASSIGNMENT_RE.sub(lambda m: m.group(1) + m.group(2) + "[REDACTED]", text)
    text = _COMMON_TOKEN_RE.sub("[REDACTED:TOKEN]", text)
    text = _EMAIL_RE.sub("[REDACTED:EMAIL]", text)
    return _CN_MOBILE_RE.sub("[REDACTED:PHONE]", text)
