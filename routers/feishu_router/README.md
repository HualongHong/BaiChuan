# Feishu Project Router MCP Server

**让不同的 Agent 共用一个飞书 bot，但各自只能看到、只能改自己项目的数据。**

一个常驻 Python 进程：持有飞书自建应用的 WebSocket 长连接接收 `im.message.receive_v1` 事件并入队，
同时作为 MCP Server（stdio / Streamable HTTP）向异构 Agent（Claude、Codex、自研 Agent…）暴露
**9 个确定性路由工具**。

关键点：数据层的多维表格标识（`base_app_token` / `table_id`）**永不离开 Router**。
调用方拿到的是不透明句柄，要读写数据只能走受控工具，每次访问都经过 ACL 判定并落审计。

---

## 为什么做这个

一个飞书自建应用同时服务多个项目时，最常见的需求是"各团队各用各的 Agent，
但都在同一个 bot 的飞书群里干活"。问题在于：

> 只要把 `base_app_token` 交给 Agent，它就能绕过一切限制去读写任何项目的表。

所以本项目**不返回**真实标识，而是：

| 层 | 内容 | 标识是否外泄 | 隔离手段 |
|---|---|---|---|
| L1 协作层 | 知识空间、群、任务、日历 | `space_id` / `chat_id` 仍返回 | 飞书原生成员权限 |
| L2 数据层 | 项目多维表格的三张语义表 | **不返回** `base_app_token` / `table_id` | 句柄化 + ACL + 审计 |

完整的权限模型与威胁边界见 [`docs/PERMISSION_MODEL.md`](docs/PERMISSION_MODEL.md)。
**请务必读一遍**——尤其是"这套模型不防什么"那一节。

## 特性

- **确定性路由**：`project_id` → 空间/群 → 语义表句柄，不猜、不问 LLM。
- **句柄化数据层**：只暴露不透明 `ref`，真实标识留在进程内。
- **调用方身份与 ACL**：HTTP Bearer / stdio 会话 key / `clientInfo.name` 兜底三级身份；
  校验顺序为 身份 → 租户 → 项目 → 能力 → 角色 → 字段。
- **越权不可区分**：无权访问与"项目不存在"返回同一个错误码 `ACCESS_DENIED`。
- **受控写**：`append_record` / `update_record` 受写能力 + 角色白名单 + 字段白名单约束，
  单表串行、每批 ≤200、批间 0.5–1s。
- **写审计**：每次数据层访问落 `write_audit` 一行，只记元数据，不记字段值。
- **一条命令即可只读**：`--read-only` 一键关掉全部写工具。
- **注册表单向只读**：项目映射只在飞书侧的"项目注册表"多维表格维护，Router 只读不写。

## 快速开始

### 1. 准备飞书自建应用

在[飞书开放平台](https://open.feishu.cn/)创建企业自建应用，开通下面这些**应用身份权限**
（两个 tab 都勾：应用身份权限 + 用户身份权限）：

```text
base:app:read          读 Base 元信息（锚点校验）
base:table:read        读表结构（锚点校验）
base:record:read       受控读
base:record:create     受控写（追加）
base:record:update     受控写（更新）
wiki:space:read        读知识空间（锚点校验）
im:message             接收消息事件
```

> 权限越少越好。Router 只需要上面这 7 项；不需要建表、不需要通讯录、不需要发消息。

再配置**事件订阅**：接收方式选**长连接**，订阅事件 `im.message.receive_v1`，发布应用版本。
把应用拉进要监听的群。

> 群消息默认只处理 @机器人 的消息。要判定「@ 的是不是本 bot」，Router 需要拿到机器人的
> `open_id`；**取不到就报错并拒绝该条群消息**，不会退化成「群里有 @ 就算 @ 机器人」——
> 那会把整群闲聊灌进队列。详见[权限模型](docs/PERMISSION_MODEL.md) §5.1。

### 2. 建"项目注册表"

项目的映射关系由飞书侧的一张多维表格维护（独立于任何项目空间，项目归档后仍可查）。
字段共 9 个：

```text
project_id        文本（主键）    例：proj_001
display_name      文本            项目名称
space_id          文本            项目知识空间的 space_id
base_app_token    文本            项目主多维表格的真实 app_token
registry_table_id 文本            artifact_registry 表的 table_id
metric_table_id   文本            metric_long 表的 table_id
review_table_id   文本（可空）    review_table 表的 table_id
project_chat_id   文本（可空）    项目群 chat_id
status            单选            active / archived
```

> ⚠️ `base_app_token` 必须是通过 `get_node` 接口从知识库 URL 里的 node_token **解析出的真实
> app_token**，不能直接填 wiki 链接里的 token。

有 `lark-cli` 的话可以一步建好：

```bash
python examples/create_registry_base.py
```

字段样例见 [`examples/registry.example.csv`](examples/registry.example.csv)。

### 3. 安装

需要 Python 3.10+。

```bash
git clone <this-repo> feishu-project-router
cd feishu-project-router
pip install .
```

开发模式：

```bash
pip install -e ".[dev]"
```

### 4. 配置 ACL（可选，但多人共用时必配）

access key 只以 sha256 形式入库，**明文不入库、不进日志、不进仓库**。

生成哈希：

```bash
python -c "import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest())" <your-access-key>
```

写一份策略文件（样例：[`examples/access_policy.example.json`](examples/access_policy.example.json)）：

```json
{
  "policies": [
    {
      "key_id": "team-a-agent",
      "key_sha256": "<sha256 of your access key>",
      "tenant_id": "default",
      "projects": ["proj_001"],
      "read_roles": ["artifact_registry", "metric_long"],
      "write_roles": ["metric_long"],
      "disabled": false,
      "field_allow": { "metric_long": ["名称", "数值"] }
    }
  ]
}
```

**不配任何策略且不设 access key 时，Router 处于开放模式**（等同 v2.0，便于单机试用）。
一旦存在任何策略或会话 key，就切到**受限模式**：每次调用都必须带合法身份，否则 `ACCESS_DENIED`。

### 5. 启动

```bash
export FEISHU_APP_ID=<your-app-id>
export FEISHU_APP_SECRET=<your-app-secret>

python -m feishu_router \
  --registry-app-token <registry-base-app-token> \
  --registry-table-id <registry-table-id> \
  --access-policy-file ./access_policy.json \
  --db-path ./router.db
```

## 接入 MCP 客户端

### stdio

```json
{
  "mcpServers": {
    "feishu-project-router": {
      "command": "python",
      "args": [
        "-m", "feishu_router",
        "--registry-app-token", "<registry-base-app-token>",
        "--registry-table-id", "<registry-table-id>"
      ],
      "env": {
        "FEISHU_APP_ID": "<your-app-id>",
        "FEISHU_APP_SECRET": "<your-app-secret>",
        "FEISHU_ROUTER_ACCESS_KEY": "<your-access-key>"
      }
    }
  }
}
```

> access key 请用**环境变量**注入，不要写进 `args`——命令行参数会出现在进程列表里。

### HTTP（多客户端）

```bash
python -m feishu_router --transport http --http-host 127.0.0.1 --http-port 8765 \
  --registry-app-token <token> --registry-table-id <table-id> \
  --access-policy-file ./access_policy.json
```

客户端每次请求带 `Authorization: Bearer <access-key>`：

```json
{
  "mcpServers": {
    "feishu-project-router": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": { "Authorization": "Bearer <your-access-key>" }
    }
  }
}
```

## 工具清单（9 个）

### 路由与协作（6 个）

| 工具 | 签名 | 说明 |
|---|---|---|
| `resolve_route` | `(project_id)` | 返回 `space_id`、`chat_id`、`capabilities` 与三张语义表的**不透明 ref 句柄**。**不返回** `base_app_token` / `table_id` |
| `get_pending_messages` | `(project_id, limit=10)` | 拉取该项目下 pending 的消息并原子置为 processing |
| `bind_chat_to_project` | `(chat_id, project_id, overwrite=false)` | 绑定群聊到项目，绑定后异步回填排队消息的 project_id |
| `update_message_status` | `(message_ids[], status)` | 置为 `done` / `failed`（只接受这两个终态） |
| `list_projects` | `(status="active")` | 列出**当前身份可见**的项目，不返回任何资源标识 |
| `get_project_by_chat` | `(chat_id)` | 按群聊查已绑定项目；无权时返回 `ACCESS_DENIED` |

### 受控读写（3 个，SPEC v2.1 新增）

| 工具 | 签名 | 说明 |
|---|---|---|
| `list_records` | `(project_id, table_role, page_size=50, filter?, view_id?)` | 读某张语义表。`table_role` 取角色名或 `ref` 句柄 |
| `append_record` | `(project_id, table_role, fields)` | 追加记录。`fields` 可传单个字典或字典列表 |
| `update_record` | `(project_id, table_role, record_id, fields)` | 更新一条记录 |

`table_role` 只接受注册表登记的三个语义角色：
`artifact_registry` / `metric_long` / `review_table`。
**不接受外部传入的 `table_id`**——真实表 id 由 Router 反查注册表得到。

## 错误码（8 个）

```
PROJECT_NOT_FOUND / PROJECT_ARCHIVED / BINDING_CONFLICT / INVALID_STATUS
ANCHOR_VALIDATION_FAILED / REGISTRY_UNAVAILABLE / DB_ERROR / ACCESS_DENIED
```

所有失败都返回 `{"ok": false, "error": {"code": ..., "message": ...}}`，不抛未捕获异常。
越权与"项目不存在"返回**同一个** `ACCESS_DENIED`，避免被用来探测项目是否存在。

## 配置项

| 参数 | 默认 | 说明 |
|---|---|---|
| `--app-id` | — | 飞书应用 App ID（或 `FEISHU_APP_ID`） |
| `--app-secret` | — | 飞书应用 App Secret（或 `FEISHU_APP_SECRET`） |
| `--db-path` | `./router.db` | SQLite 路径 |
| `--transport` | `stdio` | `stdio` | `http` |
| `--http-host` | `127.0.0.1` | HTTP 监听地址 |
| `--http-port` | `8765` | HTTP 端口 |
| `--group-policy` | `mention` | `mention`（只处理 @机器人；机器人身份取不到时**拒绝**该条群消息）| `open` |
| `--registry-app-token` | — | 项目注册表的 app_token |
| `--registry-table-id` | — | 项目注册表的 table_id |
| `--registry-sync-interval` | `300` | 注册表同步间隔（秒） |
| `--anchor-cache-ttl` | `60` | 锚点校验缓存（秒） |
| `--log-level` | `INFO` | 日志级别 |
| `--access-key` | — | stdio 会话级身份（推荐改用环境变量） |
| `--access-policy-file` | — | ACL JSON 文件路径，启动时幂等导入 |
| `--read-only` | off | 一键关闭全部写工具 |

环境变量：`FEISHU_APP_ID`、`FEISHU_APP_SECRET`、`FEISHU_ROUTER_ACCESS_KEY`。

## 开发

```bash
pip install -e ".[dev]"
pytest -q          # 36 项测试（26 项既有 + 8 项机器人身份 + 2 项配置环境变量回退）
ruff check .
python scripts/secret_scan.py   # 密钥扫描（CI 与发布前门禁共用）
```

CI 在 Python 3.10 / 3.11 / 3.12 / 3.13 上跑测试与 lint，并做密钥扫描与仓库体积检查。

## 规格文档

| 文档 | 内容 |
|---|---|
| [`docs/PERMISSION_MODEL.md`](docs/PERMISSION_MODEL.md) | 权限模型与威胁边界 |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | 架构、并发模型、数据模型 |

> 内部规格与开发日志保存在本地 `dev-docs/`，**不随本仓库分发**。

> 本项目**严格按 SPEC 实现**。要新增工具、表或配置项，先写进 SPEC 增补，再落代码。

## 路线图

- **v1.0（当前）**：单组织多项目、句柄化数据层、ACL、受控读写、写审计。
- **v2.0**：跨租户（每租户独立飞书应用凭据与注册表）、用户级 OAuth（空间级强隔离）、
  多实例编排与凭据轮换、审计导出。

## 许可证

[MIT](LICENSE)
