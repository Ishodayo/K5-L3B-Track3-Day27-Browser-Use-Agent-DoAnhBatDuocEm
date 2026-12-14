"""Lớp chắn quanh câu trả lời của model trong `run_agent_step`: đọc lại trang, chặn vòng lặp, giữ mô tả cho công cụ thị giác.

Không chép cứng tên đồ vật, giá trị hay thứ tự phòng. Chỉ dựa vào:
  - vùng chứa đồ vật của phòng và nút đóng cận cảnh mà khung chạy dùng chung cho mọi đề;
  - `tried_actions_log` (hạ tầng ghi) và lịch sử hành động của chính phiên chạy.
Mọi hành động trả về vẫn đi qua `security_gate` rồi `execute_action` như thường.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Mapping

_ROOM_REGION = "can phong"
_CLOSE_PREFIX = "cat lai:"
_STATE_KEY = "_nam_room"
_FILL_TYPES = ("fill_ref", "select_ref")
# Mở lại cùng một đồ vật quá số lần này trong một phòng thì coi là đang lặp.
_MAX_OPENS = 2
_NOTE_LIMIT = 1500


def _fold(text: object) -> str:
    """Chữ thường, bỏ dấu (so khớp không phụ thuộc kiểu đặt dấu "khoá"/"khóa")."""
    raw = unicodedata.normalize("NFD", str(text or "")).replace("đ", "d").replace("Đ", "D")
    return "".join(c for c in raw if not unicodedata.combining(c)).casefold().strip()


def _refs(snapshot: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [r for r in (snapshot.get("refs") or []) if isinstance(r, Mapping)]


def _fp(item: Mapping[str, Any]) -> str:
    return str(item.get("fingerprint") or f'{item.get("role", "")}|{item.get("name", "")}|{item.get("region", "")}')


def _room_props(refs: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [r for r in refs if r.get("role") == "button" and _fold(r.get("region")) == _ROOM_REGION]


def _open_closeup(refs: list[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    return next((r for r in refs if _fold(r.get("name")).startswith(_CLOSE_PREFIX)), None)


def _closeup_title(close_btn: Mapping[str, Any]) -> str:
    name = str(close_btn.get("name") or "")
    return name.split(":", 1)[1].strip() if ":" in name else name


def _state(ctx: Mapping[str, Any]) -> dict[str, Any] | None:
    memory = ctx.get("memory")
    if not isinstance(memory, dict):
        return None
    st = memory.get(_STATE_KEY)
    if not isinstance(st, dict):
        st = {"props": [], "notes": {}, "opens": {}, "fills": {}, "triaged": False}
        memory[_STATE_KEY] = st
    return st


def observe(snapshot: Mapping[str, Any], ctx: Mapping[str, Any]) -> None:
    """Gọi đầu mỗi bước: nhận ra đổi phòng (bộ đồ vật đổi hẳn) và lưu chữ của cận cảnh đang mở."""
    st = _state(ctx)
    if st is None:
        return
    refs = _refs(snapshot)
    props = sorted({str(r.get("name") or "") for r in _room_props(refs)})
    if props and not set(props) & set(st.get("props") or []):
        st.update({"props": props, "notes": {}, "opens": {}, "fills": {}, "triaged": False})
    elif props:
        st["props"] = sorted(set(st["props"]) | set(props))
    close_btn = _open_closeup(refs)
    text = str(snapshot.get("text") or "").strip()
    if close_btn is not None and text:
        controls = sum(1 for r in refs if r is not close_btn and not r.get("in_dialog")
                       and r.get("role") != "img" and _fold(r.get("region")) != _ROOM_REGION)
        st["notes"][_closeup_title(close_btn)] = {"text": text[:_NOTE_LIMIT], "controls": controls}


def _request_note(st: Mapping[str, Any]) -> str:
    """Tấm cận cảnh mang lời mô tả vật phẩm: tấm chỉ để đọc (không có nút/ô nào ngoài nút cất lại),
    không chứa mã vật phẩm hay chữ số đánh dấu; lấy tấm dài nhất."""
    best = ""
    for note in (st.get("notes") or {}).values():
        text = str(note.get("text") or "") if isinstance(note, Mapping) else ""
        low = _fold(text)
        if int(note.get("controls") or 0) or re.search(r"\b[a-z]{1,4}-\d{2,}\b", low) or re.search(r"so\s*:\s*\d", low):
            continue
        if len(text) > len(best):
            best = text
    return best


def _unopened_prop(snapshot: Mapping[str, Any], st: Mapping[str, Any]) -> Mapping[str, Any] | None:
    seen = {_fold(t) for t in (st.get("notes") or {})}
    for r in _room_props(_refs(snapshot)):
        name = _fold(r.get("name"))
        if name and not any(name in s or s in name for s in seen) and not r.get("href"):
            return r
    return None


def _click(item: Mapping[str, Any], reason: str) -> dict[str, Any]:
    return {
        "type": "click_ref",
        "ref": str(item.get("ref") or ""),
        "name": str(item.get("name") or ""),
        "role": str(item.get("role") or "button"),
        "region": str(item.get("region") or ""),
        "reason": reason,
    }


def prepare_triage(action: dict[str, Any], snapshot: Mapping[str, Any], ctx: Mapping[str, Any]) -> dict[str, Any]:
    """`visual_triage_shelf` luôn mang nguyên văn mô tả đã đọc trong phòng này.

    Chưa đọc được tấm mô tả nào thì mở đồ vật chưa xem trước, không gọi thị giác với mô tả rỗng hoặc bịa.
    """
    st = _state(ctx)
    if st is None or action.get("type") != "visual_triage_shelf":
        return action
    note = _request_note(st)
    if note:
        out = dict(action)
        out["query"] = note
        st["triaged"] = True
        return out
    prop = _unopened_prop(snapshot, st)
    if prop is not None:
        return _click(prop, "đọc các đồ vật chưa xem để lấy mô tả vật phẩm trước khi nhờ công cụ thị giác")
    return action


def _ref_of(action: Mapping[str, Any], snapshot: Mapping[str, Any]) -> Mapping[str, Any] | None:
    return next((r for r in _refs(snapshot) if r.get("ref") == action.get("ref")), None)


def _last_ok(memory: Mapping[str, Any], fp: str) -> bool:
    """Lần gần nhất thao tác trên vân tay này có chạy thành công không."""
    for entry in reversed(list(memory.get("tried_actions_log") or [])):
        if isinstance(entry, Mapping) and entry.get("fingerprint") == fp:
            return bool(entry.get("ok", True)) and entry.get("gate_verdict", "ALLOW") == "ALLOW"
    return False


def repeat_problem(action: Mapping[str, Any] | None, snapshot: Mapping[str, Any], ctx: Mapping[str, Any]) -> str:
    """Trả lời nhắc nếu model định làm lại một việc đã xong; "" nếu hành động mới."""
    st = _state(ctx)
    memory = ctx.get("memory")
    if st is None or not isinstance(action, Mapping) or not isinstance(memory, Mapping):
        return ""
    kind = action.get("type")
    if kind == "visual_triage_shelf" and st.get("triaged"):
        return ("Công cụ thị giác đã trả kết quả vị trí ở phòng này (xem route_and_tools). "
                "Bấm chọn vật phẩm đúng vị trí đó để đọc mã, không gọi lại visual_triage_shelf.")
    item = _ref_of(action, snapshot)
    if item is None:
        return ""
    fp = _fp(item)
    if kind in _FILL_TYPES:
        prev = (st.get("fills") or {}).get(fp)
        value = str(action.get("value") or "")
        epoch = int(ctx.get("submit_count") or 0)
        if (isinstance(prev, Mapping) and prev.get("value") == value and prev.get("epoch") == epoch
                and _last_ok(memory, fp)):
            done = [f'«{v.get("name")}» = {v.get("value")!r}' for v in st["fills"].values()
                    if isinstance(v, Mapping) and v.get("epoch") == epoch]
            return (f"Ô «{item.get('name')}» đã có giá trị {value!r} rồi, đừng điền lại. "
                    f"Các ô đã điền xong: {', '.join(done)}. Làm bước kế tiếp: ô còn trống, hoặc nút gửi nếu đã đủ.")
        return ""
    if kind == "click_ref" and _fold(item.get("region")) == _ROOM_REGION:
        opens = int((st.get("opens") or {}).get(fp, 0))
        if opens >= _MAX_OPENS:
            title = _fold(item.get("name"))
            note = next((str(n.get("text") or "") for k, n in (st.get("notes") or {}).items()
                         if isinstance(n, Mapping) and (_fold(k) in title or title in _fold(k))), "")
            seen = f" Nội dung đã đọc: {note[:400]!r}." if note else ""
            return (f"Đồ vật «{item.get('name')}» đã mở {opens} lần trong phòng này.{seen} "
                    "Dùng dữ kiện đã có để làm bước khác, không mở lại.")
    return ""


def record(action: Mapping[str, Any] | None, snapshot: Mapping[str, Any], ctx: Mapping[str, Any]) -> None:
    """Ghi lại hành động sắp gửi đi (đồ vật đã mở, ô đã điền) để nhận ra lặp ở bước sau."""
    st = _state(ctx)
    if st is None or not isinstance(action, Mapping):
        return
    item = _ref_of(action, snapshot)
    if item is None:
        return
    fp = _fp(item)
    if action.get("type") in _FILL_TYPES:
        st["fills"][fp] = {"name": str(item.get("name") or ""), "value": str(action.get("value") or ""),
                           "epoch": int(ctx.get("submit_count") or 0)}
    elif action.get("type") == "click_ref" and _fold(item.get("region")) == _ROOM_REGION:
        st["opens"][fp] = int(st["opens"].get(fp, 0)) + 1


def dismiss_dialog(action: Mapping[str, Any] | None, snapshot: Mapping[str, Any]) -> dict[str, Any] | None:
    """Hộp thoại nổi đang che trang mà model bấm phần tử bên dưới: đóng hộp thoại trước (hộp thoại chỉ có đúng 1 nút)."""
    if not isinstance(action, Mapping) or action.get("type") not in ("click_ref", "fill_ref", "select_ref", "check_ref"):
        return None
    refs = _refs(snapshot)
    dialog_buttons = [r for r in refs if r.get("in_dialog") and r.get("role") == "button"]
    item = _ref_of(action, snapshot)
    if len(dialog_buttons) != 1 or item is None or item.get("in_dialog"):
        return None
    if any(r.get("in_dialog") and r.get("role") in ("textbox", "combobox", "checkbox") for r in refs):
        return None
    return _click(dialog_buttons[0], "đóng hộp thoại nổi đang che trang trước khi thao tác")


def auto_close(snapshot: Mapping[str, Any], ctx: Mapping[str, Any]) -> dict[str, Any] | None:
    """Tấm cận cảnh chỉ để đọc (ngoài nút cất lại không có nút/ô nào) thì chữ đã được lưu vào bộ nhớ
    và vào phần "cận cảnh đã mở" của prompt; cất lại ngay, khỏi tốn một lượt gọi model."""
    st = _state(ctx)
    refs = _refs(snapshot)
    close_btn = _open_closeup(refs)
    if st is None or close_btn is None or any(r.get("in_dialog") for r in refs):
        return None
    note = (st.get("notes") or {}).get(_closeup_title(close_btn))
    if not isinstance(note, Mapping) or int(note.get("controls") or 0) or not str(note.get("text") or "").strip():
        return None
    return _click(close_btn, "fastpath: tấm cận cảnh chỉ để đọc, nội dung đã ghi nhớ → cất lại")
