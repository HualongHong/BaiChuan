---
name: kb-steward
description: 百川（Baichuan）知识库治理技能（治理/服务端）。维护周期：维护时从飞书 feedback 专用文件夹拉取反馈 → 程序自动甄别入 candidates/ → 四扫描器治理 knowledge/（字面去重/冲突检测/过期降级/待确认清单）→ 人类确认后候选入库 → 导出正式飞书知识库与 ima 包。所有新知识的唯一入口是 feedback-inbox/；绝不自动合并冲突；dry_run 默认先行，自动动作前自动打 pre-steward-* tag。
---

# kb-steward（知识库治理）

## 定位与铁律

- 所有新知识的**唯一入口**是 `feedback-inbox/`。候选 `candidates/` → 知识库 `knowledge/<domain>/` 的**唯一门控是人类确认**（`steward_inbox_resolve(promote)`）。不直接把任何经验写入活跃知识库。
- **绝不自动合并冲突**：冲突与语义近似一律进 `review-queue/` 等人工裁决。
- `dry_run: true` 是默认行为：先看"会发生什么"，确认后再 `dry_run: false` 执行。
- 执行任何自动动作（去重归档、过期降级、甄别写入）**之前**自动打 Git tag `pre-steward-<ts>`，事后可 `git diff <tag>` 追溯/回退。
- feedback 只推送到可配置的飞书 feedback 专用文件夹（即时推），**仅在维护时**拉回本地；feedback 不入 git 远端、不进 ima。
- 所有知识、候选、反馈、归档、报告和同步状态写入 `BAICHUAN_RUNTIME_DIR` 指定的本机工作区；运行目录不属于技能套件提交。

## 维护周期四步

1. **拉取**：`steward_run(scope="triage")` 首先把飞书 feedback 文件夹中外部成员的新提交拉回 `feedback-inbox/`（未配置 `feishu.feedback_space_id` 则明确提示并跳过）。
2. **甄别**：程序自动把 feedback 转为候选——`missing` → 新候选草稿；`incorrect/outdated/conflict` → 挂接 `target_entry` 的修订候选（frontmatter 标 `supersedes`）；`ambiguity` → 直接进 `review-queue/`。
3. **扫描**：`duplicates`（字面去重，按 `dedup_scope` 限定范围，保留最早，其余归档 `archive/duplicates/`）；`conflicts`（同域显式失效信号或非字面高相似 ≥ `conflict_similarity_threshold`，进 review-queue）；`stale`（引用漂移或超过 `stale_threshold_days`，仅降级不删除）；`candidates`（待确认清单，命中双信号阈值者标 `recommended`）。
4. **确认/裁决**：`steward_inbox()` 查看；`steward_inbox_resolve()` 执行。

## 工具

| 工具 | 用途 |
|---|---|
| `steward_run(scope, dry_run)` | 维护周期；scope = full/triage/duplicates/conflicts/stale/candidates |
| `steward_report(run_id, format)` | 读取报告（text/json），空 run_id = 最近一次 |
| `steward_status()` | 待甄别反馈数、待确认候选数、待裁决项数、最近运行、当前策略 |
| `steward_policy(action, updates_json)` | get/set 治理策略（覆盖层 `.steward/policy.yaml`，不动 kb-config.yaml 原件） |
| `steward_inbox()` | 列出待裁决项与待确认候选 |
| `steward_inbox_resolve(item_id, action, note, merged_content)` | 裁决与确认，见下表 |
| `verify_entry(entry_id)` | stale 条目人工核验恢复 active |
| `entry_lineage(entry_id)` | 条目前世今生（只读溯源链：条目元信息 → 来源 feedback → ledger 事件 → git 轨迹） |
| `kb_import(source, path, subdir, dry_run)` | 导入 Obsidian 既有笔记到 feedback-inbox，跳过配置与同步目录 |
| `kb_export(target, direction, dry_run)` | feishu-feedback、feishu、ima、obsidian、repositories（一个主库与多个同步库）、all |

### steward_inbox_resolve 动作语义

| action | 作用对象 | 效果 |
|---|---|---|
| `promote` | 候选（item_id = 候选相对路径） | **人类确认**：移入 `knowledge/<domain>/`，lifecycle=active |
| `suppress` | 候选 | 否决，移入 `archive/duplicates/` |
| `defer` | 两者 | 标记 deferred，暂不处理 |
| `merge` | review 项 | 需 `merged_content` 全文：写入主条目并归档其余（ambiguity 项则生成合并候选） |
| `mark_outdated` | review 项 | 把 entries[1] 置为 stale |

## 条目 Frontmatter Schema（kb-v1，与 baichuan/schema.py 校验器逐字一致）

```yaml
---
id: "kb_<12hex>"              # 稳定标识，创建脚本生成，不手写
convention: "kb-v1"           # Schema 版本，校验器要求精确匹配
title: "一句话标题"
type: "pitfall | discipline | domain-knowledge | de-ai"
domain: "writing/pitfalls"    # 物理目录路径，须已在 kb-config.yaml 声明
tags: ["latex", "citation"]   # 至少 1 个
created: "2026-11-13"
updated: "2026-11-13"
lifecycle: "candidate | active | stale | archived"
quality: 7                    # 0-10 整数
source: "manual | feedback | import"
---
```

- `id` 与 `convention` 硬性必填；允许额外字段（如 `supersedes`、`feedback_ref`）。
- **不包含任何单位归属字段**；如需声明归属，写仓库根 README，可选、不校验、不进入条目。
- 校验命令：`python -m baichuan.validate [路径]`。

## 多库合并与分发

- **入口**：`baichuan/importers/`（git 本地路径或 URL、飞书/ima 导出文件投递 connectors/*/inbox/）把存量**知识**转为 `missing` 型 feedback 记录入 `feedback-inbox/`，随后完全走同一流水线（保证单入口）。
- **出口**：`kb_export(target=feishu)` 把 `knowledge/` 推送正式飞书知识库空间（按 domain 建节点，按 `updated` 增量更新，stale/archived 标题加【已下线】）；`kb_export(target=ima)` 生成 ima outbox 导入包；`kb_export(target=obsidian)` 同步本地 Vault 的专属目录。均供 TRAE / WorkBuddy / DSH 等客户端消费。
- 飞书鉴权（SPEC v2.2）：app 凭据只存在于 feishu_router 进程；本进程只持 `FEISHU_ROUTER_ACCESS_KEY`。清单为飞书仓库配 `project_id`，空间由 router 路由解析（见 `.env.example` 与 `docs/live-credentials.md`）。
