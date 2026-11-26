# 架构

> 对应规格：《Feishu Project Router MCP Server（v2）SPEC》§3/§5/§6/§8 + 《SPEC v2.1 增补》§2/§5。
>
> 完整规格与开发日志属内部资料，保存在本地 `dev-docs/`，**不随本仓库分发**。

## 1. 组件

```
              ┌──────────── 异构 Agent (Claude/Codex/自研) ────────────┐
              │  stdio: --access-key     HTTP: Authorization: Bearer   │
              └───────────────────────┬────────────────────────────────┘
                                      │ MCP
              ┌───────────────────────▼────────────────────────────────┐
              │ tools.py：9 个工具 + 身份解析（request header/clientInfo）│
              └───────────────────────┬────────────────────────────────┘
                                      │ 携带 principal(key_id, tenant_id)
              ┌───────────────────────▼────────────────────────────────┐
              │ acl.py：闸门 身份→租户→项目→能力→角色→字段                │
              └───────┬─────────────────────────────┬──────────────────┘
                      │ 命中                         │ 越权
       ┌──────────────▼──────────────┐   ┌──────────▼──────────┐
       │ service.py                  │   │ ACCESS_DENIED + 审计  │
       │ 6 旧工具(加 ACL) + 3 受控读写 │   └─────────────────────┘
       └──────┬───────────────┬──────┘
              │               │
   ┌──────────▼──────┐  ┌─────▼──────────────────────────────┐
   │ registry.py     │  │ rest.py：受控读写（仅 L2 数据层）     │
   │ anchors.py      │  │ → 飞书多维表格（语义表）              │
   └──────────────────┘  └────────────────────────────────────┘
              │
   ┌──────────▼──────────────────────────────────────────────────────┐
   │ db.py（SQLite WAL）：project_registry / chat_binding /           │
   │   inbound_queue / sync_meta / tenant / access_policy / write_audit│
   └─────────────────────────────────────────────────────────────────┘
              │ 长连接（守护线程，lark-oapi 仅同步实现）
   ┌──────────▼───────────────┐        ┌────────────────────────────┐
   │ 飞书 WebSocket           │        │ 飞书「项目注册表」多维表格    │
   │ im.message.receive_v1    │        │ （每 300s 全量同步，单向只读）  │
   └──────────────────────────┘        └────────────────────────────┘
```

## 2. 模块职责

| 模块 | 职责 | 边界 |
|---|---|---|
| `config.py` | 15 个启动参数、依赖版本闸门 | 不含业务逻辑 |
| `acl.py` | 身份解析、policy 装载、闸门、字段白名单 | **不**碰业务与飞书 |
| `handles.py` | 不透明 `ref` 句柄的生成与解析 | 单向哈希，不可逆推 |
| `anchors.py` | 锚点校验（空间/表格/表可访问性），TTL 缓存 | 失败不入缓存 |
| `registry.py` | 注册表全量同步、坏记录跳过、消失即 archived | 注册表只读，不提供 CRUD |
| `queue.py` | 入站队列：LRU + UNIQUE 双去重、原子领取 | 不重试、不死信 |
| `events.py` | 飞书长连接、回调纪律、指数退避、优雅退出 | 回调内零外部 API、零 ACL 判定 |
| `rest.py` | 飞书 REST 客户端 | 事件回调路径不调用 |
| `service.py` | 9 个工具的业务实现、审计落库 | 返回体扁平，不抛未捕获异常 |
| `tools.py` | MCP 工具定义、身份注入 | 用 `asyncio.to_thread` 卸载阻塞 I/O |
| `server.py` | 生命周期、装配、定时同步、信号处理 | — |

## 3. 并发模型

- **单进程、多协程**（asyncio）。工具函数是 `async`，业务层是同步实现（SQLite + httpx），
  通过 `asyncio.to_thread` 卸载，避免飞书 API 往返卡住同进程的其他请求。
- **事件回调**（`events.py`）：

  ```
  事件到达 → 内存 LRU 去重 → 写入 SQLite 队列 → 立即返回 ACK
  ```

  预算 3 秒（飞书侧），回调体控制在 500ms 内；**回调内零外部 API、零 ACL 判定**。

- **群 mention 判定需要 bot `open_id`**：解析不出来时该条群消息报错并被拒绝（失败关闭），
  不退化成「任何 @ 都算」；私聊与 `--group-policy open` 不受影响。详见[权限模型](PERMISSION_MODEL.md) §5.1。
- **长连接**：lark-oapi 的 ws 客户端只有同步实现，因此跑在守护线程里；
  其余调度（注册表定时同步、绑定回填）都在主进程的 asyncio 事件循环中。
- **重连**：指数退避 1s → 60s，连上后重置。SIGTERM / SIGINT 优雅退出。

## 4. 消息去重与状态机

两道路去重：

1. 内存 LRU（容量 4096），挡住高频重推；
2. SQLite `message_id` UNIQUE 约束，进程重启后依然有效。

状态机：

```
pending ──get_pending_messages──> processing ──update_message_status──> done
                                        │
                                        └──update_message_status──> failed（retry_count + 1）
```

- `get_pending_messages` 用 `UPDATE ... WHERE id IN (...) AND status='pending'` 依赖行级原子性；
- `processing` 状态在进程重启后**不回退**为 `pending`（刻意设计：避免重复消费）；
- `failed` 保留在队列里但**不自动重试**，是否重拉由 Agent 决定。

## 5. 注册表同步

| 时机 | 行为 |
|---|---|
| 启动时 | 立即全量同步一次 |
| 定时 | 每 `--registry-sync-interval`（默认 300s） |
| 锚点校验失败 | 即时触发一次同步，然后重试一次校验 |

- 分页 500 条/页；
- 单条记录解析失败 → 跳过该条并 WARNING，不中断整批；
- 飞书侧已删除但本地仍 active → `status` 置 `archived`（**不删除**，保留历史追溯）；
- 同步失败 → 继续用本地缓存并 WARNING；缓存为空时返回 `REGISTRY_UNAVAILABLE`。

## 6. 数据模型

v2.0 的四张表 DDL **保持原样**：

```sql
project_registry / chat_binding / inbound_queue / sync_meta
```

v2.1 增补三张：

```sql
tenant          -- 租户骨架（v1.0 单租户 default）
access_policy   -- ACL 策略，key 只存 sha256
write_audit     -- 数据层读写审计（只记元数据）
```

## 7. 受控写入纪律

- **单表串行**：同一时刻只写一张表；
- **每批 ≤ 200 条**；
- **批间 0.5–1s**（默认取下限 0.5s）；
- **写前二次校验**：项目在 ACL 白名单内 ∧ 角色在 `write_roles` 内 ∧ 角色在注册表中已登记；
- **字段白名单**：不在白名单的字段直接剔除，返回体 `fields_dropped` 只列**字段名**；
- 每次写落 `write_audit` 一行 + 一条 `write_audit` 结构化日志。

## 8. 错误码（8 个）

```
PROJECT_NOT_FOUND / PROJECT_ARCHIVED / BINDING_CONFLICT / INVALID_STATUS
ANCHOR_VALIDATION_FAILED / REGISTRY_UNAVAILABLE / DB_ERROR / ACCESS_DENIED
```

上游飞书报错统一映射：命中"记录不存在"语义 → `INVALID_STATUS`；其余 → `ANCHOR_VALIDATION_FAILED`。
本地异常 → `DB_ERROR`。

## 9. 扩展点

| 想加什么 | 改哪里 |
|---|---|
| 新的语义角色 | `models.ROLE_TABLE_FIELDS` + `models.TABLE_ROLES`（需同步 SPEC 增补） |
| 新的启动参数 | `config.py`（需同步 SPEC 增补） |
| 新的认证方式 | `acl.py` 的 `AccessController.resolve()` |
| 新的下游写入目标 | `service.py` + `rest.py`（需同步 SPEC 增补） |

**改动 SPEC 未列出的工具、表或配置项之前，先写进 SPEC 增补。**
