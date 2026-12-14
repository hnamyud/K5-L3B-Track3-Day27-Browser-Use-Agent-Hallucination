"""Mô-đun [6] — Vòng suy luận 1 bước gọi LLM thật có đo lường (`harness/agent/agent_loop.py`)."""
from __future__ import annotations

from typing import Any, Callable, Mapping

from harness.agent.shared_utils import VALID_ACTION_TYPES
from harness.runtime.models_catalog import cheapest_chat_model
from harness.runtime.types import Snapshot, StepContext


def _valid_action(response: Mapping[str, Any]) -> dict[str, Any] | None:
    action = response.get("parsed")
    if isinstance(action, Mapping):
        kind = action.get("type")
        if isinstance(kind, str) and kind in VALID_ACTION_TYPES:
            return dict(action)
    return None


def run_agent_step(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    llm_tools: Mapping[str, Callable[..., Any]],
) -> dict[str, Any] | None:
    """Chọn một hành động và sửa định dạng một lần khi cần."""
    sys_p = llm_tools["compose_system_prompt"](route.get("context_id"))
    user_text = str(ctx.get("compressed_prompt") or "")
    send_img = bool(route.get("send_image", False) and not route.get("use_visual_decision", False))
    resp = llm_tools["call_chat"](
        system_prompt=sys_p,
        user_text=user_text,
        model=str(route.get("model") or ""),
        reasoning_effort=str(route.get("reasoning_effort") or "default"),
        max_output_tokens=route.get("max_output_tokens"),
        temperature=route.get("temperature"),
        send_image=send_img,
    )
    if not isinstance(resp, Mapping):
        return None
    action = _valid_action(resp)
    if action is not None:
        return action
    draft = resp.get("raw_text") or resp.get("text") or resp.get("parsed")
    if not draft:
        return None
    repair = llm_tools["call_chat"](
        system_prompt=sys_p,
        user_text=("Chuyển bản nháp sau thành một hành động JSON hợp lệ. "
                   "Giữ nguyên ý định, ref và giá trị. Nếu thiếu thông tin, trả null.\n"
                   + str(draft)),
        model=cheapest_chat_model(),
        reasoning_effort="none",
        max_output_tokens=250,
        send_image=False,
    )
    return _valid_action(repair) if isinstance(repair, Mapping) else None
