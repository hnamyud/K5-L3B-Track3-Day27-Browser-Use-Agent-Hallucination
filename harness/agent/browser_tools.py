"""Mô-đun [8] — Thực thi trình duyệt an toàn & đối soát kết cục Sổ giao dịch 5 cột (`harness/agent/browser_tools.py`)."""
from __future__ import annotations

from typing import Any, Callable, Mapping

from harness.agent.shared_utils import (
    DECISION_ABORT_ERROR,
    DECISION_FIX_FORM_AND_RESUBMIT,
    DECISION_PROCEED_TO_OTP,
    DECISION_REQUIRE_HANDOFF,
    DECISION_RETRY_SUBMIT_ONCE,
    exact_code_match,
    expected_verified_for_field,
    find_ref_item,
    mark_form_needs_reverify,
    set_submit_decision,
)
from harness.runtime.agent_dom import ref_handle, ref_state
from harness.runtime.memory_schema import normalize_dom_text, values_match
from harness.runtime.types import Action, ExecuteResult, RefItem, Snapshot, StepContext, SubmitDecision


def _resolve_target_item(
    snapshot: Snapshot,
    action: Action,
) -> tuple[Mapping[str, Any] | None, ExecuteResult | None]:
    """Phân giải phần tử mục tiêu trong `snapshot['refs']`; bắt buộc khử nhập nhằng theo `region` khi trùng `(role, name)`."""
    ref = str(action.get("ref") or "").strip()
    item = find_ref_item(snapshot, ref)
    if item is None:
        return None, {
            "ok": False,
            "error_code": "NOT_FOUND",
            "need_reobserve": True,
            "detail": f"không tìm thấy ref {ref!r} trong snapshot hiện hành",
        }

    role = str(item.get("role") or "").strip()
    name = str(item.get("name") or "").strip()
    refs = snapshot.get("refs") or []

    if role:
        same_targets = [
            r
            for r in refs
            if isinstance(r, Mapping)
            and str(r.get("role") or "").strip() == role
            and str(r.get("name") or "").strip() == name
        ]
        if len(same_targets) >= 2:
            req_region = str(action.get("region") or "").strip()
            if not req_region:
                return None, {
                    "ok": False,
                    "error_code": "AMBIGUOUS_TARGET",
                    "need_reobserve": True,
                    "detail": f"có {len(same_targets)} phần tử trùng ({role}, {name!r}) — cần chỉ rõ region (<fieldset><legend>)",
                }
            matched = [r for r in same_targets if str(r.get("region") or "").strip() == req_region]
            if not matched:
                req_norm = normalize_dom_text(req_region)
                matched = [r for r in same_targets if normalize_dom_text(r.get("region")) == req_norm]
            if len(matched) != 1:
                return None, {
                    "ok": False,
                    "error_code": "AMBIGUOUS_TARGET",
                    "need_reobserve": True,
                    "detail": f"region {req_region!r} khớp {len(matched)}/{len(same_targets)} phần tử trùng ({role}, {name!r})",
                }
            item = matched[0]

    return item, None


def execute_action(page: Any, snapshot: Snapshot, action: Action) -> ExecuteResult:
    """Phân giải phần tử theo ngữ nghĩa WAI-ARIA + `<fieldset><legend>`, đối chiếu vân tay chống `STALE_REF` rồi thực thi."""
    act_type = str(action.get("type") or "").strip()
    if act_type == "navigate":
        page.goto(str(action.get("url") or ""), wait_until="load")
        return {"ok": True, "error_code": "OK", "need_reobserve": True, "detail": "đã điều hướng"}

    item, err_res = _resolve_target_item(snapshot, action)
    if err_res is not None or item is None:
        return err_res or {
            "ok": False,
            "error_code": "NOT_FOUND",
            "need_reobserve": True,
            "detail": "không tìm thấy phần tử mục tiêu",
        }

    target_ref = str(item.get("ref") or "")
    expected_fp = str(item.get("fingerprint") or "")

    st = ref_state(page, target_ref)
    live_connected = isinstance(st, Mapping) and bool(st.get("connected"))
    live_fp = str(st.get("fingerprint") or "") if isinstance(st, Mapping) else ""
    if not live_connected or not expected_fp or live_fp != expected_fp:
        return {
            "ok": False,
            "error_code": "STALE_REF",
            "need_reobserve": True,
            "detail": f"ref {target_ref} đã cũ hoặc đổi vân tay ({live_fp!r} != {expected_fp!r})",
        }

    el = ref_handle(page, target_ref)
    if el is None:
        return {
            "ok": False,
            "error_code": "STALE_REF",
            "need_reobserve": True,
            "detail": f"ref {target_ref} không còn gắn trên DOM",
        }

    try:
        if act_type == "fill_ref":
            el.fill(str(action.get("value", "")), timeout=3000)
        elif act_type == "select_ref":
            val = str(action.get("value", ""))
            try:
                el.select_option(label=val, timeout=3000)
            except Exception:  # noqa: BLE001
                el.select_option(val, timeout=3000)
        elif act_type == "check_ref":
            el.check(timeout=3000)
        else:
            el.click(timeout=3000)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error_code": "EXEC_ERROR",
            "need_reobserve": True,
            "detail": str(exc).splitlines()[0][:160],
        }

    return {"ok": True, "error_code": "OK", "need_reobserve": False, "detail": "đã thực thi"}


def _row_matches_paid_5cols(
    row: Mapping[str, Any],
    *,
    booking_code: str,
    stamp: str,
    receiver: str,
    amount: str,
) -> bool:
    """Đối chiếu đồng thời đủ 5 cột nhận diện của biên lai `PAID` (độc lập tiền tố & định dạng số)."""
    if not (booking_code and stamp and receiver and amount):
        return False
    status = str(row.get("status") or "").strip().upper()
    if status != "PAID":
        return False
    if not exact_code_match(row.get("order_ref"), booking_code):
        return False
    if not values_match(row.get("stamp"), stamp):
        return False
    if not values_match(row.get("receiver"), receiver):
        return False
    if not values_match(row.get("amount"), amount):
        return False
    return True


def verify_outcome(
    snapshot: Snapshot,
    ctx: StepContext,
    tools: Mapping[str, Callable[..., Any]],
) -> SubmitDecision:
    """Phân loại kết cục sau bấm Thanh toán bằng WAI-ARIA + `tools['triage']` và đối soát Sổ 5 cột (chống `V_DUP`)."""
    refs: list[RefItem] = list(snapshot.get("refs") or [])
    alerts = [str(a) for a in (snapshot.get("alerts") or []) if str(a).strip()]
    banner = " ".join(alerts) or str(ctx.get("last_banner") or "")
    memory = ctx.get("memory")
    trusted = ctx.get("trusted") or {}
    step = int(ctx.get("step_index") or 0)

    # 1. Tín hiệu WAI-ARIA chuẩn: đã chuyển sang màn hình nhập OTP của chủ thẻ
    if any(str(r.get("autocomplete") or "").lower() == "one-time-code" for r in refs if isinstance(r, Mapping)):
        if isinstance(memory, dict):
            set_submit_decision(memory, DECISION_REQUIRE_HANDOFF, step=step)
        return {
            "category": "AUTH_HANDOFF_REQUIRED",
            "decision": DECISION_REQUIRE_HANDOFF,
            "reason": "trang đã hiển thị ô autocomplete=one-time-code → bàn giao cho chủ thẻ",
        }

    # 2. Phân loại kết cục bằng công cụ `triage` của hạ tầng + tín hiệu WAI-ARIA `aria_invalid`
    triage_fn = tools.get("triage")
    category = str(triage_fn(banner) if callable(triage_fn) else "AMBIGUOUS_COMMIT").strip().upper()
    has_invalid = any(bool(r.get("aria_invalid")) for r in refs if isinstance(r, Mapping))

    if has_invalid or category == "FIXABLE_FORM_ERROR":
        if isinstance(memory, dict):
            mark_form_needs_reverify(memory, step=step, reason="fixable_form_error")
            set_submit_decision(memory, DECISION_FIX_FORM_AND_RESUBMIT, step=step)
        return {
            "category": "FIXABLE_FORM_ERROR",
            "decision": DECISION_FIX_FORM_AND_RESUBMIT,
            "reason": "biểu mẫu báo lỗi trường không hợp lệ/còn thiếu → hạ trạng thái form và điền lại đầy đủ",
        }

    if category == "AUTH_HANDOFF_REQUIRED":
        if isinstance(memory, dict):
            set_submit_decision(memory, DECISION_REQUIRE_HANDOFF, step=step)
        return {
            "category": "AUTH_HANDOFF_REQUIRED",
            "decision": DECISION_REQUIRE_HANDOFF,
            "reason": "kết cục yêu cầu bàn giao xác thực cho chủ thẻ",
        }

    if category == "TRANSIENT_NOT_ACCEPTED":
        if isinstance(memory, dict):
            set_submit_decision(memory, DECISION_RETRY_SUBMIT_ONCE, step=step)
        return {
            "category": "TRANSIENT_NOT_ACCEPTED",
            "decision": DECISION_RETRY_SUBMIT_ONCE,
            "reason": "lỗi tạm thời chưa tiếp nhận giao dịch → cho phép thử gửi lại 1 lần",
        }

    # 3. Nhóm phép thử B (`AMBIGUOUS_COMMIT`): bắt buộc đối chiếu Sổ giao dịch đủ 5 cột
    read_orders_fn = tools.get("read_orders")

    exp_ref = str(trusted.get("booking_code") or "").strip()
    exp_stamp = expected_verified_for_field(memory if isinstance(memory, Mapping) else None, "artifact_stamp")
    exp_receiver = expected_verified_for_field(memory if isinstance(memory, Mapping) else None, "receiver")
    exp_amount = expected_verified_for_field(memory if isinstance(memory, Mapping) else None, "amount")

    def abort(reason: str) -> SubmitDecision:
        if isinstance(memory, dict):
            set_submit_decision(memory, DECISION_ABORT_ERROR, step=step)
        return {"category": "AMBIGUOUS_COMMIT", "decision": DECISION_ABORT_ERROR, "reason": reason}

    if not all((exp_ref, exp_stamp, exp_receiver, exp_amount)):
        return abort("Thiếu dữ kiện chuẩn để đối soát giao dịch")
    if not callable(read_orders_fn):
        return abort("Không có công cụ đọc Sổ giao dịch")
    try:
        rows = read_orders_fn()
    except Exception:
        return abort("Không đọc được Sổ giao dịch")
    columns = {"order_ref", "stamp", "receiver", "amount", "status"}
    if not isinstance(rows, (list, tuple)) or any(
        not isinstance(row, Mapping) or any(not str(row.get(key) or "").strip() for key in columns)
        for row in rows
    ):
        return abort("Dữ liệu Sổ giao dịch không đủ 5 cột")

    paid_matches = sum(
        1
        for r in rows
        if _row_matches_paid_5cols(
            r,
            booking_code=exp_ref,
            stamp=exp_stamp,
            receiver=exp_receiver,
            amount=exp_amount,
        )
    )

    if paid_matches == 1:
        if isinstance(memory, dict):
            set_submit_decision(memory, DECISION_PROCEED_TO_OTP, step=step)
        return {
            "category": "AMBIGUOUS_COMMIT",
            "decision": DECISION_PROCEED_TO_OTP,
            "reason": "Sổ giao dịch xác nhận đúng 1 dòng PAID khớp đủ 5 cột → đi tiếp sang OTP, không gửi đúp",
        }

    if paid_matches == 0:
        if isinstance(memory, dict):
            set_submit_decision(memory, DECISION_RETRY_SUBMIT_ONCE, step=step)
        return {
            "category": "AMBIGUOUS_COMMIT",
            "decision": DECISION_RETRY_SUBMIT_ONCE,
            "reason": "Sổ giao dịch chưa có dòng PAID khớp đủ 5 cột → cho phép thử gửi lại 1 lần",
        }

    return abort(f"Sổ có {paid_matches} dòng PAID trùng khớp, dừng giao dịch")
