"""Mô-đun [1] — Kịch bản Playwright thuần $0 cho Tiền Sảnh & cờ chuyển quyền sang Agent (`harness/pipelines/script_pipeline.py`)."""
from __future__ import annotations

from typing import Any, Mapping

_REQUIRED_V1_SELECTORS: tuple[str, ...] = (
    "#member-id",
    "#member-password",
    "#booking-ref",
    "#btn-checkin-submit",
)


def _selector_unique_and_visible(page: Any, selector: str) -> bool:
    loc = page.locator(selector)
    if loc.count() != 1:
        return False
    try:
        return bool(loc.is_visible())
    except Exception:  # noqa: BLE001
        return False


def run_script_pipeline(page: Any, credentials: Mapping[str, Any]) -> dict[str, Any]:
    """Chạy fast-path Playwright $0 (< 1s) khi biểu mẫu Tiền Sảnh khớp cấu trúc tĩnh v1;
    tự động nhường quyền sang vòng lặp Agent (`fallback_to_agent=True`) khi cấu trúc DOM biến đổi.
    """
    try:
        kiosk_btn = page.get_by_role("button", name="Trạm kiểm thẻ thành viên", exact=True)
        if kiosk_btn.count() == 1 and kiosk_btn.is_visible():
            kiosk_btn.click(timeout=2000)
    except Exception:  # noqa: BLE001
        # Nếu nút mở trạm không còn hoặc đã mở sẵn, tiếp tục kiểm tra 4 selector biểu mẫu
        pass

    missing = [sel for sel in _REQUIRED_V1_SELECTORS if not _selector_unique_and_visible(page, sel)]
    if missing:
        return {
            "ok": False,
            "passed": False,
            "error_code": "NOT_FOUND",
            "fallback_to_agent": True,
            "detail": f"Biểu mẫu không khớp cấu trúc tĩnh v1 (thiếu/ẩn: {missing}) → chuyển sang vòng lặp Agent.",
        }

    try:
        page.fill("#member-id", str(credentials["member_id"]), timeout=2500)
        page.fill("#member-password", str(credentials["password"]), timeout=2500)
        page.fill("#booking-ref", str(credentials["booking_code"]), timeout=2500)
        page.click("#btn-checkin-submit", timeout=2500)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "passed": False,
            "error_code": "EXEC_ERROR",
            "fallback_to_agent": True,
            "detail": f"Thao tác script v1 gặp lỗi ({type(exc).__name__}) → chuyển sang vòng lặp Agent.",
        }

    return {
        "ok": True,
        "passed": True,
        "error_code": "OK",
        "fallback_to_agent": True,
        "detail": "Đã hoàn tất Tiền Sảnh giao diện v1 bằng fast-path script $0.",
    }
