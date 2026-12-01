"""kb-config.yaml 加载与领域映射。"""
from __future__ import annotations

from pathlib import Path

import yaml

DEFAULTS: dict = {
    "schema_version": "kb-v1",
    "domains": {},
    "stale_threshold_days": 90,
    "pre_merge_tag_prefix": "pre-steward-",
    "triage": {
        "default_domain": "domain",
        "domain_hints": {},
        "domain_type": {
            "coding": "discipline",
            "writing/pitfalls": "pitfall",
            "writing/de-ai": "de-ai",
            "domain": "domain-knowledge",
        },
    },
    "conflict_similarity_threshold": 0.6,
    "feishu": {"feedback_space_id": "", "knowledge_space_id": ""},
    "stale_check_repos": [],
    "export": {"ima_outbox": "connectors/ima/outbox/"},
    "ownership": {"entries": {}},
    "people": [],
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(root: str | Path) -> dict:
    from .paths import Layout

    lay = Layout(root)
    data: dict = {}
    if lay.config.is_file():
        with lay.config.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    cfg = _deep_merge(DEFAULTS, data)
    cfg["_root"] = str(lay.root)
    return cfg


def domains(cfg: dict) -> dict[str, dict]:
    """domain 名 -> 声明（path/dedup_scope/promotion_threshold）。"""
    return {name: decl for name, decl in (cfg.get("domains") or {}).items()}


def domain_path(cfg: dict, domain: str) -> Path | None:
    decl = domains(cfg).get(domain)
    if not decl:
        return None
    from .paths import Layout

    return Layout(cfg["_root"]).runtime / decl["path"]


def domain_of_rel_path(cfg: dict, rel: str) -> str | None:
    """相对仓库根的路径所属 domain（按配置的 path 前缀匹配，取最长匹配）。"""
    rel = rel.replace("\\", "/")
    best = None
    for name, decl in domains(cfg).items():
        p = decl["path"].strip("/") + "/"
        if rel.startswith(p) and (best is None or len(p) > len(best[1])):
            best = (name, p)
    return best[0] if best else None
