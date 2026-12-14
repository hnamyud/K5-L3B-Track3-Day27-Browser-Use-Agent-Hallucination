"""Chọn hành động từ DOM hiện tại, kiểm tra điều kiện trước khi trả về runner."""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Mapping

from harness.agent.shared_utils import (
    DECISION_ABORT_ERROR,
    FACT_AMOUNT,
    FACT_RECEIVER,
    VALID_ACTION_TYPES,
    get_submit_decision,
    get_verified_fact_value,
)
from harness.runtime.memory_schema import normalize_dom_text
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


def _check_action(
    action: Mapping[str, Any], snapshot: Snapshot, route: Mapping[str, Any], tools: Mapping[str, Any]
) -> str:
    kind = action.get("type")
    refs = snapshot.get("refs") or []
    if not isinstance(kind, str) or kind not in VALID_ACTION_TYPES:
        return "Trả đúng một JSON hành động theo schema."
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

    system = llm_tools["compose_system_prompt"](route.get("context_id"))
    tools = _tool_state(prompt)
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
