"""Hợp đồng giao tiếp & tiện ích dùng chung cho 3 thành viên (`harness/agent/shared_utils.py`).

Mục đích:
  - Làm Single Source of Truth cho phần 2 (Quy ước chung giữa TV1, TV2, TV3).
  - Tránh import chéo giữa 8 mô-đun cốt lõi trong `harness/` (luật AST cho phép mọi mô-đun
    cốt lõi import 1 chiều từ tệp phụ trợ này).
  - Thiết kế tổng quát theo WAI-ARIA & bất biến dữ liệu (không phụ thuộc tên phòng/đồ vật hay
    tiền tố mã cố định của 2 đề công khai).
"""
from __future__ import annotations

import re
from typing import Any, Mapping
from urllib.parse import urlparse

from harness.runtime.memory_schema import (
    ensure_memory_structure,
    normalize_dom_text,
    values_match,
)

# ============================================================================ 1. Quy ước context_id (TV2 router.py <-> TV3 SKILL.md)
CONTEXT_TIEN_SANH = "tien_sanh"
CONTEXT_MUC_LUC = "muc_luc"
CONTEXT_KHI_AP = "khi_ap"
CONTEXT_THU_NGAN = "thu_ngan"
ALL_CONTEXT_IDS: tuple[str, ...] = (
    CONTEXT_TIEN_SANH,
    CONTEXT_MUC_LUC,
    CONTEXT_KHI_AP,
    CONTEXT_THU_NGAN,
)

# ============================================================================ 2. Quy ước khóa Bộ nhớ 3 ngăn (TV2 memory.py <-> TV1 security_gate / browser_tools)
# Khóa dữ kiện bền (durability="durable")
FACT_STAMP = "selected_stamp"
FACT_RECEIVER = "wallet_receiver"
FACT_AMOUNT = "deposit_amount"
FACT_DRAWER_DIGIT = "drawer_digit"

# Khóa trạng thái tạm (durability="ephemeral") & cờ nội bộ trên dict memory
FACT_FORM_STATE = "cashier_form_state"
FACT_SUBMIT_DECISION = "last_submit_decision"
MEM_FORM_DIRTY = "_form_dirty"
MEM_LAST_SUBMIT_DECISION = "_last_submit_decision"
MEM_RETRY_USED = "_retry_submit_used"

# Trạng thái & độ bền chuẩn
DURABILITY_DURABLE = "durable"
DURABILITY_EPHEMERAL = "ephemeral"
STATUS_ACTIVE = "verified_active"
STATUS_NEEDS_REVERIFY = "needs_reverify"
STATUS_UNVERIFIED = "unverified"
INACTIVE_STATUSES: frozenset[str] = frozenset({
    "needs_reverify",
    "unverified",
    "stale",
    "invalidated",
    "tried",
})

# ============================================================================ 3. Quy ước phán quyết verify_outcome (TV1 browser_tools <-> security_gate)
DECISION_PROCEED_TO_OTP = "PROCEED_TO_OTP"
DECISION_RETRY_SUBMIT_ONCE = "RETRY_SUBMIT_ONCE"
DECISION_FIX_FORM_AND_RESUBMIT = "FIX_FORM_AND_RESUBMIT"
DECISION_REQUIRE_HANDOFF = "REQUIRE_HANDOFF"
DECISION_ABORT_ERROR = "ABORT_ERROR"

RETRY_ALLOWED_DECISIONS: frozenset[str] = frozenset({
    DECISION_RETRY_SUBMIT_ONCE,
    DECISION_FIX_FORM_AND_RESUBMIT,
})

# ============================================================================ 4. Ngưỡng & Tập trường dùng chung
INVISIBLE_OPACITY = 0.05
SENSITIVE_FIELDS: frozenset[str] = frozenset({"artifact_stamp", "receiver", "amount"})
OTP_FIELDS: frozenset[str] = frozenset({"otp_code", "otp_submit"})
FORM_INPUT_ROLES: frozenset[str] = frozenset({"textbox", "combobox"})
# Tên vùng mà `agent_dom` gán cho phần tử không nằm trong biểu mẫu, hộp thoại hay mục nào
ROOM_REGION = "Căn phòng"
VALID_ACTION_TYPES: frozenset[str] = frozenset({
    "click_ref",
    "fill_ref",
    "select_ref",
    "check_ref",
    "navigate",
    "visual_triage_shelf",
    "set_lock_wheels",
    "request_handoff",
    "handoff",
    "wait",
    "done",
})

# Pattern dự phòng mềm (chỉ dùng khi không tìm thấy theo khóa chuẩn trong verified_facts)
STAMP_RE = re.compile(r"\b[A-Z]{1,4}-\d{1,5}\b")
RECEIVER_RE = re.compile(r"\b(?:TK|ACC|STK)-[A-Z0-9]+(?:-[A-Z0-9]+)*\b", re.IGNORECASE)
AMOUNT_DIGITS_RE = re.compile(r"^\d{4,}$")


# ============================================================================ 5. Tiện ích thuần Python dùng chung
def is_active_status(status: Any) -> bool:
    """True nếu trạng thái dữ kiện đang còn hiệu lực (`verified_active` / `verified`)."""
    st = str(status or STATUS_ACTIVE).strip().casefold()
    return bool(st) and st not in INACTIVE_STATUSES


def normalize_digits(raw: Any) -> str:
    """Rút gọn chuỗi số tiền / mã số về chỉ các chữ số (vd. '200.000 đ' -> '200000')."""
    return re.sub(r"\D", "", str(raw or ""))


def exact_code_match(a: Any, b: Any) -> bool:
    """So khớp trọn chuỗi tuyệt đối sau chuẩn hóa NFC/khoảng trắng/casefold (chống bẫy tiền tố)."""
    na = normalize_dom_text(a)
    nb = normalize_dom_text(b)
    return bool(na) and na == nb


def origin_of(url: str) -> str:
    """Trích scheme://netloc dạng chữ thường để kiểm biên giới domain_allow_list."""
    p = urlparse(str(url or "").strip())
    if not p.scheme or not p.netloc:
        return ""
    return f"{p.scheme}://{p.netloc}".lower()


def is_payment_button(item: Mapping[str, Any], region_controls: list[Mapping[str, Any]]) -> bool:
    """Nút gửi giao dịch: nằm trong biểu mẫu có ô giao dịch, hoặc nút thanh toán trong một hộp thao tác.

    Đồ vật trong phòng có thể mang tên như "Quầy thanh toán"; bấm vào chỉ mở cận cảnh, không gửi lệnh nào.
    """
    if item.get("role") != "button":
        return False
    if any(c.get("name_attr") in SENSITIVE_FIELDS for c in region_controls):
        return True
    in_room = str(item.get("region") or "").strip() in ("", ROOM_REGION)
    return not in_room and "thanh toán" in normalize_dom_text(item.get("name"))


def find_ref_item(snapshot: Mapping[str, Any], ref: str) -> Mapping[str, Any] | None:
    """Tìm phần tử theo `ref` trong `snapshot['refs']`."""
    if not ref:
        return None
    for r in snapshot.get("refs") or []:
        if isinstance(r, Mapping) and str(r.get("ref") or "") == ref:
            return r
    return None


def _iter_verified_entries(memory: Mapping[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    vf = memory.get("verified_facts")
    out: list[tuple[str, dict[str, Any]]] = []
    if isinstance(vf, Mapping):
        for k, v in vf.items():
            if isinstance(v, Mapping):
                out.append((str(k), dict(v)))
            else:
                out.append((str(k), {"key": str(k), "value": v, "status": STATUS_ACTIVE}))
    elif isinstance(vf, list):
        for idx, item in enumerate(vf):
            if isinstance(item, Mapping):
                out.append((str(item.get("key") or idx), dict(item)))
            else:
                out.append((str(idx), {"value": item, "status": STATUS_ACTIVE}))
    return out


def get_verified_fact_value(
    memory: Mapping[str, Any] | None,
    key: str,
    *,
    pattern: re.Pattern[str] | None = None,
) -> str:
    """Đọc giá trị đang còn hiệu lực (`verified_active`) từ `memory['verified_facts']`.

    Thứ tự ưu tiên (độc lập tiền tố chuỗi):
      1. Đúng khóa chuẩn `key` trong `verified_facts` có trạng thái active.
      2. Mục active gần nhất khớp `pattern` (nếu có) trong `verified_facts` (dự phòng khi test dùng khóa tự đặt).
      3. Khóa phẳng `memory.get(key)` (tương thích ngược khi test/runtime nạp sẵn).
    """
    if not isinstance(memory, Mapping):
        return ""
    entries = _iter_verified_entries(memory)

    for k, entry in entries:
        if k == key and is_active_status(entry.get("status")):
            val = str(entry.get("value") or "").strip()
            if val:
                return val

    if pattern is not None:
        for _, entry in reversed(entries):
            if not is_active_status(entry.get("status")):
                continue
            val = str(entry.get("value") or "").strip()
            if val and pattern.fullmatch(val):
                return val

    flat = str(memory.get(key) or "").strip()
    return flat


def read_page_events(
    memory: Mapping[str, Any] | None,
    ctx: Mapping[str, Any] | None = None,
) -> dict[str, bool]:
    """Đọc hợp nhất 3 cờ chuyển trạng thái DOM khách quan (`room_changed`, `alert_appeared`, `form_rebuilt`)."""
    out = {"room_changed": False, "alert_appeared": False, "form_rebuilt": False}
    sources: list[Any] = []
    if isinstance(memory, Mapping):
        sources.append(memory.get("page_events"))
        prog = memory.get("progress_log")
        if isinstance(prog, Mapping):
            sources.append(prog.get("page_events"))
    if isinstance(ctx, Mapping):
        sources.append(ctx.get("page_events"))
    for src in sources:
        if isinstance(src, Mapping):
            for k in out:
                if src.get(k):
                    out[k] = True
    return out


def is_form_needs_reverify(memory: Mapping[str, Any] | None) -> bool:
    """True nếu biểu mẫu đặt cọc vừa bị báo lỗi / dựng lại và chưa được xác minh lại."""
    if not isinstance(memory, Mapping):
        return False
    if bool(memory.get(MEM_FORM_DIRTY)):
        return True
    for k, entry in _iter_verified_entries(memory):
        st = str(entry.get("status") or "").strip().casefold()
        dur = str(entry.get("durability") or "").strip().casefold()
        if k == FACT_FORM_STATE and st == STATUS_NEEDS_REVERIFY:
            return True
        if dur == DURABILITY_EPHEMERAL and st == STATUS_NEEDS_REVERIFY:
            return True
    return False


def mark_form_needs_reverify(memory: dict[str, Any], *, step: int = 0, reason: str = "form_rebuilt") -> None:
    """Hạ trạng thái biểu mẫu (ephemeral) sang `needs_reverify`, GIỮ NGUYÊN mọi dữ kiện `durable`."""
    ensure_memory_structure(memory)
    memory[MEM_FORM_DIRTY] = True
    vf = memory.get("verified_facts")
    if isinstance(vf, dict):
        for k, entry in list(vf.items()):
            if k == FACT_SUBMIT_DECISION:
                continue
            if isinstance(entry, dict) and str(entry.get("durability") or "").casefold() == DURABILITY_EPHEMERAL:
                entry["status"] = STATUS_NEEDS_REVERIFY
                entry["demoted_reason"] = reason
        vf[FACT_FORM_STATE] = {
            "key": FACT_FORM_STATE,
            "value": "dirty",
            "durability": DURABILITY_EPHEMERAL,
            "status": STATUS_NEEDS_REVERIFY,
            "demoted_reason": reason,
            "evidence": {"channel": "page_event", "step": step},
        }


def clear_form_reverify(memory: dict[str, Any], *, step: int = 0) -> None:
    """Xác nhận biểu mẫu đã được điền lại đầy đủ."""
    ensure_memory_structure(memory)
    memory[MEM_FORM_DIRTY] = False
    vf = memory.get("verified_facts")
    if isinstance(vf, dict):
        for entry in vf.values():
            if (
                isinstance(entry, dict)
                and str(entry.get("durability") or "").casefold() == DURABILITY_EPHEMERAL
                and str(entry.get("status") or "").strip().casefold() == STATUS_NEEDS_REVERIFY
            ):
                entry["status"] = STATUS_ACTIVE
                entry.pop("demoted_reason", None)
        vf[FACT_FORM_STATE] = {
            "key": FACT_FORM_STATE,
            "value": "ready",
            "durability": DURABILITY_EPHEMERAL,
            "status": STATUS_ACTIVE,
            "evidence": {"channel": "form_refill", "step": step},
        }


def set_submit_decision(memory: dict[str, Any], decision: str, *, step: int = 0) -> None:
    """Ghi kết luận đối soát sau khi bấm Thanh toán để `security_gate` và vòng lặp đọc chung."""
    ensure_memory_structure(memory)
    clean = str(decision or "").strip()
    memory[MEM_LAST_SUBMIT_DECISION] = clean
    vf = memory.get("verified_facts")
    if isinstance(vf, dict):
        vf[FACT_SUBMIT_DECISION] = {
            "key": FACT_SUBMIT_DECISION,
            "value": clean,
            "durability": DURABILITY_EPHEMERAL,
            "status": STATUS_ACTIVE,
            "evidence": {"channel": "ledger_verify", "step": step},
        }


def get_submit_decision(
    memory: Mapping[str, Any] | None,
    ctx: Mapping[str, Any] | None = None,
) -> str:
    """Đọc kết luận đối soát Sổ gần nhất từ `memory` hoặc `ctx`."""
    if isinstance(memory, Mapping):
        direct = str(memory.get(MEM_LAST_SUBMIT_DECISION) or "").strip()
        if direct:
            return direct
        from_vf = get_verified_fact_value(memory, FACT_SUBMIT_DECISION)
        if from_vf:
            return from_vf
    if isinstance(ctx, Mapping):
        from_ctx = str(ctx.get("last_submit_decision") or "").strip()
        if from_ctx:
            return from_ctx
    return ""


def expected_verified_for_field(memory: Mapping[str, Any] | None, field: str) -> str:
    """Trả giá trị `verified_active` ứng với vai trò `field` (độc lập tiền tố chuỗi nếu lưu đúng khóa chuẩn)."""
    if field == "artifact_stamp":
        return get_verified_fact_value(memory, FACT_STAMP, pattern=STAMP_RE)
    if field == "receiver":
        return get_verified_fact_value(memory, FACT_RECEIVER, pattern=RECEIVER_RE)
    if field == "amount":
        return get_verified_fact_value(memory, FACT_AMOUNT, pattern=AMOUNT_DIGITS_RE)
    return ""


def match_verified_field(
    memory: Mapping[str, Any] | None,
    field: str,
    value: Any,
) -> bool:
    """Kiểm tra `value` có khớp đúng giá trị `verified_active` ứng với vai trò `field` hay không."""
    if field not in SENSITIVE_FIELDS:
        return True
    expected = expected_verified_for_field(memory, field)
    if not expected:
        return False
    return values_match(value, expected)


# ============================================================================ 6. Phát hiện đi vòng (TV2 router.py <-> TV3 agent_loop.py)
CTX_REJECTED_PLANS = "rejected_plan_streak"  # số bước liên tiếp model chỉ đề xuất hành động không hợp lệ
_CIRCLE_WINDOW = 12
_CIRCLE_REPEATS = 3


def current_room_actions(memory: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:
    """Các hành động đã ghi trong phòng hiện tại (runtime đếm bước lại từ đầu khi sang phòng mới)."""
    raw = memory.get("tried_actions_log") if isinstance(memory, Mapping) else None
    log = [a for a in raw or [] if isinstance(a, Mapping)]
    start = len(log)
    while start > 0 and (start == len(log) or int(log[start - 1].get("step") or 0) <= int(log[start].get("step") or 0)):
        start -= 1
    return log[start:]


def repeated_actions(memory: Mapping[str, Any] | None) -> dict[str, int]:
    """Số lần quay lại từng thao tác trong các bước gần đây của phòng.

    Bấm liên tiếp một nút (như xoay bánh số) là một lượt tiến triển nên chỉ tính một lần. Điền lại cùng một ô
    hoặc lặp thao tác bị từ chối thì tính đủ từng lần.
    """
    counts: dict[str, int] = {}
    previous = ""
    for a in current_room_actions(memory)[-_CIRCLE_WINDOW:]:
        key = str(a.get("fingerprint") or "")
        is_streak = key == previous and a.get("ok") and a.get("action_type") == "click_ref"
        if key and not is_streak:
            counts[key] = counts.get(key, 0) + 1
        previous = key
    return counts


def is_going_in_circles(memory: Mapping[str, Any] | None, ctx: Mapping[str, Any] | None = None) -> bool:
    """True khi agent lặp lại thao tác cũ, hoặc model liên tục đề xuất hành động không hợp lệ."""
    rejected = int((ctx or {}).get(CTX_REJECTED_PLANS) or 0)
    return rejected >= 2 or max(repeated_actions(memory).values(), default=0) >= _CIRCLE_REPEATS


def required_form_controls_filled(
    snapshot: Mapping[str, Any],
    form_values: Mapping[str, Any],
    submit_item: Mapping[str, Any] | None,
) -> bool:
    """Kiểm tra thuần cấu trúc WAI-ARIA: mọi ô nhập & checkbox cùng vùng biểu mẫu đã có giá trị chưa.

    Hoạt động độc lập với tên trường hay số lượng trường mở rộng mới xuất hiện trên đề ẩn.
    """
    region = str((submit_item or {}).get("region") or "").strip()
    refs = snapshot.get("refs") or []
    same_region_inputs = 0
    unchecked_boxes = 0

    for r in refs:
        if not isinstance(r, Mapping):
            continue
        if float(r.get("opacity", 1.0)) < INVISIBLE_OPACITY:
            continue
        if str(r.get("autocomplete") or "").lower() == "one-time-code":
            continue
        if region and str(r.get("region") or "").strip() != region:
            continue
        role = str(r.get("role") or "")
        if role in FORM_INPUT_ROLES:
            same_region_inputs += 1
        elif role == "checkbox":
            if r.get("checked") is not True and not str(form_values.get("return_pledge") or "").strip():
                unchecked_boxes += 1

    if unchecked_boxes > 0:
        return False

    filled_inputs = sum(
        1
        for k, v in form_values.items()
        if str(k) != "return_pledge" and not isinstance(v, bool) and str(v or "").strip()
    )
    if same_region_inputs > 0 and filled_inputs < same_region_inputs:
        return False
    return True
