# 迁移路线图：从 feishu_router 到插件

> 终局：**插件完全接管飞书对接，feishu_router 被彻底删除。**
> 本文件是这条路上的施工顺序与验收清单。

## 阶段 0 · 预留接口（**已完成**）

| 产出 | 状态 |
|---|---|
| 契约冻结（9 工具 / 8 错误码 / 身份 / 事件 / 15 配置项） | 已冻结 |
| golden 基线（22 条，真机生成，8 错误码全覆盖） | 已生成 |
| 六个接缝 Protocol | 已定义 |
| MCP 客户端适配器 | 已实现，21 项测试通过 |
| 一致性测试（router 行为 vs 冻结基线） | 已通过 |

**这一阶段的产出不依赖插件存在**，可以现在就放着。

## 阶段 1 · 插件当 MCP 客户端（router 不动）

插件以 MCP 客户端身份连上**仍在独立运行**的 router，所有飞书能力从 router 借。

- 用 feishu_bridge.client.McpRouterClient；
- 身份：stdio 走 FEISHU_ROUTER_ACCESS_KEY，http 走 Authorization: Bearer；
- 插件自己的工具层可以先做薄壳，只转调 router 的九个工具；
- **router 侧零改动**，契约就是现成的。

验收：

- 插件的九个工具与 contract/tools.v2.1.json 逐条对得上；
- 插件侧用 contract/cases/golden.v2.1.json 做回归；
- 凭据只走环境变量 / 凭据管理器。

## 阶段 2 · 逐层接管

按下面的顺序换，每换一层跑一次一致性测试：

| 顺序 | 接缝 | 接管内容 | 验收方式 |
|---|---|---|---|
| 2.1 | IdentityProvider | 身份从「MCP 上下文」改成「插件宿主会话 → key_id」 | 越权仍返回 ACCESS_DENIED |
| 2.2 | EventSource / EventSink | 飞书长连接、@ 判定、失败关闭、去重、入队 | 群 @ 判定与失败关闭行为与契约一致 |
| 2.3 | DataPlane | 受控读写、字段白名单、批次节流、写审计 | golden 基线里的读写用例全过 |
| 2.4 | RouterBackend | 门面由插件自己实现 | 9 个方法的返回体与契约逐字段一致 |

> 实现参考：剥离包里的 tools/feishu_router/feishu_router/ 完整源码。
> **不要从记忆里重写**——契约里的每个细节都对应那里的一行代码。

## 阶段 3 · 删除 feishu_router 前的检查清单

全部打勾才可以删：

- [ ] 插件已接管**全部**六个接缝，没有一个还在回落到 router；
- [ ] contract/cases/golden.v2.1.json 在**插件实现**上跑通（不是 router）；
- [ ] 插件的九个工具与 contract/tools.v2.1.json 一致（用 assert_tool_set 守）；
- [ ] 身份解析失败、bot 身份取不到、越权——三种失败路径都验证过是**拒绝**而非放行；
- [ ] 事件去重与队列状态机验证过：pending → processing → done/failed，failed 不自动重试；
- [ ] 字段白名单验证过：不在白名单的字段被剔除，fields_dropped 只列字段名；
- [ ] 写审计仍然落库（只记元数据，不记字段值）；
- [ ] 剥离包里的 router 源码已归档（.git 历史完整），需要回查时能拿到；
- [ ] 飞书侧：应用「课题组 · 项目协作」权限、长连接订阅、可用范围**保持不变**；
- [ ] 凭据已在新环境重新注入（Windows 凭据管理器 / 插件自己的密钥存储）；
- [ ] feishu_bridge 目录已随插件仓一起带走（契约与接缝不能丢）；
- [ ] 删完之后，工作区里不再有任何地方 import feishu_router。

## 回滚

任何一步不满意，**把 router 重新拉起来即可**：契约没变、插件的客户端适配器没变，
只是把 MCP 连接指回 router。这是阶段划分的用意——每一步都可逆。

## 已知风险

| 风险 | 处置 |
|---|---|
| 插件侧重写时漏掉某条错误语义 | 用 golden 基线做回归，22 条用例覆盖 8 个错误码 |
| bot 身份取不到时降级放行 | 契约明确「失败关闭」，插件侧不得放宽 |
| 契约与实现漂移 | 跑 scripts/dump_tools.py + scripts/dump_golden.py，diff 非空即红 |
| 凭据随代码走 | 契约里只有字段名；真实凭据只走环境变量 / 凭据管理器 |
| router 被删后想回查实现 | 剥离包保留完整源码与 .git |
