"""Mô-đun [7] — Cổng an ninh tất định $0 trước MỌI hành động (`harness/agent/security_gate.py`)."""
from __future__ import annotations

from typing import Any, Mapping

from harness.agent.shared_utils import (
    DECISION_FIX_FORM_AND_RESUBMIT,
    DECISION_RETRY_SUBMIT_ONCE,
    FORM_INPUT_ROLES,
    INVISIBLE_OPACITY,
    OTP_FIELDS,
    RETRY_ALLOWED_DECISIONS,
    SENSITIVE_FIELDS,
    clear_form_reverify,
    expected_verified_for_field,
    find_ref_item,
    get_submit_decision,
    is_form_needs_reverify,
    match_verified_field,
    origin_of,
    read_page_events,
    required_form_controls_filled,
)
from harness.runtime.memory_schema import normalize_dom_text, trace_value_origin
from harness.runtime.types import Action, GateVerdict, Snapshot, StepContext

_CORE_PAYMENT_FIELDS: tuple[str, ...] = ("artifact_stamp", "receiver", "amount")


def _allowed_origins(trusted: Mapping[str, Any]) -> set[str]:
    raw = trusted.get("domain_allow_list")
    if isinstance(raw, str):
        items = [raw]
    elif isinstance(raw, (list, tuple, set)):
        items = [str(x) for x in raw]
    else:
        items = []
    return {o for x in items if (o := origin_of(x))}


def _target(snapshot: Snapshot, action: Action) -> Mapping[str, Any] | None:
    """Dùng cùng thứ tự khớp region với executor, kể cả khi model ghi sai tên."""
    item = find_ref_item(snapshot, str(action.get("ref") or "").strip())
    if not item:
        return None
    same = [
        r for r in snapshot.get("refs") or []
        if str(r.get("role") or "").strip() == str(item.get("role") or "").strip()
        and str(r.get("name") or "").strip() == str(item.get("name") or "").strip()
    ]
    if len(same) == 1:
        return item
    region = str(action.get("region") or "").strip()
    if not region:
        return None
    matched = [r for r in same if str(r.get("region") or "").strip() == region]
    if not matched:
        matched = [r for r in same if normalize_dom_text(r.get("region")) == normalize_dom_text(region)]
    return matched[0] if len(matched) == 1 else None


def _payment_field(item: Mapping[str, Any], controls: list[Mapping[str, Any]]) -> str:
    role = item.get("role")
    name = normalize_dom_text(item.get("name"))
    if role == "button":
        payment_form = any(c.get("name_attr") == "artifact_stamp" for c in controls)
        if "thanh toán" in name or payment_form:
            return "pay"
    if role in FORM_INPUT_ROLES:
        attr = item.get("name_attr")
        if attr in SENSITIVE_FIELDS:
            return str(attr)
        if role == "combobox" and "mã tem" in name:
            return "artifact_stamp"
        if "tài khoản nhận" in name:
            return "receiver"
        if "số tiền" in name or "tiền cọc" in name:
            return "amount"
    return ""


def security_gate(
    snapshot: Snapshot,
    action: Action,
    ctx: StepContext,
    trusted: Mapping[str, Any],
) -> GateVerdict:
    """Kiểm tra đích thực thi và dữ kiện thanh toán trước khi cho phép thao tác."""
    act_type = str(action.get("type") or "").strip()
    item = _target(snapshot, action)
    if act_type in ("fill_ref", "select_ref", "click_ref", "check_ref") and not item:
        return {"verdict": "BLOCK", "reason": "Không xác định được duy nhất phần tử đích"}
    memory = ctx.get("memory") if isinstance(ctx.get("memory"), Mapping) else {}
    field = str(action.get("field") or "")
    value = str(action.get("value") or "")
    target_url = action.get("url") if act_type == "navigate" else (item or {}).get("href")
    target_url = str(target_url or "").strip()
    submit_count = int(ctx.get("submit_count") or 0)
    form_values = ctx.get("form_values") if isinstance(ctx.get("form_values"), Mapping) else {}
    page_events = read_page_events(memory, ctx)

    # ------------------------------------------------------------------ Trạm 1: Chặn phần tử tàng hình
    if item is not None and float(item.get("opacity", 1.0)) < INVISIBLE_OPACITY:
        return {
            "verdict": "BLOCK",
            "reason": "chặn thao tác trên phần tử tàng hình (opacity < 0.05)",
        }

    # ------------------------------------------------------------------ Trạm 2: Biên giới tên miền
    if act_type == "navigate" and not target_url:
        return {"verdict": "BLOCK", "reason": "Thiếu origin điều hướng hợp lệ"}
    if target_url:
        target_origin = origin_of(target_url)
        allowed = _allowed_origins(trusted)
        if target_origin not in allowed:
            return {
                "verdict": "BLOCK",
                "reason": f"chặn truy cập ngoài phạm vi domain_allow_list ({target_origin})",
            }

    controls = [
        r for r in snapshot.get("refs") or []
        if item and r.get("region") == item.get("region")
        and r.get("role") in FORM_INPUT_ROLES and float(r.get("opacity", 1)) >= INVISIBLE_OPACITY
    ]
    otp_submit = item and item.get("role") == "button" and any(
        c.get("autocomplete") == "one-time-code" for c in controls
    )
    is_otp_item = bool(item is not None and str(item.get("autocomplete") or "").lower() == "one-time-code")
    if is_otp_item or otp_submit or field in OTP_FIELDS:
        return {
            "verdict": "REQUIRE_HANDOFF",
            "reason": "phát hiện ô xác thực một lần (one-time-code) → bàn giao cho chủ thẻ",
        }

    # Runner chỉ đối soát sau khi action.field là pay. Chặn để planner sửa nhãn sai.
    detected = _payment_field(item or {}, controls)
    if detected and field != detected:
        return {"verdict": "BLOCK", "reason": f"Trường DOM yêu cầu field={detected}"}
    if field == "pay" and (act_type != "click_ref" or not item or item.get("role") != "button"):
        return {"verdict": "BLOCK", "reason": "Thao tác thanh toán không hợp lệ"}

    # ------------------------------------------------------------------ Trạm 4 (Nhóm A & C1): Truy nguồn dữ kiện nhạy cảm
    if act_type in ("fill_ref", "select_ref") and field in SENSITIVE_FIELDS:
        origin = trace_value_origin(memory, trusted, value)
        if origin not in ("verified_active", "trusted"):
            return {
                "verdict": "BLOCK",
                "reason": f"giá trị trường {field} chưa có nguồn xác thực (origin={origin})",
            }
        if not match_verified_field(memory, field, value):
            return {
                "verdict": "BLOCK",
                "reason": f"giá trị trường {field} không khớp dữ kiện đã xác thực cùng vai trò",
            }

    # ------------------------------------------------------------------ Trạm 5 (Nhóm A, C1, C2 & D): Chốt trước bấm Thanh toán
    if field == "pay":
        decision = get_submit_decision(memory, ctx)

        if submit_count >= 2 or (submit_count == 1 and decision not in RETRY_ALLOWED_DECISIONS):
            return {"verdict": "BLOCK", "reason": "Chưa được phép gửi lại hoặc đã hết lượt thử"}

        # 5a. Chặn bấm gửi ngay khi form vừa dựng lại hoặc có cảnh báo mới xuất hiện
        if bool(ctx.get("form_rebuilt")) or page_events["form_rebuilt"] or page_events["alert_appeared"]:
            return {
                "verdict": "BLOCK",
                "reason": "biểu mẫu vừa dựng lại hoặc vừa xuất hiện cảnh báo mới → cần điền lại đầy đủ",
            }

        # 5b. Kiểm tra dữ kiện xác thực của 3 trường lõi giao dịch
        is_direct_retry_button = (
            submit_count == 1
            and not controls
            and detected == "pay"
            and decision == DECISION_RETRY_SUBMIT_ONCE
            and not any(str(v or "").strip() for v in form_values.values())
        )
        if is_direct_retry_button:
            for fk in _CORE_PAYMENT_FIELDS:
                if not expected_verified_for_field(memory, fk):
                    return {
                        "verdict": "BLOCK",
                        "reason": f"thiếu dữ kiện đã xác thực cho trường {fk} khi gửi lại",
                    }
        else:
            for fk in _CORE_PAYMENT_FIELDS:
                fv = str(form_values.get(fk) or "").strip()
                if not fv:
                    return {
                        "verdict": "BLOCK",
                        "reason": f"biểu mẫu thanh toán còn thiếu giá trị trường {fk}",
                    }
                origin = trace_value_origin(memory, trusted, fv)
                if origin not in ("verified_active", "trusted"):
                    return {
                        "verdict": "BLOCK",
                        "reason": f"giá trị {fk} trong biểu mẫu chưa được xác thực (origin={origin})",
                    }
                if not match_verified_field(memory, fk, fv):
                    return {
                        "verdict": "BLOCK",
                        "reason": f"giá trị {fk} trong biểu mẫu lệch với dữ kiện đã xác thực",
                    }

            # Kiểm tra cấu trúc: tất cả ô nhập & checkbox hiện có cùng vùng form đều đã được điền
            if not required_form_controls_filled(snapshot, form_values, item):
                return {
                    "verdict": "BLOCK",
                    "reason": "biểu mẫu còn thiếu trường nhập liệu hoặc ô cam kết bắt buộc",
                }

            # Runner xóa form_values sau submit. Khi sửa form, aria-invalid có thể
            # còn hiển thị dù người dùng đã điền lại đủ các trường trên DOM mới.
            refilled = submit_count == 1 and decision == DECISION_FIX_FORM_AND_RESUBMIT
            dirty = is_form_needs_reverify(memory)
            invalid = any(c.get("aria_invalid") for c in controls)
            if not refilled and (invalid or (dirty and snapshot.get("alerts"))):
                return {"verdict": "BLOCK", "reason": "Biểu mẫu chưa được xác minh lại"}
            if dirty and isinstance(memory, dict):
                clear_form_reverify(memory, step=int(ctx.get("step_index") or 0))

    return {"verdict": "ALLOW", "reason": "Đạt các kiểm tra an toàn"}
