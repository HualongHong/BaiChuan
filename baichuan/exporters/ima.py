"""ima 导出（投递式）：knowledge/ → connectors/ima/outbox/ 导入包。

ima 无稳定批量写入 API，生成本地导入包 + runbook，由人工/客户端批量导入正式 ima 库。
只导出 knowledge/（feedback 永不进入 ima）。
"""
from __future__ import annotations

import json
from pathlib import Path

from .. import config as cfgmod
from ..entries import iter_entries, read_entry, rel
from ..paths import Layout
from ..security import redact_sensitive

RUNBOOK = """# ima 导入 Runbook（Baichuan 导出包）

本目录由 `kb_export(target=ima)` 生成，内容为 Git 主库 knowledge/ 的脱敏 Markdown 副本
（保留 YAML frontmatter，目录结构 = domain 路径）。

导入步骤（任选其一）：
1. ima 客户端：知识库 → 导入 → 选择本目录（或打包为 zip 后导入）。
2. 增量更新：重复导出并整体覆盖 ima 中对应文档；条目下线（stale/archived）
   请以 frontmatter 的 lifecycle 字段为准人工删除对应 ima 文档。

注意：ima 侧为正式消费库（TRAE / workbuddy 运行依赖），feedback 流程不在此流转。
"""


def export_ima(root: str | Path, dry_run: bool = True,
               outbox_override: str | Path | None = None) -> dict:
    lay = Layout(root)
    cfg = cfgmod.load_config(root)
    outbox_value = outbox_override or (cfg.get("export", {}).get("ima_outbox") or "connectors/ima/outbox/")
    outbox = Path(outbox_value)
    if not outbox.is_absolute():
        outbox = lay.runtime / outbox
    files = [p for p in iter_entries(root, subdirs=("knowledge",))]
    planned = [rel(root, p) for p in files]
    try:
        outbox_display = str(outbox.relative_to(lay.runtime))
    except ValueError:
        outbox_display = str(outbox)
    summary = {"outbox": outbox_display, "files": planned, "written": [],
               "redacted": [], "dry_run": dry_run}
    if dry_run:
        return summary
    outbox.mkdir(parents=True, exist_ok=True)
    manifest: list[dict] = []
    for p in files:
        fm, _body = read_entry(p)
        rel_out = Path(rel(root, p)).relative_to("knowledge")
        target = outbox / rel_out
        target.parent.mkdir(parents=True, exist_ok=True)
        source_text = p.read_text(encoding="utf-8")
        output_text = redact_sensitive(source_text)
        target.write_text(output_text, encoding="utf-8")
        if output_text != source_text:
            summary["redacted"].append(rel(root, p))
        manifest.append({
            "file": rel_out.as_posix(),
            "id": fm.get("id"),
            "title": fm.get("title"),
            "domain": fm.get("domain"),
            "lifecycle": fm.get("lifecycle"),
            "updated": fm.get("updated"),
        })
        try:
            written = str(target.relative_to(lay.runtime))
        except ValueError:
            written = str(target)
        summary["written"].append(written)
    (outbox / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (outbox / "RUNBOOK.md").write_text(RUNBOOK, encoding="utf-8")
    return summary
