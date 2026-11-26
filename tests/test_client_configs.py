"""TRAE、WorkBuddy、DSH 接入配置的结构与密钥边界。"""
from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def test_trae_and_workbuddy_local_examples():
    for name in ("trae.mcp.json", "workbuddy.mcp.json"):
        data = json.loads((ROOT / "mcp-config-examples" / name).read_text(encoding="utf-8"))
        assert set(data["mcpServers"]) == {"kb-steward", "kb-feedback"}
        for server in data["mcpServers"].values():
            assert server["type"] == "stdio"
            assert server["command"] == "python3"
            assert server["env"] == {}


def test_workbuddy_connector_packages_are_self_contained():
    for name in ("kb-steward", "kb-feedback"):
        package = ROOT / "connectors/workbuddy" / name
        meta = json.loads((package / "connector-meta.json").read_text(encoding="utf-8"))
        mcp = json.loads((package / "mcp.json").read_text(encoding="utf-8"))
        schema = json.loads((package / "token-schema.json").read_text(encoding="utf-8"))

        assert meta["type"] == "mcp" and meta["auth_mode"] == "token"
        assert meta["minWorkbuddyVersion"] >= "4.24.0"
        assert len(mcp["mcpServers"]) == 1
        server = mcp["mcpServers"][name]
        assert server["type"] == "stdio" and server["timeout"] == 30000

        field_keys = {field["key"] for field in schema["fields"]}
        for value in server["env"].values():
            match = re.fullmatch(r"\$\{([A-Z0-9_]+)\}", value)
            assert match and match.group(1) in field_keys
        for field in schema["fields"]:
            if "SECRET" in field["key"] or "TOKEN" in field["key"]:
                assert field["type"] == "password"

        assert (package / "icon.svg").is_file()
        packaged_skill = package / "skills" / name / "SKILL.md"
        assert packaged_skill.read_text(encoding="utf-8") == (ROOT / name / "SKILL.md").read_text(encoding="utf-8")


def test_dsh_uses_two_stdio_plugins_and_credential_references():
    data = yaml.safe_load((ROOT / "mcp-config-examples/dsh.cordis.yml").read_text(encoding="utf-8"))
    assert len(data) == 2
    assert len({item["id"] for item in data}) == 2
    for item in data:
        assert item["name"] == "@deepseek-ai/dsh-mcp-client"
        config = item["config"]
        assert config["transport"] == "stdio"
        assert config["serverName"] in {"kb-steward", "kb-feedback"}
        assert config["expandTemplates"] is True
        assert config["env"]["FEISHU_APP_ID"] == "${credential:FEISHU_APP_ID}"
        assert config["env"]["FEISHU_APP_SECRET"] == "${credential:FEISHU_APP_SECRET}"
