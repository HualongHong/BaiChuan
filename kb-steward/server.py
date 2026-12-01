#!/usr/bin/env python3
"""kb-steward：知识库治理技能（stdio MCP 服务器）。

维护周期四步：拉取（飞书 feedback 文件夹，维护时）→ 程序自动甄别（triage）
→ 四扫描器治理（去重/冲突/过期/待确认清单）→ 人类确认/裁决。
所有新知识唯一入口是 feedback-inbox/；candidates → knowledge/ 的门控是人类确认。
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yaml
from mcp.server.fastmcp import FastMCP

import baichuan.candidates as candidates
import baichuan.config as cfgmod
import baichuan.gitutil as gitutil
import baichuan.triage as triage
import baichuan.sync as syncer
from baichuan import feedback as fbmod
from baichuan.entries import bump_updated, iter_entries, read_entry, rel, write_entry
from baichuan.exporters import feishu_kb, ima as ima_exporter, obsidian as obsidian_exporter
from baichuan.carriers.router_client import FeishuError, RouterClient, default_client
from baichuan.feishu_feedback import pull_feedback, push_feedback
from baichuan.importers.obsidian import import_obsidian
from baichuan.paths import Layout, find_root
from baichuan.repositories import load_repositories, registry_configured
from baichuan.scanners import conflicts, duplicates, stale
from baichuan.security import redact_sensitive

ROOT = find_root()
if not (ROOT / "kb-config.yaml").is_file():
    # 部署防线：找不到工作区时快速失败，而不是把反馈/治理数据写进任意 cwd
    import os as _os

    raise SystemExit(
        "未找到 kb-config.yaml：请设置 BAICHUAN_ROOT 指向知识库工作区，"
        "或在该工作区内启动服务"
        f"（BAICHUAN_ROOT={_os.environ.get('BAICHUAN_ROOT', '未设置')}，cwd={_os.getcwd()}）")
LAY = Layout(ROOT)

INSTRUCTIONS = """你是百川知识库（Baichuan）的治理代理。知识维护的唯一流程：
1) steward_run(scope="triage") 维护时先拉取飞书 feedback 文件夹（未配置则跳过），再程序自动甄别入 candidates/；
2) steward_run(scope="duplicates"/"conflicts"/"stale"/"candidates") 执行对应扫描；
3) steward_inbox() 查看待裁决项与待确认候选；steward_inbox_resolve() 执行人类确认（promote=候选入库）或裁决（merge/mark_outdated/suppress/defer）；
4) kb_export() 把 knowledge/ 推送到正式飞书知识库 / ima 导出包。
铁律：绝不直接写 knowledge/ 或 candidates/ 下的条目文件（resolve/verify 工具除外）；绝不自动合并冲突；自动动作执行前会自动打 pre-steward-* tag，dry_run 默认先行。"""

mcp = FastMCP("kb-steward", instructions=INSTRUCTIONS)

SCOPES = ("full", "triage", "duplicates", "conflicts", "stale", "candidates")
AUTO_TAG_SCOPES = {"full", "triage", "duplicates", "stale"}


def _feishu_client() -> RouterClient:
    """按仓库清单解析默认飞书客户端（SPEC v2.2：经 router，无直连）。"""
    return default_client()


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _save_report(scope: str, dry_run: bool, results: dict, tag: str | None) -> str:
    run_id = "run-" + datetime.now().strftime("%Y%m%dT%H%M%S")
    LAY.reports.mkdir(parents=True, exist_ok=True)
    (LAY.reports / f"{run_id}.json").write_text(json.dumps({
        "run_id": run_id, "time": _now(), "scope": scope,
        "dry_run": dry_run, "tag": tag, "results": results,
    }, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    (LAY.reports / "latest.json").write_text(json.dumps({"run_id": run_id}), encoding="utf-8")
    return run_id


def _load_policy() -> dict:
    if LAY.policy.is_file():
        return yaml.safe_load(LAY.policy.read_text(encoding="utf-8")) or {}
    return {}


def _merged_policy() -> dict:
    cfg = cfgmod.load_config(ROOT)
    merged = {
        "conflict_similarity_threshold": cfg.get("conflict_similarity_threshold"),
        "stale_threshold_days": cfg.get("stale_threshold_days"),
        "pre_merge_tag_prefix": cfg.get("pre_merge_tag_prefix"),
        "triage_default_domain": cfg["triage"]["default_domain"],
    }
    merged.update(_load_policy())
    return merged


@mcp.tool()
def steward_run(scope: str = "full", dry_run: bool = True) -> str:
    """执行一次维护周期（先 dry_run 审阅，再 dry_run=false 执行）。

    :param scope: full | triage | duplicates | conflicts | stale | candidates
    :param dry_run: 默认 true——只报告会发生什么；false 才实际执行自动动作
    """
    if scope not in SCOPES:
        return f"错误：scope 必须是 {list(SCOPES)} 之一"
    LAY.ensure()
    cfg = cfgmod.load_config(ROOT)
    results: dict = {}

    tag = None
    if not dry_run and scope in AUTO_TAG_SCOPES:
        tag = gitutil.ensure_tag(LAY.runtime, cfg["pre_merge_tag_prefix"])

    if scope in ("full", "triage"):
        try:
            results["pull"] = pull_feedback(ROOT, _feishu_client(), cfg, dry_run=dry_run)
        except Exception as e:
            results["pull"] = {"skipped": redact_sensitive(str(e))}
        results["triage"] = triage.run_triage(ROOT, dry_run=dry_run)
    if scope in ("full", "duplicates"):
        results["duplicates"] = duplicates.run(ROOT, dry_run=dry_run)
    if scope in ("full", "conflicts"):
        results["conflicts"] = conflicts.run(ROOT, dry_run=dry_run)
    if scope in ("full", "stale"):
        results["stale"] = stale.run(ROOT, dry_run=dry_run)
    if scope in ("full", "candidates"):
        results["candidates"] = candidates.pending_list(ROOT)

    run_id = _save_report(scope, dry_run, results, tag)
    lines = [f"steward_run 完成：scope={scope} dry_run={dry_run} report={run_id}" + (f" tag={tag}" if tag else "")]
    for k, v in results.items():
        lines.append(f"[{k}] {json.dumps(v, ensure_ascii=False, default=str)[:1500]}")
    return "\n".join(lines)


@mcp.tool()
def steward_report(run_id: str = "", format: str = "text") -> str:
    """获取最近一次（或指定）维护报告。

    :param run_id: 空=最近一次
    :param format: text | json
    """
    rid = run_id
    if not rid:
        latest = LAY.reports / "latest.json"
        if not latest.is_file():
            return "尚无报告"
        rid = json.loads(latest.read_text(encoding="utf-8"))["run_id"]
    p = LAY.reports / f"{rid}.json"
    if not p.is_file():
        return f"报告不存在: {rid}"
    data = json.loads(p.read_text(encoding="utf-8"))
    if format == "json":
        return json.dumps(data, ensure_ascii=False, indent=2, default=str)
    lines = [f"报告 {rid}（{data['time']}）scope={data['scope']} dry_run={data['dry_run']}"]
    if data.get("tag"):
        lines.append(f"快照 tag: {data['tag']}（可 git diff {data['tag']} 追溯）")
    for k, v in data["results"].items():
        lines.append(f"[{k}] {json.dumps(v, ensure_ascii=False, default=str)[:1500]}")
    return "\n".join(lines)


@mcp.tool()
def steward_status() -> str:
    """当前治理状态：待处理反馈、待确认候选、待裁决项、最近运行、策略。"""
    feedbacks = fbmod.iter_feedback(ROOT)
    pending_fb = sum(1 for _, r in feedbacks if r.get("triage_status") not in {"done", "routed"})
    pend = candidates.pending_list(ROOT)
    open_items = [p for p in LAY.review_queue.glob("rq_*.json")
                  if json.loads(p.read_text(encoding="utf-8")).get("status") == "open"]
    latest = ""
    lf = LAY.reports / "latest.json"
    if lf.is_file():
        rid = json.loads(lf.read_text(encoding="utf-8"))["run_id"]
        rp = LAY.reports / f"{rid}.json"
        if rp.is_file():
            d = json.loads(rp.read_text(encoding="utf-8"))
            latest = f"{rid}（{d['time']} scope={d['scope']} dry_run={d['dry_run']}）"
    else:
        latest = "（无）"
    return json.dumps({
        "feedback_待甄别": pending_fb,
        "candidates_待确认": len(pend),
        "candidates_recommended": sum(1 for c in pend if c["recommended"]),
        "review_queue_待裁决": len(open_items),
        "最近运行": latest,
        "策略": _merged_policy(),
    }, ensure_ascii=False, indent=2)


@mcp.tool()
def steward_policy(action: str = "get", updates_json: str = "") -> str:
    """读取或更新治理策略（覆盖层 .steward/policy.yaml，不改 kb-config.yaml 原件）。

    :param action: get | set
    :param updates_json: JSON 对象，如 {"conflict_similarity_threshold": 0.7}
    """
    if action == "get":
        return json.dumps(_merged_policy(), ensure_ascii=False, indent=2)
    if action != "set":
        return "错误：action 必须是 get | set"
    try:
        updates = json.loads(updates_json or "{}")
    except json.JSONDecodeError as e:
        return f"错误：updates_json 不是合法 JSON: {e}"
    if not isinstance(updates, dict):
        return "错误：updates_json 必须是 JSON 对象"
    cur = _load_policy()
    cur.update(updates)
    LAY.steward.mkdir(parents=True, exist_ok=True)
    LAY.policy.write_text(yaml.safe_dump(cur, allow_unicode=True, sort_keys=False),
                          encoding="utf-8")
    return f"策略已更新: {json.dumps(cur, ensure_ascii=False)}"


@mcp.tool()
def steward_inbox() -> str:
    """列出待裁决项（review-queue/，status=open）与待人工确认候选（candidates/）。"""
    items = []
    for p in sorted(LAY.review_queue.glob("rq_*.json")):
        d = json.loads(p.read_text(encoding="utf-8"))
        if d.get("status") == "open":
            items.append({"item_id": d["id"], "kind": d.get("kind"), "title": d.get("title"),
                          "entries": d.get("entries"), "reason": d.get("reason")})
    return json.dumps({"review_items": items, "pending_candidates": candidates.pending_list(ROOT)},
                      ensure_ascii=False, indent=2)


def _resolve_review_item(item_path: Path, action: str, note: str, merged_content: str) -> str:
    d = json.loads(item_path.read_text(encoding="utf-8"))
    entries = d.get("entries") or []
    if action == "merge":
        if not merged_content.strip():
            return "错误：merge 需要提供 merged_content（合并后的完整条目正文）"
        if d.get("kind") == "ambiguity":
            cfg = cfgmod.load_config(ROOT)
            domain = cfg["triage"]["default_domain"]
            eid = triage.new_id("kb")
            target = LAY.candidates / domain.replace("/", "__") / f"cand_{eid[3:11]}-merged.md"
            fm = {"id": eid, "convention": "kb-v1", "title": d.get("title", "合并候选")[:60],
                  "type": triage._default_type(cfg, domain), "domain": domain,
                  "tags": [domain], "created": triage.today(), "updated": triage.today(),
                  "lifecycle": "candidate", "quality": 5, "source": "feedback"}
            write_entry(target, fm, merged_content)
            d["status"] = "resolved"
            d["resolution"] = {"action": action, "note": note, "created": str(target.relative_to(LAY.runtime))}
        else:
            if not entries:
                return "错误：该条目缺少 entries 字段，无法 merge"
            try:
                primary = LAY.safe_join(entries[0])
                others = [LAY.safe_join(r) for r in entries[1:]]
            except ValueError as e:
                return f"错误：{e}"
            fm, _ = read_entry(primary)
            bump_updated(fm)
            fm["lifecycle"] = "active"
            write_entry(primary, fm, merged_content)
            for other in others:
                if other.exists():
                    target = LAY.archive_duplicates / other.name
                    other.replace(target)
            d["status"] = "resolved"
            d["resolution"] = {"action": action, "note": note, "merged_into": entries[0],
                               "archived": entries[1:]}
    elif action == "mark_outdated":
        target_rel = entries[1] if len(entries) > 1 else (entries[0] if entries else None)
        if not target_rel:
            return "错误：该条目缺少 entries 字段"
        try:
            p = LAY.safe_join(target_rel)
        except ValueError as e:
            return f"错误：{e}"
        if not p.exists():
            return f"错误：条目不存在: {target_rel}"
        fm, body = read_entry(p)
        fm["lifecycle"] = "stale"
        bump_updated(fm)
        write_entry(p, fm, body)
        d["status"] = "resolved"
        d["resolution"] = {"action": action, "note": note, "marked": target_rel}
    elif action == "suppress":
        d["status"] = "resolved"
        d["resolution"] = {"action": action, "note": note, "effect": "保持现状，不再提示"}
    elif action == "defer":
        d["status"] = "deferred"
        d["resolution"] = {"action": action, "note": note}
    else:
        return f"错误：review 项不支持 action={action}（可用 merge/mark_outdated/suppress/defer）"
    item_path.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return f"已处理 {d['id']}: {action}" + (f"（{note}）" if note else "")


@mcp.tool()
def steward_inbox_resolve(item_id: str, action: str, note: str = "", merged_content: str = "") -> str:
    """裁决 review-queue 项，或确认/否决候选（人类确认是 candidates → knowledge 的唯一门控）。

    :param item_id: rq_... 项 id，或 candidates/ 下的候选相对路径
    :param action: merge | mark_outdated | promote | suppress | defer
    :param note: 裁决备注
    :param merged_content: merge 时的合并结果全文（必填）
    """
    item_path: Path | None = None
    try:
        candidate_path = LAY.safe_join(f"review-queue/{item_id}.json")
        if candidate_path.parent == LAY.review_queue:
            item_path = candidate_path
    except ValueError:
        item_path = None
    if item_path is not None and item_path.is_file():
        return _resolve_review_item(item_path, action, note, merged_content)
    try:
        cand = LAY.safe_join(item_id)
    except ValueError:
        return f"错误：item_id 越界（必须位于运行区内）: {item_id!r}"
    if cand.is_file() and "candidates" in cand.parts:
        if action == "promote":
            r = candidates.promote(ROOT, item_id)
            return f"已确认入库: {r['from']} → {r['to']}（lifecycle=active）"
        if action == "suppress":
            r = candidates.archive_candidate(ROOT, item_id)
            return f"已否决并归档: {r['from']} → {r['to']}"
        if action == "defer":
            return f"已保留待以后处理: {item_id}"
        return f"错误：候选仅支持 promote/suppress/defer，当前 action={action}"
    return f"错误：找不到待裁决项或候选: {item_id}（用 steward_inbox 查看有效 id）"


@mcp.tool()
def verify_entry(entry_id: str) -> str:
    """人工核验：把 stale 条目恢复为 active。

    :param entry_id: 条目 id（kb_<12hex>）或相对路径
    """
    target: Path | None = None
    try:
        p = LAY.safe_join(entry_id)
    except ValueError:
        p = None
    if p is not None and p.is_file():
        target = p
    else:
        for f in iter_entries(ROOT, subdirs=("knowledge",)):
            fm, _ = read_entry(f)
            if fm.get("id") == entry_id:
                target = f
                break
    if target is None or not target.exists():
        return f"错误：找不到条目 {entry_id}"
    fm, body = read_entry(target)
    fm["lifecycle"] = "active"
    bump_updated(fm)
    write_entry(target, fm, body)
    return f"已恢复 active: {rel(ROOT, target)}（updated={fm['updated']}）"


@mcp.tool()
def entry_lineage(entry_id: str) -> str:
    """条目前世今生（PROV-O lite，只读）：溯源链 = 条目元信息 → 来源
    feedback → ledger 事件 → git 提交轨迹。

    从既有事实组合（frontmatter/feedback/ledger/git），不写任何文件。

    :param entry_id: 条目 id（kb_<12hex>）
    """
    from baichuan.provenance import lineage

    result = lineage(ROOT, entry_id)
    if "error" in result:
        return f"错误：{result['error']}"
    entry = result["entry"]
    lines = [
        f"条目 {entry['id']}（{entry['title']}） domain={entry['domain']} "
        f"lifecycle={entry['lifecycle']} source={entry['source']}",
        f"路径: {entry['path']}（created={entry['created']} updated={entry['updated']}）",
    ]
    if entry.get("feedback_ref"):
        lines.append(f"来源反馈: {entry['feedback_ref']}"
                     + (f"（{result['feedback']['issue_type']}，{result['feedback']['source_agent']}）"
                        if result["feedback"] else "（记录未找到）"))
    if entry.get("supersedes"):
        lines.append(f"修订对象: {entry['supersedes']}")
    if result["feedback"]:
        fb = result["feedback"]
        lines.append(f"  场景: {fb['scenario']}")
    if result["ledger"]:
        lines.append(f"ledger 事件（{len(result['ledger'])} 条）:")
        for ev in result["ledger"][-10:]:
            lines.append(f"  - {json.dumps(ev, ensure_ascii=False)[:200]}")
    if result["history"]:
        lines.append(f"git 轨迹（{len(result['history'])} 条）:")
        for h in result["history"]:
            lines.append(f"  - {h['date']} {h['commit']} {h['subject']}")
    return "\n".join(lines)


@mcp.tool()
def kb_import(source: str = "obsidian", path: str = "", subdir: str = "",
              dry_run: bool = True, repo: str = "") -> str:
    """把外部知识导入 feedback-inbox；外部内容不直接写入候选或正式库。

    :param source: obsidian（笔记导入）| router_queue（经 feishu_router 消费项目消息队列）
    :param path: Obsidian Vault 路径；空值读取 OBSIDIAN_VAULT_PATH（router_queue 忽略）
    :param subdir: Vault 内可选子目录（router_queue 忽略）
    :param dry_run: 默认 true，只预览导入清单
    :param repo: router_queue 时只消费该名称 bitable 仓库的队列（缺省第一个启用仓库）
    """
    if source == "router_queue":
        try:
            from baichuan.carriers.feishu_bitable import make_port
            from baichuan.feishu_queue import consume_router_queue
            from baichuan.repositories import load_repositories

            repos = [r for r in load_repositories()
                     if r["type"] == "bitable" and r.get("enabled", True)]
            if repo:
                repos = [r for r in repos if r["name"] == repo]
            if not repos:
                return "错误：未配置启用的 bitable 仓库（BAICHUAN_KB_REPOSITORIES 清单）"
            report = consume_router_queue(ROOT, repos[0], make_port(repos[0]),
                                          limit=10, dry_run=dry_run)
            return json.dumps(report, ensure_ascii=False, indent=2)
        except Exception as e:
            return f"导入失败: {redact_sensitive(str(e))}"
    if source != "obsidian":
        return f"错误：source 必须是 ['obsidian', 'router_queue'] 之一，当前 {source!r}"
    try:
        result = import_obsidian(ROOT, path or None, subdir=subdir, dry_run=dry_run)
        return json.dumps(result, ensure_ascii=False, indent=2)
    except Exception as e:
        return f"导入失败: {redact_sensitive(str(e))}"


@mcp.tool()
def kb_export(target: str = "all", direction: str = "push", dry_run: bool = True,
              repo: str = "") -> str:
    """导出/同步：knowledge/ → 飞书、ima、Obsidian 或多仓库；feedback → 飞书专用文件夹。

    :param target: feishu-feedback | feishu | ima | obsidian | repositories | all
    :param direction: push | pull（仅 feishu-feedback 支持 pull=维护时拉取）
    :param dry_run: 默认 true
    :param repo: 非空时 repositories/feishu-feedback 只作用于该名称仓库（显式目标）
    """
    cfg = cfgmod.load_config(ROOT)
    LAY.ensure()
    out: list[str] = []

    def do_feedback() -> None:
        try:
            if direction == "pull":
                r = pull_feedback(ROOT, _feishu_client(), cfg, dry_run=dry_run)
            else:
                r = push_feedback(ROOT, _feishu_client(), cfg, dry_run=dry_run)
            out.append(f"[feishu-feedback:{direction}] {json.dumps(r, ensure_ascii=False, default=str)[:1200]}")
        except Exception as e:
            out.append(f"[feishu-feedback] 跳过/失败: {redact_sensitive(str(e))}")

    def do_feishu_kb() -> None:
        try:
            r = feishu_kb.export_kb(ROOT, _feishu_client(), cfg, dry_run=dry_run)
            out.append(f"[feishu] {json.dumps(r, ensure_ascii=False)[:1200]}")
        except Exception as e:
            out.append(f"[feishu] 跳过/失败: {redact_sensitive(str(e))}")

    def do_ima() -> None:
        r = ima_exporter.export_ima(ROOT, dry_run=dry_run)
        out.append(f"[ima] {json.dumps(r, ensure_ascii=False)[:1200]}")

    def do_obsidian() -> None:
        try:
            vault = os.environ.get("OBSIDIAN_VAULT_PATH", "")
            if not vault:
                raise ValueError("未配置 OBSIDIAN_VAULT_PATH，Obsidian 导出已跳过")
            managed_dir = os.environ.get("OBSIDIAN_MANAGED_DIR", "Baichuan")
            r = obsidian_exporter.export_obsidian(ROOT, vault, managed_dir, dry_run=dry_run)
            out.append(f"[obsidian] {json.dumps(r, ensure_ascii=False)[:1200]}")
        except Exception as e:
            out.append(f"[obsidian] 跳过/失败: {redact_sensitive(str(e))}")

    def do_repositories() -> None:
        try:
            r = syncer.sync_knowledge(ROOT, cfg, dry_run=dry_run, repo=repo)
            out.append(f"[repositories] {json.dumps(r, ensure_ascii=False)[:1200]}")
        except Exception as e:
            out.append(f"[repositories] 配置/同步失败: {redact_sensitive(str(e))}")

    targets = ("feishu-feedback", "feishu", "ima", "obsidian", "repositories", "all")
    if target not in targets:
        return f"错误：target 必须是 {' | '.join(targets)}，当前 {target!r}"

    use_registry = registry_configured()
    if target in ("feishu-feedback", "all"):
        do_feedback()
    if target == "repositories" or (target == "all" and use_registry):
        do_repositories()
    if target == "feishu" or (target == "all" and not use_registry):
        do_feishu_kb()
    if target == "ima" or (target == "all" and not use_registry):
        do_ima()
    if target == "obsidian" or (target == "all" and not use_registry and os.environ.get("OBSIDIAN_VAULT_PATH")):
        do_obsidian()
    return "\n".join(out) if out else "没有可执行的导出目标"


if __name__ == "__main__":
    mcp.run()
