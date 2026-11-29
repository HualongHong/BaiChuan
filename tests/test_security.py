"""外发内容脱敏。"""
from __future__ import annotations

import json
from pathlib import Path

from baichuan.repositories import parse_repositories
from baichuan.security import redact_sensitive

ROOT = Path(__file__).resolve().parent.parent


def test_redact_sensitive_removes_common_secrets_and_contact_details():
    secrets = {
        "api_key": "dev-api-key-123456",
        "app_secret": "dev-app-secret-123456",
        "tenant_token": "dev-tenant-token-123456",
        "token": "dev-token-123456",
        "bearer": "dev-bearer-123456",
        "common": "sk-abcdefghijklmnop1234",
        "email": "person@example.com",
        "phone": "13812345678",
    }
    text = (
        f"BAICHUAN_MODEL_API_KEY={secrets['api_key']}\n"
        f"FEISHU_APP_SECRET={secrets['app_secret']}\n"
        f"FEISHU_TENANT_ACCESS_TOKEN={secrets['tenant_token']}\n"
        f"token: {secrets['token']}\nAuthorization: Bearer {secrets['bearer']}\n{secrets['common']}\n"
        f"联系方式：{secrets['email']} / {secrets['phone']}\n"
        "https://user:password@example.com/private\n"
        "-----BEGIN PRIVATE KEY-----\nsecret-key-material\n-----END PRIVATE KEY-----"
    )

    redacted = redact_sensitive(text)

    for value in secrets.values():
        assert value not in redacted
    assert "secret-key-material" not in redacted
    assert "https://user:password@example.com" not in redacted
    assert "API_KEY=[REDACTED]" in redacted
    assert "[REDACTED:PRIVATE_KEY]" in redacted
    assert "[REDACTED:EMAIL]" in redacted
    assert "[REDACTED:PHONE]" in redacted


def test_redact_sensitive_preserves_normal_content():
    text = "保留正常的知识条目、https://example.com/docs 和 feedback_id=fb_000000000001。"
    assert redact_sensitive(text) == text


def test_environment_examples_have_valid_multi_repository_registry():
    for relative in (".env.example", "config/development.env.example"):
        values = {}
        for line in (ROOT / relative).read_text(encoding="utf-8").splitlines():
            if line and not line.startswith("#"):
                key, _, value = line.partition("=")
                values[key] = value.strip().strip("'")
        repositories = json.loads(values["BAICHUAN_KB_REPOSITORIES"])
        assert sum(repo["role"] == "primary" for repo in repositories) == 1
        assert any(repo["role"] == "sync" for repo in repositories)
        assert len({repo["name"] for repo in repositories}) == len(repositories)

        if relative.startswith("config/"):
            parse_repositories(repositories)
            assert values["BAICHUAN_MODEL_API_KEY"].endswith("not-valid")
            # SPEC v2.2：app 凭据已退出插件侧，开发样例只放 router 调用方密钥
            assert values["FEISHU_ROUTER_ACCESS_KEY"].endswith("not-valid")
            assert all(".invalid" in repo["url"] for repo in repositories)
