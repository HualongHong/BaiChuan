# 百川（Baichuan）知识库治理与反馈技能套件

百川是一套「知识持续生长、治理机制稳定」的**分布式多团队协同知识系统**：Markdown + YAML frontmatter（kb-v1）条目经**载体化同步**流向飞书空间、Git 远端、真实主机（host）与 Obsidian Vault，通过一对 MCP 技能完成 **采集 → 甄别 → 确认 → 分发** 的全流程。**飞书是唯一经受控子集的通道**（SPEC v2.2）：当交流主仓库是飞书云平台时，wiki/docx 知识库、feedback、多维表格与群消息队列全部经 `feishu_router` 桥接（baichuan 进程不接触 app 凭据），实现多用户进度协同。

设计原则：**无中心**（不设团队 Hub，权威源是仓库本身，可实例化为飞书/GitHub/主机/Obsidian）、**载体类型动态化**（新平台 = 注册载体 + 驱动 + 声明，引擎核心零平台特判）、**契约驱动**（工具面冻结为 JSON + golden 基线 + 漂移检测）、**失败关闭**、**报告冲突不静默覆盖**、**删除不传播**。当前优先服务研究团队（飞书平台共享数据），机制与具体团队/平台无关，可被任何团队直接复用（三份团队模板见 `config/team*.example.yaml`）。

**轻量应用本体**（`baichuan/ontology.py`）：SKOS 风格受控词表而非 OWL 推理机——feedback 五分类是概念体系（数据驱动、kb-config 可扩词），标签层级（`ontology.broader`）的传递闭包在加载期一次物化，运行时 O(1) 查找；triage 生成的候选自动继承祖先标签，为后续检索/分组/去重提供结构化语义。

## 流水线（单一入口）

```
客户端代理 submit_feedback ─┐
存量知识导入器(git/飞书/ima) ┼─▶ feedback-inbox/（本地暂存，不入 git 远端）
                            │     │ 写入后即时推送           ▲
                            │     ▼                        │ 维护时拉取
                            │  飞书 feedback 专用文件夹 ─────┘
                            │  （kb-config.yaml 配置 space；团队外成员直接在此提交）
                            ▼
              ①程序自动甄别(triage) ─▶ candidates/（生成/修订草稿）
                            ▼ ②四扫描器治理 + 待确认清单
                     review-queue/（冲突/语义近似，人工裁决）
                            ▼ ③人类确认 steward_inbox_resolve(promote)
                     knowledge/<domain>/（Git 主库）
                            ▼ ④导出推送（仅 knowledge/）
        正式飞书知识库 + ima 知识库（outbox 投递）+ Obsidian 本地 Vault → TRAE / workbuddy 运行依赖
```

**铁律**：所有新知识的唯一入口是 `feedback-inbox/`；候选入库的唯一门控是人类确认；feedback 只推送到飞书 feedback 专用文件夹（即时推）、只在维护时拉回，不入 git 远端、不进 ima。

## 快速开始

```bash
bash scripts/bootstrap.sh          # 引导 pip 并安装 mcp/pyyaml/pytest（venv 优先，--user 回退）
python3 -m pytest                  # 百川本体测试（在仓库根目录运行）
python3 -m baichuan.validate        # 校验 knowledge/ 与 candidates/ 条目
```

三个组成部分的测试必须**在各自目录内独立运行**（测试目录均为平铺结构，合并运行会 conftest 互相遮蔽）：

```bash
python3 -m pytest                      # 仓库根目录：百川本体
cd routers/feishu_router && python3 -m pytest   # 飞书 Router（50 项；需 lark-oapi>=1.7.3）
cd bridge && python3 -m pytest                  # 契约层（21 项，含 Router 一致性测试）
```

成员一次性配置（任选客户端，把 `mcp-config-examples/` 中对应文件内容合并进自己的配置，并把 `cwd` 改成本仓库绝对路径）：

| 客户端 | 配置文件 |
|---|---|
| Kimi Code | 项目级 `.kimi-code/mcp.json` 或用户级 `~/.kimi-code/mcp.json` |
| Claude Code | 项目根 `.mcp.json` |
| Cursor | `.cursor/mcp.json` |
| TRAE | MCP 设置 → 手动配置，合并 `trae.mcp.json` |
| WorkBuddy | 项目级 `.workbuddy/mcp.json`，或使用 `connectors/workbuddy/` 中两个独立 Connector 包 |
| DSH（DeepSeek Harness） | 合并 `dsh.cordis.yml` 中两个 MCP 客户端插件实例 |

三者详细接入步骤见 `mcp-config-examples/README.md`。

配置完成后，每次会话启动时 `kb-feedback` 的引导文本会自动注入（`InitializeResult.instructions`），代理即知道何时、如何提交反馈。

## 维护周期（治理者）

1. `steward_run(scope="triage")` —— 维护时拉取飞书 feedback 文件夹（含团队外成员提交），程序自动甄别入 `candidates/`；
2. `steward_run(scope="duplicates"/"conflicts"/"stale"/"candidates")` 或 `scope="full"` —— 先 `dry_run=true` 审阅报告，再 `dry_run=false` 执行（自动动作前自动打 `pre-steward-<ts>` tag）；
3. `steward_inbox()` 查看待裁决项与待确认候选 → `steward_inbox_resolve()` 执行人类确认/裁决；
4. `kb_export(target="all")` —— `knowledge/` 推送正式飞书知识库、生成 ima outbox 导入包；`kb_export(target="feishu-feedback", direction="push")` 补推失败反馈。

也可以命令行直接驱动（等价效果）：

```bash
python3 -m baichuan.validate knowledge/ candidates/
python3 -c "import sys; sys.path.insert(0,'.'); from baichuan.importers.git import import_git; print(import_git('.', '/path/to/old-kb-repo', dry_run=True))"
```

## 飞书配置（SPEC v2.2）

1. 在飞书开放平台创建企业自建应用，开通权限：`wiki:wiki`（知识空间读写）、`docx:document`（文档读写）、`wiki:node:update`（标题更新）、`drive:drive`（导入导出）；发布。
2. **app 凭据只注入 feishu_router 进程**（`FEISHU_APP_ID` / `FEISHU_APP_SECRET`，经 stdin 或环境变量，不落盘）；baichuan/kb-steward/kb-feedback 进程不接触 app 凭据，只持 router 签发的 `FEISHU_ROUTER_ACCESS_KEY`（见 `.env.example`）。
3. 在 `BAICHUAN_KB_REPOSITORIES` 清单为飞书仓库填 `project_id`（router 注册表项目标识）；`space_id` 可选，缺省由 router 路由解析。feedback 存储在项目 wiki 空间的 `feedback（百川）` 父节点下。
4. 未配置飞书仓库时，推送/拉取/导出会明确提示并跳过，不影响本地治理流程。

密钥只通过环境变量注入，不要写入 `kb-config.yaml` 或 MCP 配置模板。`.env`、常见私钥文件、本地 MCP 配置、`feedback-inbox/` 与 `connectors/*/inbox/` 的暂存内容均已加入 `.gitignore`；裁决队列也不会复制反馈的 `raw_context` 原文。

环境参数模板见 `.env.example`，完全虚构的开发参数见 `config/development.env.example`。真实参数必须放在仓库外；模型访问隔离、主库/同步库清单格式和外发脱敏边界见 [SECURITY.md](SECURITY.md)。

实机联调（真实凭据）用不落盘注入：Windows 凭据管理器经 SSH 管道直接把凭据送进目标机内存中的检查进程，全程无文件环节，见 [docs/live-credentials.md](docs/live-credentials.md)。

加固审计后的显式已知限制见 [docs/known-limitations.md](docs/known-limitations.md)（设计性取舍与待人工推进项）。

## 团队外成员如何提交反馈（无需 Git 权限）

在飞书 feedback 专用文件夹中直接新建一篇文档，描述：遇到的问题场景、涉及的条目（如有）、期望的修正方向。维护者执行 `steward_run(scope="triage")` 时，这些文档会被自动拉回本地并进入甄别流水线（记录为 `source_agent=feishu-external`）。

## 存量知识并入（多库合并）

存量知识（旧 Git 仓库、飞书/ima 导出文件）**不直写候选区**，而是经导入器转为 feedback 记录走同一入口：

```bash
# 旧 git 仓库（本地路径或 https URL）
python3 -m baichuan.importers.git  # 或编程调用 import_git(root, source, dry_run=False)
# 飞书 / ima 导出文件先投递到 connectors/{feishu,ima}/inbox/ 再导入
```

详见 `connectors/README.md`。

## 本机运行工作区

运行数据不属于技能套件，GitHub 不再跟踪 `archive/`、`candidates/`、`feedback-inbox/`、`review-queue/`、`knowledge/`、`.steward/` 或连接器 inbox/outbox。首次调用工具时会按需创建这些目录。

在本机环境参数文件中设置工作区入口：

```bash
BAICHUAN_RUNTIME_DIR=/absolute/path/to/Baichuan-runtime
```

该变量与 API 参数一起放在仓库外的环境文件中，再由 MCP 客户端或 shell 加载。相对路径按套件根目录解析；不设置时兼容旧行为，使用套件根目录。外部工作区首次执行自动治理时会初始化独立的本地 Git 仓库并保存现有数据，用于 `pre-steward-*` 快照，不会自动推送。

## Obsidian 本地文库

在环境参数文件中登记 Vault 与套件专属目录：

```bash
OBSIDIAN_VAULT_PATH=/absolute/path/to/Obsidian-Vault
OBSIDIAN_MANAGED_DIR=Baichuan
```

```text
kb_export(target="obsidian", dry_run=true)          # 预览同步
kb_export(target="obsidian", dry_run=false)         # 写入 Vault/Baichuan/
kb_import(source="obsidian", dry_run=true)          # 预览既有笔记导入
kb_import(source="obsidian", dry_run=false)         # 转为 feedback，等待治理与人工确认
```

Obsidian 使用原生 Markdown + YAML frontmatter，无需安装插件。同步只管理专属目录，不修改 `.obsidian`、其他笔记或目标仓库外的文件；未登记或手工修改后的同名文件会报告冲突，不直接覆盖。导入会跳过 `.obsidian`、`.git`、`.trash`、符号链接及专属同步目录，避免循环导入。

多仓库清单可添加 `{"name":"local","role":"sync","type":"obsidian","vault":"/absolute/path/to/Vault","managed_dir":"Baichuan"}`。

## 多仓库同步

在进程环境中设置 `BAICHUAN_KB_REPOSITORIES`（格式见 `.env.example`），清单必须包含一个 `primary` 和至少一个 `sync`，支持飞书、Git、真实主机（host）、ima、Obsidian 与 bitable（经 feishu_router）目标。

**双轨语义**：仓库显式声明 `carriers` 时走载体引擎（三向哈希冲突检测、push/pull/both、ledger_state 台账同步）；未声明时保持 v1 单向导出行为（兼容旧配置）。

```text
kb_export(target="repositories", dry_run=true)   # 预览全部启用目标
kb_export(target="repositories", dry_run=false)  # 实际同步
```

配置清单后，`kb_export(target="all")` 也会执行多仓库同步。载体与权威语义、平台能力边界（飞书文档 push-only 等）详见 [SECURITY.md](SECURITY.md#多仓库清单v2载体化)。

## 团队配置与多用户协同

团队配置 `team.yaml` 放运行工作区（不入 git），模板见 `config/team*.example.yaml`（研究/工程/写作三份）：

- `users`：PI/成员/外部协作者，每用户经 `key_env` 登记 router access key 的**环境变量名**（值不落盘）；
- `hosts`：多主机节点登记（owner/replica，双 owner 报告不自动选主）；
- `repositories`：团队视角的载体/权威矩阵；`policy.conflict: report-only`（不做自动合并）。

多用户进度协同经 feishu_router 消息队列：群消息 `pending → processing → done/failed` 原子认领，`kb_import(source="router_queue")` 消费为 feedback（`channel=router_queue`，透传 `assigned_to`/`claimed_by`），`feedback_query` 按渠道/认领人查询。启动对齐用 `baichuan.node.node_bootstrap()`（dry-run 先行）。

## 目录结构

```
kb-config.yaml            # 领域/阈值/飞书配置（新增知识库只改这里）
kb-steward/               # 治理技能（SKILL.md + stdio MCP server）
kb-feedback/              # 采集技能（SKILL.md + stdio MCP server）
baichuan/                  # 共享 Python 包（schema/triage/scanners/importers/exporters/feishu...）
  carriers/             # 载体层：注册表、三向哈希引擎、host/git/feishu/obsidian/ima/bitable 驱动
  contract/             # 工具面契约（tools/errors/config JSON + golden 基线 + 再生器）
  team.py               # team.yaml 团队配置加载与校验
  node.py               # 对等节点启动对齐（经共享仓库交换载体）
  feishu_queue.py       # router 消息队列消费（pending → feedback → done/failed）
routers/feishu_router/    # 多 Agent 飞书路由 MCP Server（源出 feishu-project-router，冻结态）
bridge/                   # 路由冻结契约 + 六接缝 Protocol + MCP 客户端适配器
config/team.example.yaml  # 研究团队团队配置模板（另有 engineering/writing 两份）
SPECS/distributed-sync.md # 多团队分布式协同开发规格（WP0–WP7 施工清单）
scripts/                  # 运维脚本（bootstrap、live_inject/live_check、测试空间校验）
docs/                     # 联调与凭据注入文档（live-credentials 等）
connectors/README.md      # 连接器操作说明
mcp-config-examples/      # 三客户端 MCP 配置模板
tests/                    # pytest 测试与端到端冒烟

# 以下目录由 BAICHUAN_RUNTIME_DIR 指定并在本机按需创建，不属于套件提交：
knowledge/<domain>/       # 活跃知识库（唯一经人类确认后由 steward 写入）
candidates/               # 甄别产出的候选（等待人工确认）
review-queue/             # 冲突/语义近似/含糊反馈的裁决队列
feedback-inbox/           # 反馈本地暂存
archive/duplicates/       # 去重与否决归档
.steward/                 # 报告/策略覆盖层/遥测台账/飞书同步映射
connectors/*/inbox/       # 外部导入投递
connectors/ima/outbox/    # ima 导出产物
```

## 条目 Schema（kb-v1）

```yaml
---
id: "kb_<12hex>"              # 脚本生成，不手写
convention: "kb-v1"           # 精确匹配
title: "一句话标题"
type: "pitfall | discipline | domain-knowledge | de-ai"
domain: "writing/pitfalls"    # 须已在 kb-config.yaml 声明
tags: ["latex"]               # 至少 1 个
created: "2026-11-12"
updated: "2026-11-12"
lifecycle: "candidate | active | stale | archived"
quality: 7                    # 0-10 整数
source: "manual | feedback | import"
---
```

校验：`python3 -m baichuan.validate [路径]`。字段表与 `kb-steward/SKILL.md`、校验器源码完全一致。

## 部署侧需决定的事项（来自规划书 §7 的落位）

1. **晋升阈值**已按 `kb-config.yaml` 初值配置（recall 3 / retention 0.7；coding 5 / 0.8）。该双信号**不再自动晋升**，仅作候选排序提示（recommended 标记）；用真实数据校准后如需调整，改各域 `promotion_threshold` 即可。
2. **反馈远端端点**：当前为本地暂存 + 飞书推送/维护时拉取；若团队成员普遍忘记推送，再评估为 `kb-feedback` 增加远端端点。
3. **确认/裁决责任人**：请在本文件此处写明（格式：`确认责任人：<姓名/角色>`；`裁决责任人：<姓名/角色>`）。工具不内建通知，`steward_status` / `steward_inbox` 的计数即提醒。
4. **归属声明（可选）**：本部署实例归属：`________________`（不进入条目 schema、不影响复用；留空即不声明）。

## 阶段路线

- **阶段一（当前）**：本地 Git + stdio MCP，零服务器成本。
- **阶段二（按信号触发）**：成员反复忘记 pull / 本地关键词检索失效时，把 `kb-steward` 部署为共享 Streamable HTTP 服务；知识库不搬家，成员只改 MCP 连接方式。

## 许可证

百川套件整体采用 [MIT License](LICENSE)，授权范围包括源代码、技能、配置模板、文档、测试数据与测试案例。复制、修改或分发时，请保留根目录 `LICENSE` 中的版权及许可声明。
