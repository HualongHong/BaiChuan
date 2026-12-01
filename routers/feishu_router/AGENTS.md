# AGENTS.md

让不同 Agent 共用一个飞书 bot、但各自只能读写自己项目数据的 MCP Server（句柄化数据层 + 调用方 ACL + 受控读写 + 写审计）。

## 安装与常用命令

- 装依赖：`pip install -e '.[dev]'`（需 Python >= 3.10）
- 起服务：`python -m feishu_router --app-id <id> --app-secret <secret> --registry-app-token <token> --registry-table-id <id>`
- 构建：`python -m build`
- 测试：`pytest -q`
- Lint：`ruff check .`
- 密钥扫描：`python scripts/secret_scan.py`
- 多身份：`--tenants-file tenants.json`（tenant 凭据表）；`--people-file people.json`（sender 白名单，D3）

## 目录结构

- `feishu_router/` —— 包本体：`tools.py`（17 个 MCP 工具：SPEC §7 六个 + v2.1 受控读写三个 + v2.2 wiki/docx 七个 + v2.3 report_progress 一个）、`service.py`、`acl.py`、`handles.py`、`registry.py`、`rest.py`、`db.py`、`events.py`、`tenants.py`（v2.3 多身份/白名单）
- `tests/` —— pytest 用例（50 项：v2.0/v2.1 既有 + v2.2 wiki/docx 14 项）
- `docs/` —— 对外文档：`PERMISSION_MODEL.md`（威胁边界，**必读**）、`ARCHITECTURE.md`
- `examples/` —— 注册表 Base 创建脚本、策略与 CSV 样例
- `scripts/` —— `secret_scan.py`，CI 也在跑
- `.github/workflows/ci.yml` —— CI：pytest + ruff + 密钥扫描 + 体积与制品门禁

## 代码风格

- ruff：行宽 100、目标 py310、lint 选 `E,F,W`（忽略 `E501`、`E741`）；仓库不强制格式化器
- 注释与 docstring 以中文为主；错误码、标识符、文档标题保持英文
- 对外行为写在 `docs/`；内部规格不在本仓库（见下）

## 测试要求

- `pytest -q` 必须在推送前全绿（64 passed，含 v2.3 用例）；CI 覆盖 Python 3.10–3.13
- 每加一个行为就补一条测试，参照 `tests/test_acl.py` 与 `tests/test_transport.py` 的写法
- `python scripts/secret_scan.py` 必须 0 命中；任何被跟踪文件里都不能有凭据

## 提交约定

- 从 `main` 切分支；除明确要求外不要直接推 `main`
- 提交信息用 conventional commits：`feat:` / `fix:` / `docs:` / `refactor:` / `test:`
- 一次提交只做一件事；代码、文档与 SPEC 同步更新

## 硬性规则

以下来自内部规格，不是风格偏好：

- **严格按 SPEC 实现。** 新增工具、表、配置项，必须**先**写进 SPEC 增补再落代码。v2.0 的表 DDL 是冻结的，v2.1 只**追加**三张表；既有四张表不得顺手优化。
- **真实标识绝不出服务端。** 工具返回体里不能出现 `base_app_token` 或裸 `table_id`，只有 `h_` 加 12 位十六进制的不透明 `ref`。
- **越权与「项目不存在」必须不可区分**：两者都返回 `ACCESS_DENIED`。
- **机器人身份取不到就报错，不降级**：群 `mention` 策略下拿不到 bot `open_id` 时，该条群消息报错并拒绝，不允许退化成「任何 @ 都算」。
- **`write_audit` 只记元数据**：不记字段值，不记消息正文。
- **凭据绝不进仓库。** `FEISHU_APP_ID` 与 `FEISHU_APP_SECRET` 只来自环境变量或启动参数，不进任何文件、日志与提交。

## 内部材料在哪

`dev-docs/` 存放**不允许分发**的一切。它已被 gitignore、只存在于本地 —— 不要提交，也不要把内容抄进本仓库。

| 文件 | 内容 |
|---|---|
| `dev-docs/SPEC.md` | SPEC v2.0 原文，逐字保留 |
| `dev-docs/SPEC_v2.1_addendum.md` | v2.1 增补：身份与 ACL、三张新表、句柄化、受控读写、审计 |
| `dev-docs/SPEC_v2.2_addendum.md` | v2.2 增补：wiki/docx 七个受控工具 + 直连客户端删除 |
| `dev-docs/SPEC_v2.3_addendum.md` | v2.3 增补：多 bot 分层治理（多身份接线、队列分片、白名单、wiki_only、report_progress） |
| `dev-docs/DEV_LOG.md` | 关键决策清单与理由、踩坑、验证记录 |
| `dev-docs/DEV_NOTES.md` | 本机环境事实、未决事项、飞书侧线下配合清单 |
| `dev-docs/INTERNAL_ASSETS.md` | 本仓库之外的内部材料登记 |

**改行为之前先读 `dev-docs/SPEC.md` 与三份增补（v2.1 / v2.2 / v2.3）。**
实现与规格有出入时，先列出差异并定夺，再改代码。

## 本机环境坑（Windows）

- `TEMP` 与 `TMP` 不可写，`tempfile` 会静默回退到 cwd —— 跑 pytest / pip / uv 前先把它们指到可写目录，否则产物落进仓库根
- Git 走 SSH 必须用 `<你的SSH别名>` 别名；直接用 `git@github.com` 会被这把 key 拒掉
- `choco` 写不了自己的安装目录，且本机拉不到 `ruff` 的 wheel —— 真 ruff 只在 CI 里跑