# Code Mode (`py_exec`)

PRIORITIZE TOKEN EFFICIENCY & BATCHING (`py_exec`):
- Batch multi-file reads, searches, filtering, JSON/CSV/SQLite inspection, and repetitive checks into **one `py_exec` call** (pass `cwd` on the first call) instead of scattered `read_file` / `run_command` calls.
- Print only concise summaries or key lines. If stdout exceeds `max_chars` (default 6,000), full output is saved in `_last_out` and auto-indexed in SQLite FTS5 — use `print(kb_search("..."))` or filter `_last_out` instead of re-running heavy work.
- For large logs, long docs, or web pages, call `kb_index_file(path)` / `kb_fetch(url)` then `print(kb_search("..."))` to retrieve only top relevant chunks. Use `kb_stats()` to check indexing and overflow savings.
- Reuse variables across calls; use `session="<name>"` to isolate parallel work; call `py_reset` (or `session="*"`) when switching tasks or freeing RAM.
- Keep dedicated tools for single-file edits (`edit_file`), browser work, and long-running CLI/server commands (`run_command`).
