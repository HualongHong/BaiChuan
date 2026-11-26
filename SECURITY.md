# 环境参数与敏感信息边界

## 文件分层

- `.env.example`：可提交的空值模板，说明模型、飞书凭据和多仓库清单格式。
- `config/development.env.example`：完全虚构的开发参数，可在 MIT 协议下分享；`.invalid` 域名不会连接真实服务。
- 真实环境文件：放在仓库外，例如 `~/.config/hongyan/production.env`，仅保存于受控机器或密钥管理器，不进入 Git、对话、工单或日志。

`HONGYAN_RUNTIME_DIR` 与真实凭据记录在同一个仓库外环境文件中，指向本机运行工作区。反馈、候选、归档、知识条目、裁决队列、报告、遥测和同步映射均写入该工作区，不进入技能套件仓库。

真实文件应限制为仅当前用户可读写：

```bash
chmod 600 ~/.config/hongyan/production.env
set -a
source ~/.config/hongyan/production.env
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

`HONGYAN_MODEL_*` 是给 MCP 客户端或模型网关登记的参数，HongYan MCP 服务本身不调用基础模型、也不读取这些变量。API Key 应保留在客户端或网关中，模型提示词只包含完成任务所需的最少内容。生产使用应配置 HTTPS、允许的 API 地址、超时、日志脱敏和数据保留策略。

## 发送知识库条目

飞书反馈正文、反馈索引、飞书知识条目和 ima 导出包会先经过 `hongyan.security.redact_sensitive`，隐藏常见 API Key、Token、Bearer 凭据、私钥、带凭据 URL、邮箱和手机号。原始本地条目不被改写。

自动规则只能识别已知格式，不能保证识别所有商业机密、内部地址或个人信息。外发前仍需人工审查；敏感条目不应进入公开知识库。错误、组织架构、内部空间 ID 和仓库 URL 也应按部署方政策处理。

## 多仓库清单

`HONGYAN_KB_REPOSITORIES` 是 JSON 数组，每项包含：

- `name`：唯一名称；
- `role`：`primary`（必须且只能有一个）或 `sync`（可有多个）；
- `type`：`feishu`、`git`、`ima` 或 `obsidian`；
- `space_id`：飞书空间 ID，其他类型留空；
- `url`：知识库或仓库地址，可能属于敏感信息，真实值不要提交；
- `enabled`：可选布尔值，默认 `true`；
- `branch`：Git 目标的可选分支；
- `outbox`：ima 目标的可选输出目录，也可用本地 `url` 或 `file://` 地址；
- `vault` / `managed_dir`：Obsidian Vault 路径与套件专属子目录，默认管理 `HongYan/`。

`kb_export(target="repositories")` 按清单同步所有启用目标；配置清单后，`target="all"` 也会执行多仓库同步。未配置清单时保留原有单库行为。本地 `knowledge/` 是唯一内容源，主库与同步库均为导出目标，不会从同步库反向覆盖本地内容。

飞书目标使用独立同步状态；ima 目标生成独立 outbox；Git 目标只镜像 `knowledge/`，不修改目标仓库其他目录；Obsidian 只管理 Vault 内专属目录，并保护未登记及手工修改的文件。Git 提交身份可通过 `HONGYAN_GIT_AUTHOR_NAME` 和 `HONGYAN_GIT_AUTHOR_EMAIL` 设置。所有目标默认先 dry-run，只有 `dry_run=false` 才创建远端节点、写 outbox 或推送 Git。单个目标失败不会阻断其他目标；正常结果不包含真实空间 ID、仓库 URL 或 outbox 路径，错误信息会经过敏感信息脱敏。
