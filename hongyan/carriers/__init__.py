"""载体层：类型注册表、驱动协议、canonical 哈希与三向冲突决策。

公开入口：registry.register_carrier / register_driver / driver_for；
base.canonical_hash / decide_action / CarrierDriver / MODES；
engine.sync_repository / sync_carrier；state base 管理。
"""
from . import engine, kb_entry_local, ledger_local, state  # noqa: F401
from .base import MODES, CarrierDriver, canonical_hash, decide_action
from .feishu_bitable import BitableDriver
from .feishu_remote import FeishuKbDriver
from .git_remote import GitDriver
from .host import HostDriver
from .ima_remote import ImaDriver
from .obsidian_remote import ObsidianDriver
from .registry import (  # noqa: F401
    driver_available, driver_for, known_carriers, register_carrier, register_driver,
)

register_driver("host", "*", HostDriver())
register_driver("git", "*", GitDriver())
register_driver("feishu", "*", FeishuKbDriver())
register_driver("obsidian", "*", ObsidianDriver())
register_driver("ima", "*", ImaDriver())
register_driver("bitable", "*", BitableDriver())

__all__ = [
    "MODES", "CarrierDriver", "canonical_hash", "decide_action",
    "driver_available", "driver_for", "known_carriers",
    "register_carrier", "register_driver",
    "engine", "state", "kb_entry_local", "ledger_local",
    "HostDriver", "GitDriver", "FeishuKbDriver", "ObsidianDriver", "ImaDriver",
    "BitableDriver",
]
