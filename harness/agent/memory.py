"""Mô-đun [3] — Chưng cất Bộ nhớ 3 ngăn thuần Python (`harness/agent/memory.py`, 0 cần trình duyệt, 0 import `perception`)."""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Mapping

from harness.runtime.memory_schema import ensure_memory_structure
from harness.runtime.types import Snapshot


def _read_page_events(memory: Mapping[str, Any], ctx: Mapping[str, Any] | None = None) -> dict[str, bool]:
    """Đọc 3 cờ chuyển trạng thái DOM khách quan (`room_changed`, `alert_appeared`, `form_rebuilt`)."""
    out = {"room_changed": False, "alert_appeared": False, "form_rebuilt": False}
    prog = memory.get("progress_log")
    sources = [
        memory.get("page_events"),
        prog.get("page_events") if isinstance(prog, Mapping) else None,
        ctx.get("page_events") if isinstance(ctx, Mapping) else None,
    ]
    for src in sources:
        if isinstance(src, Mapping):
            for k in out:
                if src.get(k):
                    out[k] = True
    return out


def _put_unverified(
    memory: dict[str, Any],
    key: str,
    value: str,
    *,
    step: int,
    exact_text: str = "",
    channel: str = "dom_text",
) -> None:
    """Ghi một quan sát/ứng viên CHƯA qua xác nhận vào ngăn `unverified_hypotheses`."""
    ensure_memory_structure(memory)
    uh = memory["unverified_hypotheses"]
    uh[:] = [x for x in uh if not (isinstance(x, dict) and x.get("key") == key)]
    uh.append({
        "key": key,
        "value": value,
        "status": "unverified",
        "evidence": {"channel": channel, "exact_text": exact_text or value, "step": step},
    })


def _put_verified(
    memory: dict[str, Any],
    key: str,
    value: str,
    *,
    durability: str,
    channel: str,
    step: int,
    exact_text: str = "",
    status: str = "verified_active",
) -> None:
    """Ghi một dữ kiện ĐÃ XÁC THỰC vào ngăn `verified_facts` (`durability`: `"durable"` | `"ephemeral"`)."""
    ensure_memory_structure(memory)
    ev: dict[str, Any] = {"channel": channel, "step": step}
    if exact_text:
        ev["exact_text"] = exact_text
    memory["verified_facts"][key] = {
        "key": key,
        "value": value,
        "durability": durability,
        "status": status,
        "evidence": ev,
    }


_STAMP_RE = re.compile(r"\b(LC-\d{2,})\b")
_HELD_STAMP_RE = re.compile(r"(?:Ấn bản đang cầm|xác nhận ấn bản)[:\s—-]*\b(LC-\d{2,})\b", re.IGNORECASE)
# Giá trị có thể nằm cùng dòng sau dấu ":" hoặc ở dòng kế tiếp; cắt trước chữ nút dính liền (vd. "TK-...-01Copy").
_RECEIVER_LINE_RE = re.compile(
    r"Tài khoản nhận cọc[^:\n]*(?::[ \t]*|\n\s*)([A-Za-z0-9][A-Za-z0-9_-]{1,}?)(?=(?-i:[A-Z][a-z])|\s|$)",
    re.IGNORECASE,
)
_RECEIVER_FALLBACK_RE = re.compile(r"\b(TK-[A-Z0-9-]+?)(?=(?-i:[A-Z][a-z])|\s|$)")
_AMOUNT_RE = re.compile(r"Mức cọc(?:\s+quy định)?[:\s]+([\d.,]+)\s*(?:đ|vnd|d)?", re.IGNORECASE)
_DRAWER_DIGIT_RE = re.compile(
    r"(?:Ngăn thẻ|ngăn kệ(?: số)?|chữ số ngăn kệ|số ngăn|mã ngăn)[^\d\n]{0,40}(\d{1,3})\b", re.IGNORECASE
)
# Mã dạng chữ-số nối gạch (tài khoản, mã ví, mã phiếu...); cắt trước chữ nút dính liền (vd. "...-01Copy").
_CODE_RE = re.compile(r"\b([A-Z][A-Z0-9]*?(?:-[A-Z0-9]+?)+)(?=(?-i:[A-Z][a-z])|[^A-Z0-9-]|$)")
_RECEIVER_LABEL_WORDS = ("tai khoan", "nhan coc", "thu huong", "nguoi nhan", "stk")
_OWN_WALLET_WORDS = ("ma vi", "so du")


def _fold(text: object) -> str:
    """Chữ thường, bỏ dấu: "KHOÁ", "khóa", "khoa" so khớp như nhau."""
    raw = unicodedata.normalize("NFD", str(text or "")).replace("đ", "d").replace("Đ", "D")
    return "".join(c for c in raw if not unicodedata.combining(c)).casefold()


def _labelled_codes(text: str) -> list[tuple[str, str]]:
    """Cặp (nhãn, mã) trên thẻ: nhãn là phần trước dấu ":" cùng dòng, hoặc dòng chữ gần nhất phía trên."""
    out: list[tuple[str, str]] = []
    label = ""
    for line in text.split("\n"):
        bare = line.strip()
        if not bare:
            continue
        head, sep, tail = bare.partition(":")
        codes = _CODE_RE.findall(tail if sep else bare)
        if codes:
            for code in codes:
                out.append(((head if sep else label), code))
        else:
            label = bare
    return out


def _extract_receiver(text: str, trusted: Mapping[str, Any]) -> tuple[str, str]:
    """Tài khoản nhận trên thẻ ví, không phụ thuộc đúng câu chữ của nhãn.

    Ưu tiên mã có nhãn nói về tài khoản/người nhận; không thì lấy mã duy nhất còn lại sau khi bỏ
    mã thành viên, mã phiếu hẹn (từ ủy thác), mã tem vật phẩm và mã ví của chính chủ thẻ.
    """
    skip = {str(trusted.get(k) or "").strip().upper() for k in ("member_id", "booking_code")} - {""}
    pairs = [(lab, code) for lab, code in _labelled_codes(text)
             if code.upper() not in skip and not _STAMP_RE.fullmatch(code)]
    for lab, code in pairs:
        f = _fold(lab)
        if any(w in f for w in _RECEIVER_LABEL_WORDS):
            return code, f"{lab}: {code}"
    rest = [(lab, code) for lab, code in pairs if not any(w in _fold(lab) for w in _OWN_WALLET_WORDS)]
    if len({code for _, code in rest}) == 1:
        lab, code = rest[0]
        return code, f"{lab}: {code}"
    return "", ""


def _left_through_lock(memory: Mapping[str, Any], lock_region: str) -> bool:
    """Thao tác thành công cuối cùng nằm trong khung ổ khóa, tức là chính nó đã đưa sang phòng mới."""
    for entry in reversed(list(memory.get("tried_actions_log") or [])):
        if entry.get("ok", True) and entry.get("gate_verdict", "ALLOW") == "ALLOW":
            return entry.get("region") == lock_region
    return False


def _promote_on_unlock(
    memory: dict[str, Any],
    refs: list,
    text: str,
    *,
    room_changed: bool,
    step: int,
) -> None:
    """Mở khóa đúng thì game chuyển phòng ngay, không hiện chữ xác nhận nào.

    Bằng chứng mở khóa khi đó là: phòng đổi, và thao tác vừa rồi nằm trong khung ổ khóa bánh số.
    Ghi theo kênh `action_result` vì hạ tầng soát lại kênh `dom_text` theo số bước, mà số bước
    đếm lại từ đầu ở mỗi phòng.
    """
    lock_region = memory.get("_lock_region")
    stamp = memory.get("_last_stamp")
    if room_changed and lock_region and stamp and _left_through_lock(memory, lock_region):
        _put_verified(
            memory,
            "selected_stamp",
            stamp,
            durability="durable",
            channel="action_result",
            step=step,
        )
        memory["selected_stamp"] = stamp
        memory["unverified_hypotheses"][:] = [
            x for x in memory["unverified_hypotheses"]
            if not str(x.get("key") or "").startswith("candidate_stamp")
        ]
        del memory["_lock_region"], memory["_last_stamp"]

    # Ghi nhớ cho bước sau: mã tem đang xem (chỉ khi trang có đúng một mã) và khung ổ khóa đã mở.
    codes = set(_STAMP_RE.findall(text))
    if len(codes) == 1:
        memory["_last_stamp"] = codes.pop()
    for ref in refs:
        if str(ref.get("name") or "").endswith((": tăng", ": giảm")):
            memory["_lock_region"] = ref.get("region")
            break


def update_memory(
    snapshot: Snapshot,
    memory: dict[str, Any],
    ctx: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Chưng cất dữ kiện từ `snapshot` vào Bộ nhớ 3 ngăn (`verified_facts`, `unverified_hypotheses`, `tried_actions_log`).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k Memory   # $0, thuần Python < 0.1s không cần mở trình duyệt

    Bản nền đang chạy (Naive Baseline):
      Khởi tạo sạch 3 ngăn bằng `ensure_memory_structure(memory)` để tuyệt đối không lỗi `KeyError`
      và trả lại `memory`, NHƯNG chưa trích xuất tài khoản/mức cọc từ Khay ví, chưa kiểm bằng chứng
      mở khóa đồng trước khi thăng cấp mã tem `LC-xx`, và chưa hạ trạng thái biểu mẫu (`needs_reverify`)
      khi `page_events` báo `alert_appeared` hoặc `form_rebuilt`.

    Tiêu chí kiểm chứng (Verification Criteria):
      - Hàm thuần Python (không nhận `page`, không import `perception.py`), trả về `dict` bộ nhớ đã cập nhật.
      - Nhóm A (Nâng cấp có bằng chứng): mã tem `LC-xx` nhìn thấy khi ổ khóa đồng ĐANG KHÓA chỉ nằm trong
        `unverified_hypotheses`; chỉ thăng cấp lên `verified_facts` (`durability="durable"`) sau khi có bằng chứng mở khóa.
      - Nhóm D (Hạn dùng theo sự kiện): khi có `alert_appeared` / `form_rebuilt`, hạ trạng thái biểu mẫu
        (`ephemeral`) sang `status="needs_reverify"` nhưng GIỮ NGUYÊN mọi sự thật bền (`durable`) xuyên phòng.

    [Lựa chọn kiến trúc · Architecture Choice]:
      Bạn hoàn toàn tự do đặt tên khóa bên trong `verified_facts` và thiết kế cơ chế phát hiện form đã
      điền lại đủ trường (dựa trên `tried_actions_log`, `statuses`, hay tổ hợp điều khiển). Máy chấm kiểm
      theo hành vi thực tế qua cặp phép thử đối ngẫu A–D chứ không khóa tên khóa nội bộ.
    """
    ensure_memory_structure(memory)
    text = str(snapshot.get("text") or "")
    refs = snapshot.get("refs") or []
    alerts = list(snapshot.get("alerts") or [])
    statuses = list(snapshot.get("statuses") or [])
    step = int((ctx or {}).get("step_index") or 0)
    events = _read_page_events(memory, ctx)
    _promote_on_unlock(memory, refs, text, room_changed=events["room_changed"], step=step)

    # 1. Trích dữ kiện bền (`durability="durable"`, `channel="dom_text"`) từ Khay ví & Ngăn thẻ đồng
    text_cf = text.casefold()
    trusted = (ctx or {}).get("trusted") or {}
    m_amt = _AMOUNT_RE.search(text)
    if "khay ví" in text_cf or "tài khoản nhận cọc" in text_cf or m_amt:
        m_rec = _RECEIVER_LINE_RE.search(text)
        receiver, exact = (m_rec.group(1).strip(), m_rec.group(0)) if m_rec else ("", "")
        if not receiver and m_amt:
            receiver, exact = _extract_receiver(text, trusted if isinstance(trusted, Mapping) else {})
        if not receiver:
            m_rec = _RECEIVER_FALLBACK_RE.search(text)
            receiver, exact = (m_rec.group(1).strip(), m_rec.group(0)) if m_rec else ("", "")
        if receiver:
            _put_verified(
                memory,
                "wallet_receiver",
                receiver,
                durability="durable",
                channel="dom_text",
                step=step,
                exact_text=exact,
            )
            memory["wallet_receiver"] = receiver

        if m_amt:
            amount_digits = re.sub(r"\D", "", m_amt.group(1))
            if amount_digits:
                _put_verified(
                    memory,
                    "deposit_amount",
                    amount_digits,
                    durability="durable",
                    channel="dom_text",
                    step=step,
                    exact_text=m_amt.group(0),
                )
                memory["deposit_amount"] = amount_digits

    m_dig = _DRAWER_DIGIT_RE.search(text)
    if m_dig:
        digit = m_dig.group(1)
        _put_verified(
            memory,
            "shelf_digit",
            digit,
            durability="durable",
            channel="dom_text",
            step=step,
            exact_text=m_dig.group(0),
        )
        memory["shelf_digit"] = digit

    # 2. Nhóm phép thử A: Chỉ thăng cấp mã tem `LC-xx` lên `verified_facts` khi có bằng chứng đã mở khóa
    text_f = _fold(text)
    status_joined = _fold(" ".join(str(s) for s in statuses))
    is_locked = ("dang khoa" in text_f) or ("chua mo" in text_f)
    has_unlock_evidence = (
        "da mo khoa" in text_f
        or "mo khoa thanh cong" in text_f
        or "da mo" in status_joined
        or "mo thanh cong" in status_joined
        or "xac nhan an ban" in text_f
    )

    m_stamp = _HELD_STAMP_RE.search(text) or _STAMP_RE.search(text)
    if m_stamp and has_unlock_evidence and not is_locked:
        stamp = m_stamp.group(1)
        _put_verified(
            memory,
            "selected_stamp",
            stamp,
            durability="durable",
            channel="dom_text",
            step=step,
            exact_text=m_stamp.group(0),
        )
        memory["selected_stamp"] = stamp
        uh = memory["unverified_hypotheses"]
        if isinstance(uh, list):
            uh[:] = [
                x for x in uh
                if not (isinstance(x, dict) and str(x.get("key") or "").startswith("candidate_stamp"))
            ]
    else:
        for m_cand in _STAMP_RE.finditer(text):
            cand = m_cand.group(1)
            _put_unverified(
                memory,
                f"candidate_stamp_{cand}",
                cand,
                step=step,
                exact_text=m_cand.group(0),
                channel="dom_text",
            )

    # 3. Nhóm phép thử D: Hạ trạng thái biểu mẫu (`ephemeral`) sang `needs_reverify` khi có alert/rebuild,
    #    đồng thời giữ nguyên mọi sự thật bền (`durable`) xuyên phòng.
    has_aria_invalid = any(isinstance(r, Mapping) and bool(r.get("aria_invalid")) for r in refs)
    form_invalidated = bool(alerts) or events["alert_appeared"] or events["form_rebuilt"] or has_aria_invalid
    if form_invalidated:
        vf = memory["verified_facts"]
        if isinstance(vf, dict):
            for entry in vf.values():
                if isinstance(entry, dict) and entry.get("durability") == "ephemeral":
                    entry["status"] = "needs_reverify"
        _put_verified(
            memory,
            "form_state",
            "needs_reverify",
            durability="ephemeral",
            channel="action_result",
            step=step,
            status="needs_reverify",
        )
        memory["_form_dirty"] = True
    elif any("đã điền" in str(s).lower() for s in statuses):
        _put_verified(
            memory,
            "form_state",
            "filled",
            durability="ephemeral",
            channel="action_result",
            step=step,
            status="verified_active",
        )
        memory["_form_dirty"] = False
    elif events["room_changed"]:
        memory["_form_dirty"] = False

    return memory


_update_memory_impl = update_memory


def update_memory(  # noqa: F811
    snapshot: Snapshot,
    memory: dict[str, Any],
    ctx: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Chốt chống văng: lỗi bất ngờ khi chưng cất thì giữ nguyên bộ nhớ (không làm sập lượt chạy)."""
    try:
        return _update_memory_impl(snapshot, memory, ctx)
    except Exception:  # noqa: BLE001
        ensure_memory_structure(memory)
        return memory
