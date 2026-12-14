"""Mô-đun [5] — Nén & tổ chức ngữ cảnh gửi cho LLM ở mỗi bước (`harness/agent/compress_context.py`)."""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Mapping

from harness.runtime.types import Snapshot, StepContext

# Số hành động gần nhất được giữ trong nhật ký. Hành động hỏng hoặc bị chặn được giữ lại dù cũ hơn.
_KEEP_RECENT_ACTIONS = 6
_LOG_FIELDS = ("step", "action_type", "name", "region")
_PROBLEM_FIELDS = ("gate_verdict", "error_code", "detail")
_WHEEL_NOISE = frozenset("0123456789▲▼")


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _rows(items: list) -> str:
    """Mảng JSON, mỗi phần tử một dòng."""
    return "[\n" + ",\n".join(_compact(i) for i in items) + "\n]" if items else "[]"


def _rewrite(prompt: str, pattern: str, build: Callable[[Any], str]) -> str:
    """Thay khối JSON nằm giữa nhóm 1 và nhóm 3. Đọc không được thì giữ nguyên khối đó."""

    def swap(match: re.Match) -> str:
        try:
            body = build(json.loads(match.group(2)))
        except (ValueError, TypeError, AttributeError):
            return match.group(0)
        return match.group(1) + body + match.group(3)

    return re.sub(pattern, swap, prompt, count=1, flags=re.DOTALL)


def _slim_progress(log: dict) -> str:
    actions = log.get("tried_actions_log") or []
    cutoff = len(actions) - _KEEP_RECENT_ACTIONS
    kept = []
    for index, action in enumerate(actions):
        failed = not action.get("ok", True) or action.get("gate_verdict", "ALLOW") != "ALLOW"
        if index < cutoff and not failed:
            continue
        fields = _LOG_FIELDS + (_PROBLEM_FIELDS if failed else ())
        kept.append({k: action[k] for k in fields if action.get(k) not in (None, "")})
    head = {k: v for k, v in log.items() if k != "tried_actions_log"}
    return f"{_compact(head)}\ntried_actions_log: {_rows(kept)}"


_AX_FIELD = re.compile(r'^(\s*)-\s+(combobox|textbox|checkbox)\s+"([^"]*)"([^:\n]*)(?::\s*(.*))?$')
_AX_SELECTED = re.compile(r'^\s*-\s+option\s+"([^"]*)"\s+\[selected\]')
_SECRET_AUTOCOMPLETE = frozenset({"one-time-code", "current-password", "new-password"})


def field_values(ax_tree: str) -> dict[str, str]:
    """Giá trị đang có trên trang của mỗi ô (ô chọn, ô chữ, ô tích), đọc từ cây trợ năng.

    `interactive_refs` không chứa giá trị, nên model không biết ô nào đã điền và hay làm lại.
    """
    values: dict[str, str] = {}
    combobox = None
    for line in ax_tree.split("\n"):
        field = _AX_FIELD.match(line)
        if field:
            _, role, name, attrs, text = field.groups()
            combobox = name if role == "combobox" else None
            if role == "textbox":
                values[name] = (text or "").strip().strip('"')
            elif role == "checkbox":
                values[name] = "đã tích" if "[checked" in attrs else "chưa tích"
            continue
        selected = _AX_SELECTED.match(line)
        if selected and combobox is not None:
            values[combobox] = selected.group(1)
    return values


def _slim_refs(refs: list, values: Mapping[str, str], secret: set) -> str:
    # input_type "button"/"submit" không thêm thông tin gì ngoài role="button".
    rows = []
    for ref in refs:
        row = {k: v for k, v in ref.items() if not (k == "input_type" and v in ("button", "submit"))}
        name = str(ref.get("name") or "")
        if name in values and name not in secret:
            row["current_value"] = values[name]
        rows.append(row)
    return _rows(rows)


def _slim_text(text: str, names: set, has_wheels: bool) -> str:
    """Bỏ dòng trống, dòng chỉ lặp lại tên phần tử, và các dãy số của bánh khóa."""
    lines = []
    for line in text.split("\n"):
        bare = line.strip()
        if not bare or bare in names or (has_wheels and bare in _WHEEL_NOISE):
            continue
        lines.append(line)
    return "\n".join(lines)


def _drop_open_closeup_note(prompt: str, names: set) -> str:
    """Tấm cận cảnh đang mở đã có đầy đủ trong `visible_text`, bỏ bản tóm tắt trùng của nó."""
    for name in names:
        if name.startswith("Cất lại:"):
            title = re.escape(name.removeprefix("Cất lại:").strip())
            prompt = re.sub(
                rf"\n- \[{title}\]: .*?(?=\n- \[|\n\nCác trường đã điền)",
                "",
                prompt,
                count=1,
                flags=re.DOTALL,
            )
    return prompt


def compress_context(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    default_prompt: str,
) -> str:
    """Viết gọn `default_prompt` mà không bỏ dữ kiện: mọi `ref`, `<delegation>`, `<verified_facts>`,
    giả thuyết, cảnh báo và chữ trên trang đều còn. Khối nào không nhận ra được thì giữ nguyên.
    """
    refs = snapshot.get("refs") or []
    names = {str(r.get("name") or "").strip() for r in refs} - {""}
    has_wheels = any(name.startswith("Bánh số") for name in names)

    out = _drop_open_closeup_note(default_prompt, names)
    for tag in ("delegation", "route_and_tools", "verified_facts"):
        out = _rewrite(out, rf"(<{tag}>\n)(.*?)(\n</{tag}>)", _compact)
    out = _rewrite(out, r"(<progress_log>\n)(.*?)(\n</progress_log>)", _slim_progress)
    # Không bao giờ chép giá trị ô bí mật (mật khẩu, mã OTP) vào prompt.
    secret = {
        str(r.get("name") or "") for r in refs
        if r.get("autocomplete") in _SECRET_AUTOCOMPLETE or r.get("input_type") == "password"
    }
    values = field_values(str(snapshot.get("ax_tree") or ""))
    out = _rewrite(
        out,
        r"(\ninteractive_refs:\n)(\[.*\])(\n</current_snapshot>)",
        lambda items: _slim_refs(items, values, secret),
    )
    out = re.sub(
        r"(\nvisible_text:\n)(.*?)(\n\ninteractive_refs:)",
        lambda m: m.group(1) + _slim_text(m.group(2), names, has_wheels) + m.group(3),
        out,
        count=1,
        flags=re.DOTALL,
    )
    out = re.sub(
        r"(<room_context>\n)(.*?)(\n</room_context>)",
        lambda m: m.group(1) + _slim_text(m.group(2), names, has_wheels) + m.group(3),
        out,
        count=1,
        flags=re.DOTALL,
    )
    return out
