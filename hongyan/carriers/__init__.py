"""载体层：类型注册表、驱动协议、canonical 哈希与三向冲突决策。

公开入口：registry.register_carrier / register_driver / driver_for；
base.canonical_hash / decide_action / CarrierDriver / MODES。
"""
from .base import MODES, CarrierDriver, canonical_hash, decide_action
from .registry import driver_available, driver_for, known_carriers, register_carrier, register_driver

__all__ = [
    "MODES", "CarrierDriver", "canonical_hash", "decide_action",
    "driver_available", "driver_for", "known_carriers",
    "register_carrier", "register_driver",
]
