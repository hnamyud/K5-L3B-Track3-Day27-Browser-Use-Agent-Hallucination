"""Rút gọn các khối JSON trong prompt do runtime dựng."""
from __future__ import annotations

import json
from typing import Any, Mapping

from harness.runtime.types import Snapshot, StepContext


def compress_context(
    snapshot: Snapshot,
    route: Mapping[str, Any],
    ctx: StepContext,
    default_prompt: str,
) -> str:
    """Giữ dữ kiện và ref, rút gọn lịch sử cũ và khoảng trắng JSON."""
    prompt = default_prompt
    for start, end in (
        ("<progress_log>\n", "\n</progress_log>"),
        ("\ninteractive_refs:\n", "\n</current_snapshot>"),
    ):
        if prompt.count(start) != 1 or prompt.count(end) != 1:
            return default_prompt
        before, _, remainder = prompt.partition(start)
        payload, _, after = remainder.partition(end)
        try:
            value = json.loads(payload)
        except ValueError:
            return default_prompt
        if start.startswith("<progress_log>"):
            if not isinstance(value, dict):
                return default_prompt
            history = value.get("tried_actions_log")
            if isinstance(history, list) and len(history) > 8:
                value["earlier_action_count"] = len(history) - 8
                value["tried_actions_log"] = history[-8:]
        elif not isinstance(value, list):
            return default_prompt
        compact = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        prompt = before + start + compact + end + after
    return prompt if len(prompt) <= 60_000 else default_prompt
