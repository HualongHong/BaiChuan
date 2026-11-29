"""载体类型与平台驱动的注册表。

新增平台/数据形态的三步（SPECS §2 原则 2）：
1. register_carrier(name) 登记载体类型；
2. 实现 CarrierDriver 并 register_driver(platform, carrier, driver)；
3. 仓库清单声明 carriers: {<carrier>: <mode>}。

平台驱动可用 "*" 载体通配（如 host 支持全载体）。
"""
from __future__ import annotations

from .base import CarrierDriver

_CARRIERS: set[str] = set()
_DRIVERS: dict[tuple[str, str], CarrierDriver] = {}


def register_carrier(name: str) -> None:
    name = str(name).strip()
    if not name or not name.replace("_", "").replace("-", "").isalnum():
        raise ValueError(f"载体类型名非法: {name!r}")
    _CARRIERS.add(name)


def known_carriers() -> set[str]:
    return set(_CARRIERS)


def register_driver(platform: str, carrier: str, driver: CarrierDriver) -> None:
    if carrier != "*" and carrier not in _CARRIERS:
        raise ValueError(f"载体 {carrier} 未注册（先 register_carrier）")
    _DRIVERS[(platform, carrier)] = driver


def driver_for(platform: str, carrier: str) -> CarrierDriver | None:
    return _DRIVERS.get((platform, carrier)) or _DRIVERS.get((platform, "*"))


def driver_available(platform: str, carrier: str) -> bool:
    return driver_for(platform, carrier) is not None


# v1 载体类型（asset 占位：只登记不传输；table_record/message 在 WP3 注册驱动）
for _name in ("kb_entry", "table_record", "message", "ledger_state", "asset"):
    register_carrier(_name)
