# 已知限制（加固审计后的显式记录）

2026-11-26 两轮完整审计（安全边界 / 输入校验 / 错误处理 / 临时文件与并发 /
文档漂移 / 测试缺口 / 效率）+ 2026-11-27/28 真实租户实机联调（wiki/云文档/
多维表格/群聊全链路打通，期间修复 7 处实机缺陷）后，以下限制为**有意设计
或显式搁置**，非缺陷。中高价值问题已清零；新发现问题请先对照本清单。

## 设计性限制（不修）

1. **飞书知识库导出为 push-only**：脱敏行格式不可逆，双向权威由
   git/host 载体承担（README/SECURITY 已写明）。
2. **删除不传播**：任一侧条目消失在三向比较中判 conflict，由人工裁决，
   永不静默删除另一侧内容。
3. **router 队列 dry_run 不预览内容**：契约为原子认领（pending→processing），
   无回退路径，预览会把消息卡在 processing。检测与消费必须同一调用路径
   （2026-11-28 群聊实机踩坑确认）。
4. **创建知识空间需人工**：飞书建空间 API 仅支持 user_access_token，
   应用身份无法创建；测试/正式空间均由人在客户端创建后把应用加为成员
   （见 docs/live-credentials.md）。多维表格则可应用身份 API 代建。
5. **错误回显经 redact_sensitive 脱敏**：个别非秘密但形似密钥的字符串
   可能被误遮，换取"秘密绝不外泄"的确定性。
6. **脱敏边界**：脱敏只施加于 outward 消费侧（飞书/ima/outbox/obsidian
    vault/bitable 字段）；git/host 同步镜像必须无损往返（canonical 保真），
   其远端仓库按受信基础设施对待，不做内容脱敏。

## 低优先级遗留（已知，暂接受）

7. **sync-state 无跨进程文件锁**：原子写（tmp+os.replace）已消除半截
   文件；两个 sync 进程完全并发时仍是 last-write-wins。维护节奏为单人
   串行，风险接受；如需并行消费再引入 flock。
8. **飞书远端人工修改检测不在 v1**：feishu 定位为消费端，远端被人工
   改动后首次同步按"本地 vs base"单向判定处理。
9. **git http(s) 载体每次同步一次浅克隆**：批量接口已把 N 条一次克隆
   落地；跨多次的克隆缓存（持久 worktree 池）收益低风险高，不做。
10. **BridgePort stdio 逐调用拉起 router 子进程**：单次 spawn 实测 4-5s
    （解释器+依赖导入+auth+首轮注册表同步），引擎级 bitable 往返（数次
    调用）约 90s。低频维护场景可接受；生产高频请用 http 长驻模式——
    `FEISHU_ROUTER_ENDPOINT` 指向常驻 router 服务（--transport http），
    注册表同步与 token 缓存均在进程内摊销。

## 待用户回来后推进（非代码问题）

11. **仓库转公开**：用户确认提交材料后再把 MIT 仓库转 public。
12. **lab-feishu 项目融合**：external/lab-feishu/ 为私有参考材料，
    吸收方案搁置中。
13. **router 生产部署形态**：当前 router 以开发/联调形态运行；正式接入
    需决定常驻方式（systemd/supervisor/容器）与 access_policy 的真实
    密钥分发流程（每用户一 key，sha256 入库）。

## SPEC v2.2 融合改造相关（2026-11-29）

11. **直连 FeishuClient 已删除**：baichuan 包不再出现 app 凭据；唯一例外是
    `scripts/feishu_admin.py`（运维引导专用，不进运行时 import，凭据仍走
    stdin 注入）。飞书 I/O 一律经 feishu_router + `RouterClient`。
12. **feedback 存储位置迁移**：feedback 文档从独立 feedback 空间迁到项目
    wiki 空间内 `feedback（百川）` 父节点下（SPEC v2.2 §4.6）；旧空间的
    历史 feedback 需人工迁移或在飞书侧归档。`feishu.feedback_space_id`
    配置项降级为遗留提示，不再被读取。
13. **router 侧需给调用方密钥补 wiki 角色**：access_policy 的
    read_roles/write_roles 需含 `"wiki"` 虚拟角色，否则 v2.2 的
    wiki/docx 工具一律 ACCESS_DENIED（默认拒绝）。
14. **待用户授权（飞书开放平台侧）**：应用需新增 scope `wiki:node:update`
    （或更大的 `wiki:wiki`）并发布新版本，`wiki_update_node_title` 才能
    过权限闸门（2026-11-29 实机确认；建节点/读写正文不需要）。端点形状已
    实机修正为 `POST .../nodes/{token}/update_title`（旧 PUT 路径 404）。
15. **client_factory 语义变更**：按仓库工厂（入参 repository），零参工厂
    已废弃；外部集成若注入过该钩子需同步调整。
