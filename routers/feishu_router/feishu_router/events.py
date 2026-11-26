"""飞书长连接模块（SPEC §6）。

- 只订阅 im.message.receive_v1；
- 回调体控制在 500ms 以内，且**禁止任何外部 API 调用**：
  事件到达 -> 内存 LRU 去重 -> 写入 SQLite 队列 -> 立即返回 ACK；
- 重连采用指数退避：初始 1 秒，倍增，上限 60 秒，成功后重置；
- 收到 SIGTERM / SIGINT 时优雅关闭，等待正在写入 SQLite 的操作完成。
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from typing import Any, List, Optional

from .config import RouterConfig
from .logs import StructuredLogger
from .queue import MessageQueue

HANDLER_BUDGET_MS = 500
RECONNECT_INITIAL = 1
RECONNECT_MAX = 60


class BotIdentityUnavailable(RuntimeError):
    """机器人 open_id 取不到时抛出：无法判定群消息是否 @ 了本 bot。

    这里**刻意不做降级**——退化成「群里有 @ 就算 @ 机器人」会把整群闲聊
    灌进队列，比漏掉消息危险得多（SPEC v2.1 增补 §6.1）。
    """


def _open_id_of(mention: Any) -> str:
    mid = getattr(mention, "id", None)
    if mid is None and isinstance(mention, dict):
        mid = mention.get("id")
    open_id = getattr(mid, "open_id", None)
    if open_id is None and isinstance(mid, dict):
        open_id = mid.get("open_id")
    return open_id or ""


class EventIngestor:
    def __init__(
        self,
        queue: MessageQueue,
        config: RouterConfig,
        logger: StructuredLogger,
        bot_open_id: str = "",
    ) -> None:
        self._queue = queue
        self._config = config
        self._log = logger
        self._bot_open_id = bot_open_id or ""

    def set_bot_open_id(self, open_id: str) -> None:
        self._bot_open_id = open_id or ""

    @property
    def bot_open_id(self) -> str:
        return self._bot_open_id

    # -- 群策略（SPEC §6.1）--------------------------------------------
    def _mentions_bot(self, mentions: List[Any]) -> bool:
        """判定消息是否 @ 了本 bot。

        bot open_id 解析不出来时**抛错**，不降级成「有 @ 就算」——
        那会把整群闲聊当成 @机器人 的消息灌进队列。
        """
        if not self._bot_open_id:
            raise BotIdentityUnavailable(
                "bot open_id 未解析出来，无法判定消息是否 @ 本机器人"
            )
        open_ids = [oid for oid in (_open_id_of(m) for m in (mentions or [])) if oid]
        if not open_ids:
            return False
        return self._bot_open_id in open_ids

    # -- 事件处理（SPEC §3 / §6.3）-------------------------------------
    def handle_receive_v1(self, data: Any) -> bool:
        started = time.perf_counter()
        event = getattr(data, "event", None)
        message = getattr(event, "message", None)
        if message is None:
            return False
        message_id = getattr(message, "message_id", "") or ""
        if not message_id:
            return False
        chat_id = getattr(message, "chat_id", "") or ""
        chat_type = getattr(message, "chat_type", "") or ""
        message_type = getattr(message, "message_type", "") or ""
        mentions = list(getattr(message, "mentions", None) or [])
        sender = getattr(event, "sender", None)
        sender_id = getattr(sender, "sender_id", None)
        sender_open_id = getattr(sender_id, "open_id", "") or ""
        content = getattr(message, "content", "") or ""

        # 只有「群聊 + mention 策略」才需要判定 @ 对象；私聊与 open 策略不受影响
        applies_mention_policy = chat_type == "group" and self._config.group_policy == "mention"
        if applies_mention_policy:
            try:
                mentioned = self._mentions_bot(mentions)
            except BotIdentityUnavailable as exc:
                # 失败关闭：报错并拒绝该条消息，绝不按「任何 @ 都算」处理
                self._log.error(
                    "bot_identity_unavailable",
                    reason=str(exc),
                    message_id=message_id,
                    chat_id=chat_id,
                )
                return False
        else:
            mentioned = any(_open_id_of(m) for m in mentions)

        if applies_mention_policy and not mentioned:
            self._log.debug(
                "event_skipped_not_mentioned",
                message_id=message_id,
                chat_id=chat_id,
            )
            return False

        # project_id 在入队时由 chat_binding 解析（纯本地库查询，不触外部 API）
        project_id = self._queue.project_for_chat(chat_id)

        inserted = self._queue.enqueue(
            message_id=message_id,
            chat_id=chat_id,
            content=content,
            sender_id=sender_open_id or None,
            project_id=project_id,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        self._log.info(
            "event_received",
            message_id=message_id,
            chat_id=chat_id,
            project_id=project_id or "",
            message_type=message_type,
            mentioned=mentioned,
            enqueued=inserted,
            elapsed_ms=round(elapsed_ms, 1),
        )
        if elapsed_ms > HANDLER_BUDGET_MS:
            self._log.warning(
                "event_handler_slow", message_id=message_id, elapsed_ms=round(elapsed_ms, 1)
            )
        return inserted


class EventBridge:
    """持有飞书 WebSocket 长连接，把 im.message.receive_v1 交给 EventIngestor。

    lark-oapi 的 ws 客户端只有同步实现，因此长连接跑在守护线程里；
    其余调度（注册表定时同步、绑定回填）都在服务进程的 asyncio 事件循环中。
    """

    def __init__(
        self,
        config: RouterConfig,
        logger: StructuredLogger,
        ingestor: EventIngestor,
    ) -> None:
        self._config = config
        self._log = logger
        self._ingestor = ingestor
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> bool:
        if self._thread and self._thread.is_alive():
            return True
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="feishu-ws", daemon=True)
        self._thread.start()
        return True

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=timeout)
        self._log.info("ws_bridge_stopped")

    # -- 连接与退避 ---------------------------------------------------
    def _run(self) -> None:
        try:
            import lark_oapi
            from lark_oapi import EventDispatcherHandler
            from lark_oapi.ws import Client as WsClient
        except Exception as exc:
            self._log.error("ws_import_failed", reason=str(exc))
            return

        logging.basicConfig(
            stream=sys.stderr,
            level=logging.WARNING,
            format="%(asctime)s %(levelname)s lark_oapi %(message)s",
        )

        backoff = RECONNECT_INITIAL
        while not self._stop.is_set():
            started = time.monotonic()
            connected = False
            try:
                handler = (
                    EventDispatcherHandler.builder("", "")
                    .register_p2_im_message_receive_v1(self._on_message)
                    .build()
                )
                client = WsClient(
                    self._config.app_id,
                    self._config.app_secret,
                    event_handler=handler,
                    log_level=lark_oapi.LogLevel.WARNING,
                    # 自己实现指数退避，关闭 SDK 内置的固定间隔重连
                    auto_reconnect=False,
                )
                self._log.info(
                    "ws_connecting", group_policy=self._config.group_policy
                )
                client.start()
            except Exception as exc:
                self._log.warning("ws_connect_failed", reason=str(exc))
            else:
                self._log.info("ws_disconnected")
            connected = (time.monotonic() - started) >= 2.0
            if self._stop.is_set():
                break
            if connected:
                # 曾经连上过 -> 退避重置
                backoff = RECONNECT_INITIAL
            self._log.info("ws_retry_wait", seconds=backoff)
            self._stop.wait(backoff)
            backoff = min(backoff * 2, RECONNECT_MAX)

    def _on_message(self, data: Any) -> None:
        try:
            self._ingestor.handle_receive_v1(data)
        except Exception as exc:
            self._log.error("event_handler_error", reason=str(exc))
