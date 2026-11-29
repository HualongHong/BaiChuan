"""WP3 测试：bitable 驱动（table_record 载体）与 router 队列消费通道。"""
from __future__ import annotations

import json

from baichuan import feedback as fbmod
from baichuan.carriers import engine
from baichuan.feishu_queue import consume_router_queue


class FakePort:
    """同步 RouterPort fake：内存表 + 消息队列（模拟原子认领）。"""

    def __init__(self):
        self.tables: dict[str, dict[str, dict]] = {
            "artifact_registry": {},
            "metric_long": {},
            "review_table": {},
        }
        self.messages: list[dict] = []
        self.status_log: list[tuple[str, str]] = []
        self._n = 0

    def resolve_route(self, project_id: str) -> dict:
        return {"project_id": project_id,
                "tables": {role: {"ref": f"h_{role}"} for role in self.tables}}

    def list_records(self, project_id: str, table_role: str) -> list[dict]:
        return [{"record_id": rid, "fields": dict(fields)}
                for rid, fields in self.tables.get(table_role, {}).items()]

    def append_record(self, project_id: str, table_role: str, fields: dict) -> dict:
        self._n += 1
        rid = f"rec{self._n:04d}"
        self.tables[table_role][rid] = dict(fields)
        return {"record_id": rid}

    def update_record(self, project_id: str, table_role: str,
                      record_id: str, fields: dict) -> dict:
        self.tables[table_role][record_id] = dict(fields)
        return {"record_id": record_id}

    def get_pending_messages(self, project_id: str, limit: int = 10) -> list[dict]:
        batch, self.messages = self.messages[:limit], self.messages[limit:]
        return batch

    def update_message_status(self, project_id: str, message_id: str, status: str) -> dict:
        assert status in ("done", "failed")
        self.status_log.append((message_id, status))
        return {"message_id": message_id, "status": status}


def _bitable_repo(**carriers):
    carriers = carriers or {"table_record": "both"}
    return {"name": "bt", "role": "sync", "type": "bitable", "space_id": "",
            "url": "", "vault": "", "managed_dir": "Baichuan", "enabled": True,
            "carriers": carriers, "authority": [], "project_id": "proj_001"}


# ---------- bitable 驱动 ----------

def test_bitable_pull_mirrors_remote_tables(ws, tmp_path):
    port = FakePort()
    port.tables["metric_long"]["r1"] = {"metric": " retention ", "value": 0.7}
    port.tables["artifact_registry"]["r9"] = {"name": "报告A"}
    repo = _bitable_repo()
    res = engine.sync_repository(ws, repo, dry_run=False,
                                 client_factory=lambda repository: port)
    rec = next(r for r in res["results"] if r["carrier"] == "table_record")
    assert rec["status"] == "ok" and len(rec["pulled"]) == 2
    mirror = ws / ".steward" / "router-sync" / "bt"
    metric = mirror / "metric_long.jsonl"
    rows = [json.loads(l) for l in metric.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["record_id"] == "r1" and rows[0]["fields"]["value"] == 0.7
    # 二次同步 skip
    res2 = engine.sync_repository(ws, repo, dry_run=False,
                                  client_factory=lambda repository: port)
    rec2 = next(r for r in res2["results"] if r["carrier"] == "table_record")
    assert rec2["skipped"] == 2


def test_bitable_push_appends_local_new_records(ws, tmp_path):
    port = FakePort()
    repo = _bitable_repo()
    # 预置一条远端记录建立镜像，再本地加一条新记录
    port.tables["metric_long"]["r1"] = {"metric": "m1"}
    engine.sync_repository(ws, repo, dry_run=False, client_factory=lambda repository: port)
    mirror = ws / ".steward" / "router-sync" / "bt" / "metric_long.jsonl"
    lines = mirror.read_text(encoding="utf-8").splitlines()
    lines.append(json.dumps({"record_id": "local-1", "fields": {"metric": "m2"}},
                            ensure_ascii=False))
    mirror.write_text("\n".join(lines) + "\n", encoding="utf-8")
    res = engine.sync_repository(ws, repo, dry_run=False,
                                 client_factory=lambda repository: port)
    rec = next(r for r in res["results"] if r["carrier"] == "table_record")
    assert "metric_long/local-1" in rec["pushed"]
    assert any(f["metric"] == "m2"
               for f in port.tables["metric_long"].values())


def test_bitable_remote_update_pulls_back(ws, tmp_path):
    port = FakePort()
    port.tables["metric_long"]["r1"] = {"metric": "m1", "v": 1}
    repo = _bitable_repo()
    engine.sync_repository(ws, repo, dry_run=False, client_factory=lambda repository: port)
    port.tables["metric_long"]["r1"] = {"metric": "m1", "v": 2}
    res = engine.sync_repository(ws, repo, dry_run=False,
                                 client_factory=lambda repository: port)
    rec = next(r for r in res["results"] if r["carrier"] == "table_record")
    assert rec["pulled"] == ["metric_long/r1"]
    rows = [json.loads(l) for l in (ws / ".steward" / "router-sync" / "bt"
                                    / "metric_long.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows[0]["fields"]["v"] == 2


def test_bitable_dual_change_conflict(ws, tmp_path):
    port = FakePort()
    port.tables["metric_long"]["r1"] = {"metric": "m1", "v": 1}
    repo = _bitable_repo()
    engine.sync_repository(ws, repo, dry_run=False, client_factory=lambda repository: port)
    port.tables["metric_long"]["r1"] = {"metric": "m1", "v": 2}
    mirror = ws / ".steward" / "router-sync" / "bt" / "metric_long.jsonl"
    rows = [json.loads(l) for l in mirror.read_text(encoding="utf-8").splitlines()]
    rows[0]["fields"]["v"] = 3
    mirror.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                      encoding="utf-8")
    res = engine.sync_repository(ws, repo, dry_run=False,
                                 client_factory=lambda repository: port)
    rec = next(r for r in res["results"] if r["carrier"] == "table_record")
    assert rec["status"] == "conflict" and rec["conflicts"] == ["metric_long/r1"]
    assert port.tables["metric_long"]["r1"]["v"] == 2  # 远端未被覆盖


# ---------- 队列消费 ----------

def test_queue_converts_pending_messages_to_feedback(ws, tmp_path):
    port = FakePort()
    port.messages = [
        {"id": "m1", "text": "知识库缺少某内容，反复遇到"},
        {"id": "m2", "text": "条目 A 与条目 B 矛盾"},
    ]
    repo = _bitable_repo()
    report = consume_router_queue(ws, repo, port, dry_run=False)
    assert report["converted"] == ["m1", "m2"]
    assert ("m1", "done") in port.status_log and ("m2", "done") in port.status_log
    feedbacks = [rec for _p, rec in fbmod.iter_feedback(ws)]
    channels = {f["channel"] for f in feedbacks}
    assert channels == {"router_queue"}
    types = {f["feedback_id"]: f["issue_type"] for f in feedbacks}
    by_scenario = {f["scenario"]: f["issue_type"] for f in feedbacks}
    assert by_scenario["知识库缺少某内容，反复遇到"] == "missing"
    assert by_scenario["条目 A 与条目 B 矛盾"] == "conflict"
    assert all(f["source_agent"] == "router:proj_001" for f in feedbacks)


def test_queue_dry_run_does_not_advance_status(ws, tmp_path):
    port = FakePort()
    port.messages = [{"id": "m1", "text": "问题场景"}]
    repo = _bitable_repo()
    report = consume_router_queue(ws, repo, port, dry_run=True)
    assert report["dry_run"] and report["received"] == 0
    # 原子认领语义：dry_run 不取队列，消息仍在、状态未推进、无 feedback
    assert port.messages, "dry_run 不应消耗队列"
    assert port.status_log == []
    assert fbmod.iter_feedback(ws) == []


def test_queue_empty_text_marks_failed(ws, tmp_path):
    port = FakePort()
    port.messages = [{"id": "m1", "text": ""}]
    repo = _bitable_repo()
    report = consume_router_queue(ws, repo, port, dry_run=False)
    assert report["failed"] == ["m1"]
    assert ("m1", "failed") in port.status_log


def test_queue_unresolved_project_fails_closed(ws, tmp_path):
    class NoRoutePort(FakePort):
        def resolve_route(self, project_id: str) -> dict:
            return {}

    repo = _bitable_repo()
    try:
        consume_router_queue(ws, repo, NoRoutePort(), dry_run=True)
        raise AssertionError("应抛出项目未解析错误")
    except ValueError as e:
        assert "未解析" in str(e)
    except ValueError as e:
        assert "router 未解析到项目" in str(e)


def test_queue_failure_reports_redacted_error(ws, tmp_path, monkeypatch):
    port = FakePort()
    port.messages = [{"id": "m1", "text": "正常文本"}]
    repo = _bitable_repo()

    def boom(root, rec):
        raise RuntimeError("disk full; api_key=supersecretvalue123")

    monkeypatch.setattr(fbmod, "write_feedback", boom)
    report = consume_router_queue(ws, repo, port, dry_run=False)
    assert report["failed"] == ["m1"]
    assert ("m1", "failed") in port.status_log
    err = report["errors"]["m1"]
    assert "supersecretvalue123" not in err
    assert "[REDACTED]" in err


def test_bridge_port_unwraps_envelopes_to_lists():
    """回归：raise_for_status 返回业务字段 dict，协议要求 list[dict]；
    不解包时驱动迭代的是字典键（str），实机首测即暴露。"""
    from baichuan.carriers import feishu_bitable

    class _FakeResult:
        def __init__(self, data):
            self._data = data

        def raise_for_status(self):
            return self._data

    port = feishu_bitable.BridgePort({"url": ""})
    port._call = lambda op: _FakeResult({"records": [{"record_id": "r1"}], "count": 1})
    assert port.list_records("p", "metric_long") == [{"record_id": "r1"}]
    port._call = lambda op: _FakeResult({"messages": [{"message_id": "m1"}], "count": 1})
    assert port.get_pending_messages("p") == [{"message_id": "m1"}]


def test_bridge_port_update_message_status_maps_args():
    """回归：客户端契约是 (message_ids, status)，直接透传三元组会
    TypeError（实机首测暴露）；message_id 全局唯一，应包成单元素列表。"""
    import asyncio

    from baichuan.carriers import feishu_bitable

    captured: dict = {}

    class _FakeClient:
        async def update_message_status(self, message_ids, status):
            captured["args"] = (message_ids, status)
            return {"ok": True, "count": 1}

    class _FakeResult:
        def raise_for_status(self):
            return {"count": 1}

    def fake_call(op):
        asyncio.run(op(_FakeClient()))
        return _FakeResult()

    port = feishu_bitable.BridgePort({"url": ""})
    port._call = fake_call
    port.update_message_status("proj", "m1", "done")
    assert captured["args"] == (["m1"], "done")


def test_bridge_port_stdio_args_honor_env(monkeypatch):
    """FEISHU_ROUTER_DB_PATH / FEISHU_ROUTER_POLICY_FILE 经环境变量传给
    stdio 子进程：否则 router.db 落仓库目录，受限模式也无从挂载策略。"""
    from baichuan.carriers import feishu_bitable

    monkeypatch.delenv("FEISHU_ROUTER_DB_PATH", raising=False)
    monkeypatch.delenv("FEISHU_ROUTER_POLICY_FILE", raising=False)
    assert feishu_bitable.BridgePort._stdio_args() == [
        "-m", "feishu_router", "--transport", "stdio"]
    monkeypatch.setenv("FEISHU_ROUTER_DB_PATH", "/dev/shm/x.db")
    monkeypatch.setenv("FEISHU_ROUTER_POLICY_FILE", "/dev/shm/pol.json")
    assert feishu_bitable.BridgePort._stdio_args() == [
        "-m", "feishu_router", "--transport", "stdio",
        "--db-path", "/dev/shm/x.db",
        "--access-policy-file", "/dev/shm/pol.json"]
