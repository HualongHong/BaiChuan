"""多仓库清单解析与校验。"""
from __future__ import annotations

import json

import pytest

from hongyan.repositories import load_repositories, parse_repositories


def _registry() -> list[dict]:
    return [
        {"name": "main", "role": "primary", "type": "feishu", "space_id": "main-space"},
        {"name": "mirror", "role": "sync", "type": "feishu", "space_id": "mirror-space"},
        {"name": "archive", "role": "sync", "type": "git", "url": "https://example.com/archive.git",
         "enabled": False},
    ]


def test_load_repositories_from_environment():
    repositories = load_repositories({"HONGYAN_KB_REPOSITORIES": json.dumps(_registry())})
    assert [repo["name"] for repo in repositories] == ["main", "mirror", "archive"]
    assert repositories[0]["role"] == "primary"
    assert repositories[2]["enabled"] is False


@pytest.mark.parametrize("mutate, message", [
    (lambda repos: repos.append(repos[0] | {"name": "second-main"}), "只能包含一个 primary"),
    (lambda repos: repos.__delitem__(slice(1, 3)), "至少包含一个 sync"),
    (lambda repos: repos[1].update(name="main"), "名称重复"),
    (lambda repos: repos[1].update(space_id=""), "缺少 space_id"),
    (lambda repos: repos[2].update(url="https://user:secret@example.com/repo.git"), "不得包含"),
])
def test_invalid_registries_are_rejected(mutate, message):
    repositories = _registry()
    mutate(repositories)
    with pytest.raises(ValueError, match=message):
        parse_repositories(repositories)


def test_missing_registry_is_rejected():
    with pytest.raises(ValueError, match="未配置"):
        load_repositories({})
