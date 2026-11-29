# 交接文档：鸿雁（HongYan）→ 百川（Baichuan）改名

> 取名「百川」，取**百川归海**之意：各团队、各平台的知识如江河入海，汇入同一知识库。
> 本文档对应一次**仓库内已完成的改名** + 一份**仓库外需人工执行的清单**。
> 改名全部落在工作区，**尚未 commit**；建议将本次改名作为独立提交。

---

## 一、仓库内已完成的变更（可直接 diff 复查）

| 类别 | 旧 | 新 |
|---|---|---|
| 中文品牌名 | 鸿雁 | 百川 |
| 英文品牌名 | HongYan | Baichuan |
| 环境变量前缀 | `HONGYAN_*` | `BAICHUAN_*`（ROOT / RUNTIME_DIR / KB_REPOSITORIES / GIT_AUTHOR_NAME / GIT_AUTHOR_EMAIL / MODEL_API_KEY / MODEL_BASE_URL / MODEL_NAME / LIVE_INJECTED） |
| Python 包目录 | `hongyan/` | `baichuan/`（`git mv` 保留文件历史） |
| pyproject 项目名 | `hongyan-kb` | `baichuan-kb` |
| 远端台账目录 | `.hongyan-state/` | `.baichuan-state/`（git / host 载体） |
| Obsidian 同步清单 | `.hongyan-manifest.json` | `.baichuan-manifest.json` |
| 开发运行目录 | `.hongyan-runtime/` | `.baichuan-runtime/`（.gitignore 与 development.env.example） |
| Git 提交占位身份 | `HongYan Sync` / `hongyan-sync@example.invalid` 等 | `Baichuan Sync` / `baichuan-sync@example.invalid` 等 |
| Obsidian 默认管理子目录 | `HongYan` | `Baichuan` |
| 飞书 feedback 父节点标题 | `feedback（鸿雁）` | `feedback（百川）` |
| 飞书反馈索引标题 | `反馈索引 (HongYan)` | `反馈索引 (Baichuan)` |
| 本地开发目录约定 | `/WORKSPACE/Dev/HongYan` | `/WORKSPACE/Dev/Baichuan`（docs 已同步） |

- 共 130 个跟踪文件、469 行替换；替换映射只有四条：`鸿雁→百川`、`HongYan→Baichuan`、`HONGYAN→BAICHUAN`、`hongyan→baichuan`，全部大小写敏感，无词边界误伤。
- `git grep -E 'hongyan|HongYan|HONGYAN|鸿雁'` 在跟踪文件中**零命中**（`router.db*`、`external/` 为本地未跟踪产物，见第二节）。
- 验证结果：根套件 **238 passed**；`bridge/` **22 passed**；`routers/feishu_router/` 45 passed + 5 failed——这 5 个失败在未改名的原始 HEAD 上复现（worktree 对照），**与本次改名无关**，属既有问题。

## 二、你需要亲手执行的事项（按顺序）

### 1. 提交改名

```bash
cd /WORKSPACE/Dev/HongYan
git add -A
git commit -m "chore(rename): 鸿雁 HongYan → 百川 Baichuan"
```

### 2. 重命名开发文件夹

```bash
mv /WORKSPACE/Dev/HongYan /WORKSPACE/Dev/Baichuan
cd /WORKSPACE/Dev/Baichuan
```

### 3. 重命名 GitHub 仓库并更新本地 remote

- 网页端：`github.com/HualongHong/HONGYAN` → Settings → Rename repository → 新名 **`BaiChuan`**（注意大小写：B-a-i-C-h-u-a-n）。
- 本地更新 remote（改名后旧 URL 虽会 301 重定向，但应尽早切换）：

```bash
git remote set-url origin git@github.com:HualongHong/BaiChuan.git
```

- 两处 `docUrl` 已写为 `.../BaiChuan/blob/main/SECURITY.md`：`connectors/workbuddy/kb-steward/token-schema.json`、`connectors/workbuddy/kb-feedback/token-schema.json`，与上述新名一致，无需再改。
- git 历史**不改写**：旧 commit 消息（含 `feat(hongyan)` 等）与旧占位作者保留原样。

### 4. 更新仓库外环境文件与本机 MCP 客户端配置

- 环境文件（如 `~/.config/hongyan/production.env`，建议目录一并改名为 `~/.config/baichuan/`）：
  - 变量名全部 `HONGYAN_*` → `BAICHUAN_*`；
  - 值里的路径同步改：`HONGYAN_ROOT=/.../HongYan` → `BAICHUAN_ROOT=/.../Baichuan`、`HONGYAN_RUNTIME_DIR=/.../HongYan-runtime` → `.../Baichuan-runtime`。
- 各 MCP 客户端配置（`~/.kimi-code/mcp.json`、`~/.claude.json` / `.mcp.json`、Cursor、TRAE、WorkBuddy、DSH）：`cwd` 改为新仓库绝对路径，`env` 键名改为 `BAICHUAN_*`。仓库内模板（`mcp-config-examples/`、`connectors/workbuddy/*/mcp.json`）已更新，可直接照抄。

### 5. 运行工作区与远端状态迁移（重点）

代码按新名字找下列工件，**不改名就会被当作全新/未管理对象**：

| 工件 | 位置 | 处理 |
|---|---|---|
| 本机运行工作区 | `HONGYAN_RUNTIME_DIR` 指向的目录（如 `~/HongYan-runtime`） | 目录改名为 `...-runtime` 新概念名并更新环境文件；`.steward/sync-state.json` 可保留（按 node_token 记录，与标题无关） |
| 远端台账目录 | 每个 git/host 载体仓库根下 `.hongyan-state/` | 改名为 `.baichuan-state/`（含 `ledger.jsonl`） |
| Obsidian Vault | 管理子目录 `Vault/HongYan/`、清单 `Vault/.hongyan-manifest.json` | 两者都改名为 `Vault/Baichuan/`、`Vault/.baichuan-manifest.json`。**只改其一会导致同步清单对不上，已有文件被报「同名文件并非 Baichuan 管理」冲突**；若暂不想动 Vault，在环境文件显式设 `OBSIDIAN_MANAGED_DIR=HongYan` 并把清单文件名改回旧名 |
| 本地联调 SQLite | 仓库根 `router.db*`（gitignored） | 内含旧名审计记录，可删除重建或保留不管 |

飞书 feedback 注意：拉取按父节点标题 `feedback（百川）` 过滤。改名后**旧节点 `feedback（鸿雁）` 下的历史文档不会被拉回**，推送则会新建百川父节点。需要在飞书把旧父节点下的文档移到新父节点下（或接受并存）。

### 6. 飞书侧活资源人工改名（代码触及不到）

按 `docs/live-credentials.md` 的清单逐项在飞书客户端改名（不改不影响推送/同步，只影响观感与上面的 feedback 拉取）：

- 知识空间「鸿雁测试空间 HongYan-Test」
- 多维表格「鸿雁测试注册表 HongYan-Test-Registry」「鸿雁测试项目库 HongYan-Test-Project」
- 群「鸿雁联调群」
- feedback 父节点 `feedback（鸿雁）`、索引文档 `反馈索引 (HongYan)`

### 7. 回归验证

```bash
cd /WORKSPACE/Dev/Baichuan
python3 -m pytest                 # 期望 238 passed
cd bridge && python3 -m pytest    # 期望 22 passed；cd ..
python3 -m baichuan.validate      # 校验知识条目
```

再各客户端连一次 `kb-feedback`（看引导语）、`kb-steward`（`steward_status`）冒烟。

## 三、回滚

- commit 前：`git reset --hard HEAD` 即可完全回到旧名（改名未提交）。
- commit 后：`git revert <改名提交>`；目录与仓库名如已改，按第二节倒序改回。

## 四、已知留白

- `routers/feishu_router` 有 5 个**既有**测试失败（`tests/test_transport.py` 等），在改名前的 HEAD 上同样失败，建议另行排查。
- `external/lab-feishu/` 是 gitignored 的本地参考项目，不在改名范围。
