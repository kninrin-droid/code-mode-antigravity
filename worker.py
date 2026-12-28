#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Persistent Python worker for Code Mode Antigravity v2.1.

Features:
  - Preserves variables, imports, and functions across calls
  - Hides redundant [value] None outputs
  - Smart Overflow: saves long stdout into `_last_out` and auto-indexes it into SQLite FTS5
  - Zero-dependency local FTS5 knowledge base helpers:
      kb_index, kb_index_file, kb_search, kb_fetch, kb_stats
  - Bounded linecache so long sessions do not leak memory
"""
import ast
from html.parser import HTMLParser
import io
import json
import linecache
import os
import re
import sqlite3
import sys
import traceback
import urllib.parse
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", newline="\n")
sys.stdin.reconfigure(encoding="utf-8")

DEFAULT_MAX_CHARS = 6000
HARD_MAX_CHARS = 50000
MAX_LINECACHE_ENTRIES = 50
DEFAULT_CHUNK_CHARS = 1200


class _HTMLToMarkdown(HTMLParser):
    """Lightweight stdlib HTML-to-text extractor keeping headings and dropping script/style."""

    SKIP_TAGS = {"script", "style", "noscript", "svg", "head"}
    BLOCK_TAGS = {"p", "div", "section", "article", "li", "tr", "br", "pre", "blockquote"}
    HEADING_TAGS = {"h1": "#", "h2": "##", "h3": "###", "h4": "####", "h5": "#####", "h6": "######"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._heading_prefix = None
        self._heading_buf = []
        self._parts = []
        self.headings = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if t in self.HEADING_TAGS:
            self._heading_prefix = self.HEADING_TAGS[t]
            self._heading_buf = []
            self._parts.append("\n")
        elif t in self.BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in self.SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1
            return
        if self._skip_depth:
            return
        if t in self.HEADING_TAGS and self._heading_prefix:
            title = " ".join("".join(self._heading_buf).split())
            if title:
                line = "%s %s" % (self._heading_prefix, title)
                self.headings.append(line)
                self._parts.append("\n%s\n" % line)
            self._heading_prefix = None
            self._heading_buf = []
        elif t in self.BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data):
        if self._skip_depth:
            return
        if self._heading_prefix is not None:
            self._heading_buf.append(data)
        else:
            self._parts.append(data)

    def get_text(self):
        raw = "".join(self._parts)
        lines = [" ".join(line.split()) for line in raw.splitlines()]
        cleaned = []
        prev_blank = False
        for line in lines:
            if not line:
                if not prev_blank:
                    cleaned.append("")
                prev_blank = True
            else:
                cleaned.append(line)
                prev_blank = False
        return "\n".join(cleaned).strip()


def _chunk_text(text, max_chunk=DEFAULT_CHUNK_CHARS):
    """Split text into line-tracked chunks, respecting Markdown headings and fenced code blocks."""
    lines = text.splitlines()
    if not lines:
        return []
    chunks = []
    buf = []
    buf_len = 0
    start_line = 1
    heading = ""
    in_fence = False

    def flush(end_line):
        nonlocal buf, buf_len, start_line
        body = "\n".join(buf).strip()
        if body:
            chunks.append((heading, body, "L%d-L%d" % (start_line, end_line)))
        buf = []
        buf_len = 0
        start_line = end_line + 1

    for idx, line in enumerate(lines, 1):
        stripped = line.lstrip()
        if stripped.startswith("```"):
            in_fence = not in_fence
        if not in_fence and re.match(r"^#{1,6}\s+\S", stripped):
            if buf:
                flush(idx - 1)
            heading = stripped[:160]
        buf.append(line)
        buf_len += len(line) + 1
        # Keep fenced code blocks intact up to 2x max_chunk before forcing a split.
        limit = max_chunk * 2 if in_fence else max_chunk
        if buf_len >= limit:
            flush(idx)
    if buf:
        flush(len(lines))
    return chunks


class _LocalKB:
    """In-memory SQLite FTS5 knowledge base (zero dependencies, automatic fallback if FTS5 absent)."""

    def __init__(self):
        self._conn = None
        self._fts5 = False
        self._fallback = []  # [(source, heading, body, line_range)]
        self.searches = 0
        self.raw_overflow_chars = 0
        self.sent_overflow_chars = 0

    def _ensure_db(self):
        if self._conn is not None or self._fallback:
            return
        try:
            conn = sqlite3.connect(":memory:")
            conn.execute(
                "CREATE VIRTUAL TABLE chunks USING fts5("
                "source, heading, body, line_range UNINDEXED)"
            )
            self._conn = conn
            self._fts5 = True
        except sqlite3.OperationalError:
            # shortcut: Python built without FTS5 falls back to token scoring in RAM
            self._conn = None
            self._fts5 = False

    def index(self, source, text, replace=True, chunk_chars=DEFAULT_CHUNK_CHARS):
        if not isinstance(source, str) or not source.strip():
            raise ValueError("source must be a non-empty string")
        source = source.strip()
        text = "" if text is None else str(text)
        self._ensure_db()
        chunks = _chunk_text(text, max_chunk=max(300, int(chunk_chars)))
        if self._fts5:
            if replace:
                self._conn.execute("DELETE FROM chunks WHERE source = ?", (source,))
            if chunks:
                self._conn.executemany(
                    "INSERT INTO chunks(source, heading, body, line_range) VALUES (?, ?, ?, ?)",
                    [(source, h, b, lr) for h, b, lr in chunks],
                )
            self._conn.commit()
        else:
            if replace:
                self._fallback = [row for row in self._fallback if row[0] != source]
            for h, b, lr in chunks:
                self._fallback.append((source, h, b, lr))
        return {"source": source, "chunks": len(chunks), "chars": len(text)}

    def index_file(self, path, source=None, encoding="utf-8", replace=True):
        abs_path = os.path.abspath(path)
        with open(abs_path, "r", encoding=encoding, errors="replace") as fh:
            text = fh.read()
        src = source or os.path.basename(abs_path)
        info = self.index(src, text, replace=replace)
        info["path"] = abs_path
        info["lines"] = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
        return info

    def fetch(self, url, source=None, timeout=15):
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in ("http", "https"):
            raise ValueError("kb_fetch only supports http:// and https:// URLs")
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "code-mode-antigravity/2.1 (+local-fts5)"},
        )
        with urllib.request.urlopen(req, timeout=max(1, min(int(timeout), 60))) as resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            raw = resp.read(5 * 1024 * 1024)  # 5 MB safety cap
            charset = resp.headers.get_content_charset() or "utf-8"
        decoded = raw.decode(charset, errors="replace")
        headings = []
        if "html" in ctype or "<html" in decoded[:500].lower():
            parser = _HTMLToMarkdown()
            parser.feed(decoded)
            text = parser.get_text()
            headings = parser.headings[:20]
        else:
            text = decoded
            headings = [
                ln.strip()[:120]
                for ln in text.splitlines()
                if re.match(r"^#{1,6}\s+\S", ln.lstrip())
            ][:20]
        src = source or (parsed.netloc + (parsed.path or "/"))[:120]
        info = self.index(src, text, replace=True)
        info["url"] = url
        info["headings"] = headings
        return info

    def _query_fts5(self, tokens, top, source):
        for joiner in (" AND ", " OR "):
            expr = joiner.join('"%s"' % t.replace('"', '""') for t in tokens)
            if source:
                sql = (
                    "SELECT source, heading, body, line_range FROM chunks "
                    "WHERE chunks MATCH ? AND source = ? ORDER BY bm25(chunks) LIMIT ?"
                )
                rows = self._conn.execute(sql, (expr, source, top)).fetchall()
            else:
                sql = (
                    "SELECT source, heading, body, line_range FROM chunks "
                    "WHERE chunks MATCH ? ORDER BY bm25(chunks) LIMIT ?"
                )
                rows = self._conn.execute(sql, (expr, top)).fetchall()
            if rows:
                return rows
        return []

    def search(self, query, top=5, source=None, max_chars=4000):
        self.searches += 1
        tokens = re.findall(r"\w+", str(query or ""), re.UNICODE)
        if not tokens:
            return "(empty query)"
        top = max(1, min(int(top or 5), 25))
        max_chars = max(500, min(int(max_chars or 4000), HARD_MAX_CHARS))

        rows = []
        if self._fts5 and self._conn is not None:
            rows = self._query_fts5(tokens, top, source)
        elif self._fallback:
            low_tokens = [t.lower() for t in tokens]
            scored = []
            for row in self._fallback:
                if source and row[0] != source:
                    continue
                hay = (row[1] + "\n" + row[2]).lower()
                score = sum(hay.count(t) for t in low_tokens)
                if score > 0:
                    scored.append((score, row))
            scored.sort(key=lambda item: item[0], reverse=True)
            rows = [row for _, row in scored[:top]]

        if not rows:
            return "(no matches for %r)" % query

        out = []
        total = 0
        for idx, (src, heading, body, lr) in enumerate(rows, 1):
            hdr = "[#%d %s | %s%s]" % (idx, src, lr, (" | " + heading) if heading else "")
            block = hdr + "\n" + body
            if total + len(block) > max_chars and out:
                out.append("... [truncated remaining matches at %d chars]" % max_chars)
                break
            out.append(block)
            total += len(block) + 2
        return "\n\n".join(out)

    def stats(self):
        sources = 0
        chunks = 0
        indexed_chars = 0
        if self._fts5 and self._conn is not None:
            row = self._conn.execute(
                "SELECT COUNT(DISTINCT source), COUNT(*), COALESCE(SUM(LENGTH(body)), 0) FROM chunks"
            ).fetchone()
            sources, chunks, indexed_chars = row[0], row[1], row[2]
        elif self._fallback:
            sources = len({r[0] for r in self._fallback})
            chunks = len(self._fallback)
            indexed_chars = sum(len(r[2]) for r in self._fallback)
        saved_pct = 0.0
        if self.raw_overflow_chars > 0:
            saved_pct = round((1.0 - self.sent_overflow_chars / self.raw_overflow_chars) * 100.0, 1)
        return {
            "fts5": self._fts5,
            "sources": sources,
            "chunks": chunks,
            "indexed_chars": indexed_chars,
            "searches": self.searches,
            "raw_overflow_chars": self.raw_overflow_chars,
            "sent_overflow_chars": self.sent_overflow_chars,
            "saved_pct": saved_pct,
        }


KB = _LocalKB()

STATE = {
    "__name__": "__main__",
    "kb_index": KB.index,
    "kb_index_file": KB.index_file,
    "kb_search": KB.search,
    "kb_fetch": KB.fetch,
    "kb_stats": KB.stats,
}
_EXEC_SEQ = 0
_CACHE_KEYS = []


def _smart_overflow(text, limit):
    """Save overflowing stdout into `_last_out`, auto-index into FTS5, and return head+tail preview."""
    raw_len = len(text)
    if raw_len <= limit:
        return text, raw_len
    STATE["_last_out"] = text
    KB.index("_last_out", text, replace=True)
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
        "\n... [overflow: %d chars / %d lines saved in _last_out & indexed in FTS5 — "
        "use print(kb_search('...')) or filter _last_out] ...\n"
    ) % (raw_len, total_lines)
    preview = head + note + tail
    KB.raw_overflow_chars += raw_len
    KB.sent_overflow_chars += len(preview)
    return preview, raw_len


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

    stdout_text, raw_stdout_chars = _smart_overflow(
        out_buf.getvalue().decode("utf-8", "replace"), limit
    )
    stderr_text = err_buf.getvalue().decode("utf-8", "replace")
    return {
        "ok": ok,
        "stdout": stdout_text,
        "stderr": stderr_text,
        "value": repr(value)[:20000] if has_value else None,
        "has_value": has_value,
        "raw_stdout_chars": raw_stdout_chars,
        "sent_stdout_chars": len(stdout_text),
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
