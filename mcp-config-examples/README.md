# 客户端接入

所有客户端复用 `kb-feedback` 与 `kb-steward` 两个 stdio MCP 服务。先把 `cwd` 和 `BAICHUAN_ROOT` 改为套件绝对路径，把 `BAICHUAN_RUNTIME_DIR` 改为仓库外的本机工作区；真实密钥不要写入示例文件。

## TRAE

在 TRAE 的 MCP 设置中选择手动配置，合并 `trae.mcp.json` 的 `mcpServers`。TRAE 支持 stdio，两个服务可以同时配置。将自定义智能体关联到这两个服务后，反馈工具与治理工具即可使用。

官方说明：https://docs.trae.ai/ide/model-context-protocol?_lang=zh

## WorkBuddy

仅本机项目使用时，可把 `workbuddy.mcp.json` 合并到项目级 `.workbuddy/mcp.json`，由启动 WorkBuddy 的环境提供凭据。

需要 Connector 包时，分别使用：

- `connectors/workbuddy/kb-feedback/`
- `connectors/workbuddy/kb-steward/`

WorkBuddy 的 Connector 规范要求一个包只配置一个 MCP Server，因此不能把两个服务合并进同一个正式 Connector。安装前把各包 `mcp.json` 的 `cwd` 改为套件绝对路径，再通过连接表单填写路径和凭据。表单使用 `${VAR}` 注入，不包含真实密钥。

官方规范：https://open.workbuddy.cn/docs/connector

## DSH（DeepSeek Harness）

把 `dsh.cordis.yml` 中两个插件实例合并到 DSH 的 `cordis.yml` 或 patch。每个实例使用 `@deepseek-ai/dsh-mcp-client`，工具分别暴露为：

- `mcp__kb-steward__<tool>`
- `mcp__kb-feedback__<tool>`

示例通过 `${credential:FEISHU_APP_ID}` 和 `${credential:FEISHU_APP_SECRET}` 读取凭据，需要预先配置 DSH credential provider。DSH 会清洗 stdio 子进程继承的敏感环境变量，因此不能直接依赖宿主环境继承。多仓库或短期 Token 可按同样方式添加 `${credential:BAICHUAN_KB_REPOSITORIES}` / `${credential:FEISHU_TENANT_ACCESS_TOKEN}`。

官方说明：https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.zh.md

## 验证边界

仓库测试会校验 JSON/YAML 结构、WorkBuddy 表单引用和 Skill 同步，并通过真实 MCP 子进程完成协议握手与工具调用。未安装客户端的环境无法代替 TRAE、WorkBuddy、DSH 的真实版本兼容性测试；部署后应在各客户端中执行一次工具列表检查与 dry-run。

## feishu_router 串联（多用户协同可选）

研究团队的多用户队列/多维表格协同需要第三个服务：`routers/feishu_router/`。百川的 `bitable` 仓库与 `kb_import(source="router_queue")` 以 MCP 客户端身份连接它（stdio 或 http）。

```json
{
  "mcpServers": {
    "feishu-router": {
      "command": "python3",
      "args": ["-m", "feishu_router", "--transport", "stdio"],
      "cwd": "/absolute/path/to/Baichuan/routers/feishu_router",
      "env": {
        "FEISHU_APP_ID": "cli_xxx",
        "FEISHU_APP_SECRET": "xxx",
        "FEISHU_ROUTER_REGISTRY_APP_TOKEN": "xxx",
        "FEISHU_ROUTER_REGISTRY_TABLE_ID": "xxx"
      }
    }
  }
}
```

router 的契约（9 工具 / 8 错误码 / golden 基线）冻结在 `bridge/contract/`；启动参数与权限模型见其 `docs/PERMISSION_MODEL.md`。Baichuan 侧通过 `FEISHU_ROUTER_ACCESS_KEY`（每用户一 key）+ `FEISHU_ROUTER_ENDPOINT`（http 端点，留空走 stdio）接入；密钥只走环境变量，详见 [SECURITY.md](../SECURITY.md)。
