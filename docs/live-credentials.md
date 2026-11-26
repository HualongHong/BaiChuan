# 不落盘凭据注入（实机联调）

实机联调需要真实飞书凭据，但凭据**不落 Linux 磁盘**：凭据从 Windows 凭据
管理器经 SSH 管道直接流入目标机上测试进程的内存（环境变量），管道两端都
没有文件环节。

## 原理

```
Windows 凭据管理器 ──读内存──> PowerShell 变量 ──管道──> ssh stdin
        ──> 服务端 sshd stdin ──> scripts/live_inject.py（内存解析 JSON）
        ──> 子进程环境变量（HOME/TMPDIR/XDG 重定向到 /dev/shm 私有目录）
```

- `scripts/live_inject.py`：从 stdin 读一行 JSON（键值均为字符串），注入子
  进程环境；子进程 stdout/stderr 逐行脱敏（凭据值及其 URL 编码形态替换为
  `***`）；凭据出现在子进程 argv 时拒绝启动；退出码透传。
- `scripts/live_check.py`：默认子命令，鸿雁侧最小实机检查（只读）——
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
$payload | ssh <linux主机> "cd /WORKSPACE/Dev/HongYan && python3 scripts/live_inject.py"
```

- 最后一行不加 `-- 命令` 时默认执行 `scripts/live_check.py`；
- `$payload` 只存在于 PowerShell 变量，不落 Windows 磁盘；ssh 命令行里
  不含任何秘密（秘密走 stdin 管道）；
- 若愿以本地文件作中间态（会失去"两端都不落盘"的性质），把第二、三行换成
  `Get-Content .\live-env.json -Raw | ssh ...`。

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

## 验证记录（2026-11-26，合成凭据）

- mock 飞书服务端到端 round-trip：管道注入 → auth 换取 token → wiki
  列举计数，mock 断言收到的 app_id/app_secret 与注入值一致；
- 输出脱敏：子进程回显秘密及其 URL 编码形态均被替换为 `***`；
- 磁盘零残留：运行后仓库、`/tmp`、`/dev/shm` 均无秘密字符串与临时目录。
