# 环境参数与敏感信息边界

## 失败关闭（分布式协同的基线纪律）

- 身份解析不到、bot 身份缺失、凭据缺失、router 不可达或返回 ACCESS_DENIED：一律**拒绝并报错**，不降级放行、不绕过 router 裸写飞书（继承 feishu_router 硬性规则）。
- 越权与"资源不存在"对外不可区分（ACCESS_DENIED），防止探测。
- 冲突一律报告人工裁决（`report-only`），系统不做自动合并、不自动选主、不传播删除。

## router 权限矩阵（bitable 仓库 / 消息队列）

| 能力 | 所需配置 | 边界 |
|---|---|---|
| table_record 双向同步 | `FEISHU_ROUTER_ACCESS_KEY` + 项目授权 | 句柄化表引用，真实 `app_token`/`table_id` 不出 router |
| 队列消费（router_queue） | 同上 | 原子认领；failed 不自动重试，人工处理 |
| 用户级隔离 | 每用户一个 access key（team.yaml `key_env` 登记变量名） | 用户只能读写授权项目；外部协作者经 key 接触，不接触节点文件系统 |

`FEISHU_ROUTER_ACCESS_KEY` 与 `FEISHU_ROUTER_ENDPOINT` 只走环境变量；team.yaml 只登记**变量名**（`key_env`），密钥值绝不落盘。router 侧写审计只记元数据（不记字段值与消息正文）。router 启动所需的注册表标识（`FEISHU_ROUTER_REGISTRY_APP_TOKEN`/`_TABLE_ID`）同样只走环境变量或 CLI——argv 对本机所有用户可见，联调注入会被 `scripts/live_inject.py` 拒绝；stdio 子进程的数据库路径与访问策略经 `FEISHU_ROUTER_DB_PATH`/`FEISHU_ROUTER_POLICY_FILE` 指定，避免运行产物落仓库目录。不落盘凭据注入的完整流程见 [docs/live-credentials.md](docs/live-credentials.md)。

## 文件分层

- `.env.example`：可提交的空值模板，说明模型、飞书凭据、router 参数和多仓库清单格式。
- `config/development.env.example`：完全虚构的开发参数，可在 MIT 协议下分享；`.invalid` 域名不会连接真实服务。
- 真实环境文件：放在仓库外，例如 `~/.config/baichuan/production.env`，仅保存于受控机器或密钥管理器，不进入 Git、对话、工单或日志。
- `team.yaml` 真实副本放运行工作区（`BAICHUAN_RUNTIME_DIR`），不入 git；`config/team*.example.yaml` 三份模板只含占位符。

`BAICHUAN_RUNTIME_DIR` 与真实凭据记录在同一个仓库外环境文件中，指向本机运行工作区。反馈、候选、归档、知识条目、裁决队列、报告、遥测和同步映射均写入该工作区，不进入技能套件仓库。

真实文件应限制为仅当前用户可读写：

```bash
chmod 600 ~/.config/baichuan/production.env
set -a
source ~/.config/baichuan/production.env
set +a
```

开发环境可直接加载虚构参数：

```bash
set -a
source config/development.env.example
set +a
```

`.gitignore` 只防止误提交，**不能阻止大模型或工具读取文件**。部分客户端会保护 `.env`，但 shell、其他工具或不同客户端可能没有同样限制。

## 防止模型读取真实参数

1. 真实环境文件放在仓库工作区之外，模型不获得其路径内容；不要把它作为附件、上下文或工具参数传入。
2. 密钥只注入 MCP 服务、模型客户端或网关的进程环境，不通过模型工具提供读取环境变量或读取配置文件的接口。
3. 在客户端工具策略中禁止读取 `.env*`、密钥文件和仓库外的凭据目录；同时限制 shell，不能仅依赖文本文件过滤。
4. 生产环境使用独立操作系统用户、最小权限和短期 Token；模型工具与密钥进程隔离，日志中禁止记录请求头和请求体。
5. MCP 返回值只提供操作状态、条目 ID 和脱敏错误，不回显 API Key、App Secret、Token 或完整环境清单。

## 访问基础模型

`BAICHUAN_MODEL_*` 是给 MCP 客户端或模型网关登记的参数，Baichuan MCP 服务本身不调用基础模型、也不读取这些变量。API Key 应保留在客户端或网关中，模型提示词只包含完成任务所需的最少内容。生产使用应配置 HTTPS、允许的 API 地址、超时、日志脱敏和数据保留策略。

## 发送知识库条目

飞书反馈正文、反馈索引、飞书知识条目和 ima 导出包会先经过 `baichuan.security.redact_sensitive`，隐藏常见 API Key、Token、Bearer 凭据、私钥、带凭据 URL、邮箱和手机号。原始本地条目不被改写。

自动规则只能识别已知格式，不能保证识别所有商业机密、内部地址或个人信息。外发前仍需人工审查；敏感条目不应进入公开知识库。错误、组织架构、内部空间 ID 和仓库 URL 也应按部署方政策处理。

## 多仓库清单（v2：载体化）

`BAICHUAN_KB_REPOSITORIES` 是 JSON 数组，每项包含：

- `name`：唯一名称；
- `role`：`primary`（必须且只能有一个）或 `sync`（可有多个）；
- `type`：`feishu`、`git`、`ima`、`obsidian`、`host` 或 `bitable`；
- `space_id`：飞书空间 ID，其他类型留空；
- `url`：知识库或仓库地址（host 用本地路径或 `file://`，bitable 用 router http 端点或留空走 stdio），可能属于敏感信息，真实值不要提交；
- `project_id`：bitable 类型的 router 项目标识；
- `enabled`：可选布尔值，默认 `true`；
- `branch`：Git 目标的可选分支；
- `outbox`：ima 目标的可选输出目录，也可用本地 `url` 或 `file://` 地址；
- `vault` / `managed_dir`：Obsidian Vault 路径与套件专属子目录，默认管理 `Baichuan/`；
- `carriers`：载体声明 `{kb_entry: "both", ...}`（`off/push/pull/both`）；**显式声明的仓库走载体引擎**（三向哈希、双向、冲突报告），不声明则保持 v1 导出行为；
- `authority`：该仓库作为权威源的载体列表（必须同时声明 `both`；冲突人工裁决时作为参考）。

载体类型：`kb_entry`（知识条目）、`table_record`（语义表记录，bitable）、`message`（队列消息）、`ledger_state`（遥测台账）、`asset`（占位）。平台能力不同：feishu 文档导出为 **push-only**（导出格式脱敏不可逆）；git/host 支持全载体双向；obsidian 双向且 manifest 保护手工修改；ima 为投递式单向。

`kb_export(target="repositories")` 按清单同步所有启用目标；配置清单后，`target="all"` 也会执行多仓库同步。未配置清单时保留原有单库行为。所有目标默认先 dry-run，只有 `dry_run=false` 才写远端。单个目标失败不阻断其他目标；结果不回显真实空间 ID、仓库 URL 或 outbox 路径，错误经脱敏。删除不传播：任一侧条目消失报告为冲突。
