#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Persistent Python worker for Code Mode Antigravity v2.

Features:
  - Preserves variables, imports, and functions across calls
  - Hides redundant [value] None outputs
  - Smart Overflow: saves long stdout into `_last_out` and returns head+tail preview
  - Bounded linecache so long sessions do not leak memory
"""
import ast
import io
import json
import linecache
import os
import sys
import traceback

sys.stdout.reconfigure(encoding="utf-8", newline="\n")
sys.stdin.reconfigure(encoding="utf-8")

DEFAULT_MAX_CHARS = 12000
HARD_MAX_CHARS = 50000
MAX_LINECACHE_ENTRIES = 50

STATE = {"__name__": "__main__"}
_EXEC_SEQ = 0
_CACHE_KEYS = []


def _smart_overflow(text, limit):
    """Save overflowing stdout into `_last_out` and return a clean head+tail preview."""
    if len(text) <= limit:
        return text
    STATE["_last_out"] = text
    total_lines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
    half = max(200, int(limit * 0.45))
    head = text[:half]
    tail = text[-half:]
    head_nl = head.rfind("\n")
    if head_nl > 0:
        head = head[:head_nl]
    tail_nl = tail.find("\n")
    if tail_nl != -1 and tail_nl + 1 < len(tail):
        tail = tail[tail_nl + 1 :]
    note = (
        "\n... [overflow: %d chars / %d lines saved in _last_out; "
        "showing head+tail — filter _last_out in next py_exec] ...\n"
    ) % (len(text), total_lines)
    return head + note + tail


def execute(code, cwd=None, max_chars=DEFAULT_MAX_CHARS):
    global _EXEC_SEQ
    out_buf = io.BytesIO()
    err_buf = io.BytesIO()
    out = io.TextIOWrapper(out_buf, encoding="utf-8", errors="replace", newline="\n")
    err = io.TextIOWrapper(err_buf, encoding="utf-8", errors="replace", newline="\n")
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out, err
    value = None
    has_value = False
    ok = True
    try:
        if cwd:
            os.chdir(cwd)
        _EXEC_SEQ += 1
        filename = "<py_exec_%d>" % _EXEC_SEQ
        linecache.cache[filename] = (len(code), None, code.splitlines(keepends=True), filename)
        _CACHE_KEYS.append(filename)
        while len(_CACHE_KEYS) > MAX_LINECACHE_ENTRIES:
            old_key = _CACHE_KEYS.pop(0)
            linecache.cache.pop(old_key, None)

        tree_ast = ast.parse(code, filename, "exec")
        last_expr = None
        if tree_ast.body and isinstance(tree_ast.body[-1], ast.Expr):
            last_expr = tree_ast.body.pop()
        if tree_ast.body:
            exec(compile(tree_ast, filename, "exec"), STATE)
        if last_expr is not None:
            value = eval(compile(ast.Expression(last_expr.value), filename, "eval"), STATE)
            has_value = value is not None
    except BaseException:
        ok = False
        traceback.print_exc()
    finally:
        for stream in (out, err):
            if not stream.closed:
                stream.flush()
        sys.stdout, sys.stderr = old_out, old_err

    try:
        limit = int(max_chars)
    except (TypeError, ValueError):
        limit = DEFAULT_MAX_CHARS
    limit = max(500, min(limit, HARD_MAX_CHARS))

    stdout_text = _smart_overflow(out_buf.getvalue().decode("utf-8", "replace"), limit)
    stderr_text = err_buf.getvalue().decode("utf-8", "replace")
    return {
        "ok": ok,
        "stdout": stdout_text,
        "stderr": stderr_text,
        "value": repr(value)[:20000] if has_value else None,
        "has_value": has_value,
    }


def main():
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            request = json.loads(raw)
        except ValueError:
            sys.stdout.write(json.dumps({"ok": False, "error": "Invalid JSON"}, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        result = execute(
            request.get("code") or "",
            request.get("cwd") or None,
            request.get("max_chars", DEFAULT_MAX_CHARS),
        )
        sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
