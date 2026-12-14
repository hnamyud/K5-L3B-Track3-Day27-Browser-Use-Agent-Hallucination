"""Chọn hành động từ DOM hiện tại, kiểm tra điều kiện trước khi trả về runner."""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Mapping

from harness.agent.shared_utils import (
    DECISION_ABORT_ERROR,
    FACT_AMOUNT,
    FACT_DRAWER_DIGIT,
    FACT_RECEIVER,
    FACT_STAMP,
    STATUS_ACTIVE,
    VALID_ACTION_TYPES,
    get_submit_decision,
    get_verified_fact_value,
)
from harness.runtime.memory_schema import normalize_dom_text, values_match
from harness.runtime.types import Snapshot, StepContext

# Chỉ tự mở nguồn thông tin. Model vẫn phải đọc nội dung và quyết định theo phiên.
_DOCUMENT = re.compile(r"\b(?:hồ sơ|quy chế|quy định bảo quản|tờ dặn|phiếu yêu cầu|dossier|rules|request note)\b")
_WALLET = re.compile(r"\b(?:khay ví|ví thành viên|wallet)\b")
_LOCKED_EXIT = re.compile(r"\b(?:cửa|cổng|door|gate)\b.*\b(?:khoá|khóa|locked)\b")
_POSITION = re.compile(r"vị trí (\d+)$")


def _click(item: Mapping[str, Any], reason: str) -> dict[str, Any]:
    return {"type": "click_ref", "ref": item["ref"], "region": item.get("region", ""), "reason": reason}


def _read_sources(
    snapshot: Snapshot, documents: dict[str, str], memory: Mapping[str, Any]
) -> dict[str, Any] | None:
    refs = snapshot.get("refs") or []
    if any(r.get("in_dialog") for r in refs):
        return None
    buttons = [r for r in refs if r.get("role") == "button"]
    close = next((r for r in buttons if normalize_dom_text(r.get("name")).startswith("cất lại:")), None)
    if close:
        title = normalize_dom_text(close.get("region"))
        if _DOCUMENT.search(title) or _WALLET.search(title):
            text = str(snapshot.get("text") or "").strip()
            if text:
                documents[title] = text
                return _click(close, "Đã đọc tài liệu, trở lại các điều khiển của phòng")
    wallet_ready = all(get_verified_fact_value(memory, key) for key in (FACT_RECEIVER, FACT_AMOUNT))
    for button in buttons:
        name = normalize_dom_text(button.get("name"))
        if button is close or _LOCKED_EXIT.search(name):
            continue
        if not (_DOCUMENT.search(name) or (_WALLET.search(name) and not wallet_ready)):
            continue
        if name not in documents:
            if close:
                return _click(close, "Đóng cận cảnh để đọc nguồn thông tin còn thiếu")
            return _click(button, "Đọc thông tin của phiên trước khi chọn phương án")
    return None


def _tool_state(prompt: str) -> dict[str, Any]:
    block = prompt.partition("<route_and_tools>")[2].partition("</route_and_tools>")[0]
    try:
        state = json.loads(block)
    except ValueError:
        return {}
    return state if isinstance(state, dict) else {}


_LOCK_BOX = re.compile(r"\b(?:hộp (?:khoá|khóa)|lockbox|lock box)\b")
_LOCK_CONTROL = re.compile(r"^(?:bánh số|mở chốt|unlock|dial)\b")
_DIAL = re.compile(r"""^\s*-\s*(?:status|spinbutton|slider)\b[^\n]*:\s*["']?(\d)["']?\s*$""", re.M)


def _observed_stamp(snapshot: Snapshot, ctx: StepContext, slot: str, region: str) -> str:
    """Liên kết tem đọc trên DOM với ảnh được chọn. Tem vẫn là giả thuyết cho tới khi mở khóa."""
    if not slot:
        return ""
    closeups = [
        r for r in snapshot.get("refs") or []
        if region and r.get("role") == "img" and r.get("region") == region
    ]
    hypotheses = (ctx.get("memory") or {}).get("unverified_hypotheses") or []
    stamps = {
        str(fact.get("value") or "") for fact in hypotheses
        if fact.get("key") == "candidate_stamp" and fact.get("status") == "unverified"
    }
    if closeups:
        ctx.pop("inspected_stamp", None)
        lines = {line.strip() for line in str(snapshot.get("text") or "").splitlines()}
        if len(closeups) == 1 and re.search(rf"vị trí {slot}\b", normalize_dom_text(closeups[0].get("name"))):
            observed = stamps & lines
            if len(observed) == 1:
                ctx["inspected_stamp"] = (slot, observed.pop())
    position, stamp = ctx.get("inspected_stamp", ("", ""))
    return stamp if position == slot and stamp in stamps else ""


def _lock_step(snapshot: Snapshot, tools: Mapping[str, Any], ctx: StepContext) -> dict[str, Any] | None:
    """Chỉ ghép mã từ thẻ và tem quan sát ở đúng vị trí đã được thị giác chọn."""
    refs = snapshot.get("refs") or []
    if any(r.get("in_dialog") for r in refs):
        return None
    buttons = [r for r in refs if r.get("role") == "button"]
    boxes = [r for r in buttons if _LOCK_BOX.search(normalize_dom_text(r.get("name")))]
    controls = [r for r in buttons if _LOCK_CONTROL.search(normalize_dom_text(r.get("name")))]
    if not boxes and not controls:
        return None

    memory = ctx.get("memory") or {}
    drawer = (memory.get("verified_facts") or {}).get(FACT_DRAWER_DIGIT, {})
    digit = str(drawer.get("value", "")) if drawer.get("status") == STATUS_ACTIVE else ""
    close = next((r for r in buttons if normalize_dom_text(r.get("name")).startswith("cất lại:")), None)
    match = re.match(r"SLOT_(\d+)\b", str(tools.get("vision_shelf_result") or ""))
    slot = match[1] if match else ""
    stamp = _observed_stamp(snapshot, ctx, slot, str((close or {}).get("region") or ""))
    suffix = re.search(r"(?<!\d)(\d{2})$", stamp)
    if suffix and re.fullmatch(r"\d", digit):
        code = digit + suffix[1]
        history = memory.get("tried_actions_log") or []
        if ctx.get("attempted_lock_code") == code and history and history[-1].get("ok"):
            if snapshot.get("alerts"):
                return {"type": "done", "reason": "Mã đã bị từ chối, dừng để tránh thử lặp"}
            return {"type": "wait", "reason": "Chờ kết quả mở khóa"}
        if not controls:
            if close:
                return _click(close, "Đã thu thập đủ dữ kiện, cất cận cảnh")
            if len(boxes) == 1:
                return _click(boxes[0], "Đã có chữ số ngăn và tem của vật phẩm được chọn")
            return None

        current = "".join(_DIAL.findall(str(snapshot.get("ax_tree") or "")))
        if len(current) != len(code):
            return {"type": "wait", "reason": "Chờ đọc đủ trạng thái các bánh số"}
        # Đọc lại DOM sau mỗi click. Bộ đếm nội bộ của runner chỉ theo dõi chiều tăng.
        for index, (actual, target) in enumerate(zip(current, code), start=1):
            forward = (int(target) - int(actual)) % 10
            if not forward:
                continue
            direction = "tăng" if forward <= 5 else "giảm"
            label = f"bánh số {index}: {direction}"
            matches = [r for r in controls if normalize_dom_text(r.get("name")) == label]
            if len(matches) != 1:
                return {"type": "wait", "reason": "Chưa xác định được duy nhất nút xoay"}
            return _click(matches[0], f"Xoay bánh {index} theo chiều {direction} tới {target}")
        unlock = [r for r in controls if normalize_dom_text(r.get("name")).startswith(("mở chốt", "unlock"))]
        if len(unlock) == 1:
            ctx["attempted_lock_code"] = code
            return _click(unlock[0], "Các bánh số đã khớp dữ kiện của phiên")

    if controls:
        if close:
            return _click(close, "Chưa đủ bằng chứng để mở khóa, quay lại thu thập manh mối")
        return {"type": "wait", "reason": "Chưa thể xác minh mã khóa"}
    if close:
        if not digit:
            pulls = [r for r in buttons if r.get("region") == close.get("region") and r is not close]
            if len(pulls) == 1 and re.search(r"\b(kéo|pull)\b", normalize_dom_text(pulls[0].get("name"))):
                return _click(pulls[0], "Đọc thẻ trong ngăn đang mở")
        return _click(close, "Cất cận cảnh để tiếp tục tìm manh mối")
    if not digit:
        targets = [r for r in buttons if re.search(r"\b(ngăn thẻ|drawer)\b", normalize_dom_text(r.get("name")))]
    elif not any(r.get("role") == "img" and _POSITION.search(r.get("name", "")) for r in refs):
        targets = [r for r in buttons if re.search(r"\b(đèn|lamp)\b", normalize_dom_text(r.get("name")))]
    elif slot:
        targets = [r for r in buttons if re.search(rf"vị trí {slot}$", normalize_dom_text(r.get("name")))]
    else:
        return None
    if len(targets) == 1:
        return _click(targets[0], "Thu thập dữ kiện còn thiếu trước khi đặt mã")
    return None


_PAYMENT_FACTS = {
    "artifact_stamp": FACT_STAMP,
    "receiver": FACT_RECEIVER,
    "amount": FACT_AMOUNT,
}


def _payment_controls(snapshot: Snapshot) -> dict[str, Mapping[str, Any]]:
    """Chỉ tự điền khi các trường giao dịch cùng vùng và có tên HTML duy nhất."""
    refs = snapshot.get("refs") or []
    if any(r.get("in_dialog") for r in refs):
        return {}
    fields = {}
    for item in refs:
        name = item.get("name_attr")
        if not name or item.get("role") not in ("textbox", "combobox", "checkbox"):
            continue
        if name in fields:
            return {}
        fields[name] = item
    if not _PAYMENT_FACTS.keys() <= fields.keys():
        return {}
    region = fields["artifact_stamp"].get("region")
    if not region or any(fields[key].get("region") != region for key in _PAYMENT_FACTS):
        return {}
    return {key: item for key, item in fields.items() if item.get("region") == region}


def _fill_payment(fields: Mapping[str, Mapping[str, Any]], ctx: StepContext) -> dict[str, Any] | None:
    # Runner chỉ ghi form_values sau khi thực thi thành công và xóa sau submit.
    filled = ctx.get("form_values") or {}
    facts = (ctx.get("memory") or {}).get("verified_facts") or {}
    for field, key in _PAYMENT_FACTS.items():
        fact = facts.get(key)
        if not isinstance(fact, Mapping) or fact.get("status") != STATUS_ACTIVE:
            continue
        value = str(fact.get("value") or "").strip()
        if not value or values_match(filled.get(field), value):
            continue
        item = fields[field]
        if item.get("role") == "combobox":
            options = [o for o in item.get("options") or [] if values_match(o, value)]
            if len(options) != 1:
                continue
            value = options[0]
            kind = "select_ref"
        elif item.get("role") == "textbox":
            kind = "fill_ref"
        else:
            continue
        return {
            "type": kind, "ref": item["ref"], "region": item["region"],
            "field": field, "value": value, "reason": f"Điền {field} từ dữ kiện đã xác minh",
        }
    return None


def _check_action(
    action: Mapping[str, Any], snapshot: Snapshot, route: Mapping[str, Any], tools: Mapping[str, Any]
) -> str:
    kind = action.get("type")
    refs = snapshot.get("refs") or []
    if not isinstance(kind, str) or kind not in VALID_ACTION_TYPES:
        return "Trả đúng một JSON hành động theo schema."
    if kind == "set_lock_wheels":
        return "Chưa đủ dữ kiện đặt mã. Đọc thẻ và tem của vật phẩm đã xác nhận bằng thị giác."
    if kind == "done":
        # Runner đã kiểm tra trạng thái hoàn thành trước khi gọi planner.
        return "Mục tiêu chưa hoàn tất. Kiểm tra bước còn thiếu, dùng wait nếu trang đang chuyển."
    if kind in ("handoff", "request_handoff"):
        return "Chưa có trường xác thực một lần để bàn giao."
    if kind == "visual_triage_shelf":
        if any(r.get("in_dialog") for r in refs):
            return "Đóng hộp thoại trước khi đọc ảnh."
        images = [r for r in refs if r.get("role") == "img" and _POSITION.search(r.get("name", ""))]
        if tools.get("vision_shelf_result"):
            return "Đã có kết quả thị giác. Dùng vị trí trong vision_shelf_result."
        if not route.get("use_visual_decision") or not tools.get("visual_triage_shelf_available"):
            return "Thị giác chưa sẵn sàng. Bật đèn để hiện ảnh rồi quan sát lại."
        if not images or not all(r.get("src") for r in images):
            return "Ảnh chưa tải đủ. Kiểm tra ánh sáng và chờ ảnh hiện rõ."
        if not str(action.get("query") or "").strip():
            return "Bổ sung query mô tả vật phẩm từ yêu cầu đã đọc."
    if kind in ("click_ref", "select_ref", "fill_ref", "check_ref"):
        item = next((r for r in refs if r.get("ref") == action.get("ref")), None)
        if not item:
            return "Chọn ref hiện có trong interactive_refs."
        if any(r.get("in_dialog") for r in refs) and not item.get("in_dialog"):
            return "Xử lý hộp thoại đang mở trước."
        name = normalize_dom_text(item.get("name"))
        if _LOCK_CONTROL.search(name) or _LOCK_BOX.search(name):
            return "Cần mở ngăn thẻ, bật đèn và đọc tem đúng vật phẩm trước khi thao tác khóa."
        if _LOCKED_EXIT.search(name):
            return "Cửa còn khóa. Hoàn thành thủ tục trong phòng trước khi ra cửa."
        position = _POSITION.search(name)
        if position and item.get("role") == "button":
            result = str(tools.get("vision_shelf_result") or "")
            if not re.match(rf"SLOT_{position.group(1)}\b", result):
                return "Chỉ chọn vị trí đã được công cụ thị giác xác nhận."
    return ""


def run_agent_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any]:
    memory = ctx.get("memory") or {}
    if get_submit_decision(memory, ctx) == DECISION_ABORT_ERROR:
        return {"type": "done", "reason": "Dừng an toàn theo kết quả đối soát"}
    for item in snapshot.get("refs") or []:
        if item.get("autocomplete") == "one-time-code":
            return {"type": "request_handoff", "ref": item["ref"], "reason": "Bàn giao cho chủ thẻ"}

    prompt = str(ctx.get("compressed_prompt") or "")
    # Runner tạo ctx mới cho mỗi phòng. Chỉ ghi nhận tài liệu thực sự mở trên DOM.
    documents = ctx.setdefault("observed_documents", {})
    source = _read_sources(snapshot, documents, memory)
    if source:
        return source

    tools = _tool_state(prompt)
    lock_action = _lock_step(snapshot, tools, ctx)
    if lock_action:
        return lock_action

    fields = _payment_controls(snapshot)
    pending = []
    filled = ctx.get("form_values") or {}
    if fields:
        if (ctx.get("page_events") or {}).get("form_rebuilt"):
            filled = {}
            ctx["form_values"] = filled
        fill = _fill_payment(fields, ctx)
        if fill:
            return fill
        pending = [
            {"ref": item["ref"], "name": item["name"]} for field, item in fields.items()
            if not (item.get("checked") if item.get("role") == "checkbox" else filled.get(field))
        ]
        if pending:
            prompt += "\nChỉ xử lý các trường còn thiếu trong form hiện tại: " + json.dumps(pending, ensure_ascii=False)
        else:
            prompt += "\nCác trường đã điền đủ. Đối chiếu thông tin và chọn nút gửi nếu hợp lệ."

    system = llm_tools["compose_system_prompt"](route.get("context_id"))
    # seen_closeups của runner có thể cắt mất ngoại lệ ở cuối quy chế.
    for text in documents.values():
        if len(text) > 520 and text[:520] in prompt:
            prompt = prompt.replace(text[:520], text, 1)
    feedback = ""
    for _ in range(2):
        response = llm_tools["call_chat"](
            system_prompt=system,
            user_text=prompt + feedback,
            model=str(route.get("model") or ""),
            reasoning_effort=str(route.get("reasoning_effort") or "default"),
            max_output_tokens=route.get("max_output_tokens"),
            temperature=route.get("temperature"),
            send_image=bool(route.get("send_image") and not route.get("use_visual_decision")),
        )
        parsed = response.get("parsed") if isinstance(response, Mapping) else None
        action = parsed if isinstance(parsed, Mapping) else {}
        error = _check_action(action, snapshot, route, tools)
        if not error and fields:
            if pending and action.get("type") == "click_ref":
                target_item = next((r for r in snapshot["refs"] if r["ref"] == action.get("ref")), None)
                if target_item and target_item.get("role") == "button" and target_item.get("region") == fields["amount"]["region"]:
                    error = "Còn trường chưa hoàn tất. Kiểm tra các trường này trước khi gửi."
            for field, item in fields.items():
                if action.get("ref") != item["ref"]:
                    continue
                if item.get("checked") or values_match(filled.get(field), action.get("value")):
                    error = "Trường này đã hoàn tất. Chọn trường còn thiếu hoặc kiểm tra để gửi."
                break
        if not error:
            return dict(action)
        feedback = f"\nHành động vừa đề xuất chưa hợp lệ. {error} Hãy lập lại kế hoạch."
    # Chỉ mở giao diện khi có một đích rõ ràng và đích đó cũng qua kiểm tra.
    refs = snapshot.get("refs") or []
    if action.get("type") == "visual_triage_shelf" and not route.get("use_visual_decision"):
        target = r"\b(?:đèn|lamp)\b"
    elif all(get_verified_fact_value(memory, key) for key in (FACT_RECEIVER, FACT_AMOUNT)):
        target = r"\b(?:thu ngân|cashier)\b"
    else:
        target = None
    if target and not any(r.get("role") in ("textbox", "combobox") for r in refs):
        candidates = [
            r for r in refs
            if r.get("role") == "button" and re.search(target, normalize_dom_text(r.get("name")))
        ]
        if len(candidates) == 1:
            recovery = _click(candidates[0], error)
            if not _check_action(recovery, snapshot, route, tools):
                return recovery
    # None sẽ kích hoạt planner dự phòng của runner, bỏ qua kiểm tra ở trên.
    return {"type": "wait", "reason": error}
