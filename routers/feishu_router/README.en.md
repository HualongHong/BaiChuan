# Feishu Project Router MCP Server

**Let several Agents share one Feishu bot, while each one only sees and only writes its own project's data.**

A single long-running Python process: it holds a WebSocket connection to your Feishu app,
receives `im.message.receive_v1` events and queues them, and simultaneously acts as an MCP Server
(stdio / Streamable HTTP) exposing **9 deterministic routing tools** to heterogeneous agents
(Claude, Codex, your own agent…).

The key property: the multi-dimensional table identifiers of the data layer
(`base_app_token` / `table_id`) **never leave the Router**. Callers receive opaque handles;
reading and writing data is only possible through the controlled tools, and every access is
gated by ACL and recorded in the audit table.

---

## Why this exists

When one Feishu app serves several projects, the common requirement is "each team runs its own
agent, but everyone works in the same bot's Feishu group". The catch:

> The moment you hand `base_app_token` to an agent, it can bypass every restriction and read
> or write any project's table.

So this project **does not return real identifiers**. Instead:

| Layer | Contents | Identifiers leaked? | Isolation |
|---|---|---|---|
| L1 collaboration | Wiki spaces, chats, tasks, calendar | `space_id` / `chat_id` still returned | Native Feishu membership permissions |
| L2 data | The three semantic tables of a project's Bitable | **Never** returns `base_app_token` / `table_id` | Handle-only + ACL + audit |

See [`docs/PERMISSION_MODEL.md`](docs/PERMISSION_MODEL.md) for the full model and threat
boundary. **Please read it** — especially the section on what this does *not* protect against.

## Features

- **Deterministic routing**: `project_id` → space/chat → semantic table handles. No guessing, no LLM.
- **Handle-only data layer**: opaque `ref` handles; real identifiers stay inside the process.
- **Caller identity & ACL**: three-tier identity (HTTP Bearer → stdio session key → `clientInfo.name`
  fallback); checks run in the order identity → tenant → project → capability → role → field.
- **Indistinguishable denial**: unauthorised access and "project does not exist" return the same
  error code, `ACCESS_DENIED`.
- **Controlled writes**: `append_record` / `update_record` are constrained by write capability,
  role whitelist and field whitelist; single-table serial, ≤200 per batch, 0.5–1s between batches.
- **Write audit**: every data-layer access lands one row in `write_audit` — metadata only, never field values.
- **One-flag read-only**: `--read-only` disables every write tool at once.
- **Registry is read-only**: project mappings live in a Feishu "project registry" Bitable that the
  Router only reads.

## Quick start

### 1. Prepare a Feishu custom app

Create an enterprise custom app on the [Feishu Open Platform](https://open.feishu.cn/) and grant
these **app-identity permissions** (tick both tabs: app identity and user identity):

```text
base:app:read          read Bitable metadata (anchor validation)
base:table:read        read table structure (anchor validation)
base:record:read       controlled reads
base:record:create     controlled writes (append)
base:record:update     controlled writes (update)
wiki:space:read        read wiki space (anchor validation)
im:message             receive message events
```

> Grant the minimum. The Router needs exactly these 7; it does not create tables, read the
> directory, or send messages.

Then configure **event subscription**: delivery method **long connection**, event
`im.message.receive_v1`, and publish a version of the app. Add the app to the groups you want to watch.

> Group messages are handled only when the bot is mentioned. Deciding *whether the mention targets
> this bot* requires the bot's `open_id`; **when it cannot be resolved the message is rejected with an
> error** rather than treated as "any mention counts" — that would flood the queue with chatter.
> See the [permission model](docs/PERMISSION_MODEL.md) §5.1.

### 2. Create the "project registry"

Project mappings live in a Bitable maintained on the Feishu side (independent of any project space,
so it stays queryable after a project is archived). Nine fields:

```text
project_id        text (primary)   e.g. proj_001
display_name      text             project name
space_id          text             the project's wiki space id
base_app_token    text             real app_token of the project's main Bitable
registry_table_id text             table_id of the artifact_registry table
metric_table_id   text             table_id of the metric_long table
review_table_id   text (optional)  table_id of the review_table table
project_chat_id   text (optional)  project group chat_id
status            single select    active / archived
```

> ⚠️ `base_app_token` must be the **real app_token** resolved from the wiki URL's node_token via
> the `get_node` API — not the token embedded in the wiki link.

With `lark-cli` installed you can create it in one step:

```bash
python examples/create_registry_base.py
```

A field sample lives in [`examples/registry.example.csv`](examples/registry.example.csv).

### 3. Install

Python 3.10+.

```bash
git clone <this-repo> feishu-project-router
cd feishu-project-router
pip install .
```

For development:

```bash
pip install -e ".[dev]"
```

### 4. Configure ACL (optional, required when several agents share the Router)

Access keys are stored as sha256 only — **the plaintext never touches the database, the logs or the repo**.

Generate the hash:

```bash
python -c "import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest())" <your-access-key>
```

Write a policy file (sample: [`examples/access_policy.example.json`](examples/access_policy.example.json)):

```json
{
  "policies": [
    {
      "key_id": "team-a-agent",
      "key_sha256": "<sha256 of your access key>",
      "tenant_id": "default",
      "projects": ["proj_001"],
      "read_roles": ["artifact_registry", "metric_long"],
      "write_roles": ["metric_long"],
      "disabled": false,
      "field_allow": { "metric_long": ["Name", "Value"] }
    }
  ]
}
```

**With no policy and no session key the Router runs in open mode** (equivalent to v2.0 — handy for a
single-machine trial). As soon as any policy or session key exists it switches to **restricted mode**:
every call must present a valid identity, otherwise `ACCESS_DENIED`.

### 5. Run

```bash
export FEISHU_APP_ID=<your-app-id>
export FEISHU_APP_SECRET=<your-app-secret>

python -m feishu_router \
  --registry-app-token <registry-base-app-token> \
  --registry-table-id <registry-table-id> \
  --access-policy-file ./access_policy.json \
  --db-path ./router.db
```

## Connect an MCP client

### stdio

```json
{
  "mcpServers": {
    "feishu-project-router": {
      "command": "python",
      "args": [
        "-m", "feishu_router",
        "--registry-app-token", "<registry-base-app-token>",
        "--registry-table-id", "<registry-table-id>"
      ],
      "env": {
        "FEISHU_APP_ID": "<your-app-id>",
        "FEISHU_APP_SECRET": "<your-app-secret>",
        "FEISHU_ROUTER_ACCESS_KEY": "<your-access-key>"
      }
    }
  }
}
```

> Pass the access key via the **environment**, not `args` — command-line arguments show up in the
> process list.

### HTTP (multiple clients)

```bash
python -m feishu_router --transport http --http-host 127.0.0.1 --http-port 8765 \
  --registry-app-token <token> --registry-table-id <table-id> \
  --access-policy-file ./access_policy.json
```

Clients send `Authorization: Bearer <access-key>` on every request:

```json
{
  "mcpServers": {
    "feishu-project-router": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": { "Authorization": "Bearer <your-access-key>" }
    }
  }
}
```

## Tools (9)

### Routing & collaboration (6)

| Tool | Signature | Description |
|---|---|---|
| `resolve_route` | `(project_id)` | Returns `space_id`, `chat_id`, `capabilities` and **opaque ref handles** for the three semantic tables. **Never** returns `base_app_token` / `table_id` |
| `get_pending_messages` | `(project_id, limit=10)` | Fetches the project's pending messages and atomically marks them processing |
| `bind_chat_to_project` | `(chat_id, project_id, overwrite=false)` | Binds a chat to a project; queued messages are backfilled asynchronously |
| `update_message_status` | `(message_ids[], status)` | Sets `done` / `failed` (only these two terminal states) |
| `list_projects` | `(status="active")` | Lists projects **visible to the current identity**; returns no resource identifiers |
| `get_project_by_chat` | `(chat_id)` | Looks up the bound project; `ACCESS_DENIED` when not permitted |

### Controlled read/write (3, new in SPEC v2.1)

| Tool | Signature | Description |
|---|---|---|
| `list_records` | `(project_id, table_role, page_size=50, filter?, view_id?)` | Reads a semantic table. `table_role` takes a role name or a `ref` handle |
| `append_record` | `(project_id, table_role, fields)` | Appends a record. `fields` accepts one dict or a list of dicts |
| `update_record` | `(project_id, table_role, record_id, fields)` | Updates one record |

`table_role` only accepts the three semantic roles registered in the registry:
`artifact_registry` / `metric_long` / `review_table`.
**An externally supplied `table_id` is never accepted** — the Router resolves the real table id
from the registry itself.

## Error codes (8)

```
PROJECT_NOT_FOUND / PROJECT_ARCHIVED / BINDING_CONFLICT / INVALID_STATUS
ANCHOR_VALIDATION_FAILED / REGISTRY_UNAVAILABLE / DB_ERROR / ACCESS_DENIED
```

Every failure returns `{"ok": false, "error": {"code": ..., "message": ...}}`; no uncaught exceptions
escape. Unauthorised access and "project does not exist" return the **same** `ACCESS_DENIED`, so the
API cannot be used to probe which project ids exist.

## Configuration

| Flag | Default | Description |
|---|---|---|
| `--app-id` | — | Feishu app id (or `FEISHU_APP_ID`) |
| `--app-secret` | — | Feishu app secret (or `FEISHU_APP_SECRET`) |
| `--db-path` | `./router.db` | SQLite path |
| `--transport` | `stdio` | `stdio` | `http` |
| `--http-host` | `127.0.0.1` | HTTP bind address |
| `--http-port` | `8765` | HTTP port |
| `--group-policy` | `mention` | `mention` (only @bot; messages are **rejected** when the bot identity cannot be resolved) | `open` |
| `--registry-app-token` | — | app_token of the project registry Bitable |
| `--registry-table-id` | — | table_id of the project registry |
| `--registry-sync-interval` | `300` | registry sync interval (seconds) |
| `--anchor-cache-ttl` | `60` | anchor validation cache (seconds) |
| `--log-level` | `INFO` | log level |
| `--access-key` | — | stdio session identity (prefer the env var) |
| `--access-policy-file` | — | ACL JSON file, imported idempotently at startup |
| `--read-only` | off | disable every write tool |

Environment variables: `FEISHU_APP_ID`, `FEISHU_APP_SECRET`, `FEISHU_ROUTER_ACCESS_KEY`.

## Development

```bash
pip install -e ".[dev]"
pytest -q          # 34 tests (26 existing + 8 bot identity)
ruff check .
python scripts/secret_scan.py   # secret scan, shared by CI and the pre-release gate
```

CI runs the tests and lint on Python 3.10 / 3.11 / 3.12 / 3.13, plus a secret scan and a repository
size check.

## Specification

| Document | Contents |
|---|---|
| [`docs/PERMISSION_MODEL.md`](docs/PERMISSION_MODEL.md) | Permission model and threat boundary |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Architecture, concurrency model, data model |

> The internal specification and development log live in the local `dev-docs/` directory and are **not distributed with this repository**.

> This project **implements the SPEC strictly**. Any new tool, table or configuration item must be
> written into a SPEC addendum first, and only then implemented.

## Roadmap

- **v1.0 (current)**: single organisation, multiple projects, handle-only data layer, ACL, controlled
  read/write, write audit.
- **v2.0**: cross-tenant (per-tenant Feishu credentials and registry), user-level OAuth for
  space-level isolation, multi-instance orchestration with credential rotation, audit export.

## License

[MIT](LICENSE)
