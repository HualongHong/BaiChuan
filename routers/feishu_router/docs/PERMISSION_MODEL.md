# 权限模型与威胁边界

> 对应规格：《Feishu Project Router MCP Server（v2）SPEC》§4/§7 + 《SPEC v2.1 增补》§1/§4。

## 1. 要解决的问题

同一个飞书自建应用（bot）同时服务多个项目时，**不同项目的调用方不应该看到或改动对方的数据**。

在 v2.0 里这条命题**不成立**：`resolve_route` 把 `base_app_token` 与三张 `table_id` 直接交给调用方，
拿到这些标识之后，调用方可以完全绕开 Router，直接用飞书 API 读写该项目的多维表格。
ACL 只能拦住"调 Router 的那一次调用"，拦不住"拿到 token 之后的一切"。

v2.1 的解法是：**数据层的真实标识永不离开 Router**。

## 2. 两层模型

| 层 | 内容 | 资源标识是否外泄 | 隔离手段 |
|---|---|---|---|
| **L1 协作层** | 知识空间、群、任务、日历 | `space_id` / `chat_id` **仍然返回** | 飞书原生成员权限 |
| **L2 数据层** | 项目多维表格的三张语义表 | **不返回** `base_app_token` / `table_id` | v2.1：句柄化 + ACL + 审计 |

L2 的访问路径只有一条：`list_records` / `append_record` / `update_record` 三个受控工具。
调用方拿到的是不透明句柄 `ref`（`sha256(app_token|table_id|project_id)` 前 12 位），
不是可用于直接访问飞书的标识。

## 3. 身份来源与信任级别

| 顺序 | 传输 | 取值方式 | 信任级别 |
|---|---|---|---|
| 1 | HTTP | 每请求头 `Authorization: Bearer <access_key>` | **强**：每次请求独立鉴权，支持多客户端并发 |
| 2 | stdio | `--access-key` / `FEISHU_ROUTER_ACCESS_KEY` | 中：会话级，适合单客户端 |
| 3 | 兜底 | MCP `clientInfo.name` 映射到 `access_policy.key_id` | **弱**：客户端自报，不是认证 |

**规则**：

- 优先级 1 一旦出现（哪怕 key 错误），**不再向下回退**，直接判越权；
- 优先级 3 仅适用于"单用户、可信本机"场景。任何多用户部署必须用优先级 1 或 2；
- access key **只以 sha256 形式入库**，明文不落盘、不进日志、不进仓库。

## 4. 校验顺序

```
身份 → 租户 → 项目白名单 → 能力（read/write）→ 表角色 → 字段白名单
```

任何一步不过，统一返回 `ACCESS_DENIED`。

## 5. 开闭模型

| 条件 | 模式 | 行为 |
|---|---|---|
| `access_policy` 表为空且未配置会话 key | 开放模式 | 不做身份判定，全部项目与角色可见（等同 v2.0，便于试用） |
| 存在任一 policy，或配置了会话级 access key | 受限模式 | 每次调用都必须解析出合法 principal，否则 `ACCESS_DENIED` |

受限模式**失败关闭**：解析不出身份就拒绝，不会悄悄退回开放模式。

### 5.1 事件入口同样失败关闭

`--group-policy mention`（默认）下，群消息要判定「是否 @ 了本 bot」，
必须先拿到机器人的 `open_id`（`GET /open-apis/bot/v3/info`）。

**取不到就报错，不做降级**：不会退化成「群里有 @ 就算 @ 机器人」——
那会把整群闲聊全部灌进队列。解析失败时：

| 时机 | 行为 |
|---|---|
| 启动解析 | 记 `bot_identity_missing_open_id` / `bot_info_unavailable` 两条 **ERROR** 日志 |
| 消息到达 | 记 `bot_identity_unavailable` **ERROR** 日志，该条群消息**不入队** |

私聊（p2p）与 `--group-policy open` 不需要判定 @ 对象，不受影响。

## 6. 不泄露原则

无权访问时统一返回 `ACCESS_DENIED`：

- 项目不在白名单 → `ACCESS_DENIED`
- 项目根本不存在（受限模式下）→ `ACCESS_DENIED`
- 只读身份调用写工具 → `ACCESS_DENIED`
- 角色不在能力集 → `ACCESS_DENIED`

**不得**通过错误码差异让调用方探测"某个 project_id 是否存在"。

## 7. 审计

每次数据层访问都落一行 `write_audit`（表名沿用 SPEC 增补 DDL，实际记录**读写**元数据）：

| 字段 | 含义 |
|---|---|
| `key_id` / `tenant_id` | 调用方身份 |
| `project_id` / `table_role` | 目标 |
| `action` | `append` / `update` / `read` |
| `record_id` | 目标记录 |
| `result` | `ok` / `denied` / `error` |
| `error_code` | 失败时的错误码 |
| `duration_ms` | 耗时 |

**只记元数据，不记字段值、不记消息正文。** 被拒绝的请求同样落审计。

## 8. 威胁边界：这套模型**不**防什么

必须对使用者讲清楚：

1. **不防持有 app secret 的人。** 拿到 `FEISHU_APP_SECRET` 就能直接以应用身份访问全部项目数据，
   ACL 完全失效。app secret 只能存在受控环境里。
2. **不防拿到 access key 的人。** access key 就是调用方的身份凭据，等价于一把钥匙。
   用环境变量传递、限制端口暴露范围。
3. **L1 协作层不隔离。** `space_id` / `chat_id` 仍然返回给被授权的调用方。
   知识空间的强隔离依赖飞书原生的空间成员权限；v2.1 **不做**用户级 OAuth。
4. **不防飞书应用本身的权限过大。** 应用在多维表格上的权限越大，Router 之外的可写面就越大。
   请只给应用开通必需的最小权限。
5. **不做字段级内容校验。** 只做字段**名**白名单，不校验取值合法性。
6. **不做写入回滚与补偿事务。** 写失败可能产生部分成功。

## 9. 部署建议

| 场景 | 建议 |
|---|---|
| 单人本机试用 | 开放模式（不配 policy）即可 |
| 团队内多 Agent | HTTP 传输 + 每个 Agent 一个 access key + policy 文件 |
| 跨团队共享同一 Router | 一个 key 对应一个团队，`projects` 精确到项目 |
| 对外暴露 | 放在反向代理后，TLS 终止，access key 走环境变量注入，**不要**走命令行参数 |

`--read-only` 可以在任何时候一键关掉全部写工具，作为临时止血开关。

## 10. 相关文件

- 架构：[`docs/ARCHITECTURE.md`](ARCHITECTURE.md)
- 策略示例：[`examples/access_policy.example.json`](../examples/access_policy.example.json)

> 完整规格与开发日志属内部资料，保存在本地 `dev-docs/`，**不随本仓库分发**。
