# Code Mode (`py_exec`)
ƯU TIÊN TỐI ƯU TOKEN & LƯỢT GỌI MODEL (`py_exec` / `code-mode`):
- Gom các thao tác đọc nhiều tệp, tìm kiếm, lọc dữ liệu, kiểm tra JSON/CSV hoặc các bước kiểm tra lặp đi lặp lại vào **một lần gọi `py_exec`** (truyền `cwd` ở lần gọi đầu tiên), thay vì gọi rời rạc nhiều lượt `read_file`/`run_command`.
- Chỉ dùng `py_exec` để đọc/lọc/kiểm tra/tính toán hàng loạt; sửa 1 file vẫn dùng `edit_file`, web dùng tool trình duyệt, lệnh CLI/server vẫn dùng `run_command`.
- Batch multi-file reads, filtering, JSON/CSV inspection, or repetitive checks into **one `py_exec` call** (pass `cwd` on the first call).
- Only `print()` summaries or key lines. If stdout exceeds `max_chars` (default 12,000), the full output is saved in `_last_out` — filter `_last_out` in the next call instead of re-running heavy work.
- Reuse variables across calls; pass `session="<name>"` to isolate parallel work; call `py_reset` (or `session="*"`) when switching tasks or clearing heavy RAM.
- Keep using dedicated tools for single-file edits (`edit_file`), browser work, or long-running shell commands (`run_command`).
