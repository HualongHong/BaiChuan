"""进程入口（SPEC §7 / §8 / §9）。

装配服务 -> 启动后台任务（注册表定时同步 + 飞书长连接）-> 按 --transport 运行 MCP Server。
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
import threading
from contextlib import asynccontextmanager
from typing import Any, Optional, Sequence

from .acl import AccessController
from .anchors import AnchorValidator
from .config import RouterConfig, check_dependency_versions, config_from_args
from .db import Database
from .errors import ConfigError
from .events import EventBridge, EventIngestor
from .logs import StructuredLogger
from .queue import MessageQueue
from .registry import Registry
from .rest import FeishuRest, bot_open_id_of
from .service import RouterService
from .tools import build_server


def _fail_startup(message: str, code: str = "CONFIG_ERROR") -> int:
    import json
    from datetime import datetime, timezone

    record = {
        "event": "startup_error",
        "timestamp": datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z"),
        "level": "ERROR",
        "code": code,
        "message": message,
    }
    sys.stderr.write(json.dumps(record, ensure_ascii=False) + "\n")
    sys.stderr.flush()
    return 2


def build_service(
    config: RouterConfig, logger: StructuredLogger
) -> "tuple[RouterService, Registry, MessageQueue, Database]":
    db = Database(config.db_path)
    rest = FeishuRest(config.app_id, config.app_secret)
    registry = Registry(db, rest, config, logger)
    anchors = AnchorValidator(rest, logger, ttl_seconds=config.anchor_cache_ttl)
    queue = MessageQueue(db, logger)

    # SPEC v2.1：ACL 闸门 + 策略装载（启动时幂等导入）
    acl = AccessController(
        db,
        logger,
        session_key=getattr(config, "access_key", "") or "",
        read_only=bool(getattr(config, "read_only", False)),
    )
    if getattr(config, "access_policy_file", ""):
        try:
            acl.load_policy_file(config.access_policy_file)
        except Exception as exc:
            db.close()
            raise ConfigError("装载 access policy 文件失败: %s" % exc)

    service = RouterService(db, registry, anchors, queue, config, logger, acl=acl)
    return service, registry, queue, db


def _redirect_stdout_logs_to_stderr() -> None:
    """把第三方 SDK 挂在 stdout 上的日志改道到 stderr。

    lark_oapi 在 import 时给 "Lark" logger 挂了一个 StreamHandler(sys.stdout)，
    stdio 传输下 stdout 是 MCP 的 JSON-RPC 通道，SDK 的任何一行非 JSON-RPC 输出
    都会让客户端解析失败（JSONRPCMessage 校验错误 -> BrokenResourceError）。
    这里在启动时统一改道，保留日志内容、只换通道。
    """
    # lark_oapi 是惰性导入的：先强制导入，让它把自己的 stdout handler 注册出来，
    # 否则 handler 会在改道之后才挂上，stdout 仍会被污染。
    try:
        import lark_oapi  # noqa: F401
    except Exception:
        pass
    loggers = [
        obj
        for obj in list(logging.root.manager.loggerDict.values())
        if isinstance(obj, logging.Logger)
    ]
    loggers.append(logging.getLogger())
    for logger in loggers:
        for handler in list(logger.handlers):
            if getattr(handler, "stream", None) is sys.stdout:
                handler.setStream(sys.stderr)


def _build_logger(config: RouterConfig) -> StructuredLogger:
    """按传输方式选择日志通道。

    stdio 下 stdout 属于 MCP 的 JSON-RPC 通道，所有日志（含第三方 SDK 的）
    必须走 stderr，否则会把协议流写脏。
    """
    if config.transport == "stdio":
        _redirect_stdout_logs_to_stderr()
    return StructuredLogger(
        stream=sys.stderr if config.transport == "stdio" else sys.stdout,
        level=config.log_level,
        secrets=[config.app_secret],
        app_id=config.app_id,
    )


def _install_signal_handlers(stop_event: threading.Event, logger: StructuredLogger) -> None:
    def handler(signum, _frame):
        stop_event.set()
        logger.info("shutdown_signal", signal=int(signum))
        raise SystemExit(0)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, handler)
        except Exception:
            pass


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        config = config_from_args(argv)
        versions = check_dependency_versions()
        config.require()
    except ConfigError as exc:
        return _fail_startup(str(exc))

    # stdio 传输的 stdout 是 MCP 的 JSON-RPC 通道，日志必须走 stderr
    logger = _build_logger(config)
    logger.info(
        "server_starting",
        transport=config.transport,
        http_host=config.http_host,
        http_port=config.http_port,
        group_policy=config.group_policy,
        db_path=str(config.db_path),
        registry_sync_interval=config.registry_sync_interval,
        anchor_cache_ttl=config.anchor_cache_ttl,
        # SPEC v2.1：只报告「是否配置」，绝不输出 access key 本身
        access_key_configured=bool(config.access_key),
        access_policy_file=bool(config.access_policy_file),
        read_only=config.read_only,
        versions=versions,
    )

    try:
        service, registry, queue, _db = build_service(config, logger)
    except Exception as exc:
        return _fail_startup("初始化失败: %s" % exc, code="INIT_ERROR")

    stop_event = threading.Event()
    ingestor = EventIngestor(queue, config, logger)
    bridge = EventBridge(config, logger, ingestor)
    _install_signal_handlers(stop_event, logger)

    @asynccontextmanager
    async def lifespan(_server: Any):
        stop = asyncio.Event()

        async def sync_loop() -> None:
            while not stop.is_set():
                try:
                    await asyncio.to_thread(registry.sync)
                except Exception as exc:
                    logger.warning("registry_sync_deferred", reason=str(exc))
                try:
                    await asyncio.wait_for(
                        stop.wait(), timeout=max(1, config.registry_sync_interval)
                    )
                except asyncio.TimeoutError:
                    continue

        async def resolve_bot_identity() -> None:
            try:
                info = await asyncio.to_thread(registry.rest.get_bot_info)
                open_id = bot_open_id_of(info)
                if open_id:
                    ingestor.set_bot_open_id(open_id)
                    logger.info("bot_identity_resolved")
                else:
                    logger.error(
                        "bot_identity_missing_open_id",
                        detail="机器人 open_id 取不到：群消息按失败关闭处理，不入队",
                    )
            except Exception as exc:
                logger.error(
                    "bot_info_unavailable",
                    reason=str(exc),
                    detail="机器人身份查询失败：群消息按失败关闭处理，不入队",
                )

        sync_task = asyncio.create_task(sync_loop())
        identity_task = asyncio.create_task(resolve_bot_identity())
        bridge.start()
        try:
            yield {}
        finally:
            stop.set()
            for task in (sync_task, identity_task):
                task.cancel()
            bridge.stop()
            logger.info("server_stopped")

    mcp = build_server(service, config, logger, lifespan=lifespan)
    if config.transport == "http":
        logger.info(
            "server_listening",
            url="http://%s:%d/mcp" % (config.http_host, config.http_port),
        )
        mcp.run(transport="streamable-http")
    else:
        logger.info("server_ready_stdio")
        mcp.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
