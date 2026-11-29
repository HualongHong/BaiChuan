# connectors：多库合并与分发操作手册

本目录承载百川（Baichuan）与 Git / 飞书 / ima 三源之间的**导入投递**与**导出产出**。实际 inbox/outbox 位于 `BAICHUAN_RUNTIME_DIR` 指定的本机工作区，不属于技能套件提交。

## 边界（先读）

- **feedback 只走飞书 feedback 专用文件夹**：`submit_feedback` 即时推送；维护时 `steward_run(scope="triage")` 或 `kb_export(target="feishu-feedback", direction="pull")` 拉回。feedback 不入 git 远端、不进 ima。
- **入口（外部 → Git）**：所有存量知识先转为 feedback 记录进 `feedback-inbox/`，再经 triage → candidates → 人类确认 → `knowledge/`。不直写候选区/活跃库。
- **出口（Git → 外部）**：只导出 `knowledge/<domain>/`。

## 导入（存量知识并入）

| 来源 | 方式 | 命令/入口 |
|---|---|---|
| Git 仓库 | 本地路径或 https URL（自动浅克隆到临时目录） | `python3 -m baichuan.importers.git`（模块内 `import_git(root, source, subdir="", dry_run=True)`） |
| 飞书历史库 | 导出为 Markdown 后投递 `connectors/feishu/inbox/` | `baichuan.importers.feishu_import.import_feishu(root, dry_run=True)` |
| ima 历史库 | 导出为 Markdown 后投递 `connectors/ima/inbox/` | `baichuan.importers.ima_import.import_ima(root, dry_run=True)` |

- 幂等：导入记录的 `feedback_id` 由内容哈希确定性生成，重复导入自动跳过。
- 建议先 `dry_run=True` 预览，再 `dry_run=False` 写入。

## 导出（knowledge/ → 正式库）

| 目标 | 方式 | 入口 |
|---|---|---|
| 正式飞书知识库 | 按 domain 建 wiki 父节点；每条目一节点（Markdown 源文本）；按 `updated` 增量更新；stale/archived 标题加【已下线】 | `kb_export(target="feishu")` / `baichuan.exporters.feishu_kb.export_kb` |
| ima 知识库 | 生成 `connectors/ima/outbox/` 导入包（`manifest.json` + `RUNBOOK.md` + Markdown 目录树），人工/客户端批量导入 | `kb_export(target="ima")` / `baichuan.exporters.ima.export_ima` |
| 飞书 feedback 文件夹 | 推送本地反馈 / 维护时拉取外部提交 | `kb_export(target="feishu-feedback", direction="push"/"pull")` |
| 多仓库主库/同步库 | 按 `BAICHUAN_KB_REPOSITORIES` 同步多个飞书、ima、Git、Obsidian 目标，独立状态、失败隔离 | `kb_export(target="repositories", dry_run=true/false)` |
| Obsidian 本地 Vault | 同步专属目录或导入既有笔记，保护手工修改和其他文件 | `kb_export(target="obsidian")` / `kb_import(source="obsidian")` |

## 飞书联调备注

- 鉴权：`FEISHU_APP_ID` / `FEISHU_APP_SECRET` 环境变量 → `tenant_access_token`。
- 同步映射存 `.steward/sync-state.json`（feedback 的 pushed/pulled、kb 的 entry→node 映射、索引文档）。**该文件已 gitignore**，含租户内节点 token。
- 防循环：推送过的文档按 `feedback_id` 记录，拉回过的文档按 `node_token` 记录；外部提交拉回后标 `sync_status=pulled`，推送自动跳过。
- 已实机确认（2026-11-27）：该租户 `wiki create node` 必须显式传 `node_type: "origin"`，隐式缺省报 `99992402`；`exporters/feishu_kb.py` 的导入任务 `point` 挂载结构仍以真实租户联调为准。客户端 transport 可整体注入（见 `tests/test_feishu.py` 的 fake transport 写法）。

## 回滚

- 治理动作（去重归档、过期降级、确认入库）执行前自动打 `pre-steward-<ts>` tag：`git diff pre-steward-<ts>..HEAD` 查看，`git revert`/手动恢复均可。
- 导出到飞书/ima 的内容如需撤回：飞书侧删除对应 wiki 节点即可（同步映射会重建）；ima 侧按 `manifest.json` 人工删除对应文档。
