---
name: kb-feedback
description: 百川（Baichuan）客户端反馈采集技能。引导代理识别知识库问题（missing/incorrect/outdated/conflict/ambiguity），生成结构化反馈提交到 feedback-inbox/（并即时推送到飞书 feedback 专用文件夹）。仅限采集，无权写候选区或活跃知识库。当知识库条目与实际任务不符、引用失效、问题未被覆盖、条目互相矛盾或表述含糊时使用。
---

# kb-feedback（客户端反馈采集）

## 职责边界

- **只写** `feedback-inbox/`（本地暂存，不入 git 远端）与 `.steward/ledger.jsonl`（使用遥测）。运行目录由 `BAICHUAN_RUNTIME_DIR` 指定，默认兼容使用套件根目录。
- **无权写** `candidates/` 与 `knowledge/`——所有新知识必须经 feedback 入口，由 `kb-steward` 甄别、人类确认后入库。
- feedback 的规范对外出口是可配置的**飞书 feedback 专用文件夹**：`submit_feedback` 写入后即推送；**只有在维护时**才由飞书拉回本地（由 `kb-steward` 的 `steward_run(scope=triage)` 触发）。
- feedback 不写入 ima，不入 git 远端。

## 何时提交反馈（引导代理的判断标准）

| issue_type | 触发场景 |
|---|---|
| `missing` | 反复遇到同一个未被知识库覆盖的问题 |
| `incorrect` | 条目内容与当前任务实际需求不符 |
| `outdated` | 条目引用的文件、函数或配置已不存在 |
| `conflict` | 条目之间内容矛盾 |
| `ambiguity` | 条目表述含糊、无法执行 |

## 工具

### `submit_feedback(issue_type, scenario, target_entry="", suggested_fix="", raw_context="", source_agent="")`

写入 `feedback-inbox/<timestamp>-<hash>.json`。记录结构（校验器同表严格检查必填项）：

```json
{
  "feedback_id": "fb_<12hex>",
  "submitted_at": "ISO 8601",
  "source_agent": "客户端标识（外部成员经飞书拉回时 feishu-external；导入器 importer-<源>）",
  "target_entry": "条目 id 或路径（若可识别）",
  "issue_type": "missing | incorrect | outdated | conflict | ambiguity",
  "scenario": "触发问题的具体任务上下文（1-3 句）",
  "suggested_fix": "期望的修正方向（可选）",
  "raw_context": "相关对话片段引用（可选，注意脱敏）",
  "sync_status": "local | pushed | pulled | failed"
}
```

- `feedback_id` 由脚本自动生成，**不要求人手动填写**。
- 推送飞书失败不阻断提交：记录标 `sync_status: failed`，之后由 `kb-steward` 的 `kb_export(target=feishu-feedback, direction=push)` 批量补推。

### `record_usage(entry_id, event)`

追加 `.steward/ledger.jsonl` 遥测：`recalled`（被检索引用）/ `retained`（引用后保留）/ `overridden`（引用后被纠正）。这是候选排序提示（recommended）的数据来源，不影响入库门控。

## 明确禁止

- 不要直接修改 `knowledge/`、`candidates/` 下的任何文件。
- 不要跳过 `submit_feedback` 自行在输出中"记下"问题。
- 不要在 `raw_context` 中放入未脱敏的密钥、个人信息或他人数据。
