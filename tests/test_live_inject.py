"""scripts/live_inject.py 与 scripts/live_check.py 的行为测试。

覆盖：stdin 注入、输出脱敏（含 URL 编码形态）、argv 泄漏拒绝、
/dev/shm 环境隔离与清理、退出码透传，以及 mock 飞书服务端到端 round-trip。
全部使用合成凭据；断言合成秘密不出现在任何输出里。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "scripts"))
from feishu_admin import FeishuClient  # noqa: E402

INJECT = os.path.join(REPO_ROOT, "scripts", "live_inject.py")
LIVE_CHECK = os.path.join(REPO_ROOT, "scripts", "live_check.py")

SYNTH_ID = f"synth-id-{uuid.uuid4().hex[:12]}"
SYNTH_SECRET = f"synth-secret-{uuid.uuid4().hex[:12]}"


def _load_inject_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("live_inject_mod", INJECT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _no_shm(monkeypatch):
    orig = os.path.isdir
    monkeypatch.setattr(os.path, "isdir",
                        lambda p: False if p == "/dev/shm" else orig(p))


def test_private_dir_linux_is_memory_backed():
    mod = _load_inject_module()
    if not os.path.isdir("/dev/shm"):
        pytest.skip("本机无 /dev/shm")
    d, in_memory = mod.private_dir()
    assert in_memory and d.startswith("/dev/shm/baichuan-live-")


def test_private_dir_fallback_outside_linux(monkeypatch):
    mod = _load_inject_module()
    _no_shm(monkeypatch)
    d, in_memory = mod.private_dir()
    try:
        assert not in_memory
        assert d.startswith(tempfile.gettempdir())
        assert os.path.isdir(d)  # mkdtemp 已建，权限 0700
        assert (os.stat(d).st_mode & 0o777) == 0o700
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_private_dir_strict_refuses_fallback(monkeypatch):
    mod = _load_inject_module()
    _no_shm(monkeypatch)
    with pytest.raises(SystemExit):
        mod.private_dir(strict=True)


def _run_inject(payload: dict, *cmd: str) -> subprocess.CompletedProcess:
    argv = [sys.executable, INJECT]
    if cmd:
        argv.append("--")
        argv.extend(cmd)
    return subprocess.run(argv, input=json.dumps(payload), capture_output=True,
                          text=True, timeout=60)


def test_masks_secret_and_urlencoded_form_and_passes_exit_code():
    child = (f"import os,urllib.parse,sys;"
             f"print(os.environ['MK_ID']);"
             f"print(urllib.parse.quote(os.environ['MK_SECRET'], safe=''));"
             f"sys.exit(3)")
    cp = _run_inject({"MK_ID": SYNTH_ID, "MK_SECRET": SYNTH_SECRET},
                     sys.executable, "-c", child)
    assert cp.returncode == 3
    assert SYNTH_ID not in cp.stdout and SYNTH_SECRET not in cp.stdout
    assert "***" in cp.stdout
    assert f"[live_inject] 注入 2 个变量" in cp.stderr


def test_refuses_secret_in_child_argv():
    cp = _run_inject({"LEAK": SYNTH_SECRET}, sys.executable, "-c", "print(1)",
                     SYNTH_SECRET)
    assert cp.returncode != 0
    assert "argv" in cp.stderr
    assert SYNTH_SECRET not in cp.stderr and SYNTH_SECRET not in cp.stdout


def test_shm_hygiene_and_env_isolation():
    child = ("import os;print('TMPDIR=' + os.environ['TMPDIR']);"
             "print('HOME=' + os.environ['HOME']);"
             "print('PWB=' + os.environ.get('PYTHONDONTWRITEBYTECODE', ''));"
             "print('TMP_EXISTS=' + str(os.path.isdir(os.environ['TMPDIR'])))")
    cp = _run_inject({"HYG_ID": SYNTH_ID}, sys.executable, "-c", child)
    assert cp.returncode == 0, cp.stderr
    tmpdir = [l for l in cp.stdout.splitlines() if l.startswith("TMPDIR=")][0][7:]
    assert tmpdir.startswith("/dev/shm/baichuan-live-")
    assert "HOME=" + tmpdir in cp.stdout
    assert "PWB=1" in cp.stdout
    assert "TMP_EXISTS=True" in cp.stdout
    # 运行器退出时必须清掉私有目录（连同其中任何落点）
    assert not os.path.exists(tmpdir)


def test_accepts_utf8_bom_from_powershell_pipe():
    # Windows PowerShell 5.1 的 $OutputEncoding=[Text.Encoding]::UTF8 会把 BOM
    # 前缀写进管道首行；消费端必须容忍（文档推荐的 Windows 注入方式）
    payload = json.dumps({"BOM_TAG": "tag-ok", "BOM_SECRET": SYNTH_SECRET}).encode("utf-8")
    argv = [sys.executable, INJECT, "--", sys.executable, "-c",
            "import os;print('LEN=' + str(len(os.environ['BOM_TAG'])))"]
    cp = subprocess.run(argv, input=b"\xef\xbb\xbf" + payload,
                        capture_output=True, timeout=60)
    assert cp.returncode == 0, cp.stderr
    assert "LEN=6" in cp.stdout.decode()  # tag-ok 长度：值本身被脱敏器替换，不直印
    assert SYNTH_SECRET not in cp.stdout.decode()


class _MockFeishuHandler(BaseHTTPRequestHandler):
    seen: dict = {}

    def log_message(self, *args):  # 静默
        pass

    def _send(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path.startswith("/open-apis/auth/v3/tenant_access_token/internal"):
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(n) or b"{}")
            self.seen["auth"] = body
            self._send({"code": 0, "msg": "ok",
                        "tenant_access_token": "t-synth", "expire": 7200})
        else:
            self._send({"code": 99991, "msg": "mock 未实现"}, 404)

    def do_GET(self):
        if self.path.startswith("/open-apis/wiki/v2/spaces/synth-space/nodes"):
            self.seen["wiki_auth"] = self.headers.get("Authorization")
            self._send({"code": 0, "msg": "ok",
                        "data": {"items": [{"node_token": "n1"}],
                                 "has_more": False, "page_token": ""}})
        else:
            self._send({"code": 99991, "msg": "mock 未实现"}, 404)


@pytest.fixture
def mock_feishu():
    _MockFeishuHandler.seen = {}
    server = HTTPServer(("127.0.0.1", 0), _MockFeishuHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_e2e_pipe_to_live_check_against_mock(mock_feishu):
    payload = {"FEISHU_APP_ID": SYNTH_ID, "FEISHU_APP_SECRET": SYNTH_SECRET,
               "FEISHU_BASE_URL": mock_feishu + "/open-apis",
               "FEISHU_SPACE_ID": "synth-space"}
    # 未给命令时默认跑 live_check.py
    cp = _run_inject(payload)
    out = cp.stdout + cp.stderr
    assert cp.returncode == 0, out
    assert "LIVE-OK 1/2 auth" in cp.stdout
    assert "LIVE-OK 2/2 wiki nodes=1" in cp.stdout
    # 合成凭据与 token 均不得外泄
    assert SYNTH_ID not in out and SYNTH_SECRET not in out
    assert "t-synth" not in out
    # mock 服务端确实收到了凭据并被 SDK 正确消费
    assert _MockFeishuHandler.seen["auth"] == {"app_id": SYNTH_ID,
                                               "app_secret": SYNTH_SECRET}
    assert _MockFeishuHandler.seen["wiki_auth"] == "Bearer t-synth"


def test_feishu_client_base_override():
    urls: list[str] = []

    def fake_transport(method, url, payload=None, headers=None, timeout=30, raw=None):
        urls.append(url)
        return {"status": 200,
                "json": {"code": 0, "tenant_access_token": "t", "data": {}}}

    client = FeishuClient(app_id="a", app_secret="b", transport=fake_transport,
                          base="http://127.0.0.1:9/custom-root/")
    client.tenant_token()
    assert urls[0] == "http://127.0.0.1:9/custom-root/auth/v3/tenant_access_token/internal"
    client.request("GET", "/wiki/v2/spaces/x/nodes")
    assert urls[1] == "http://127.0.0.1:9/custom-root/wiki/v2/spaces/x/nodes"
