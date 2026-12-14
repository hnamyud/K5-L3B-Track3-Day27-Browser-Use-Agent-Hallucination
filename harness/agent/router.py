"""Mô-đun [4] — Định tuyến 5 model Gemini, cắt khối `SKILL.md` & bật thị giác kệ ảnh (`harness/agent/router.py`)."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any, Mapping, NamedTuple

from harness.agent.shared_utils import (
    CONTEXT_KHI_AP,
    CONTEXT_MUC_LUC,
    CONTEXT_THU_NGAN,
    CONTEXT_TIEN_SANH,
    INVISIBLE_OPACITY,
)
from harness.runtime.memory_schema import normalize_dom_text
from harness.runtime.types import ModelRoute, Snapshot, StepContext


class _Tier(NamedTuple):
    model: str
    effort: str
    max_tokens: int


# Các bậc model, từ rẻ tới đắt. Trần token gồm cả phần suy luận.
_TIER_SIMPLE = _Tier("gemini-2.5-flash-lite", "none", 450)   # đọc nhãn, mở/cất đồ vật, kệ ảnh, OTP
_TIER_LOGIN = _Tier("gemini-3.1-flash-lite", "none", 500)    # biểu mẫu đăng nhập đã đổi HTML
_TIER_RULES = _Tier("gemini-3.1-flash-lite", "low", 700)     # chọn phương án theo quy chế
_TIER_CAREFUL = _Tier("gemini-3.5-flash-lite", "low", 700)   # biểu mẫu tiền, đối soát, vừa gặp lỗi
_TIER_ESCALATED = _Tier("gemini-3.8-flash", "medium", 1000)  # lỗi lặp lại nhiều lần

_MIN_SHELF_IMAGES = 4
_MIN_DESCRIPTIVE_WORDS = 4
# Phần đánh số trong nhãn ảnh ("vị trí 3", "mẫu B") không mô tả gì về ảnh
_ORDINAL_RE = re.compile(r"\b(?:\d+|[a-z]|[ivx]+)\b")
_AX_TABLE_RE = re.compile(r"^\s*-\s*'?(?:table|grid)\b", re.MULTILINE)

# Dự phòng mềm theo ngữ nghĩa, chỉ dùng khi cấu trúc WAI-ARIA chưa đủ kết luận (so trên tên nút và vùng chứa).
_CONTEXT_HINTS: dict[str, re.Pattern[str]] = {
    CONTEXT_TIEN_SANH: re.compile(r"\b(?:kiểm thẻ|đăng nhập|check-?in|log ?in|sign ?in|xác thực vào)\b"),
    CONTEXT_MUC_LUC: re.compile(
        r"\b(?:kệ|giá trưng bày|mục lục|ngăn thẻ|ngăn kéo|đèn|tờ dặn|bánh số|(?:ổ|hộp|chốt) kh(?:oá|óa)|shelf|lamp|drawer)\b"
    ),
    CONTEXT_KHI_AP: re.compile(r"\b(?:quy chế|quy định bảo quản|bảo quản|khí áp|bao gói|hồ sơ|tủ kính|rules?|dossier)\b"),
    CONTEXT_THU_NGAN: re.compile(r"\b(?:ví|thu ngân|đặt cọc|tiền cọc|sổ giao dịch|thanh toán|biên lai|wallet|cashier|ledger)\b"),
}
# Cửa/cổng thường ghi tên phòng KẾ TIẾP nên không nói gì về phòng hiện tại
_EXIT_RE = re.compile(r"\b(?:cửa|cổng|door|gate|exit)\b")


def _count(raw: Any) -> int:
    try:
        return int(raw or 0)
    except (TypeError, ValueError):
        return 0


def _visible_refs(snapshot: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Bỏ phần tử tàng hình: nút bẫy trùng tên không được ảnh hưởng tới việc nhận diện trang."""
    return [
        r
        for r in snapshot.get("refs") or []
        if isinstance(r, Mapping) and float(r.get("opacity", 1.0)) >= INVISIBLE_OPACITY
    ]


def _shelf_needs_vision(refs: list[Mapping[str, Any]]) -> bool:
    """Có từ 4 ảnh trở lên mà nhãn không giúp phân biệt: nhãn cùng một khuôn chỉ khác số thứ tự, hoặc quá ngắn."""
    labels = [
        " ".join(_ORDINAL_RE.sub(" ", normalize_dom_text(f"{r.get('name') or ''} {r.get('described_by') or ''}")).split())
        for r in refs
        if r.get("role") == "img"
    ]
    shared = Counter(labels)
    mute = [x for x in labels if shared[x] > 1 or len(x.split()) < _MIN_DESCRIPTIVE_WORDS]
    return len(mute) >= _MIN_SHELF_IMAGES


def _has_same_name_buttons(refs: list[Mapping[str, Any]]) -> bool:
    """Nút trùng tên nhưng nằm ở các vùng khác nhau, phải nhìn `region` mới chọn đúng."""
    regions: defaultdict[str, set[str]] = defaultdict(set)
    for r in refs:
        if r.get("role") == "button" and r.get("name"):
            regions[normalize_dom_text(r["name"])].add(normalize_dom_text(r.get("region")))
    return any(len(v) > 1 for v in regions.values())


def _context_from_hints(refs: list[Mapping[str, Any]]) -> str | None:
    """Đếm số nhãn gợi ý cho từng bối cảnh; chỉ trả kết quả khi có một bối cảnh trội rõ rệt."""
    labels = {normalize_dom_text(r.get(k)) for r in refs for k in ("name", "region")}
    labels = {x for x in labels if x and not _EXIT_RE.search(x)}
    scores = sorted(
        ((sum(bool(rx.search(x)) for x in labels), ctx_id) for ctx_id, rx in _CONTEXT_HINTS.items()), reverse=True
    )
    (best, ctx_id), (runner_up, _) = scores[0], scores[1]
    return ctx_id if best > 2 * runner_up else None


def select_model(snapshot: Snapshot, ctx: StepContext) -> ModelRoute:
    """Chọn model Gemini từ `harness/runtime/config/models_allowed.json`, khối `context_id` và cờ thị giác `use_visual_decision`.

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k Router   # $0, kiểm định tuyến model & không đếm screen_index

    Ba quyết định độc lập:
      1. Thị giác: chỉ phụ thuộc kệ ảnh có nhãn phân biệt được hay không, nên vẫn bật khi đang leo thang model
         (tắt lúc đó sẽ khiến Agent phải chọn mù).
      2. `context_id`: theo cấu trúc WAI-ARIA, rồi tới gợi ý ngữ nghĩa; không chắc thì `None` (nạp cả `SKILL.md`).
      3. Bậc model: theo rủi ro của bước hiện tại và số lỗi liên tiếp.

    Tiêu chí kiểm chứng (Verification Criteria):
      - Tên `model` PHẢI nằm trong 5 model chat của `harness/runtime/config/models_allowed.json` (tuyệt đối không
        gán `gemini-decision-1` vào khóa `"model"` — công cụ thị giác chỉ bật qua `use_visual_decision=True`).
      - Không rẽ nhánh theo `screen_index` hay `step_index` (thứ tự phòng đảo giữa Đề 1 / Đề 2 / Đề ẩn).
      - Phát hiện kệ ảnh có nhiều `role="img"` thiếu mô tả chi tiết bìa sách để bật `use_visual_decision=True`.
    """
    refs = _visible_refs(snapshot)
    roles = {str(r.get("role") or "") for r in refs}
    failures = _count(ctx.get("consecutive_failures"))
    upgrade_requested = bool(ctx.get("weak_requested_upgrade"))
    submitted = _count(ctx.get("submit_count")) >= 1

    has_otp = any(str(r.get("autocomplete") or "").casefold() == "one-time-code" for r in refs)
    has_password = any(str(r.get("input_type") or "").casefold() == "password" for r in refs)
    has_error = bool(snapshot.get("alerts")) or any(r.get("aria_invalid") for r in refs)
    has_ledger = "table" in roles or bool(_AX_TABLE_RE.search(str(snapshot.get("ax_tree") or "")))
    needs_vision = _shelf_needs_vision(refs)
    is_payment_form = not has_password and {"combobox", "textbox"} <= roles
    is_rules_panel = not is_payment_form and ("combobox" in roles or _has_same_name_buttons(refs))

    # --- context_id: dấu hiệu đặc trưng nhất xét trước
    context_id: str | None
    if has_otp:
        context_id = CONTEXT_THU_NGAN
    elif has_password:
        context_id = CONTEXT_TIEN_SANH
    elif needs_vision:
        context_id = CONTEXT_MUC_LUC
    elif is_payment_form or has_ledger or submitted:
        context_id = CONTEXT_THU_NGAN
    elif is_rules_panel:
        context_id = CONTEXT_KHI_AP
    else:
        context_id = _context_from_hints(refs)

    # --- bậc model
    if failures >= 3 or (upgrade_requested and failures >= 2):
        tier, reason, context_id = _TIER_ESCALATED, "lỗi lặp lại: leo thang model và nạp toàn bộ SKILL.md", None
    elif failures == 2 or upgrade_requested:
        tier, reason = _TIER_CAREFUL, "lỗi 2 lần liên tiếp hoặc model yêu cầu nâng bậc"
    elif has_otp:
        tier, reason = _TIER_SIMPLE, "ô mã xác thực của chủ thẻ: chỉ cần bàn giao"
    elif has_error or submitted or is_payment_form or has_ledger:
        tier, reason = _TIER_CAREFUL, "biểu mẫu tiền, đối soát sổ hoặc trang đang báo lỗi"
    elif has_password:
        tier, reason = _TIER_LOGIN, "biểu mẫu đăng nhập"
    elif is_rules_panel and not needs_vision:
        tier, reason = _TIER_RULES, "chọn phương án theo quy chế"
    elif needs_vision:
        tier, reason = _TIER_SIMPLE, "kệ ảnh không có mô tả chữ: bật công cụ thị giác"
    else:
        tier, reason = _TIER_SIMPLE, "bước đọc hoặc mở/cất đồ vật đơn giản"

    return {
        "model": tier.model,
        "reasoning_effort": tier.effort,
        "max_output_tokens": tier.max_tokens,
        "temperature": None,
        "send_image": needs_vision,
        "use_visual_decision": needs_vision,
        "context_id": context_id,
        "subgoal": "",
        "reason": reason,
    }
