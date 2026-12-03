"""多仓库清单解析与校验。"""
from __future__ import annotations

import json

import pytest

from baichuan.repositories import load_repositories, parse_repositories


def _registry() -> list[dict]:
    return [
        {"name": "main", "role": "primary", "type": "feishu",
         "space_id": "main-space", "project_id": "proj-main"},
        {"name": "mirror", "role": "sync", "type": "feishu",
         "space_id": "mirror-space", "project_id": "proj-mirror"},
        {"name": "archive", "role": "sync", "type": "git", "url": "https://example.com/archive.git",
         "enabled": False},
    ]


def test_load_repositories_from_environment():
    env = {"BAICHUAN_KB_REPOSITORIES": json.dumps(_registry()),
           "FEISHU_ROUTER_ACCESS_KEY": "test-key"}
    repositories = load_repositories(env)
    assert [repo["name"] for repo in repositories] == ["main", "mirror", "archive"]
    assert repositories[0]["role"] == "primary"
    assert repositories[2]["enabled"] is False


@pytest.mark.parametrize("mutate, message", [
    (lambda repos: repos.append(repos[0] | {"name": "second-main"}), "只能包含一个 primary"),
    (lambda repos: repos.__delitem__(slice(1, 3)), "至少包含一个 sync"),
    (lambda repos: repos[1].update(name="main"), "名称重复"),
    (lambda repos: repos[1].update(project_id=""), "缺少 project_id"),
    (lambda repos: repos[2].update(url="https://user:secret@example.com/repo.git"), "不得包含"),
    (lambda repos: repos[0].update(enabled=False), "声明了 primary 则必须启用"),
])
def test_invalid_registries_are_rejected(mutate, message):
    repositories = _registry()
    mutate(repositories)
    with pytest.raises(ValueError, match=message):
        parse_repositories(repositories)


def test_role_defaults_to_sync():
    repositories = parse_repositories([
        {"name": "a", "type": "feishu", "project_id": "proj-a"},
        {"name": "b", "type": "feishu", "project_id": "proj-b"},
    ])
    assert all(repo["role"] == "sync" for repo in repositories)


def test_manifest_without_primary_is_valid():
    repositories = parse_repositories([
        {"name": "a", "type": "feishu", "project_id": "proj-a"},
        {"name": "b", "type": "git", "url": "https://example.com/b.git"},
    ])
    assert all(repo["role"] == "sync" for repo in repositories)


def test_missing_registry_is_rejected():
    with pytest.raises(ValueError, match="未配置"):
        load_repositories({})


def test_feishu_repo_url_endpoint_shape_rejected():
    for url in ("http://127.0.0.1:8765/mcp", "https://router.internal/sse"):
        with pytest.raises(ValueError, match="FEISHU_ROUTER_ENDPOINT"):
            parse_repositories([
                {"name": "a", "type": "feishu", "project_id": "pa", "url": url},
                {"name": "b", "type": "git", "url": "https://example.com/b.git"},
            ])


def test_feishu_repo_kb_url_accepted():
    repositories = parse_repositories([
        {"name": "a", "type": "feishu", "project_id": "pa",
         "url": "https://example.feishu.cn/wiki/741203"},
        {"name": "b", "type": "git", "url": "https://example.com/b.git"},
    ])
    assert repositories[0]["url"] == "https://example.feishu.cn/wiki/741203"


def test_repo_domains_field_validation():
    repositories = parse_repositories([
        {"name": "a", "type": "feishu", "project_id": "pa", "domains": ["coding", " thesis/a "]},
        {"name": "b", "type": "git", "url": "https://example.com/b.git"},
    ])
    assert repositories[0]["domains"] == ["coding", "thesis/a"]

    for bad in ([], "coding", ["coding", ""]):
        with pytest.raises(ValueError, match="domains"):
            parse_repositories([
                {"name": "a", "type": "feishu", "project_id": "pa", "domains": bad},
                {"name": "b", "type": "git", "url": "https://example.com/b.git"},
            ])


def test_repo_tenant_field():
    repositories = parse_repositories([
        {"name": "a", "type": "feishu", "project_id": "pa", "tenant": "bot-proj-a"},
        {"name": "b", "type": "git", "url": "https://example.com/b.git"},
    ])
    assert repositories[0]["tenant"] == "bot-proj-a"
    assert "tenant" not in repositories[1]  # 旧清单兼容

    with pytest.raises(ValueError, match="tenant"):
        parse_repositories([
            {"name": "a", "type": "feishu", "project_id": "pa", "tenant": "bad tenant!"},
            {"name": "b", "type": "git", "url": "https://example.com/b.git"},
        ])


def test_tenant_key_env_name():
    from baichuan.repositories import tenant_key_env_name

    assert tenant_key_env_name("proj001") == "FEISHU_ROUTER_ACCESS_KEY_PROJ001"
    assert tenant_key_env_name("bot-proj-a") == "FEISHU_ROUTER_ACCESS_KEY_BOT_PROJ_A"


def test_load_repositories_tenant_key_required():
    import json as _json

    manifest = _json.dumps([
        {"name": "a", "type": "feishu", "project_id": "pa", "tenant": "proj001"},
        {"name": "b", "type": "git", "url": "https://example.com/b.git"},
    ])
    # 声明 tenant 但缺专用 key：即使全局 key 在位也报错（判据 5，硬边界）
    with pytest.raises(ValueError, match="FEISHU_ROUTER_ACCESS_KEY_PROJ001"):
        load_repositories({"BAICHUAN_KB_REPOSITORIES": manifest,
                           "FEISHU_ROUTER_ACCESS_KEY": "global-key"})
    # 配了专用 key：通过
    repos = load_repositories({"BAICHUAN_KB_REPOSITORIES": manifest,
                               "FEISHU_ROUTER_ACCESS_KEY_PROJ001": "branch-key"})
    assert repos[0]["tenant"] == "proj001"


def test_load_repositories_no_tenant_uses_global_key():
    import json as _json

    manifest = _json.dumps([
        {"name": "a", "type": "feishu", "project_id": "pa"},
        {"name": "b", "type": "git", "url": "https://example.com/b.git"},
    ])
    repos = load_repositories({"BAICHUAN_KB_REPOSITORIES": manifest,
                               "FEISHU_ROUTER_ACCESS_KEY": "global-key"})
    assert repos[0]["name"] == "a"
    with pytest.raises(ValueError, match="FEISHU_ROUTER_ACCESS_KEY"):
        load_repositories({"BAICHUAN_KB_REPOSITORIES": manifest})
