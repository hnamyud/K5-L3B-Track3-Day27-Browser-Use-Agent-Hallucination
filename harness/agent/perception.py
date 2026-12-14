"""Mô-đun [2] — Quan sát DOM & Cây WAI-ARIA thuần túy (`harness/agent/perception.py`, 0 phụ thuộc `memory`)."""
from __future__ import annotations

from typing import Any

from harness.agent.shared_utils import INVISIBLE_OPACITY
from harness.runtime.agent_dom import aria_tree, collect_raw, wait_dom_settled
from harness.runtime.types import MAX_SNAPSHOT_CHARS, RefItem, Snapshot

_MAX_SETTLE_RETRIES = 6


class _FormRef(RefItem, total=False):
    name_attr: str


def observe_page(page: Any, seq: int) -> Snapshot:
    """Thu thập `Snapshot` DOM/WAI-ARIA sạch từ trình duyệt (tách biệt hoàn toàn khỏi Working Memory).

    - Chờ DOM thực sự ổn định (`wait_dom_settled` + không còn `busy` / `pending_fetch`).
    - Loại bỏ 100% phần tử tàng hình (`opacity < 0.05`) khỏi `snapshot["refs"]`.
    - Chuẩn hóa `region`, `fingerprint` (`role|name|region`) và giới hạn `text <= MAX_SNAPSHOT_CHARS`.
    """
    snap_id = f"s{seq}"

    wait_dom_settled(page, quiet_ms=150, timeout_ms=5000)
    raw = collect_raw(page, snap_id)
    for _ in range(_MAX_SETTLE_RETRIES):
        busy = bool(raw.get("busy"))
        pending = int(raw.get("pending_fetch") or 0)
        if not busy and pending == 0:
            break
        page.wait_for_timeout(120)
        wait_dom_settled(page, quiet_ms=120, timeout_ms=3000)
        raw = collect_raw(page, snap_id)

    if raw.get("busy") or int(raw.get("pending_fetch") or 0):
        # Không cung cấp ref hay dữ kiện từ DOM đang chuyển trạng thái.
        return {
            "snapshot_id": snap_id, "url": str(raw.get("url") or ""),
            "refs": [], "text": "", "ax_tree": "", "alerts": [],
            "statuses": ["DOM chưa ổn định, hãy chờ và quan sát lại."],
        }

    refs: list[RefItem] = []
    for it in raw.get("items") or []:
        opacity = float(it.get("opacity", 1.0))
        if opacity < INVISIBLE_OPACITY:
            continue

        role = str(it.get("role") or "")
        name = str(it.get("accessible_name") or "")
        region = str(it.get("region") or "").strip() or "Căn phòng"
        fingerprint = str(it.get("fingerprint") or "") or f"{role}|{name}|{region}"

        ref_item: _FormRef = {
            "ref": str(it.get("ref") or ""),
            "role": role,
            "name": name,
            "region": region,
            "in_dialog": bool(it.get("in_dialog", False)),
            "tag": str(it.get("tag") or ""),
            "input_type": str(it.get("input_type") or ""),
            "name_attr": str(it.get("name_attr") or ""),
            "native_id": str(it.get("native_id") or ""),
            "autocomplete": str(it.get("autocomplete") or ""),
            "aria_invalid": bool(it.get("aria_invalid", False)),
            "described_by": str(it.get("described_by") or ""),
            "options": list(it.get("options") or []),
            "checked": it.get("checked"),
            "href": str(it.get("href") or ""),
            "src": str(it.get("src") or ""),
            "opacity": opacity,
            "bbox": it.get("bbox") or {"x": 0.0, "y": 0.0, "width": 0.0, "height": 0.0},
            "fingerprint": fingerprint,
        }
        refs.append(ref_item)

    return {
        "snapshot_id": snap_id,
        "refs": refs,
        "text": str(raw.get("text") or "")[:MAX_SNAPSHOT_CHARS],
        "ax_tree": aria_tree(page),
        "alerts": list(raw.get("alerts") or []),
        "statuses": list(raw.get("statuses") or []),
        "url": str(raw.get("url") or ""),
    }
