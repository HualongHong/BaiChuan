"""§9 启动参数环境变量回退：registry 两个标识符可经环境变量注入，不落 argv。

argv 对本机所有用户可见；联调注入（scripts/live_inject.py）会拒绝任何含
秘密/标识符值的命令行。CLI 显式传入时仍优先于环境变量。
"""

from __future__ import annotations

from feishu_router.config import config_from_args


def test_registry_params_fall_back_to_env(monkeypatch):
    monkeypatch.setenv("FEISHU_APP_ID", "cli_env")
    monkeypatch.setenv("FEISHU_APP_SECRET", "sec_env")
    monkeypatch.setenv("FEISHU_ROUTER_REGISTRY_APP_TOKEN", "bascn_env")
    monkeypatch.setenv("FEISHU_ROUTER_REGISTRY_TABLE_ID", "tblEnv")
    cfg = config_from_args([])
    assert cfg.app_id == "cli_env"
    assert cfg.app_secret == "sec_env"
    assert cfg.registry_app_token == "bascn_env"
    assert cfg.registry_table_id == "tblEnv"


def test_registry_cli_wins_over_env(monkeypatch):
    monkeypatch.setenv("FEISHU_ROUTER_REGISTRY_APP_TOKEN", "bascn_env")
    monkeypatch.setenv("FEISHU_ROUTER_REGISTRY_TABLE_ID", "tblEnv")
    cfg = config_from_args([
        "--app-id", "cli_x",
        "--app-secret", "sec_x",
        "--registry-app-token", "bascn_cli",
        "--registry-table-id", "tblCli",
    ])
    assert cfg.registry_app_token == "bascn_cli"
    assert cfg.registry_table_id == "tblCli"
