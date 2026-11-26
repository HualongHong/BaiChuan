"""结构化日志。

- 每条记录固定含 event 与 timestamp；
- 消息正文永不落日志（content/text/body 等键在写出前被丢弃）；
- app_secret 与其它密钥值在写出前被替换为 ***，app_id 只保留后四位。
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

_BODY_KEYS = {"content", "text", "body", "message_content", "raw_content", "title_text"}
_LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}


def mask_app_id(app_id: str) -> str:
    if not app_id:
        return ""
    return "..." + app_id[-4:]


class StructuredLogger:
    def __init__(
        self,
        stream: Optional[Any] = None,
        level: str = "INFO",
        secrets: Iterable[str] = (),
        app_id: str = "",
    ) -> None:
        self._stream = stream if stream is not None else sys.stderr
        self._level = _LEVELS.get(str(level).upper(), _LEVELS["INFO"])
        self._secrets = [s for s in secrets if s and len(s) >= 4]
        self._app_id = app_id or ""

    # -- 输出通道 -------------------------------------------------------
    def use_stdout(self) -> None:
        self._stream = sys.stdout

    def use_stderr(self) -> None:
        self._stream = sys.stderr

    @property
    def stream(self):
        return self._stream

    # -- 写日志 ---------------------------------------------------------
    def _enabled(self, level: str) -> bool:
        return _LEVELS.get(level, _LEVELS["INFO"]) >= self._level

    def _scrub(self, value: Any) -> Any:
        if isinstance(value, str):
            out = value
            for secret in self._secrets:
                if secret and secret in out:
                    out = out.replace(secret, "***")
            return out
        if isinstance(value, dict):
            return {k: self._scrub(v) for k, v in value.items() if k not in _BODY_KEYS}
        if isinstance(value, (list, tuple)):
            return [self._scrub(v) for v in value]
        return value

    def log(self, event: str, level: str = "INFO", **fields: Any) -> None:
        if not self._enabled(level):
            return
        record: dict = {
            "event": event,
            "timestamp": datetime.now(timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": level,
        }
        for key, value in fields.items():
            if key in _BODY_KEYS:
                continue
            record[key] = self._scrub(value)
        if self._app_id:
            record.setdefault("app_id", mask_app_id(self._app_id))
        try:
            self._stream.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            self._stream.flush()
        except Exception:  # 日志失败不能影响主流程
            pass

    def debug(self, event: str, **fields: Any) -> None:
        self.log(event, "DEBUG", **fields)

    def info(self, event: str, **fields: Any) -> None:
        self.log(event, "INFO", **fields)

    def warning(self, event: str, **fields: Any) -> None:
        self.log(event, "WARNING", **fields)

    def error(self, event: str, **fields: Any) -> None:
        self.log(event, "ERROR", **fields)
