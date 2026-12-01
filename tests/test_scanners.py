"""扫描器测试：字面去重 / 冲突检测 / 过期降级。"""
from __future__ import annotations

import json

from baichuan.entries import read_entry
from baichuan.paths import Layout
from baichuan.scanners import conflicts, duplicates, stale


def test_duplicates_archives_keeping_earliest(repo, make_entry):
    body = "完全相同的正文内容，逐字一致。"
    make_entry(domain="coding", title="重复条目", body=body,
               eid="kb_000000000001", created="2026-10-01")
    dup = make_entry(domain="coding", title="重复条目", body=body,
                     eid="kb_000000000002", created="2026-11-01")
    s = duplicates.run(repo, dry_run=True)
    assert len(s["archived"]) == 1
    assert not list(Layout(repo).archive_duplicates.glob("*.md"))

    s = duplicates.run(repo, dry_run=False)
    assert len(s["archived"]) == 1
    assert not dup.exists()
    archived = list(Layout(repo).archive_duplicates.glob("*.md"))
    assert len(archived) == 1


def test_duplicates_scope_cross_vs_within(repo, make_entry):
    body = "跨域相同内容。"
    make_entry(domain="domain", title="跨域同文", body=body, eid="kb_000000000010")
    other = make_entry(domain="coding", title="跨域同文", body=body, eid="kb_000000000011")
    # domain 是 cross-domain：允许与 coding 去重 → 归档 domain 侧
    s = duplicates.run(repo, dry_run=False)
    assert any("knowledge/domain" in a for a in s["archived"])
    assert other.exists()


def test_conflicts_lifecycle_signal(repo, make_entry):
    make_entry(title="同题条目", body="内容A", lifecycle="active",
               eid="kb_000000000020", created="2026-10-01")
    make_entry(title="同题条目", body="内容A 已失效版本", lifecycle="stale",
               eid="kb_000000000021", created="2026-09-01")
    s = conflicts.run(repo, dry_run=True)
    assert s["items"] and not list(Layout(repo).review_queue.glob("*.json"))
    s = conflicts.run(repo, dry_run=False)
    items = list(Layout(repo).review_queue.glob("rq_lifecycle_*.json"))
    assert len(items) == 1
    rec = json.loads(items[0].read_text(encoding="utf-8"))
    assert rec["status"] == "open" and len(rec["entries"]) == 2 and rec["draft_text"]


def test_conflicts_similarity_signal(repo, make_entry):
    base = "这条规范要求所有的提交都必须在本地通过静态检查之后才能推送远端仓库"
    make_entry(title="规范一", body=base, eid="kb_000000000030")
    make_entry(title="规范二", body=base.replace("才能", "才可以"),
               eid="kb_000000000031")
    s = conflicts.run(repo, dry_run=False)
    assert list(Layout(repo).review_queue.glob("rq_similar_*.json"))


def test_conflicts_computes_shingles_once_per_entry(repo, make_entry, monkeypatch):
    for i in range(3):
        make_entry(title=f"独立条目{i}", body=f"第{i}条正文具有独立内容{i}",
                   eid=f"kb_00000000003{i}")

    original_shingles = conflicts.shingles
    calls = 0

    def counted_shingles(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original_shingles(*args, **kwargs)

    monkeypatch.setattr(conflicts, "shingles", counted_shingles)
    conflicts.run(repo, dry_run=True)
    assert calls == 3


def test_stale_time_and_reference(repo, make_entry):
    old = make_entry(title="老条目", body="没有引用", updated="2025-01-01",
                     eid="kb_000000000040")
    ref_missing = make_entry(title="坏引用", body="参见 no/such/file.py 的实现",
                             eid="kb_000000000041", updated="2026-11-01")
    ref_ok = make_entry(title="好引用", body="参见 kb-config.yaml 的配置",
                        eid="kb_000000000042", updated="2026-11-01")
    s = stale.run(repo, dry_run=True)
    paths = [m["path"] for m in s["marked"]]
    assert any("老条目" in p for p in paths)
    assert not any("坏引用" in p for p in paths)   # BUG-003：引用漂移不再直接降级
    assert not any("好引用" in p for p in paths)
    flagged = [f["path"] for f in s["flagged"]]
    assert any("坏引用" in p for p in flagged)
    assert not any("好引用" in p for p in flagged)

    stale.run(repo, dry_run=False)
    fm_old, _ = read_entry(old)
    fm_miss, _ = read_entry(ref_missing)
    fm_ok, _ = read_entry(ref_ok)
    assert fm_old["lifecycle"] == "stale"          # 时间信号仍直接降级
    assert fm_miss["lifecycle"] == "active"        # 引用漂移只进 review-queue
    assert fm_ok["lifecycle"] == "active"
    from baichuan.paths import Layout
    rq = list(Layout(repo).review_queue.glob("rq_stale_refs_*.json"))
    assert rq, "引用漂移应生成 review-queue 提示项"


def test_stale_reference_keeps_leading_dot(repo, make_entry):
    """.mcp.json 不再被正则截成 mcp.json（前者在库根存在时不得误报）。"""
    (repo / ".mcp.json").write_text("{}", encoding="utf-8")
    make_entry(title="点前缀", body="配置见 .mcp.json",
               eid="kb_000000000043", updated="2026-11-01")
    s = stale.run(repo, dry_run=True)
    assert s["flagged"] == []


def test_stale_reference_resolves_against_extra_roots(repo, make_entry):
    """知识库位于项目内时，stale_check_repos: [\"../\"] 让项目根相对路径可解析。"""
    (repo.parent / "scripts").mkdir(exist_ok=True)
    (repo.parent / "scripts" / "run.py").write_text("print(1)\n", encoding="utf-8")
    cfg_path = repo / "kb-config.yaml"
    cfg_path.write_text(cfg_path.read_text(encoding="utf-8")
                        .replace("stale_check_repos: []", 'stale_check_repos: ["../"]'),
                        encoding="utf-8")
    make_entry(title="项目内引用", body="参见 scripts/run.py 的实现",
               eid="kb_000000000044", updated="2026-11-01")
    make_entry(title="真缺失", body="参见 scripts/gone.py 的实现",
               eid="kb_000000000045", updated="2026-11-01")
    s = stale.run(repo, dry_run=True)
    flagged_paths = [f["path"] for f in s["flagged"]]
    assert not any("项目内引用" in p for p in flagged_paths)
    assert any("真缺失" in p for p in flagged_paths)


def test_stale_reference_dry_run_writes_nothing(repo, make_entry):
    make_entry(title="坏引用", body="参见 no/such/file.py",
               eid="kb_000000000046", updated="2026-11-01")
    stale.run(repo, dry_run=True)
    from baichuan.paths import Layout
    assert not list(Layout(repo).review_queue.glob("*.json"))
