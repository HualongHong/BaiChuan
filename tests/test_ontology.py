"""轻量应用本体（baichuan/ontology.py）：SKOS 词表、闭包物化、分类一致性。

选型见模块 docstring：SKOS（非 OWL）+ 加载期闭包物化，运行时零推理成本。
"""
from __future__ import annotations

from baichuan import feishu_feedback, feishu_queue
from baichuan.ontology import ISSUE_TYPES, Ontology, classify_feedback


# ----------------------------------------------------------------------
# 分类：与历史规则语义等价（回归）
# ----------------------------------------------------------------------

def test_classify_each_type_by_keyword():
    assert classify_feedback("文档里没有这部分") == "missing"
    assert classify_feedback("这个结论不对") == "incorrect"
    assert classify_feedback("链接已失效") == "outdated"
    assert classify_feedback("两处说法矛盾") == "conflict"
    assert classify_feedback("读不懂这句话想表达什么") == "ambiguity"


def test_classify_priority_is_scheme_order():
    # 同时命中 missing 与 conflict：按 ISSUE_TYPES 顺序先 missing
    assert classify_feedback("缺少且前后矛盾") == "missing"


def test_classify_shared_between_queue_and_feedback():
    # 两处调用点共用同一份词表（历史上是重复的两份规则）
    text = "实验记录缺少对照组说明"
    assert feishu_queue._classify(text) == feishu_feedback._classify_external(text) == "missing"


def test_issue_types_match_contract_set():
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    errors = json.loads((root / "baichuan" / "contract" / "errors.json").read_text(encoding="utf-8"))
    assert set(ISSUE_TYPES) == set(errors["enums"]["issue_type"])


# ----------------------------------------------------------------------
# 层级闭包
# ----------------------------------------------------------------------

def test_closure_transitive_and_reflexive():
    onto = Ontology(broader={"python/asyncio": ["python"], "python": ["programming"]})
    assert onto.closure("python/asyncio") == {"python/asyncio", "python", "programming"}
    assert onto.closure("python") == {"python", "programming"}
    assert onto.closure("unknown") == {"unknown"}  # 未知标签闭包即自身


def test_closure_cycle_safe():
    onto = Ontology(broader={"a": ["b"], "b": ["a"]})
    assert onto.closure("a") == {"a", "b"}


def test_expand_order_and_dedup():
    onto = Ontology(broader={"python": ["programming"]})
    assert onto.expand(["python", "git", "python"]) == ["python", "programming", "git"]
    assert onto.expand([]) == []


def test_narrowest_keeps_most_specific():
    onto = Ontology(broader={"python/asyncio": ["python"], "python": ["programming"]})
    assert onto.narrowest(["python/asyncio", "python", "programming"]) == ["python/asyncio"]
    assert onto.narrowest(["python", "git"]) == ["python", "git"]


# ----------------------------------------------------------------------
# 配置集成
# ----------------------------------------------------------------------

def test_from_config_merges_broader_and_keywords():
    cfg = {"ontology": {
        "broader": {"rust": ["programming"]},
        "issue_keywords": {"missing": ["欠缺"]},
    }}
    onto = Ontology.from_config(cfg)
    assert onto.closure("rust") == {"rust", "programming"}
    assert onto.classify_feedback("这里欠缺一个说明") == "missing"
    # 内置词不被覆盖，只追加
    assert classify_feedback("没有覆盖") == "missing"


def test_from_config_empty_is_default_scheme():
    onto = Ontology.from_config({})
    assert onto.classify_feedback("内容过时了") == "outdated"


# ----------------------------------------------------------------------
# triage 集成：候选标签带祖先（ richer tags，不改存储格式）
# ----------------------------------------------------------------------

def test_triage_candidate_tags_include_ancestors(repo, make_feedback):
    from baichuan.entries import read_entry
    from baichuan.triage import run_triage

    make_feedback(scenario="python 函数报错缺少示例")
    run_triage(repo, dry_run=False)
    candidates = list((repo / "candidates").rglob("*.md"))
    assert candidates
    fm, _body = read_entry(candidates[0])
    # kb-config.yaml ontology.broader: bug -> debugging（coding 域前三个提示词
    # 是 代码/函数/bug）；候选标签自动带上祖先 debugging
    assert "bug" in fm["tags"] and "debugging" in fm["tags"]


# ----------------------------------------------------------------------
# 外置词表（ontology.yaml）与反向边
# ----------------------------------------------------------------------

def test_narrower_and_descendants_derived():
    onto = Ontology(broader={"python/asyncio": ["python"], "python": ["programming"]})
    assert onto.narrower("python") == {"python/asyncio"}
    assert onto.descendants("programming") == {"python", "python/asyncio"}
    assert onto.narrower("unknown") == set()


def test_roots_are_top_level():
    onto = Ontology(broader={"python/asyncio": ["python"], "python": ["programming"],
                             "git": ["tooling"]})
    assert onto.roots() == ["programming", "tooling"]


def test_merge_appends_without_overriding():
    base = Ontology(broader={"python": ["programming"]})
    override = Ontology(broader={"python": ["engineering"], "rust": ["programming"]})
    merged = base.merge(override)
    # 既有父级不被覆盖，新层级并入
    assert merged.closure("python") == {"python", "programming", "engineering"}
    assert merged.closure("rust") == {"rust", "programming"}


def test_load_workspace_merges_yaml_and_kb_config(repo):
    from baichuan.ontology import load

    onto = load(repo)
    # ontology.yaml（仓库根）：bug -> debugging；kb-config 无 ontology 节
    assert onto.closure("bug") == {"bug", "debugging"}
    # 缓存：同内容第二次返回同一实例
    assert load(repo) is onto


def test_load_workspace_kb_config_override(tmp_path):
    from baichuan.ontology import load

    (tmp_path / "kb-config.yaml").write_text(
        "schema_version: kb-v1\n"
        "ontology:\n"
        "  broader:\n"
        "    go: [programming]\n",
        encoding="utf-8")
    onto = load(tmp_path)
    assert onto.closure("go") == {"go", "programming"}  # kb-config 覆盖层生效
    assert onto.closure("unknown") == {"unknown"}


# ----------------------------------------------------------------------
# 缺口推理（missing 反馈分派）
# ----------------------------------------------------------------------

def test_gap_concepts_implied_minus_covered():
    onto = Ontology(broader={"python/asyncio": ["python"], "python": ["programming"]})
    gap = onto.gap_concepts(["python/asyncio"], ["python"])
    assert gap == ["python/asyncio"]  # programming 已被 python 的闭包覆盖


def test_gap_concepts_empty_when_covered():
    onto = Ontology(broader={"python": ["programming"]})
    assert onto.gap_concepts(["python"], ["python"]) == []


def test_triage_missing_feedback_records_gap(repo, make_feedback):
    from baichuan.entries import read_entry
    from baichuan.triage import run_triage

    make_feedback(issue="missing", scenario="python 函数报错缺少示例")
    run_triage(repo, dry_run=False)
    candidates = list((repo / "candidates").rglob("*.md"))
    assert candidates
    fm, _body = read_entry(candidates[0])
    # ontology.yaml: bug -> debugging；知识库为空 → 概念全部缺口
    assert "debugging" in fm.get("gap", [])
    assert "bug" in fm["gap"]
