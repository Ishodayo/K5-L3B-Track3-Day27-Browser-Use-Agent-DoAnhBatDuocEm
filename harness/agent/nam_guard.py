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
        st = {"props": [], "notes": {}, "opens": {}, "fills": {}, "triaged": False, "base": []}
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
        st.update({"props": props, "notes": {}, "opens": {}, "fills": {}, "triaged": False, "base": []})
    elif props:
        st["props"] = sorted(set(st["props"]) | set(props))
    close_btn = _open_closeup(refs)
    text = str(snapshot.get("text") or "").strip()
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    if close_btn is None:
        # Chữ nền của phòng khi không mở cận cảnh nào: để tách riêng phần chữ của từng tấm cận cảnh.
        st["base"] = sorted(set(st.get("base") or []) | set(lines))[-400:]
        return
    if text:
        base = set(st.get("base") or [])
        own = [ln for ln in lines if ln not in base and not _fold(ln).lstrip("✕× ").startswith(_CLOSE_PREFIX.rstrip(":"))] or lines
        shelf_regions = {r.get("region") for r in refs if r.get("role") == "img"}
        controls = sum(1 for r in refs if r is not close_btn and not r.get("in_dialog") and r.get("role") != "img"
                       and _fold(r.get("region")) != _ROOM_REGION and r.get("region") not in shelf_regions)
        st["notes"][_closeup_title(close_btn)] = {"text": "\n".join(own)[:_NOTE_LIMIT], "controls": controls}


def _request_note(st: Mapping[str, Any], strict: bool = True) -> str:
    """Tấm cận cảnh mang lời mô tả vật phẩm.

    Chặt: tấm chỉ để đọc (không có nút/ô nào ngoài nút cất lại), không chứa mã vật phẩm hay chữ số đánh dấu.
    Nới: mọi tấm đã đọc. Trong mỗi mức lấy tấm dài nhất.
    """
    best = ""
    for note in (st.get("notes") or {}).values():
        if not isinstance(note, Mapping):
            continue
        text = str(note.get("text") or "")
        low = _fold(text)
        if strict and (int(note.get("controls") or 0) or re.search(r"\b[a-z]{1,4}-\d{2,}\b", low)
                       or re.search(r"so\s*:\s*\d", low)):
            continue
        if len(text) > len(best):
            best = text
    return best


def _unopened_prop(snapshot: Mapping[str, Any], st: Mapping[str, Any]) -> Mapping[str, Any] | None:
    seen = {_fold(t) for t in (st.get("notes") or {})}
    clicked = st.get("opens") or {}
    for r in _room_props(_refs(snapshot)):
        name = _fold(r.get("name"))
        if clicked.get(_fp(r)) or r.get("href"):
            continue
        if name and not any(name in s or s in name for s in seen):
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
    if not note:
        prop = _unopened_prop(snapshot, st)
        if prop is not None:
            return _click(prop, "đọc các đồ vật chưa xem để lấy mô tả vật phẩm trước khi nhờ công cụ thị giác")
        given = " ".join(str(action.get(k) or "") for k in ("query", "librarian_request", "target_description")).strip()
        # Đã xem hết đồ vật mà không có tấm "chỉ để đọc": dùng mô tả model đưa, hoặc tấm dài nhất đã đọc,
        # hoặc chữ trên trang. Không bao giờ gọi thị giác với mô tả rỗng (cổng trả lỗi, khung chạy văng cả phòng).
        note = given or _request_note(st, strict=False) or str(snapshot.get("text") or "").strip()[:_NOTE_LIMIT]
    if not note:
        return {"type": "wait", "reason": "chưa có mô tả vật phẩm để nhờ công cụ thị giác — quan sát lại"}
    out = dict(action)
    out["query"] = note
    out["reason"] = f"thị giác với mô tả đã đọc: {note[:160]}"
    st["triaged"] = True
    return out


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
    name_f = _fold(item.get("name"))
    if kind == "click_ref" and not name_f.startswith(_CLOSE_PREFIX) and not name_f.endswith((": tang", ": giam")):
        opens = int((st.get("opens") or {}).get(fp, 0))
        limit = _MAX_OPENS if _fold(item.get("region")) == _ROOM_REGION else _MAX_OPENS + 1
        if opens >= limit:
            title = _fold(item.get("name"))
            note = next((str(n.get("text") or "") for k, n in (st.get("notes") or {}).items()
                         if isinstance(n, Mapping) and (_fold(k) in title or title in _fold(k))), "")
            seen = f" Nội dung đã đọc: {note[:400]!r}." if note else ""
            return (f"«{item.get('name')}» đã bấm {opens} lần trong phòng này mà chưa qua phòng.{seen} "
                    "Dùng dữ kiện đã có để làm bước khác (bước kế tiếp của quy trình), không bấm lại.")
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
    elif action.get("type") == "click_ref":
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

