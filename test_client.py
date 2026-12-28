#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Comprehensive test suite for Code Mode Antigravity v2.1 over MCP stdio JSON-RPC."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(BASE, "server.py")


def main():
    with tempfile.TemporaryDirectory() as tmp_log_dir:
        _run_suite(tmp_log_dir)


def _run_suite(tmp_log_dir):
    env = os.environ.copy()
    env["CODE_MODE_LOG_DIR"] = tmp_log_dir
    proc = subprocess.Popen(
        [sys.executable, "-u", SERVER],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )

    def send_raw(req_id, method, params=None):
        msg = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()

    def recv_raw():
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("Server did not respond: %s" % proc.stderr.read())
        return json.loads(line)

    def rpc(req_id, method, params=None):
        send_raw(req_id, method, params)
        return recv_raw()

    init = rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test"}})
    print("initialize:", init["result"]["serverInfo"], "| protocol:", init["result"]["protocolVersion"])
    assert init["result"]["serverInfo"]["version"] == "2.1.0", init

    tools = [t["name"] for t in rpc(2, "tools/list")["result"]["tools"]]
    print("tools:", tools)
    assert tools == ["py_exec", "py_reset"], tools

    # 1. Basic state + hide [value] None
    r1 = rpc(3, "tools/call", {"name": "py_exec", "arguments": {"code": "import os\nx = 41\nprint(os.getcwd())", "cwd": BASE}})
    t1 = r1["result"]["content"][0]["text"]
    print("py_exec #1:", t1.replace("\n", " | "))
    assert os.path.normcase(BASE) in os.path.normcase(t1)
    assert "[value] None" not in t1, "Should hide [value] None: " + t1

    r2 = rpc(4, "tools/call", {"name": "py_exec", "arguments": {"code": "print(x + 1, os.getcwd())"}})
    t2 = r2["result"]["content"][0]["text"]
    assert "42" in t2 and os.path.normcase(BASE) in os.path.normcase(t2) and "[value] None" not in t2

    # 2. Value still shown when non-None
    r_val = rpc(5, "tools/call", {"name": "py_exec", "arguments": {"code": "x + 1"}})
    assert r_val["result"]["isError"] is False and "[value] 42" in r_val["result"]["content"][0]["text"], r_val

    # 3. Built-in helpers are not preloaded
    r_nohelp = rpc(
        6,
        "tools/call",
        {
            "name": "py_exec",
            "arguments": {"code": "print([n for n in ('find_files', 'grep', 'read_json', 'tree', 'state') if n in globals()])"},
        },
    )
    assert r_nohelp["result"]["isError"] is False and r_nohelp["result"]["content"][0]["text"] == "[]", r_nohelp

    # 4. Smart Overflow -> saved in _last_out
    r_ov = rpc(
        7,
        "tools/call",
        {
            "name": "py_exec",
            "arguments": {
                "code": "print('\\n'.join(f'L{i:04d}_' + 'x'*50 for i in range(600)))",
                "max_chars": 4000,
            },
        },
    )
    t_ov = r_ov["result"]["content"][0]["text"]
    print("overflow len:", len(t_ov))
    assert r_ov["result"]["isError"] is False, t_ov[:300]
    assert "[overflow:" in t_ov and "_last_out" in t_ov and "L0599_" in t_ov, t_ov[-200:]

    r_ov2 = rpc(
        8,
        "tools/call",
        {
            "name": "py_exec",
            "arguments": {"code": "lines = _last_out.splitlines()\nprint(len(lines), lines[300][:10])"},
        },
    )
    t_ov2 = r_ov2["result"]["content"][0]["text"]
    print("_last_out filter:", t_ov2)
    assert "600 L0300_" in t_ov2, t_ov2

    # 4b. Auto-indexed _last_out searchable via SQLite FTS5
    r_fts_ov = rpc(
        801,
        "tools/call",
        {
            "name": "py_exec",
            "arguments": {"code": "print(kb_search('L0300_', source='_last_out', top=2))"},
        },
    )
    t_fts_ov = r_fts_ov["result"]["content"][0]["text"]
    assert r_fts_ov["result"]["isError"] is False and "_last_out" in t_fts_ov and "L0300_" in t_fts_ov, t_fts_ov

    # 4c. kb_index_file + punctuation-safe FTS5 query
    r_idx = rpc(
        802,
        "tools/call",
        {
            "name": "py_exec",
            "arguments": {
                "code": (
                    "info = kb_index_file('README.vi.md')\n"
                    "print('INDEXED:', info['chunks'], info['lines'])\n"
                    "print(kb_search('SQLite-FTS5: kb_search/BM25', source='README.vi.md', top=2))"
                )
            },
        },
    )
    t_idx = r_idx["result"]["content"][0]["text"]
    print("kb_index_file:", t_idx.splitlines()[0])
    assert r_idx["result"]["isError"] is False and "INDEXED:" in t_idx and "FTS5" in t_idx, t_idx

    # 4d. kb_fetch against local offline HTTP server (strips <script>, extracts headings)
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = (
                "<html><head><title>Doc</title><script>var BAD_SCRIPT=1;</script></head>"
                "<body><h1>Proxy Guide</h1><p>Intro text.</p>"
                "<h2>Fix Git Clone</h2><p>Use local proxy port 7890 for git clone.</p></body></html>"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    port = httpd.server_address[1]
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()
    try:
        r_fetch = rpc(
            803,
            "tools/call",
            {
                "name": "py_exec",
                "arguments": {
                    "code": (
                        f"f = kb_fetch('http://127.0.0.1:{port}/guide')\n"
                        "print('HEADINGS:', f['headings'])\n"
                        "print('SEARCH:', kb_search('proxy 7890', source=f['source']))\n"
                        "print('STATS:', kb_stats())"
                    )
                },
            },
        )
    finally:
        httpd.shutdown()
        httpd.server_close()
    t_fetch = r_fetch["result"]["content"][0]["text"]
    print("kb_fetch:", t_fetch.splitlines()[0])
    assert r_fetch["result"]["isError"] is False, t_fetch
    assert "# Proxy Guide" in t_fetch and "## Fix Git Clone" in t_fetch, t_fetch
    assert "7890" in t_fetch and "BAD_SCRIPT" not in t_fetch, t_fetch
    assert "'fts5': True" in t_fetch and "'saved_pct':" in t_fetch, t_fetch

    # 5. Parallel named sessions + isolation
    t0 = time.perf_counter()
    send_raw(9, "tools/call", {"name": "py_exec", "arguments": {"session": "alpha", "code": "import time; tag='A'; time.sleep(0.45); print(tag)"}})
    send_raw(10, "tools/call", {"name": "py_exec", "arguments": {"session": "beta", "code": "import time; tag='B'; time.sleep(0.45); print(tag)"}})
    res_a = recv_raw()
    res_b = recv_raw()
    elapsed = time.perf_counter() - t0
    by_id = {res_a["id"]: res_a, res_b["id"]: res_b}
    print(f"parallel sessions elapsed: {elapsed:.2f}s | alpha={by_id[9]['result']['content'][0]['text']} | beta={by_id[10]['result']['content'][0]['text']}")
    assert by_id[9]["result"]["content"][0]["text"] == "A"
    assert by_id[10]["result"]["content"][0]["text"] == "B"
    assert elapsed < 0.85, f"Expected parallel execution < 0.85s, got {elapsed:.2f}s"

    # Verify isolation between alpha and beta
    r_iso = rpc(11, "tools/call", {"name": "py_exec", "arguments": {"session": "alpha", "code": "print(tag, 'x' in globals())"}})
    assert r_iso["result"]["content"][0]["text"] == "A False", r_iso

    # 6. Worker crash captures real stderr
    r_crash = rpc(
        12,
        "tools/call",
        {
            "name": "py_exec",
            "arguments": {"session": "beta", "code": "import os; os.write(2, b'FATAL_NATIVE_BOOM\\n'); os._exit(2)"},
        },
    )
    t_crash = r_crash["result"]["content"][0]["text"]
    print("crash stderr capture:", t_crash.replace("\n", " | "))
    assert r_crash["result"]["isError"] is True and "FATAL_NATIVE_BOOM" in t_crash, t_crash

    # 7. Error handling & bad cwd & timeout
    r_bad = rpc(13, "tools/call", {"name": "py_exec", "arguments": {"code": "1", "cwd": os.path.join(BASE, "_no_such_dir_")}})
    assert r_bad["result"]["isError"] is True

    r_to = rpc(14, "tools/call", {"name": "py_exec", "arguments": {"session": "beta", "code": "import time; time.sleep(3)", "timeout": 1}})
    assert r_to["result"]["isError"] is True and "Timed out" in r_to["result"]["content"][0]["text"]

    # 8. Reset single session vs all sessions
    r_rst1 = rpc(15, "tools/call", {"name": "py_reset", "arguments": {"session": "alpha"}})
    assert "alpha" in r_rst1["result"]["content"][0]["text"]
    r_chk = rpc(16, "tools/call", {"name": "py_exec", "arguments": {"session": "alpha", "code": "print('tag' in globals())"}})
    assert r_chk["result"]["content"][0]["text"] == "False"

    r_rst_all = rpc(17, "tools/call", {"name": "py_reset", "arguments": {"session": "*"}})
    assert "All" in r_rst_all["result"]["content"][0]["text"]
    r_chk_def = rpc(18, "tools/call", {"name": "py_exec", "arguments": {"code": "print('x' in globals())"}})
    assert r_chk_def["result"]["content"][0]["text"] == "False"

    proc.stdin.close()
    proc.wait(timeout=10)
    print("server exit:", proc.returncode)
    assert proc.returncode == 0

    # 9. Verify ONE log file per agent session, named after clientInfo, with all runs appended
    day_dirs = [os.path.join(tmp_log_dir, d) for d in os.listdir(tmp_log_dir)]
    assert len(day_dirs) == 1 and os.path.isdir(day_dirs[0]), day_dirs
    logged_files = sorted(os.listdir(day_dirs[0]))
    assert len(logged_files) == 1 and logged_files[0].startswith("test_"), logged_files
    with open(os.path.join(day_dirs[0], logged_files[0]), "r", encoding="utf-8") as fh:
        log_txt = fh.read()
    assert log_txt.startswith("Agent: test |"), log_txt[:80]
    assert log_txt.count("py-session=") >= 10, log_txt.count("py-session=")
    assert "x = 41" in log_txt and "| OK" in log_txt and "[STDOUT]" in log_txt, log_txt
    assert "overflow:" in log_txt and "saved " in log_txt, log_txt
    print("session log verified:", logged_files[0], log_txt.count("py-session="), "runs")

    print("ALL V2.1 CHECKS PASSED")


if __name__ == "__main__":
    main()
