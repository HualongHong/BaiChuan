# 不落盘凭据注入（实机联调）

实机联调需要真实飞书凭据，但凭据**不落 Linux 磁盘**：凭据从 Windows 凭据
管理器经 SSH 管道直接流入目标机上测试进程的内存（环境变量），管道两端都
没有文件环节。

## 原理

```
Windows 凭据管理器 / macOS Keychain / Linux secret-tool ──读内存──> shell 变量 ──管道──> ssh stdin
        ──> 服务端 sshd stdin ──> scripts/live_inject.py（内存解析 JSON）
        ──> 子进程环境变量（HOME/TMPDIR/XDG 重定向到 /dev/shm 私有目录）
```

- `scripts/live_inject.py`：从 stdin 读一行 JSON（键值均为字符串），注入子
  进程环境；子进程 stdout/stderr 逐行脱敏（凭据值及其 URL 编码形态替换为
  `***`）；凭据出现在子进程 argv 时拒绝启动；退出码透传。
- `scripts/live_check.py`：默认子命令，百川侧最小实机检查（只读）——
  ① 用 `FEISHU_APP_ID`/`FEISHU_APP_SECRET` 换 `tenant_access_token`；
  ② 若解析到 space_id（`--space-id` > `FEISHU_SPACE_ID` > kb-config.yaml
  的 `feishu.knowledge_space_id`），列举 wiki 根节点计数。
  输出 `LIVE-OK`/`LIVE-SKIP`/`LIVE-FAIL` 行，绝不打印 token 与 secret。

防御边界：磁盘持久化与跨用户可见性（argv、`/proc`、日志、缓存）。同用户
对本机内存的检视不在防御范围内。

## Windows 侧一键命令（PowerShell）

前置（只需一次）：`Install-Module CredentialManager`（凭据目标名按需改，
下面以 `feishu-router` 为例，即此前登记 app-secret 的目标）。

```powershell
$s = Get-StoredCredential -Target "feishu-router"
$payload = @{
    FEISHU_APP_ID     = "cli_填你的app_id"
    FEISHU_APP_SECRET = $s.GetNetworkCredential().Password
} | ConvertTo-Json -Compress
$payload | ssh <linux主机> "cd /WORKSPACE/Dev/Baichuan && python3 scripts/live_inject.py"
```

- 最后一行不加 `-- 命令` 时默认执行 `scripts/live_check.py`；
- `$payload` 只存在于 PowerShell 变量，不落 Windows 磁盘；ssh 命令行里
  不含任何秘密（秘密走 stdin 管道）；
- 若愿以本地文件作中间态（会失去"两端都不落盘"的性质），把第二、三行换成
  `Get-Content .\live-env.json -Raw | ssh ...`。

## 多端适配

凭据存放侧（在哪台机器上发起注入，就从哪取秘密，均只读内存不落盘）：

| 发起端 | 秘密来源 | 取值命令 |
|---|---|---|
| Windows | 凭据管理器 | `Get-StoredCredential -Target <名>` |
| macOS | Keychain | `security find-generic-password -s <名> -w` |
| Linux | libsecret / pass | `secret-tool lookup service <名>` |

秘密就在本机时（无密钥环工具也可），终端内 `read -s` 读入、直接管道注入，
不回显、不进 history（history 只记下含 `$SEC` 字面量的命令行）：

```bash
read -rs -p "App Secret: " SEC; echo
printf '{"FEISHU_APP_ID":"cli_填你的AppID","FEISHU_APP_SECRET":"%s"}' "$SEC" \
  | python3 scripts/live_inject.py
unset SEC
```

> 注意：不要把秘密直接打进行命令本身——那会被 history 持久化。

macOS 发起示例（ssh 到 Ubuntu 开发服务器）：

```bash
PAYLOAD=$(jq -nc --arg id "cli_填你的app_id" \
  --arg sec "$(security find-generic-password -s feishu-router -w)" \
  '{FEISHU_APP_ID:$id, FEISHU_APP_SECRET:$sec}')
echo "$PAYLOAD" | ssh <linux主机> "cd /WORKSPACE/Dev/Baichuan && python3 scripts/live_inject.py"
unset PAYLOAD
```

测试执行侧（跑 `live_inject.py` 的那台机器）的保证等级：

| 执行端 | 私有目录 | 保证等级 |
|---|---|---|
| Linux（含 Ubuntu 开发服务器、UOS/麒麟等国产发行版） | `/dev/shm`（tmpfs） | 严格：只驻留内存 |
| macOS / Windows | 系统临时目录 + 即时擦除 | 弱：数据可能短暂经过 SSD，磨损均衡使其不可可靠清除 |

弱保证场景可加 `--strict` 让运行器直接拒绝回退（联调宁可不做，不留痕）：

```bash
python3 scripts/live_inject.py --strict -- python3 scripts/live_check.py
```

## 变体

- **指定 wiki 空间**：JSON 里加 `"FEISHU_SPACE_ID": "空间id"`，或追加
  `-- python3 scripts/live_check.py --space-id 空间id`。
- **私有部署 / Lark 国际版**：JSON 里加 `"FEISHU_BASE_URL":
  "https://xxx/open-apis"`（完整 API 根，含 `/open-apis` 路径）。
- **router 联调**：追加 `-- python3 -m feishu_router --app-id ... ` 的形式
  会把秘密写进 argv，**不允许**；router 的 env 注入同样走 JSON 键值
  （`FEISHU_ROUTER_ACCESS_KEY` 等），命令里只放非秘密参数。
- **跑 pytest**：子命令自带 `-p no:cacheprovider`，例如
  `-- python3 -m pytest tests/test_feishu.py -p no:cacheprovider`。

## 测试专用资源

原则：测试需要的一律建**测试专用实例**，与正式知识空间完全隔离，永不
混用。清单如下（space_id 是标识符不是秘密）：

| 资源 | 名称 | 标识 | 创建方式 |
|---|---|---|---|
| 飞书 wiki 测试空间 | 百川测试空间 Baichuan-Test | spc_example_space_id | 人工创建（见下；wiki 建空间仅用户身份） |
| router 注册表多维表格 | 百川测试注册表 Baichuan-Test-Registry | app=`bascnExampleRegistry` table=`tblRegistryExample` | 应用身份 API 代建（九字段 DDL，见 router SPEC §4.2） |
| 测试项目库多维表格 | 百川测试项目库 Baichuan-Test-Project | app=`bascnExampleProject`；artifact_registry=`tblArtifactExample` metric_long=`tblMetricExample` review_table=`tblReviewExample` | 应用身份 API 代建（三张角色表） |
| 注册表项目行 | hy-live-proj | record=`recExampleRow` | 应用身份 API 写入（指向测试空间 + 项目库） |
| 测试群（机器人已入群） | 百川联调群 | `oc_example_chat` | 人工创建；事件订阅 im.message.receive_v1 已开（长连接） |

**为什么空间要人工创建**：飞书「创建知识空间」接口仅支持
user_access_token（用户身份），不支持应用身份（tenant_access_token），
与权限 scope 无关（[官方文档](https://open.feishu.cn/document/server-docs/docs/wiki-v2/space/create)、
[API 参考](https://feishu.apifox.cn/api-10829904)）。步骤：

1. 在飞书客户端知识库页面新建空间「百川测试空间 Baichuan-Test」；
2. 给应用授权（知识库成员面板**不能直接搜索机器人**，二选一）：
   - **方式一（优先）**：知识库页面右上角「···」→「添加文档应用」，
     直接添加本套件的自建应用；
   - **方式二（兜底）**：建一个飞书群把机器人拉进去，再在知识库设置 →
     成员里把**这个群**加为成员（权限经群继承）；
   - 两种方式都给到「可编辑」。若界面都走不通，参考
     [飞书帮助中心](https://www.feishu.cn/hc/zh-CN/articles/530997871518-%E8%AE%BE%E7%BD%AE%E5%BD%93%E5%89%8D%E7%9F%A5%E8%AF%86%E5%BA%93%E7%AE%A1%E7%90%86%E5%91%98%E5%92%8C%E6%88%90%E5%91%98)；
3. 复制空间 id（空间设置页 URL 末段数字），跑下面的校验命令。

校验并打联调标记（幂等，可重复跑；在 dev-host 或客户端终端整段复制，
盲打新 secret，`sp_填空间id` 换成第 3 步的 id）：

```bash
read -rs -p "App Secret: " SEC; echo; \
printf '{"FEISHU_APP_ID":"cli_填你的AppID","FEISHU_APP_SECRET":"%s","FEISHU_SPACE_ID":"sp_填空间id"}' "$SEC" \
  | ssh user@dev-host "python3 /WORKSPACE/Dev/Baichuan/scripts/live_inject.py -- python3 /WORKSPACE/Dev/Baichuan/scripts/live_setup_test_space.py"; unset SEC
```

在 dev-host 本机则去掉 `ssh user@dev-host "` 与结尾引号。成功标志：
`TEST-SPACE-OK space_id=...`。若报无权限错误，检查第 2 步的成员授权。

## 下一轮联调准备清单（群聊，bitable 资源已备齐）

bitable（table_record）已实机全链路验证（见下），所需资源均由应用身份
API 代建完成。群聊（router_queue）还差两件**只能你动手**的事：

| 资源 | 用途 | 准备方式 |
|---|---|---|
| 测试群 + 机器人入群 | 群聊消息通道 | 飞书客户端建群 → 群设置添加本应用机器人 |
| 事件订阅 `im.message.receive_v1` | 长连接收群消息 | 开放平台后台「事件订阅」开启该事件（使用**长连接**模式接收，无需公网回调） |

完成后无需改注入文件（router 走 app 凭据 + 上面已登记的注册表标识，
access key 只认 access_policy 表里的 sha256，见 `examples/access_policy.example.json`）。
把机器人拉进群后，在注册表项目行 `project_chat_id` 填群 id（可选，绑定
映射用），即可实机群消息入队 → 消费 -> feedback 全链路。

router 环境的 `lark-oapi` 依赖（`pip install -e '.[dev]'`）需已安装；
http 传输模式另设 `FEISHU_ROUTER_ENDPOINT`，不填则 stdio 拉起。

## 验证记录（2026-11-28，群聊全链路实机）

- 用户在测试群 @机器人 发消息（chat oc_example_chat），
  ws 长连接即时收到（event_received，mentioned=true，elapsed_ms=0.2），
  按 chat_binding 解析项目入队；
- `consume_router_queue` 真实消费路径：认领 → 自动归类 missing →
  写入 feedback-inbox（channel=router_queue）→ 置 done，队列清空；
- 实机暴露并修复：`BridgePort.update_message_status` 参数映射错误
  （客户端契约为 (message_ids, status)），fake port 测试掩盖；
- 队列语义教训：get_pending_messages 是原子认领（pending→processing），
  「轮询查看」会把消息卡在 processing——检测与消费必须同一调用路径；
- stdio 模式实机确认：router.db 默认落 cwd（曾写进仓库目录，已清理并
  支持 FEISHU_ROUTER_DB_PATH / FEISHU_ROUTER_POLICY_FILE 环境变量）。

## 验证记录（2026-11-28，router / bitable 实机）

- **router 冒烟**：stdio 拉起 feishu_router（db 放 /dev/shm），注册表首轮
  同步成功；access_policy（sha256 key）ACL 生效；resolve_route 锚点校验
  通过（测试空间 + 项目库三表可达）；append/list/update_record 真实读写
  项目库多维表格；get_pending_messages 可达；
- **引擎级 bitable 往返**：本地镜像 → router → 真实多维表格推送创建成功，
  二次同步幂等（skipped），反向 pull 把远端记录落进本地镜像；
- 实机暴露并修复：`BridgePort.list_records/get_pending_messages` 未解包
  信封（驱动迭代的是字典键），fake port 测试覆盖不到的真实缺陷；
- 建表字段形态实机确认：bitable 建表 API 的 `type` 要整数码
  （1=文本，3=单选，选项放 `property.options`），lark-cli 的字符串形态
  `"text"` 会被该租户判 `99992402`。

## 验证记录（2026-11-27/28，真实租户）

- `live_setup_test_space.py --space-id spc_example_space_id` 输出
  `TEST-SPACE-OK`：应用身份可列节点、可建标记节点（幂等）；
- 实机确认该租户 `wiki create node` 必须显式 `node_type: "origin"`，
  隐式缺省报 `99992402`（已固化进 router v2.2 的 `rest.wiki_create_node`
  与 `scripts/feishu_admin.py`，均有单测）。

## 验证记录（2026-11-26，合成凭据）

- mock 飞书服务端到端 round-trip：管道注入 → auth 换取 token → wiki
  列举计数，mock 断言收到的 app_id/app_secret 与注入值一致；
- 输出脱敏：子进程回显秘密及其 URL 编码形态均被替换为 `***`；
- 磁盘零残留：运行后仓库、`/tmp`、`/dev/shm` 均无秘密字符串与临时目录。
