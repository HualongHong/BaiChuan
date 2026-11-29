"""轻量应用本体（hongyan/ontology.py）：SKOS 词表、闭包物化、分类一致性。

选型见模块 docstring：SKOS（非 OWL）+ 加载期闭包物化，运行时零推理成本。
"""
from __future__ import annotations

from hongyan import feishu_feedback, feishu_queue
from hongyan.ontology import ISSUE_TYPES, Ontology, classify_feedback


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
    errors = json.loads((root / "hongyan" / "contract" / "errors.json").read_text(encoding="utf-8"))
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
    from hongyan.entries import read_entry
    from hongyan.triage import run_triage

    make_feedback(scenario="python 函数报错缺少示例")
    run_triage(repo, dry_run=False)
    candidates = list((repo / "candidates").rglob("*.md"))
    assert candidates
    fm, _body = read_entry(candidates[0])
    # kb-config.yaml ontology.broader: bug -> debugging（coding 域前三个提示词
    # 是 代码/函数/bug）；候选标签自动带上祖先 debugging
    assert "bug" in fm["tags"] and "debugging" in fm["tags"]
