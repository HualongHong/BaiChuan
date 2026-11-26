"""Feishu Project Router MCP Server。

按《Feishu Project Router MCP Server（v2）SPEC》实现，并按
《SPEC v2.1 增补》扩展：调用方身份与 ACL、句柄化的数据层、受控读写工具、写审计。

常驻进程持有飞书 WebSocket 长连接接收消息并入队，同时作为 MCP Server
（stdio / Streamable HTTP）向异构 Agent 暴露 9 个工具。
"""

__version__ = "1.0.0"
__all__ = ["__version__"]
