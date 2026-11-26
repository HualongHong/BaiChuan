# feishu_bridge —— 飞书对接的预留接口层

> **一句话**：把「飞书项目路由」对外暴露的接口**冻结成契约**，并给出可替换的接缝，
> 让后续插件能把这段能力整个接过去，**接完之后 feishu_router 可以被彻底删掉**。

## 为什么它不在 feishu_router 仓里

既定方向（D-41）：本项目在更高层级融入另一个插件，**插件完成后 feishu_router 完全清除**。

如果接口定义住在 router 仓里，router 一删，接口定义跟着一起没了——插件就得从头反推
「原来的工具叫什么、返回长什么样、错误码有哪些」。所以本目录是**独立**的：

- **契约是纯数据**，不依赖任何实现，router 删掉也照样有效；
- **接缝是 Protocol**，插件按需替换其中任意一层；
- **客户端适配器**已经把「插件当 MCP 客户端」这条路写好，插件直接用。

router 的**实现源码不会丢**：剥离包「20261012_滤芯指示剂_剥离包_2026-11-26.zip」
里带了完整源码与 .git 历史，插件开发时需要参考实现从那里取。

## 三块内容

| 目录 | 内容 | 依赖 |
|---|---|---|
| contract/ | 9 个工具、8 个错误码、身份模型、事件语义、15 个配置项、22 条 golden 基线 | 纯 JSON |
| feishu_bridge/protocol.py | 六个接缝 Protocol：IdentityProvider / EventSource / EventSink / ToolExecutor / RouterBackend / DataPlane | 标准库 |
| feishu_bridge/client.py | MCP 客户端适配器：九个语义方法 → MCP 工具调用 | 标准库（用 MCP SDK 时才导入） |

### 契约文件

| 文件 | 冻结了什么 |
|---|---|
| contract/tools.v2.1.json | 9 个工具的名称、描述、入参 JSON Schema（**从活的 MCP server 内省生成**） |
| contract/errors.v2.1.json | 8 个错误码的含义与可重试性；成功 / 失败信封形状 |
| contract/identity.v2.1.json | Principal 字段、身份解析优先级、传输方式、闸门顺序、字段白名单规则 |
| contract/events.v2.1.json | 事件订阅、回调纪律、@ 判定、队列状态机、去重、限额、事件形状 |
| contract/config.v2.1.json | 15 个启动参数（含环境变量与默认值）、依赖版本闸门 |
| contract/cases/golden.v2.1.json | 22 条**真机**请求 / 响应基线，覆盖 8 个错误码全部 |
| contract/tools.generated.json | 工具契约的再生产物（scripts/dump_tools.py 生成），用来发现漂移 |

### 六个接缝

~~~text
                 ┌──────────── 插件（宿主）────────────┐
                 │  IdentityProvider  身份从哪来         │
                 │  EventSource/Sink  事件从哪来、到哪去   │
                 │  ToolExecutor      工具怎么执行         │
                 │  RouterBackend     插件看到的门面       │
                 │  DataPlane         受控读写             │
                 └──────────────────┬──────────────────┘
                                    │ 实现可替换
        ┌───────────────────────────┴───────────────────────────┐
        │  现在：MCP 客户端 → feishu_router（独立进程 / 服务）    │
        │  将来：插件内部直接实现这些接缝，router 删掉          │
        └───────────────────────────────────────────────────────┘
~~~

## 最小用法（插件当 MCP 客户端）

~~~python
from feishu_bridge.client import McpRouterClient

async with McpRouterClient.connect_stdio(
    "python", ["-m", "feishu_router", "--transport", "stdio"],
    env={"FEISHU_ROUTER_ACCESS_KEY": access_key},   # 凭据只走环境变量
) as client:
    env = await client.resolve_route("proj_001")
    if not env.ok:
        raise RuntimeError("%s: %s" % (env.error.code, env.error.message))
    data = env.raise_for_status()      # 失败会抛 RouterCallError
    ref = data["tables"]["metric_long"]["ref"]
~~~

HTTP 传输换成 McpRouterClient.connect_http(url, headers={"Authorization": "Bearer <key>"})。

## 跑测试

~~~powershell
# 契约与客户端测试（不依赖 router，任何地方都能跑）
python -m pytest -q tests/test_contract.py tests/test_client.py

# 一致性测试（需要 router 源码在 ROUTER_REPO，否则自动 skip）
$env:ROUTER_REPO='<仓库根>'
python -m pytest -q
~~~

当前状态：**21 passed**。

## 契约纪律

1. **契约冻结**：工具、错误码、配置项要增删必须有理由；要改先改 contract/*.json，
   再改实现，最后跑 scripts/dump_tools.py / scripts/dump_golden.py 重新冻结。
2. **不新造轮子**：插件侧要加能力，优先在接缝上扩展，不在 router 里加第 10 个工具。
3. **凭据零落盘**：access key 与 App Secret 只走环境变量 / 凭据管理器，
   契约文件里只有**字段名**没有值。
4. **失败关闭**：身份解析不到、bot 身份取不到，越权一律拒绝，不降级放行。
5. **router 删掉后**：本目录与 contract/ 必须仍然独立可跑——
   tests/test_contract.py 就是这条约束的守门人。

## 相关文档

- 接管路线图与「删 router 前检查清单」：**MIGRATION.md**
- 契约与实现的设计依据：tools/feishu_router/dev-docs/DEV_LOG.md（D-41、§3.19）
- 目录级迁移入口：交接/交接文档_工作区剥离与独立维护.md
