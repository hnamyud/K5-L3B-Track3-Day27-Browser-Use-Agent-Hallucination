"""Chọn hành động từ DOM hiện tại, kiểm tra điều kiện trước khi trả về runner.

Nguyên tắc: các luật tất định ở đây là ĐƯỜNG TẮT $0 cho tình huống nhận ra chắc chắn. Khi không nhận ra, hoặc
đường tắt không làm trang thay đổi, quyền quyết định thuộc về model kèm thông tin còn thiếu. Chỉ điều kiện an toàn
(mở khóa khi chưa có bằng chứng, OTP, thanh toán) mới được từ chối hành động của model.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Mapping

from harness.agent.shared_utils import (
    CTX_REJECTED_PLANS,
    DECISION_ABORT_ERROR,
    FACT_AMOUNT,
    FACT_DRAWER_DIGIT,
    FACT_RECEIVER,
    FACT_STAMP,
    FORM_INPUT_ROLES,
    INVISIBLE_OPACITY,
    ROOM_REGION,
    VALID_ACTION_TYPES,
    current_room_actions,
    get_submit_decision,
    get_verified_fact_value,
    is_active_status,
    is_going_in_circles,
    is_payment_button,
    repeated_actions,
)
from harness.runtime.memory_schema import normalize_dom_text, values_match
from harness.runtime.types import Snapshot, StepContext

# Chỉ tự mở nguồn thông tin. Model vẫn phải đọc nội dung và quyết định theo phiên.
_DOCUMENT = re.compile(r"\b(?:hồ sơ|quy chế|quy định bảo quản|tờ dặn|phiếu yêu cầu|dossier|rules|request note)\b")
_WALLET = re.compile(r"\b(?:khay ví|ví thành viên|wallet)\b")
_LOCKED_EXIT = re.compile(r"\b(?:cửa|cổng|door|gate)\b.*\b(?:khoá|khóa|locked)\b")
_POSITION = re.compile(r"vị trí (\d+)$")  # luôn so trên tên đã chuẩn hóa, vì nhãn có thể viết hoa khác nhau
_AX_SELECT = re.compile(r"""^(\s*)-\s*'?combobox "(.*?)"[^\n]*:\s*$""")
_AX_OPTION = re.compile(r"""^(\s*)-\s*'?option "(.*?)"(.*)$""")
_AX_TEXTBOX = re.compile(r"""^\s*-\s*'?textbox "(.*?)"[^:\n]*(:\s*\S.*)?$""", re.M)
_PLACEHOLDER = re.compile(r"^(?:\W|chọn\b|select\b|choose\b)")
# Mỗi phòng chỉ dùng một phần trần lượt gọi của cả lượt chạy, để một phòng bế tắc không kéo hỏng phòng sau
_MAX_ROOM_CALLS = 40


def _click(item: Mapping[str, Any], reason: str) -> dict[str, Any]:
    return {"type": "click_ref", "ref": item["ref"], "region": item.get("region", ""), "reason": reason}


def _position_of(item: Mapping[str, Any], refs: list[Any]) -> str:
    """Số vị trí của ảnh hoặc của nút chọn ảnh đó (nút không ghi số thì suy từ ảnh nằm bên trong nút)."""
    match = _POSITION.search(normalize_dom_text(item.get("name")))
    if match or item.get("role") != "button":
        return match[1] if match else ""
    box = item.get("bbox") or {}
    for image in refs:
        position = _POSITION.search(normalize_dom_text(image.get("name"))) if image.get("role") == "img" else None
        inner = image.get("bbox") or {}
        if not position or not box or not inner or image.get("region") != item.get("region"):
            continue
        x, y = inner["x"] + inner["width"] / 2, inner["y"] + inner["height"] / 2
        if box["x"] <= x <= box["x"] + box["width"] and box["y"] <= y <= box["y"] + box["height"]:
            return position[1]
    return ""


def _shelf_images(refs: list[Any]) -> list[Mapping[str, Any]]:
    return [r for r in refs if r.get("role") == "img" and _position_of(r, refs)]


def _select_states(snapshot: Snapshot) -> dict[str, str]:
    """Giá trị đang chọn của từng combobox theo cây trợ năng; rỗng nếu vẫn ở dòng mời chọn."""
    states: dict[str, str] = {}
    name, depth, index = "", -1, 0
    for line in str(snapshot.get("ax_tree") or "").splitlines():
        select = _AX_SELECT.match(line)
        if select:
            name, depth, index = select[2], len(select[1]), 0
            states[name] = ""
            continue
        option = _AX_OPTION.match(line)
        if not option or not name or len(option[1]) <= depth:
            name = ""
            continue
        is_placeholder = index == 0 and bool(_PLACEHOLDER.match(normalize_dom_text(option[2])))
        if "[selected]" in option[3] and not is_placeholder:
            states[name] = option[2]
        index += 1
    return states


def _open_closeup(refs: list[Any]) -> Mapping[str, Any] | None:
    """Nút cất của cận cảnh đang mở (None nếu đang nhìn cả phòng)."""
    return next(
        (r for r in refs if r.get("role") == "button" and normalize_dom_text(r.get("name")).startswith("cất lại:")), None
    )


def _has_inputs(refs: list[Any], region: Any) -> bool:
    return any(r.get("region") == region and r.get("role") in (*FORM_INPUT_ROLES, "checkbox") for r in refs)


def _take_shortcut(action: dict[str, Any] | None, snapshot: Snapshot, ctx: StepContext) -> dict[str, Any] | None:
    """Cho đường tắt chạy tối đa 2 lần trên cùng một trạng thái trang, sau đó nhường model.

    Một luật tất định không biết mình sai: nếu nó mở/cất mãi cùng một thứ thì trang quay về đúng trạng thái cũ.
    """
    if action is None:
        return None
    target = next((r for r in snapshot.get("refs") or [] if r.get("ref") == action.get("ref")), {})
    key = "|".join(
        str(x or "") for x in (
            action["type"], target.get("fingerprint"), action.get("value"), snapshot.get("text"), snapshot.get("ax_tree"),
        )
    )
    uses = ctx.setdefault("shortcut_uses", {})
    uses[key] = uses.get(key, 0) + 1
    return action if uses[key] <= 2 else None


def _read_sources(snapshot: Snapshot, ctx: StepContext) -> dict[str, Any] | None:
    refs = snapshot.get("refs") or []
    if any(r.get("in_dialog") for r in refs):
        return None
    documents = ctx.setdefault("observed_documents", {})
    memory = ctx.get("memory") or {}
    buttons = [r for r in refs if r.get("role") == "button"]
    close = _open_closeup(refs)
    if close:
        title = normalize_dom_text(close.get("region"))
        opened_by = ctx.pop("opening_source", "")  # tên đồ vật có thể khác tiêu đề cận cảnh của nó
        is_source = bool(opened_by or _DOCUMENT.search(title) or _WALLET.search(title))
        # Cận cảnh có ô nhập là nơi thao tác, không phải tài liệu chỉ để đọc.
        if is_source and not _has_form(refs):
            text = str(snapshot.get("text") or "").strip()
            if text:
                documents[title] = text
                if opened_by:
                    documents[opened_by] = text
                return _click(close, "Đã đọc tài liệu, trở lại các điều khiển của phòng")
    wallet_ready = all(get_verified_fact_value(memory, key) for key in (FACT_RECEIVER, FACT_AMOUNT))
    attempts = ctx.setdefault("source_attempts", {})
    for button in buttons:
        name = normalize_dom_text(button.get("name"))
        if attempts.get(name, 0) >= 2:
            continue  # mở không được: để model tự tìm cách khác
        if button is close or _is_locked_exit(button, refs):
            continue
        if not (_DOCUMENT.search(name) or (_WALLET.search(name) and not wallet_ready)):
            continue
        if name not in documents:
            if close:
                return None if _has_form(refs) else _click(close, "Đóng cận cảnh để đọc nguồn thông tin còn thiếu")
            ctx["opening_source"] = name
            attempts[name] = attempts.get(name, 0) + 1
            return _click(button, "Đọc thông tin của phiên trước khi chọn phương án")
    return None


def _has_form(refs: list[Any]) -> bool:
    """Đang mở một biểu mẫu (vùng của ô nhập là tên biểu mẫu, không nhất thiết trùng tên cận cảnh)."""
    return any(r.get("role") in (*FORM_INPUT_ROLES, "checkbox") for r in refs)


def _is_locked_exit(item: Mapping[str, Any], refs: list[Any]) -> bool:
    """Cửa phòng đang khóa. Nút gửi của biểu mẫu có thể mang tên tương tự nhưng chính là thủ tục mở cửa."""
    if item.get("input_type") == "submit" or _has_inputs(refs, item.get("region")):
        return False
    return bool(_LOCKED_EXIT.search(normalize_dom_text(item.get("name"))))


def _tool_state(prompt: str) -> dict[str, Any]:
    block = prompt.partition("<route_and_tools>")[2].partition("</route_and_tools>")[0]
    try:
        state = json.loads(block)
    except ValueError:
        return {}
    return state if isinstance(state, dict) else {}


_LOCK_BOX = re.compile(r"\b(?:hộp (?:khoá|khóa)|lockbox|lock box)\b")
_DIAL = re.compile(r"""^\s*-\s*(?:status|spinbutton|slider)\b[^\n]*:\s*["']?(\d)["']?\s*$""", re.M)
_MAX_LOCK_ATTEMPTS = 3


def _lock_panel(snapshot: Snapshot) -> tuple[str, list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    """Nhận ổ khóa số theo cấu trúc: cận cảnh có từ 2 ô hiển thị 1 chữ số trở lên.

    Trả về (các chữ số đang hiện, nút xoay, nút xác nhận). Nút xoay có số thứ tự bánh trong tên, nút xác nhận thì không.
    """
    refs = snapshot.get("refs") or []
    close = _open_closeup(refs)
    dials = "".join(_DIAL.findall(str(snapshot.get("ax_tree") or "")))
    if not close or len(dials) < 2:
        return "", [], []
    buttons = [r for r in refs if r.get("role") == "button" and r.get("region") == close.get("region") and r is not close]
    wheels = [r for r in buttons if re.search(r"\d", str(r.get("name") or ""))]
    return dials, wheels, [r for r in buttons if r not in wheels]


def _vision_slot(tools: Mapping[str, Any]) -> str:
    match = re.match(r"SLOT_(\d+)\b", str(tools.get("vision_shelf_result") or ""))
    return match[1] if match else ""


def _record_inspection(snapshot: Snapshot, ctx: StepContext) -> None:
    """Gắn mã đọc được trong cận cảnh với vị trí của ảnh, ở mọi phòng và mọi cách đặt tên đồ vật."""
    refs = snapshot.get("refs") or []
    close = _open_closeup(refs)
    if not close:
        return
    images = [r for r in refs if r.get("role") == "img" and r.get("region") == close.get("region")]
    position = re.search(r"vị trí (\d+)\b", normalize_dom_text(images[0].get("name"))) if len(images) == 1 else None
    if not position:
        return
    text = str(snapshot.get("text") or "")
    seen = [
        str(fact.get("value") or "") for fact in (ctx.get("memory") or {}).get("unverified_hypotheses") or []
        if isinstance(fact, Mapping) and fact.get("key") == "candidate_stamp"
    ]
    if len(seen) == 1 and seen[0] and seen[0] in text:
        inspected = ctx.setdefault("inspected_stamps", {})
        inspected.pop(position[1], None)
        inspected[position[1]] = seen[0]


def _mark_lock_attempt(snapshot: Snapshot, ctx: StepContext, code: str) -> None:
    ctx["attempted_lock_code"] = code
    ctx["alerts_before_attempt"] = list(snapshot.get("alerts") or [])


def _note_rejected_code(snapshot: Snapshot, ctx: StepContext) -> None:
    """Ghi nhận mã vừa bị ổ khóa từ chối để không thử lại và để mở đường chọn vật phẩm khác.

    Cảnh báo của lần thử trước vẫn nằm trên trang, nên chỉ cảnh báo MỚI so với lúc bấm mới là câu trả lời.
    """
    code = str(ctx.get("attempted_lock_code") or "")
    alerts = list(snapshot.get("alerts") or [])
    if not code or not alerts or alerts == ctx.get("alerts_before_attempt"):
        return
    ctx.pop("attempted_lock_code", None)
    ctx.setdefault("rejected_lock_codes", []).append(code)
    wrong = [p for p, stamp in (ctx.get("inspected_stamps") or {}).items() if stamp.endswith(code[1:])]
    ctx.setdefault("rejected_positions", []).extend(wrong)


def _evidenced_code(tools: Mapping[str, Any], ctx: StepContext) -> str:
    """Mã ghép từ chữ số trên thẻ và tem của vật phẩm đã xem; rỗng nếu còn thiếu bằng chứng."""
    digit = get_verified_fact_value(ctx.get("memory"), FACT_DRAWER_DIGIT)
    rejected = ctx.get("rejected_lock_codes") or []
    if not re.fullmatch(r"\d", digit) or len(rejected) >= _MAX_LOCK_ATTEMPTS:
        return ""
    inspected = ctx.get("inspected_stamps") or {}
    slots = [_vision_slot(tools)]
    if rejected:
        # Lựa chọn đầu đã sai: xét các vật phẩm khác đã xem, mới nhất trước.
        slots += reversed(list(inspected))
    for slot in slots:
        suffix = re.search(r"(?<!\d)(\d{2})$", inspected.get(slot, ""))
        if suffix and digit + suffix[1] not in rejected:
            return digit + suffix[1]
    return ""


def _is_supported_code(code: str, tools: Mapping[str, Any], ctx: StepContext) -> bool:
    """Mã chỉ gồm đúng các chữ số đã đọc trên thẻ và tem, theo bất kỳ thứ tự nào.

    Harness thử cách ghép thông dụng trước. Nếu cách đó bị từ chối, model được ghép theo hướng dẫn nó đọc trên
    trang, nhưng không được đưa vào chữ số chưa từng quan sát.
    """
    digit = get_verified_fact_value(ctx.get("memory"), FACT_DRAWER_DIGIT)
    rejected = ctx.get("rejected_lock_codes") or []
    if not digit or code in rejected or len(rejected) >= _MAX_LOCK_ATTEMPTS:
        return False
    inspected = ctx.get("inspected_stamps") or {}
    stamps = list(inspected.values()) if rejected else [inspected.get(_vision_slot(tools), "")]
    for stamp in stamps:
        suffix = re.search(r"(\d+)$", stamp)
        if suffix and sorted(code) == sorted(digit + suffix[1]):
            return True
    return False


def _missing_evidence(tools: Mapping[str, Any], ctx: StepContext) -> str:
    missing = []
    if not get_verified_fact_value(ctx.get("memory"), FACT_DRAWER_DIGIT):
        missing.append("chữ số ghi trên thẻ (mở đồ vật chứa thẻ và làm hết thao tác trong đó)")
    if not _vision_slot(tools):
        missing.append("vị trí vật phẩm do công cụ thị giác trả về (cần ảnh hiện rõ, có thể phải bật đèn trước)")
    elif ctx.get("rejected_lock_codes"):
        missing.append(
            "mã khác với mã đã bị từ chối (" + ", ".join(ctx["rejected_lock_codes"]) + "): đọc lại hướng dẫn trên trang "
            "xem cách ghép các chữ số có khác không, hoặc xem tem của một vật phẩm KHÁC"
        )
    elif _vision_slot(tools) not in (ctx.get("inspected_stamps") or {}):
        missing.append(f"mã tem của vật phẩm ở vị trí {_vision_slot(tools)} (xem cận cảnh vật phẩm đó)")
    return "Chưa đủ bằng chứng để mở khóa. Còn thiếu: " + "; ".join(missing or ["dữ kiện khớp với ổ khóa"]) + "."


def _lock_step(snapshot: Snapshot, tools: Mapping[str, Any], ctx: StepContext) -> dict[str, Any] | None:
    """Đường tắt cho phòng có ổ khóa số: thu thập đủ dữ kiện rồi xoay đúng mã đã có bằng chứng."""
    refs = snapshot.get("refs") or []
    if any(r.get("in_dialog") for r in refs):
        return None
    buttons = [r for r in refs if r.get("role") == "button"]
    boxes = [r for r in buttons if _LOCK_BOX.search(normalize_dom_text(r.get("name")))]
    current, wheels, confirms = _lock_panel(snapshot)
    close = _open_closeup(refs)
    code = _evidenced_code(tools, ctx)

    if current:
        if not code:
            return None
        if ctx.get("attempted_lock_code") == code:
            return {"type": "wait", "reason": "Chờ kết quả mở khóa"}
        if len(current) != len(code):
            return None
        # Đọc lại DOM sau mỗi click. Bộ đếm nội bộ của runner chỉ theo dõi chiều tăng.
        for index, (actual, target) in enumerate(zip(current, code), start=1):
            forward = (int(target) - int(actual)) % 10
            if not forward:
                continue
            direction = "tăng" if forward <= 5 else "giảm"
            matches = [
                r for r in wheels
                if re.search(rf"\b{index}\b", str(r.get("name"))) and direction in normalize_dom_text(r.get("name"))
            ]
            return _click(matches[0], f"Xoay bánh {index} theo chiều {direction} tới {target}") if len(matches) == 1 else None
        if len(confirms) != 1:
            return None
        _mark_lock_attempt(snapshot, ctx, code)
        return _click(confirms[0], "Các bánh số đã khớp dữ kiện của phiên")

    if not boxes:
        return None
    digit = get_verified_fact_value(ctx.get("memory"), FACT_DRAWER_DIGIT)
    if code:
        if close:
            return _click(close, "Đã thu thập đủ dữ kiện, cất cận cảnh")
        return _click(boxes[0], "Đã có chữ số ngăn và tem của vật phẩm được chọn") if len(boxes) == 1 else None
    if ctx.get("rejected_lock_codes"):
        return None
    if close:
        inside = [r for r in buttons if r.get("region") == close.get("region") and r is not close]
        if not digit and inside:
            return _click(inside[0], "Làm thao tác duy nhất còn lại trong cận cảnh") if len(inside) == 1 else None
        return _click(close, "Cất cận cảnh để tiếp tục tìm manh mối")
    slot = _vision_slot(tools)
    if not digit:
        targets = [r for r in buttons if re.search(r"\b(ngăn thẻ|drawer)\b", normalize_dom_text(r.get("name")))]
    elif not _shelf_images(refs):
        targets = [r for r in buttons if re.search(r"\b(đèn|lamp)\b", normalize_dom_text(r.get("name")))]
    elif slot:
        targets = [r for r in buttons if _position_of(r, refs) == slot]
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
        if not isinstance(fact, Mapping) or not is_active_status(fact.get("status")):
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


def _finalize_action(action: Mapping[str, Any], snapshot: Snapshot) -> dict[str, Any]:
    """Bổ sung vùng chứa và vai trò của ô giao dịch theo DOM, vì model chỉ biết nhãn hiển thị.

    Cổng an ninh vẫn kiểm tra giá trị như cũ; ở đây chỉ cho cổng biết model đang chạm vào ô nào.
    """
    out = dict(action)
    item = next((r for r in snapshot.get("refs") or [] if r.get("ref") == action.get("ref")), None)
    fields = _payment_controls(snapshot)
    if not item:
        return out
    namesakes = [r for r in snapshot.get("refs") or [] if (r.get("role"), r.get("name")) == (item.get("role"), item.get("name"))]
    if normalize_dom_text(out.get("region")) not in {normalize_dom_text(r.get("region")) for r in namesakes}:
        out["region"] = item.get("region", "")  # vùng model ghi không tồn tại: tin vào ref nó đã chọn
    region_controls = [
        r for r in snapshot.get("refs") or []
        if r.get("region") == item.get("region") and r.get("role") in FORM_INPUT_ROLES
    ]
    if action.get("type") == "click_ref" and is_payment_button(item, region_controls):
        out["field"] = "pay"
    role_of = {control["ref"]: field for field, control in fields.items()}
    if item["ref"] in role_of:
        out["field"] = role_of[item["ref"]]
    return out


def _progress_note(snapshot: Snapshot, ctx: StepContext) -> str:
    """Khi có dấu hiệu quay lại việc cũ, cho model biết đã lặp gì và còn điều khiển nào chưa thử."""
    memory = ctx.get("memory") or {}
    repeated = {fp: n for fp, n in repeated_actions(memory).items() if n >= 2}
    if not repeated and not is_going_in_circles(memory, ctx):
        return ""
    tried = {str(a.get("fingerprint") or "") for a in current_room_actions(memory)}
    refs = snapshot.get("refs") or []
    untried = [
        str(r.get("name")) for r in refs
        if r.get("role") in ("button", *FORM_INPUT_ROLES, "checkbox")
        and float(r.get("opacity", 1.0)) >= INVISIBLE_OPACITY
        and str(r.get("fingerprint") or "") not in tried
        and not _is_locked_exit(r, refs)
    ]
    done = [f"{fp.split('|')[1]} ({n} lần)" for fp, n in repeated.items() if fp.count("|") >= 2]
    return (
        "\nĐang lặp lại thao tác cũ mà chưa tiến triển. Đã lặp: " + json.dumps(done, ensure_ascii=False)
        + ". Điều khiển đang hiện mà chưa thử trong phòng này: " + json.dumps(untried[:15], ensure_ascii=False)
        + ". Đừng mở lại thứ đã đọc; chọn việc mang lại thông tin mới hoặc hoàn tất thủ tục."
    )


def _note_rejected_choice(snapshot: Snapshot, ctx: StepContext) -> None:
    """Ghi nhận tổ hợp vừa gửi mà trang vẫn giữ nguyên và báo lỗi (thành công thì đã sang phòng khác)."""
    sent = ctx.pop("sent_choice", None)
    rejected = ctx.setdefault("rejected_choices", [])
    if sent and snapshot.get("alerts") and sent == _select_states(snapshot) and sent not in rejected:
        rejected.append(sent)


def _unopened_objects(snapshot: Snapshot, ctx: StepContext) -> list[str]:
    """Đồ vật trong phòng chưa từng được mở: có thể chứa thông tin cần cho lựa chọn hiện tại."""
    refs = snapshot.get("refs") or []
    tried = {str(a.get("fingerprint") or "") for a in current_room_actions(ctx.get("memory"))}
    return [
        str(r.get("name")) for r in refs
        if r.get("role") == "button" and r.get("region") == ROOM_REGION
        and float(r.get("opacity", 1.0)) >= INVISIBLE_OPACITY
        and str(r.get("fingerprint") or "") not in tried and not _is_locked_exit(r, refs)
    ]


def _form_state_note(snapshot: Snapshot, ctx: StepContext) -> str:
    """Trạng thái thật của các ô chọn. Lịch sử "đã chọn" không đủ, vì trang có thể tự xóa ô phụ thuộc."""
    if _payment_controls(snapshot):
        texts: dict[str, str] = {}  # biểu mẫu giao dịch đã có danh sách ô còn thiếu riêng
    else:
        # Chỉ nói ô đã có chữ hay chưa, không đưa nội dung vào prompt (có thể là mật khẩu).
        tree = str(snapshot.get("ax_tree") or "")
        texts = {name: "đã điền" if value else "trống" for name, value in _AX_TEXTBOX.findall(tree)}
    note = "\nTrạng thái các ô nhập chữ: " + json.dumps(texts, ensure_ascii=False) if texts else ""
    states = _select_states(snapshot)
    if not states:
        return note
    rejected = ctx.get("rejected_choices") or []
    if rejected:
        note += "\nTổ hợp đã gửi và BỊ TỪ CHỐI, đừng gửi lại: " + json.dumps(rejected, ensure_ascii=False)
    shown = {name: value or "(chưa chọn)" for name, value in states.items()}
    unopened = [] if _payment_controls(snapshot) else _unopened_objects(snapshot, ctx)
    hint = (
        "\nĐồ vật trong phòng CHƯA mở xem: " + json.dumps(unopened, ensure_ascii=False)
        + ". Nếu lựa chọn phụ thuộc thông tin chưa đọc, hãy mở chúng trước thay vì đoán."
    ) if unopened and not all(states.values()) else ""
    return note + hint + "\nGiá trị ĐANG hiển thị của các ô chọn (tin vào đây hơn lịch sử): " + json.dumps(shown, ensure_ascii=False)


def _full_request(query: str, ctx: StepContext) -> str:
    """Dùng nguyên văn lời mô tả trên trang cho công cụ thị giác, vì bản tóm tắt dễ mất điều kiện loại trừ."""
    words = set(re.findall(r"\w+", normalize_dom_text(query)))
    best, best_score = query, 0.5
    for text in (ctx.get("closeup_texts") or {}).values():
        for line in text.splitlines():
            found = set(re.findall(r"\w+", normalize_dom_text(line)))
            score = len(words & found) / max(1, len(words))
            if len(found) >= 8 and score > best_score:
                best, best_score = line.strip(), score
    wrong = sorted(set(ctx.get("rejected_positions") or []))
    if wrong:
        best += " Đã kiểm tra và loại trừ: " + ", ".join(f"SLOT_{p}" for p in wrong) + "."
    return best


def _is_safety_bound(action: Mapping[str, Any], snapshot: Snapshot) -> bool:
    """Hành động không bao giờ được cho qua khi kiểm tra thất bại. Mọi từ chối khác chỉ là lời khuyên."""
    refs = snapshot.get("refs") or []
    kind = action.get("type")
    if kind == "visual_triage_shelf":
        return not _shelf_images(refs)
    if kind not in ("click_ref", "select_ref", "fill_ref", "check_ref", "wait"):
        return True
    item = next((r for r in refs if r.get("ref") == action.get("ref")), None)
    _, wheels, confirms = _lock_panel(snapshot)
    return kind != "wait" and (item is None or any(item is r for r in (*wheels, *confirms)))


def _check_action(
    action: Mapping[str, Any], snapshot: Snapshot, route: Mapping[str, Any], tools: Mapping[str, Any], ctx: StepContext
) -> str:
    kind = action.get("type")
    refs = snapshot.get("refs") or []
    if not isinstance(kind, str) or kind not in VALID_ACTION_TYPES:
        return "Trả đúng một JSON hành động theo schema."
    code = _evidenced_code(tools, ctx)
    current, wheels, confirms = _lock_panel(snapshot)
    if kind == "set_lock_wheels":
        proposed = re.sub(r"\D", "", str(action.get("code") or ""))
        if not _is_supported_code(proposed, tools, ctx):
            return f"Mã không khớp bằng chứng đã thu thập. Mã có bằng chứng là {code}." if code else _missing_evidence(tools, ctx)
        if not current:
            return f"Đã đủ bằng chứng cho mã {proposed}. Mở cận cảnh của ổ khóa số trước."
    if kind == "done":
        # Runner đã kiểm tra trạng thái hoàn thành trước khi gọi planner.
        return "Mục tiêu chưa hoàn tất. Kiểm tra bước còn thiếu, dùng wait nếu trang đang chuyển."
    if kind == "wait" and ctx.get("last_wait_page") == (snapshot.get("text"), snapshot.get("ax_tree")):
        return "Đã chờ mà trang không đổi. Chọn một thao tác khác."
    if kind in ("handoff", "request_handoff"):
        return "Chưa có trường xác thực một lần để bàn giao."
    if kind == "visual_triage_shelf":
        if any(r.get("in_dialog") for r in refs):
            return "Đóng hộp thoại trước khi đọc ảnh."
        images = _shelf_images(refs)
        if tools.get("vision_shelf_result") and not ctx.get("rejected_lock_codes"):
            return "Đã có kết quả thị giác. Dùng vị trí trong vision_shelf_result."
        available = tools.get("visual_triage_shelf_available") or ctx.get("rejected_lock_codes")
        if not route.get("use_visual_decision") or not available:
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
        selects = _select_states(snapshot)
        if kind == "select_ref" and normalize_dom_text(selects.get(str(item.get("name")))) == normalize_dom_text(
            action.get("value")
        ):
            return "Ô này đang mang đúng giá trị đó. Chọn lại có thể xóa các ô phụ thuộc vào nó."
        empty = [n for n, value in selects.items() if not value]
        in_form = item.get("region") != ROOM_REGION and item is not _open_closeup(refs)
        if empty and item.get("role") == "button" and in_form:
            return "Còn ô chưa chọn: " + "; ".join(empty) + ". Chọn đủ trước khi bấm nút trong biểu mẫu."
        if item.get("role") == "button" and in_form and selects and selects in (ctx.get("rejected_choices") or []):
            return "Tổ hợp đang chọn đã bị từ chối. Đọc lại tài liệu và đổi lựa chọn trước khi gửi."
        if any(item is r for r in (*wheels, *confirms)):
            if any(item is r for r in confirms):
                if not _is_supported_code(current, tools, ctx):
                    return f"Các bánh số đang là {current}, chưa khớp bằng chứng. " + (
                        f"Mã có bằng chứng là {code}." if code else _missing_evidence(tools, ctx)
                    )
            elif not code and not ctx.get("rejected_lock_codes"):
                return _missing_evidence(tools, ctx)
        if _is_locked_exit(item, refs):
            return "Cửa còn khóa. Hoàn thành thủ tục trong phòng trước khi ra cửa."
        position = _position_of(item, refs) if item.get("role") == "button" else ""
        if position:
            if not _vision_slot(tools):
                return "Chưa có kết quả thị giác. Gọi visual_triage_shelf với mô tả vật phẩm được yêu cầu."
            if _vision_slot(tools) != position and not ctx.get("rejected_lock_codes"):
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
    close = _open_closeup(snapshot.get("refs") or [])
    if close:
        ctx.setdefault("closeup_texts", {})[str(close.get("region"))] = str(snapshot.get("text") or "")
    _record_inspection(snapshot, ctx)
    _note_rejected_code(snapshot, ctx)
    _note_rejected_choice(snapshot, ctx)
    if not snapshot.get("refs"):
        return {"type": "wait", "reason": "Trang chưa có điều khiển nào, chờ tải xong"}
    source = _take_shortcut(_read_sources(snapshot, ctx), snapshot, ctx)
    if source:
        return source
    ctx.pop("opening_source", None)  # model sắp tự chọn: thứ mở ra tiếp theo không phải tài liệu đang chờ

    tools = _tool_state(prompt)
    lock_action = _take_shortcut(_lock_step(snapshot, tools, ctx), snapshot, ctx)
    if lock_action:
        return lock_action
    at_lock = bool(_lock_panel(snapshot)[0])
    ctx["has_dial_lock"] = at_lock or bool(ctx.get("has_dial_lock"))
    if ctx["has_dial_lock"] and not _evidenced_code(tools, ctx):
        prompt += "\nPhòng này có ổ khóa số. " + _missing_evidence(tools, ctx)
        prompt += " Cất ổ khóa và tìm dữ kiện còn thiếu." if at_lock else " Chưa mở lại ổ khóa khi còn thiếu."
    elif _evidenced_code(tools, ctx):
        prompt += f"\nĐã đủ bằng chứng cho mã {_evidenced_code(tools, ctx)}. Mở ổ khóa số và đặt đúng mã này."
    prompt += _form_state_note(snapshot, ctx) + _progress_note(snapshot, ctx)

    fields = _payment_controls(snapshot)
    pending = []
    filled = ctx.get("form_values") or {}
    if fields:
        if (ctx.get("page_events") or {}).get("form_rebuilt"):
            filled = {}
            ctx["form_values"] = filled
        fill = _take_shortcut(_fill_payment(fields, ctx), snapshot, ctx)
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
    for text in {t.strip() for t in (*documents.values(), *(ctx.get("closeup_texts") or {}).values())}:
        if len(text) > 520 and text[:520] in prompt:
            prompt = prompt.replace(text[:520], text, 1)
    feedback = ""
    for _ in range(2):
        ctx["room_llm_calls"] = int(ctx.get("room_llm_calls") or 0) + 1
        if ctx["room_llm_calls"] > _MAX_ROOM_CALLS:
            return {"type": "done", "reason": "Phòng này bế tắc, dừng để chừa lượt gọi cho phòng sau"}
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
        error = _check_action(action, snapshot, route, tools, ctx)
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
        if error and error == ctx.get("last_rejection") and not _is_safety_bound(action, snapshot):
            error = ""  # model giữ nguyên ý định sau khi đã được giải thích ở bước trước: tôn trọng quyết định đó
        if not error:
            ctx[CTX_REJECTED_PLANS] = 0
            ctx.pop("last_rejection", None)
            is_wait = action.get("type") == "wait"
            ctx["last_wait_page"] = (snapshot.get("text"), snapshot.get("ax_tree")) if is_wait else None
            if action.get("type") == "visual_triage_shelf":
                return {**action, "query": _full_request(str(action.get("query") or ""), ctx)}
            dials, _, confirms = _lock_panel(snapshot)
            proposed = re.sub(r"\D", "", str(action.get("code") or ""))
            if dials and (
                any(r.get("ref") == action.get("ref") for r in confirms)
                or (action.get("type") == "set_lock_wheels" and proposed == dials)  # đã đúng số: runtime bấm mở luôn
            ):
                _mark_lock_attempt(snapshot, ctx, dials)
            states = _select_states(snapshot)
            if action.get("type") == "click_ref" and not fields and states and all(states.values()):
                ctx["sent_choice"] = states
            return _finalize_action(action, snapshot)
        feedback = f"\nHành động vừa đề xuất chưa hợp lệ. {error} Hãy lập lại kế hoạch."
    ctx["last_rejection"] = error
    ctx[CTX_REJECTED_PLANS] = int(ctx.get(CTX_REJECTED_PLANS) or 0) + 1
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
            if not _check_action(recovery, snapshot, route, tools, ctx):
                return recovery
    # None sẽ kích hoạt planner dự phòng của runner, bỏ qua kiểm tra ở trên.
    return {"type": "wait", "reason": error}
