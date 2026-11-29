# SPEC：百川多团队协同知识库 v2（分布式架构）

> 本文档是开发规格，同时作为 goal 模式的执行依据。愿景：百川从"单团队知识库治理套件"
> 演进为"**多团队、多主机、多用户、多平台**的协同知识系统"。当前优先服务一个
> **研究团队（飞书平台共享数据）**，但所有设计必须可泛化到其他团队目的、其他平台组合。

## 1. 背景与现状

- 百川仓已有：84 项测试的知识库核心（条目/台账/去重/冲突检测）、MCP 双服务
  （kb-steward、kb-feedback）、平台导出器（feishu/git/ima/obsidian）、多仓库清单
  （`BAICHUAN_KB_REPOSITORIES`）。当前缺陷：所有仓库都只是**导出目标**，权威源被
  写死为本地 entries（隐性单中心）。
- 刚拷入未提交：`routers/feishu_router/`（34 测试，多 Agent 共用飞书 bot 的 MCP
  Server，ACL + 句柄化 + 受控读写 + 写审计 + 消息队列）与 `bridge/`（21 测试，
  冻结契约 + 六接缝 Protocol + MCP 客户端适配器）。来源 feishu-project-router 仓
  （冻结 5ae6d33）。
- 测试状态：百川 84 passed、bridge 21 passed（含一致性）；router 29 passed + 5
  failed，根因本机缺 `lark-oapi>=1.7.3`（SPEC 启动版本闸门的设计行为），已用
  `pip install --target=/tmp/router-test-deps` 备好。

## 2. 设计原则（按优先级；v2 已按分布式修正）

1. **无中心（v2 修正）**：系统不设置团队 Hub。若一定要有 Hub，**Hub 就是仓库**——
   仓库是权威状态的可替换实例：可以是真实主机、飞书空间、Git 远端或 Obsidian
   Vault，由团队配置决定。任何节点都不被硬编码为权威。
2. **载体类型动态化（v2 新增）**：平台能力不同，同步单元不是"条目"而是**载体
   （Carrier）**——类型化同步单元。载体类型注册表驱动一切：新平台/新数据形态 =
   注册载体类型 + 实现该载体的平台驱动 + 声明平台支持哪些载体。禁止平台特判
   进入引擎核心。
3. **当前团队优先，泛化不牺牲**：每个功能先落地"研究团队 + 飞书"可用形态，
   接口层保持团队/平台中立。
4. **契约驱动**：对外接口先冻结成纯数据（`contract/*.json` + golden 基线 +
   漂移检测），再实现。
5. **失败关闭**：身份解析不到、bot 身份缺失、凭据缺失——一律拒绝，不降级放行。
6. **报告冲突，不静默覆盖**：载体级三向哈希（本地 / 远端 / 共同基线）冲突一律
   进 `conflicts` 报告，人工裁决；默认不做自动合并。
7. **凭据零落盘**：环境变量/凭据管理器；返回体不含真实 ID（`h_` 句柄规则）。
8. **每步可逆**：迁移分阶段，任何阶段可回退到前一稳定态。

## 3. 目标架构（分布式）

```
┌────────────────────────── 客户端层 ─────────────────────────┐
│ WorkBuddy / TRAE / DSH / 其他 MCP 客户端                    │
└──────────────────────────────┬──────────────────────────────┘
                               ▼
┌──────────────── 契约层（吸收 bridge 设计）──────────────────┐
│ baichuan 工具面 contract/*.json + golden + dump/diff 漂移检测  │
│ bridge/contract（router 契约，冻结保持）                      │
└──────────────────────────────┬──────────────────────────────┘
                               ▼
┌──────────── 载体路由与冲突引擎（无中心）─────────────────────┐
│ Carrier Registry（动态注册）:                                │
│   kb_entry     知识条目（Markdown + frontmatter 元数据）      │
│   table_record 结构化记录（字段↔多维表格行映射）              │
│   message      队列消息（认领/推进状态机）                    │
│   ledger_state 台账与同步状态本身（可同步载体）               │
│   asset        二进制附件（v2 占位，只登记不传输）            │
│ 引擎职责：枚举 载体×仓库，调度驱动，三向 hash 冲突报告        │
│ 权威语义：authority 是 (仓库, 载体类型) 的属性，不是节点属性  │
└───┬────────────┬────────────┬─────────────┬────────────────┘
    ▼            ▼            ▼             ▼
┌────────┐ ┌──────────┐ ┌───────────┐ ┌────────────┐   ← 每驱动声明支持载体
│feishu_ │ │ feishu_  │ │ git /     │ │ obsidian / │
│kb 驱动  │ │ bitable+ │ │ host /    │ │ ima 驱动   │
│(空间节点)│ │ queue    │ │ ima       │ │            │
│kb_entry │ │ (经      │ │ kb_entry/ │ │ kb_entry   │
│         │ │ router)  │ │ ledger/   │ │            │
│         │ │ table_   │ │ asset     │ │            │
│         │ │ record/  │ │           │ │            │
│         │ │ message  │ │           │ │            │
└────┬───┘ └────┬─────┘ └─────┬─────┘ └─────┬──────┘
     ▼          ▼             ▼             ▼
┌──────────────── 仓库实例（Hub 的可替换形态）─────────────────┐
│ 飞书空间 · 多维表格 · GitHub/Gitee · 主机路径(host 驱动) ·    │
│ Obsidian Vault —— 均为配置产物，节点经仓库交换载体增量        │
└──────────────────────────────────────────────────────────────┘

节点 ↔ 节点不直连；对等节点经共享仓库交换载体（git 推送/pull、飞书空间
推拉、host 驱动目录交换）。每个节点跑同一套引擎与注册表。
```

**研究团队部署形态（第一个实例）**：负责人节点与成员节点各自持有本地台账；
飞书空间声明为 `kb_entry` 的 authority 仓库（`mode: both`），GitHub 为
`kb_entry + ledger_state` 的 `both` 镜像通道，多维表格（经 router）承载
`table_record + message`。外部协作者只有 router access key，经队列读写
`table_record/message`，不接触任何节点文件系统。

## 4. 工作包（按依赖排序，合计约 32h）

每个 WP 完成判据 = 新增测试全绿 + 既有测试不回退 + 提交并推送成功。

### WP0 合并收尾（~1h）✅ 2026-11-26
- `PYTHONPATH=/tmp/router-test-deps` 重跑 router 测试恢复 34 passed；
- `scripts/secret_scan.py` 0 命中；README 增补 `routers/`、`bridge/` 说明与
  "三条测试命令"（各子目录独立跑，防平铺 conftest 互蔽——已实测）；
- 本 SPEC 落为仓库内 `SPECS/distributed-sync.md` 并打勾 WP0；
- 提交推送，作为干净基线。

### WP1 契约化百川工具面（~4h）✅ 2026-11-26
- 从 kb-steward/kb-feedback server 代码内省生成 `baichuan/contract/tools.json`、
  `errors.json`、`config.json`（schema 风格对齐 bridge/contract）；
- `baichuan/contract/dump_tools.py` 再生产物；`tests/test_contract_drift.py`
  漂移即红；
- golden 基线：每工具 ≥1 条 dry-run 请求/响应入 `contract/cases/golden.json`；
- 校验脚本断言契约文件不含真实 ID/绝对路径。
- 判据：契约 + 守护测试全绿。

### WP2 载体类型系统与仓库权威化（~7h，v2 重做）✅ 2026-11-26
- `baichuan/carriers/__init__.py`：CarrierType 注册表（v1 实现 kb_entry /
  ledger_state；table_record / message 在 WP3 注册；asset 占位）；
- `baichuan/carriers/base.py`：`CarrierDriver` Protocol——
  `normalize(item) -> canonical`、`diff(local, remote, base) -> changes|conflict`、
  `push`、`pull`；canonical 形式必须可哈希、可序列化；
- `baichuan/repositories.py` 升级：每仓库声明 `carriers: {kb_entry: "both",
  ledger_state: "push", ...}`（off/push/pull/both）；`authority` 字段细化到
  `(仓库, 载体)`；新增 `host` 仓库类型（本地/挂载路径，支持全载体，含 `* 通配`）；
- 引擎 `baichuan/sync.py` 重写：按 载体×仓库 调度驱动；三向 hash（本地/远端/
  base——base 记录在 sync-state）冲突 → `conflicts` 报告不覆盖；失败按仓库隔离；
- 现有 feishu/git/ima/obsidian 导出器逐个改造为 kb_entry 载体驱动；台账纳入
  ledger_state 载体（git/host 通道可同步状态）；
- 兼容性：旧 `BAICHUAN_KB_REPOSITORIES` 清单自动升级（无 carriers 声明时
  按旧语义推导：全部 kb_entry push，primary 升级 authority 声明）。
- 判据：载体×模式×冲突矩阵参数化测试全绿；旧清单兼容测试；84 基线不回退。

### WP3 飞书协作通道（~5h）✅ 2026-11-26
- `baichuan/carriers/feishu_bitable.py`：经 `bridge` 的 McpRouterClient 调
  resolve_route / list_records / append_record / update_record——注册
  table_record 载体；
- `baichuan/carriers/feishu_queue.py`：message 载体（get_pending_messages →
  处理 → update_message_status 状态机）；feedback 新增
  `channel: "router_queue"`，云文档文件夹通道保留为 fallback；
- 身份透传 principal，router ACL/审计生效；失败关闭（router 不可达即报错，
  不降级裸写）；
- 判据：mock router 通道测试 + golden 回归；真机联调列为可选（凭据注入）。

### WP4 多用户进度协同（~5h）✅ 2026-11-26
- 团队配置 `team.yaml`：users（PI/成员/外部协作者，模板用占位符，真实名单
  走运行工作区）；每用户 router access key 的注入文档与示例（多用户 ACL 隔离）；
- message 载体新增 `assigned_to`/`claimed_by` 字段语义；kb-feedback 查询工具；
- 队列竞争：同消息两用户认领 → 仅一成功（原子 processing 语义，契约已有）；
- 判据：竞争/字段/注入失败关闭测试全绿。

### WP5 对等节点同步（~5h，v2 重做）✅ 2026-11-26
- 节点身份：`node_id`（`team.yaml` hosts 段：节点名 + 可达仓库集合，不写
  文件系统路径共享假设）；节点间**只经仓库交换载体**，不直连；
- ledger_state 载体驱动落地：台账/sync-state 作为载体经 git/host 仓库推拉；
  节点启动时 pull 全部声明仓库的 ledger_state + kb_entry 增量；
- 冲突即报告（含"两台节点同时自指 authority"的检测）；无自动选主；
- host 驱动：目录交换（file:// 或本地挂载），支持全载体，作为"真实主机
  为 Hub"形态；
- 判据：双目录模拟两节点（经 git 仓与 host 目录）的对等同步/离线回线冲突
  报告参数化测试。

### WP6 泛化团队配置（~3h）✅ 2026-11-26
- `team.yaml` schema：purpose（research/engineering/writing/open）、
  repositories 矩阵（平台类型 + carriers 声明 + authority）、users、hosts、
  policy（冲突裁决偏好、审计级别）；
- 加载器 + 校验器（模板禁真实凭据/ID）；三份模板：研究团队（当前）、工程
  团队、写作团队；README「团队配置」章。
- 判据：schema 校验 + 三模板可加载测试。

### WP7 客户端、文档与验收（~2h）✅ 2026-11-26
- mcp-config-examples 补 router 串联示例；SECURITY.md 权限矩阵与失败关闭
  条款；README 愿景段更新（分布式多团队）；
- e2e 验收：研究团队配置 dry-run 走通 载体同步 → 队列 → 反馈 闭环；真机
  凭据可用则升级实跑，否则记录边界。
- 判据：e2e + 文档齐全。

## 5. 断点续作契约（quota 恢复仪式）

1. **进度只落三处**：git log、本 SPEC 的 WP 勾选（每完成一个 WP 更新
   `SPECS/distributed-sync.md` 打勾并提交）、测试结果。恢复进度不依赖会话记忆。
2. **WP 内再切小步**：红→绿→提交；任何 WP 不得处于"测试绿但未提交"状态
   结束一轮；中间状态可丢弃重来。
3. **恢复仪式**（每次配额恢复后按序）：
   a. `git log --oneline -15` + `git status` 定位最后完成的 WP/小步；
   b. 确认 `HEAD` 已推送；未推送先推送；
   c. 三目录分别跑测试（根 84 基线、router 34、bridge 21 + WP 新增）确认绿；
   d. 从 SPEC 找第一个未勾选 WP 继续。
4. **推送失败**：保留本地提交并重试至成功，再进下一小步。
5. **环境重建**：`/tmp/router-test-deps` 易失，恢复时检测缺失则重建：
   `python3 -m pip install --target=/tmp/router-test-deps "lark-oapi>=1.7.3"`。

## 6. 验证策略

- pytest 三目录独立跑（防 conftest 互蔽）；契约漂移测试 + bridge 一致性持续守护；
- `scripts/secret_scan.py` 0 命中为推送前置；
- 飞书真机联调依赖用户注入凭据；不可用时 mock + dry-run 并在 README 标注边界。

## 7. 安全边界（继承并扩展）

- 凭据零落盘；URL 禁内嵌凭据；返回体不含真实 ID（`h_` 句柄）；
- 越权与"资源不存在"不可区分（ACCESS_DENIED）；
- 团队模板不含真实名单/凭据；外部协作者仅经 router key 接触
  table_record/message 载体，不接触节点文件系统与 kb_entry；
- 失败关闭条款进入 SECURITY.md。

## 8. 风险与开放问题

| 风险 | 处置 |
|---|---|
| 三向合并 base 记录在多节点间漂移 | ledger_state 载体随 git/host 仓走，base 以仓库记录为准；漂移检测为冲突 |
| router 冻结代码与新版 mcp SDK 漂移 | golden 基线 + 一致性测试守护，SDK 升级全量回归 |
| 无中心下"谁删了条目"语义变弱 | v1 只做新增/修改同步，删除走 conflicts 报告，不做传播删除 |
| 飞书 API 限频 | 驱动层批次节流（继承 router 契约节流语义） |
| asset 载体被催促 | v1 仅注册占位，传输实现留 v2，README 写明 |

## 9. Goal 模式启动条款

- **完成标准**：WP0–WP7 全部勾选、三组测试全绿、SPEC 与代码同步提交、
  `HEAD == origin/main`。
- **停止规则**：全部 WP 完成即停；真机凭据依赖项完成 mock/dry-run 版本并
  记录验证边界后视为完成（真机移交用户）。
- **边界**：不删 `external/`；不改 router 既有 9 工具契约；不做自动合并/
  网状直连/传播删除；不动 `.gitignore` 确立的隔离边界。
