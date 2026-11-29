"""载体同步引擎：按 (仓库, 载体, mode) 调度驱动，三向哈希决策，base 落盘。

职责边界（SPECS §3）：引擎只做调度、冲突汇总与 base 管理；
平台差异全部在驱动内；删除不传播（decide_action 判 conflict）。
"""
from __future__ import annotations

from pathlib import Path

from ..paths import Layout
from . import kb_entry_local, ledger_local, state
from .base import decide_action
from .registry import driver_for


def sync_carrier(root, repository: dict, carrier: str, mode: str,
                 dry_run: bool = True, client_factory=None,
                 state_path: Path | None = None) -> dict:
    """单 (仓库, 载体) 同步；返回结果记录（含 conflicts，永不静默覆盖）。"""
    record = {"carrier": carrier, "mode": mode, "dry_run": dry_run,
              "created": 0, "updated": 0, "skipped": 0,
              "pushed": [], "pulled": [], "conflicts": [], "status": "ok"}
    driver = driver_for(repository["type"], carrier)
    if driver is None:
        record["status"] = "failed"
        record["error"] = f"平台 {repository['type']} 的载体 {carrier} 驱动未实现"
        return record
    if mode in ("pull", "both") and not getattr(driver, "supports_pull", True):
        record["status"] = "failed"
        record["error"] = f"平台 {repository['type']} 的载体 {carrier} 不支持 pull（请改 mode 为 push）"
        return record

    lay = Layout(root)
    sync_state_path = state_path or lay.sync_state
    st = state.load_bases(sync_state_path)
    repo_name = repository["name"]
    base = state.base_for(st, repo_name, carrier)

    local = driver.local_hashes(root, repository, carrier)
    enumerable = getattr(driver, "enumerable_remote", True)
    remote = driver.remote_hashes(root, repository, carrier, client_factory) if enumerable else {}
    keys = sorted(set(local) | set(remote))
    plan = {k: decide_action(local.get(k), remote.get(k), base.get(k)) for k in keys}
    if not enumerable:
        # 无远端枚举能力的投递式平台：只做 本地 vs base 的单向判定
        plan = {k: ("skip" if base.get(k) == local[k] else "push") for k in local}
    adjust = getattr(driver, "adjust_plan", None)
    if adjust is not None:
        plan = dict(adjust(root, repository, carrier, plan, local, remote, base))
    record["conflicts"] = sorted(k for k, a in plan.items() if a == "conflict")
    record["planned_push"] = sorted(k for k, a in plan.items() if a == "push")
    record["planned_pull"] = sorted(k for k, a in plan.items() if a == "pull")
    record["blocked"] = sorted(  # 决策需要但 mode 拦截的动作：报告给用户
        k for k, a in plan.items()
        if (a == "push" and mode not in ("push", "both"))
        or (a == "pull" and mode not in ("pull", "both")))

    new_base = dict(base)
    push_items: dict[str, dict] = {}
    pull_keys: list[str] = []
    for key, action in plan.items():
        if action == "conflict":
            continue  # 保留旧 base，等待人工裁决
        if action == "skip":
            agreed = local.get(key) if key in local else remote.get(key)
            if agreed is not None:
                new_base[key] = agreed  # 含首次同步建立 base
                record["skipped"] += 1
            continue
        want_push = action == "push" and mode in ("push", "both")
        want_pull = action == "pull" and mode in ("pull", "both")
        if not (want_push or want_pull):
            continue  # 方向被 mode 禁止：不做动作，base 维持
        if want_push:
            try:
                push_items[key] = driver.fetch_local(root, repository, carrier, key)
            except Exception as e:
                record.setdefault("item_errors", {})[key] = f"{type(e).__name__}: {e}"
                new_base.pop(key, None)  # 状态未知：不记录 base，下次重判
        else:
            pull_keys.append(key)

    def note_error(key: str, err: str) -> None:
        record.setdefault("item_errors", {})[key] = err
        new_base.pop(key, None)  # 状态未知：不记录 base，下次重判

    def count(key: str, outcome: str) -> None:
        if outcome in ("created", "updated", "skipped"):
            record[outcome] += 1

    # push 批处理：有 push_many 且覆盖本载体的驱动一次完成
    # （如 git 一次克隆一次提交），否则逐键走单条 push
    if push_items:
        if (carrier in getattr(driver, "batch_carriers", ())
                and callable(getattr(driver, "push_many", None))):
            try:
                outcomes, errors = driver.push_many(
                    root, repository, carrier, push_items, dry_run=dry_run,
                    client_factory=client_factory)
            except Exception as e:  # 批量通道整体失败：全部记为未决
                for key in push_items:
                    note_error(key, f"{type(e).__name__}: {e}")
            else:
                for key, outcome in outcomes.items():
                    record["pushed"].append(key)
                    new_base[key] = local[key]
                    count(key, outcome)
                for key, err in errors.items():
                    note_error(key, err)
        else:
            for key, canonical in push_items.items():
                try:
                    outcome = driver.push(root, repository, carrier, key, canonical,
                                          dry_run=dry_run, client_factory=client_factory)
                except Exception as e:  # 单项失败不阻断其余条目
                    note_error(key, f"{type(e).__name__}: {e}")
                    continue
                record["pushed"].append(key)
                new_base[key] = local[key]
                count(key, outcome)

    # pull 批处理：有 pull_many 且覆盖本载体的驱动一次取回，否则逐键 fetch+pull
    if pull_keys:
        if (carrier in getattr(driver, "batch_carriers", ())
                and callable(getattr(driver, "pull_many", None))):
            try:
                outcomes, errors = driver.pull_many(
                    root, repository, carrier, pull_keys, dry_run=dry_run,
                    client_factory=client_factory)
            except Exception as e:
                for key in pull_keys:
                    note_error(key, f"{type(e).__name__}: {e}")
            else:
                for key, outcome in outcomes.items():
                    record["pulled"].append(key)
                    new_base[key] = remote[key]
                    count(key, outcome)
                for key, err in errors.items():
                    note_error(key, err)
        else:
            for key in pull_keys:
                try:
                    canonical = driver.fetch(root, repository, carrier, key, client_factory)
                    outcome = driver.pull(root, repository, carrier, key, canonical,
                                          dry_run=dry_run)
                except Exception as e:
                    note_error(key, f"{type(e).__name__}: {e}")
                    continue
                record["pulled"].append(key)
                new_base[key] = remote[key]
                count(key, outcome)

    if record["conflicts"]:
        record["status"] = "conflict"
    if record.get("item_errors"):
        record["status"] = "failed" if record["status"] == "ok" else record["status"]

    if not dry_run:
        # 重读再写回：push/pull 驱动可能已把各自平台状态（如飞书节点映射）
        # 写入同一文件，避免用过期快照覆盖。
        st = state.load_bases(sync_state_path)
        state.set_base(st, repo_name, carrier, new_base)
        state.save_bases(sync_state_path, st)
    return record


def sync_repository(root, repository: dict, dry_run: bool = True,
                    client_factory=None, state_path: Path | None = None) -> dict:
    """单仓库全部声明载体的同步；失败按载体隔离。"""
    results = []
    failed = 0
    for carrier, mode in repository["carriers"].items():
        if mode == "off":
            continue
        try:
            rec = sync_carrier(root, repository, carrier, mode, dry_run=dry_run,
                               client_factory=client_factory, state_path=state_path)
        except Exception as e:  # 载体级失败不蔓延到其他载体
            rec = {"carrier": carrier, "mode": mode, "status": "failed", "error": str(e)}
        if rec.get("status") in ("failed", "conflict"):
            failed += 1
        results.append(rec)
    return {"name": repository["name"], "role": repository["role"],
            "type": repository["type"], "dry_run": dry_run,
            "results": results, "failed": failed, "ok": failed == 0}
