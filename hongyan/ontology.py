"""轻量应用本体（SKOS 风格）：issue_type 概念体系 + 标签层级闭包。

选型与理由：
- **SKOS 而非 OWL**：知识库词表是「受控词表 + 层级」场景，SKOS 的
  Concept / broader / narrower 恰好够用，推理只剩传递闭包，成本近零。
  OWL DL 推理机或图数据库对 Markdown + git 载体是负优化（推理延迟、
  额外存储、与批量同步哲学相悖）。
- **闭包物化在加载/构造期**（一次 O(V+E)），运行时全是 frozenset 查找
  O(1)——与套件「git 载体批量同步」一致：推理成本付一次，查询零成本。

结构：
- ISSUE_SCHEME：feedback 五分类（与 contract/errors.json 的 issue_type
  集合一致）是 skos:Concept 实例；中文关键词近似 skos:altLabel。
  classify_feedback 用数据驱动取代 feishu_feedback / feishu_queue 里两份
  重复散落的 if/else 规则（实验室可加词不改代码）。
- 标签层级：broader 映射来自 kb-config 的 ontology.broader（可选），
  项目特有层级走配置，跨项目通用概念才进 DEFAULT_BROADER。
"""
from __future__ import annotations

from typing import Iterable

#: feedback 五分类（顺序即分类优先级：先命中先返回）
ISSUE_TYPES = ("missing", "incorrect", "outdated", "conflict", "ambiguity")

#: skos:Concept 集合；keywords 是该概念的中文触发词（skos:altLabel 近似）。
#: ambiguity 是缺省概念（skos:Collection 的兜底成员），无触发词。
ISSUE_SCHEME: dict[str, dict] = {
    "missing": {"label": "知识缺失",
                "keywords": ["缺少", "没有", "未覆盖", "找不到", "缺失"]},
    "incorrect": {"label": "知识错误",
                  "keywords": ["错误", "不对", "有误", "不准"]},
    "outdated": {"label": "知识过时",
                 "keywords": ["过时", "失效", "不存在", "已删除", "过期"]},
    "conflict": {"label": "知识冲突",
                 "keywords": ["矛盾", "冲突", "不一致"]},
    "ambiguity": {"label": "表述歧义", "keywords": []},
}

#: 跨项目通用层级；项目特有层级放 kb-config ontology.broader
DEFAULT_BROADER: dict[str, list[str]] = {}


class Ontology:
    """词表 + 物化闭包。构造一次、随处复用；纯内存、无 I/O。

    broader 的键是下级概念，值是其上级概念列表（近似 skos:broader）。
    闭包是自反传递的：closure(t) 恒含 t 本身。环（a↔b）安全：seen 去重。
    """

    def __init__(self, broader: dict | None = None,
                 issue_keywords: dict | None = None):
        merged: dict[str, list[str]] = {k: list(v) for k, v in DEFAULT_BROADER.items()}
        for child, parents in (broader or {}).items():
            slot = merged.setdefault(str(child), [])
            for parent in parents or []:
                parent = str(parent)
                if parent not in slot:
                    slot.append(parent)
        self._broader = merged
        narrower: dict[str, list[str]] = {}
        for child, parents in merged.items():
            for parent in parents:
                slot = narrower.setdefault(parent, [])
                if child not in slot:
                    slot.append(child)
        self._narrower = narrower
        keywords = {issue: list(spec["keywords"]) for issue, spec in ISSUE_SCHEME.items()}
        for issue, words in (issue_keywords or {}).items():
            if issue in keywords:
                for word in words or []:
                    word = str(word)
                    if word not in keywords[issue]:
                        keywords[issue].append(word)
        self._keywords = keywords
        nodes = set(merged) | {p for parents in merged.values() for p in parents}
        self._closure: dict[str, frozenset[str]] = {
            node: frozenset(self._walk(node)) for node in nodes
        }

    def _walk(self, node: str) -> set[str]:
        seen = {node}
        stack = [node]
        while stack:
            current = stack.pop()
            for parent in self._broader.get(current, ()):
                if parent not in seen:
                    seen.add(parent)
                    stack.append(parent)
        return seen

    # ---- 标签闭包 -----------------------------------------------------
    def closure(self, tag: str) -> frozenset[str]:
        """tag 及全部祖先（自反）。未知标签闭包即自身。"""
        return self._closure.get(tag, frozenset({tag}))

    def expand(self, tags: Iterable[str]) -> list[str]:
        """标签 + 全部祖先，输入顺序在前、去重。无层级配置时恒等于输入。"""
        out: list[str] = []
        for tag in tags or []:
            for concept in [tag, *sorted(self.closure(tag) - {tag})]:
                if concept not in out:
                    out.append(concept)
        return out

    def narrowest(self, tags: Iterable[str]) -> list[str]:
        """集合里最具体的概念：排除「其某个后代也在集合中」的标签。"""
        items = list(tags or [])
        closures = {t: self.closure(t) for t in items}
        return [t for t in items
                if not any(t != other and t in closures[other] for other in items)]

    # ---- 反向边（skos:narrower，由 broader 自动推导）--------------------
    def narrower(self, tag: str) -> frozenset[str]:
        """tag 的直接下级（skos:narrower）。未知标签返回空集。"""
        return frozenset(self._narrower.get(tag, ()))

    def descendants(self, tag: str) -> frozenset[str]:
        """tag 的全部下级（传递闭包，不含自身）。环安全。"""
        seen: set[str] = set()
        stack = list(self._narrower.get(tag, ()))
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            stack.extend(self._narrower.get(current, ()))
        return frozenset(seen)

    def roots(self) -> list[str]:
        """没有任何上级的概念（词表顶层），排序返回。"""
        return sorted(t for t in self._closure if not self._broader.get(t))

    # ---- feedback 分类 -------------------------------------------------
    def classify_feedback(self, text: str) -> str:
        """数据驱动的五分类：按 ISSUE_TYPES 优先级命中关键词；缺省 ambiguity。"""
        for issue in ISSUE_TYPES:
            if issue == "ambiguity":
                continue
            if any(word in text for word in self._keywords[issue]):
                return issue
        return "ambiguity"

    # ---- 构造 ----------------------------------------------------------
    @classmethod
    def from_config(cls, cfg: dict | None) -> "Ontology":
        onto = (cfg or {}).get("ontology") or {}
        broader = {str(k): [str(p) for p in (v or [])]
                   for k, v in (onto.get("broader") or {}).items()}
        keywords = {str(k): [str(w) for w in (v or [])]
                    for k, v in (onto.get("issue_keywords") or {}).items()}
        return cls(broader=broader, issue_keywords=keywords)

    @classmethod
    def from_yaml(cls, text: str | None) -> "Ontology":
        """独立词表文件 ontology.yaml（SKOS 概念的归属地）。

        格式与 kb-config 的 ontology 节相同；文件缺失/空时返回默认词表。
        """
        if not text or not text.strip():
            return cls()
        import yaml

        data = yaml.safe_load(text) or {}
        if not isinstance(data, dict):
            raise ValueError("ontology.yaml 必须是 YAML 映射")
        return cls(
            broader={str(k): [str(p) for p in (v or [])]
                     for k, v in (data.get("broader") or {}).items()},
            issue_keywords={str(k): [str(w) for w in (v or [])]
                            for k, v in (data.get("issue_keywords") or {}).items()},
        )

    def merge(self, other: "Ontology") -> "Ontology":
        """合并另一词表：other 的层级与扩词并入自身（去重追加，不覆盖既有）。

        kb-config 的 ontology 节作为项目级覆盖层：
        from_workspace = ontology.yaml.merge(kb-config)。"""
        broader = {k: list(v) for k, v in self._broader.items()}
        for child, parents in other._broader.items():
            slot = broader.setdefault(child, [])
            for parent in parents:
                if parent not in slot:
                    slot.append(parent)
        keywords = {k: list(v) for k, v in self._keywords.items()}
        for issue, words in other._keywords.items():
            slot = keywords.setdefault(issue, [])
            for word in words:
                if word not in slot:
                    slot.append(word)
        return _rebuild(broader, keywords)

    # ---- 缺口推理 -------------------------------------------------------
    def gap_concepts(self, implied: Iterable[str],
                     covered: Iterable[str]) -> list[str]:
        """implied 概念的闭包中尚未被 covered 闭包覆盖的部分（排序列表）。

        missing 反馈的分派依据：反馈暗示的概念空间里，知识库还缺哪一层。
        """
        implied_closure: set[str] = set()
        for tag in implied or []:
            implied_closure |= self.closure(tag)
        covered_closure: set[str] = set()
        for tag in covered or []:
            covered_closure |= self.closure(tag)
        return sorted(implied_closure - covered_closure)


def _rebuild(broader: dict, keywords: dict) -> "Ontology":
    onto = Ontology()
    onto._broader = {k: list(v) for k, v in broader.items()}
    narrower: dict[str, list[str]] = {}
    for child, parents in onto._broader.items():
        for parent in parents:
            narrower.setdefault(parent, []).append(child)
    onto._narrower = narrower
    onto._keywords = {k: list(v) for k, v in keywords.items()}
    nodes = set(onto._broader) | {p for ps in onto._broader.values() for p in ps}
    onto._closure = {node: frozenset(onto._walk(node)) for node in nodes}
    return onto


_workspace_cache: dict[str, "Ontology"] = {}


def load(root) -> Ontology:
    """工作区词表：ontology.yaml（主）.merge(kb-config ontology 节)（项目覆盖）。

    按 (ontology.yaml 内容, kb-config ontology 节) 缓存，同一工作区只物化一次。
    """
    import json as _json
    from pathlib import Path as _P

    from .paths import Layout

    lay = Layout(_P(str(root)))
    text = lay.ontology.read_text(encoding="utf-8") if lay.ontology.is_file() else ""
    cfg = {}
    if lay.config.is_file():
        import yaml

        cfg = (yaml.safe_load(lay.config.read_text(encoding="utf-8")) or {}).get("ontology") or {}
    key = _json.dumps({"file": text, "cfg": cfg}, sort_keys=True, ensure_ascii=False)
    onto = _workspace_cache.get(key)
    if onto is None:
        onto = Ontology.from_yaml(text).merge(Ontology.from_config({"ontology": cfg}))
        _workspace_cache[key] = onto
    return onto


_default: Ontology | None = None


def default() -> Ontology:
    """进程级共享实例（无配置层级时的默认词表）。"""
    global _default
    if _default is None:
        _default = Ontology()
    return _default


def classify_feedback(text: str) -> str:
    return default().classify_feedback(text)
