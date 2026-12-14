"""Mô-đun [3] — Chưng cất Bộ nhớ 3 ngăn thuần Python (`harness/agent/memory.py`, 0 cần trình duyệt, 0 import `perception`)."""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterator, Mapping, NamedTuple

from harness.agent.shared_utils import (
    DURABILITY_DURABLE,
    DURABILITY_EPHEMERAL,
    FACT_AMOUNT,
    FACT_DRAWER_DIGIT,
    FACT_FORM_STATE,
    FACT_RECEIVER,
    FACT_STAMP,
    INVISIBLE_OPACITY,
    MEM_FORM_DIRTY,
    MEM_LAST_SUBMIT_DECISION,
    clear_form_reverify,
    exact_code_match,
    is_active_status,
    is_form_needs_reverify,
    mark_form_needs_reverify,
    normalize_digits,
    read_page_events,
)
from harness.runtime.memory_schema import ensure_memory_structure, normalize_dom_text, values_match
from harness.runtime.types import Snapshot

# Khóa ứng viên trong `unverified_hypotheses` và 2 khóa nội bộ (không xuất ra prompt)
CANDIDATE_STAMP = "candidate_stamp"
_MEM_CANDIDATES = "_stamp_candidates"  # mọi mã tem đã thấy, mới nhất ở cuối
_MEM_LOCK_CODE = "_lock_code_seen"     # tổ hợp số đọc được lần gần nhất trên ổ khóa số

# ---------------------------------------------------------------- Mẫu giá trị (chạy trên văn bản gốc)
_STAMP_CODE_RE = re.compile(r"(?<![\w-])[A-Z]{1,6}-\d{1,6}(?![\w-])")
_ACCOUNT_RE = re.compile(r"(?=[^\W_]*[\w-]*\d)[^\W_][\w-]{3,39}")
_MONEY_RE = re.compile(
    r"(\d{1,3}(?:[., \u00a0]\d{3})+|\d{4,})\s*(?:đồng|vnđ|vnd|đ|₫)?\s*(?:[.;]|/.*|\(.*\))?", re.IGNORECASE
)
# Từ có thể là chữ của nút bị innerText dính liền vào giá trị ("...-01Copy", "... đCopy")
_GLUED_WORD_RE = re.compile(r"(?<=[A-Z0-9đ₫])[^\W\d_]{2,}")

# ---------------------------------------------------------------- Mẫu nhãn (chạy trên văn bản đã `_fold` bỏ dấu)
# Nhãn chỉ để ƯU TIÊN khi trang có nhiều giá trị cùng hình dạng. Khi nhãn lạ, tài khoản, mức cọc và mã tem vẫn
# được suy từ cấu trúc trang (xem `_extract_durable_facts` và `_find_stamps`).
_RECEIVER_LABEL_RE = re.compile(
    r"\b(?:tai khoan|stk|account)\b(?!.*\bgui\b).*\b(?:nhan|thu huong|coc|receiver|beneficiary)\b"
    r"|\b(?:don vi|ben|noi) (?:nhan|thu huong)\b|\b(?:receiver|beneficiary|payee)\b"
)
_RECEIVER_LABEL_EXCLUDE_RE = re.compile(r"\b(?:nguon|hoan tra|khong|cu|het hieu luc)\b")
_AMOUNT_LABEL_RE = re.compile(r"\b(?:coc|ky quy|deposit)\b")
_AMOUNT_LABEL_EXCLUDE_RE = re.compile(
    r"\b(?:so du|con lai|kha dung|balance|han muc|toi da|toi thieu|tren|duoi|da (?:thu|tra|coc)|tai khoan|khong|cu)\b"
)
_OFFICIAL_LABEL_RE = re.compile(r"\b(?:chinh thuc|quy dinh|hien hanh|official|required)\b")
# Nhãn ngăn/kệ, phủ định và tên chốt khác phải so trên chữ CÓ DẤU: bỏ dấu thì "ngăn" = "ngân", "cửa" = "của", "tủ" = "từ"
_DRAWER_LABEL_RE = re.compile(r"\b(?:ngăn|kệ|hộc|drawer|shelf)\b|\bchữ số (?:đầu|mở đầu)\b")
_DRAWER_LABEL_EXCLUDE_RE = re.compile(r"\b(?:tủ|cabinet)\b")
_STAMP_CONTEXT_RE = re.compile(r"\b(?:tem|luu chieu|an ban|vat pham|hien vat|stamp|artifact)\b")
_STAMP_CONTEXT_EXCLUDE_RE = re.compile(r"\b(?:phieu|vi thanh vien|ma vi|ma thanh vien|tai khoan)\b")
# Dòng sổ/cảnh báo: không phải nguồn công bố dữ kiện
_REJECTED_LINE_RE = re.compile(r"\b(?:failed|rejected|tu choi|canh bao|khong khop|khong hop le)\b")

# ---------------------------------------------------------------- Tín hiệu mở khóa (văn bản đã `_fold`, trừ 2 mẫu có dấu)
_LOCK_NOUN_RE = re.compile(r"\b(?:khoa|chot|lock|unlock|unlocked)\b")
# Khẳng định đã xong = động từ mở + dấu hiệu hoàn thành ("đã ..." đứng trước, hoặc "... rồi/xong/thành công" đứng sau).
# Chỉ có động từ ("mở khóa") thì có thể là tên nút hoặc lời hướng dẫn.
_OPEN_VERB = r"(?:mo|nha|bat|giai|go|open|unlock)"
_OPENED_RE = re.compile(
    rf"\bda (?:\w+ )?{_OPEN_VERB}\b|\b{_OPEN_VERB}\b[^,]{{0,24}}\b(?:roi|xong|thanh cong)\b|\b(?:unlocked|opened)\b"
)
# Dạng trạng thái: "<ổ khóa>: mở", "<ổ khóa> trạng thái mở"
_OPEN_STATE_RE = re.compile(rf"(?::|\btrang thai|\bstatus|\bis)\s*(?:dang )?{_OPEN_VERB}\s*$")
_CARD_CONFIRMED_RE = re.compile(r"\bthe (?:tu |luu )?kho\b.{0,24}\b(?:xac nhan|bat ra|da nhan)\b")
_NEGATED_RE = re.compile(
    r"\b(?:chưa|không|thất bại|sai|nếu|khi|hãy|sẽ|cần|phải|not|failed|if|when|until)\b"
)
_STILL_LOCKED_RE = re.compile(r"\b(?:dang|con|van|bi) (?:bi )?(?:khoa|dong)\b|\bchua (?:duoc )?(?:mo|nha|bat|go|giai)\b|\b(?:is|still) locked\b")
# Cửa/cổng/tủ là chốt của phòng khác, không phải bằng chứng cho mã tem (trừ khi câu nói rõ về ổ/hộp/chốt)
_OTHER_LOCK_RE = re.compile(r"\b(?:cửa|cổng|tủ|door|gate|cabinet)\b")
_THIS_LOCK_RE = re.compile(r"\b(?:hop|o khoa|chot|box)\b")
_OPEN_ACTION_RE = re.compile(rf"\b{_OPEN_VERB}\b")
# Giá trị 1 chữ số của điều khiển dạng bánh số trong cây WAI-ARIA: `- status "...": "7"`
_AX_DIAL_RE = re.compile(r"""^\s*-\s*(?:status|spinbutton|slider)\b[^\n]*:\s*["']?(\d)["']?\s*$""", re.MULTILINE)
_AX_BUTTON_TEXT_RE = re.compile(r"""^\s*-\s*'?button\b[^\n]*"'?(?:\s*\[[^\]]*\])*:\s*["']?(.+?)["']?\s*$""", re.MULTILINE)
_FILL_ACTIONS = frozenset({"fill_ref", "select_ref", "check_ref"})
_FORM_CONTROL_ROLES = frozenset({"textbox", "combobox", "checkbox", "radio"})


def _put_unverified(
    memory: dict[str, Any],
    key: str,
    value: str,
    *,
    step: int,
    exact_text: str = "",
    channel: str = "dom_text",
) -> None:
    """Ghi một quan sát/ứng viên CHƯA qua xác nhận vào ngăn `unverified_hypotheses`."""
    ensure_memory_structure(memory)
    uh = memory["unverified_hypotheses"]
    uh[:] = [x for x in uh if not (isinstance(x, dict) and x.get("key") == key)]
    uh.append({
        "key": key,
        "value": value,
        "status": "unverified",
        "evidence": {"channel": channel, "exact_text": exact_text or value, "step": step},
    })


def _put_verified(
    memory: dict[str, Any],
    key: str,
    value: str,
    *,
    durability: str,
    channel: str,
    step: int,
    exact_text: str = "",
    status: str = "verified_active",
) -> None:
    """Ghi một dữ kiện ĐÃ XÁC THỰC vào ngăn `verified_facts` (`durability`: `"durable"` | `"ephemeral"`)."""
    ensure_memory_structure(memory)
    ev: dict[str, Any] = {"channel": channel, "step": step}
    if exact_text:
        ev["exact_text"] = exact_text
    memory["verified_facts"][key] = {
        "key": key,
        "value": value,
        "durability": durability,
        "status": status,
        "evidence": ev,
    }


def _fold(raw: Any) -> str:
    """Chữ thường, bỏ dấu tiếng Việt, gộp khoảng trắng (`khoá`/`khóa`/`KHÓA` -> `khoa`)."""
    decomposed = unicodedata.normalize("NFD", normalize_dom_text(raw).replace("đ", "d"))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _read_step(snapshot: Mapping[str, Any], ctx: Mapping[str, Any]) -> int:
    """`ctx["step_index"]`, nếu thiếu hoặc hỏng thì lấy số trong `snapshot["snapshot_id"]`."""
    for raw in (ctx.get("step_index"), normalize_digits(snapshot.get("snapshot_id"))):
        try:
            return int(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
    return 0


def _normalize_containers(memory: dict[str, Any]) -> None:
    """`ensure_memory_structure` chấp nhận cả list lẫn dict; các hàm ghi ở đây cần dict (facts) và list (giả thuyết)."""
    ensure_memory_structure(memory)
    vf = memory["verified_facts"]
    if isinstance(vf, list):
        memory["verified_facts"] = {
            str(x.get("key") or f"fact_{i}") if isinstance(x, Mapping) else f"fact_{i}": x for i, x in enumerate(vf)
        }
    uh = memory["unverified_hypotheses"]
    if isinstance(uh, dict):
        memory["unverified_hypotheses"] = [
            {"key": str(k), **v} if isinstance(v, Mapping) else {"key": str(k), "value": v} for k, v in uh.items()
        ]


def _drop_unverified(memory: dict[str, Any], key: str) -> None:
    uh = memory["unverified_hypotheses"]
    uh[:] = [x for x in uh if not (isinstance(x, Mapping) and x.get("key") == key)]


def _has_active_fact(memory: Mapping[str, Any], key: str) -> bool:
    cur = memory["verified_facts"].get(key)
    return isinstance(cur, Mapping) and is_active_status(cur.get("status"))


def _put_durable(memory: dict[str, Any], key: str, value: str, *, step: int, channel: str, exact_text: str) -> None:
    """Ghi dữ kiện bền; giữ nguyên bằng chứng cũ nếu cùng giá trị đang còn hiệu lực."""
    if _has_active_fact(memory, key) and values_match(memory["verified_facts"][key].get("value"), value):
        return
    _put_verified(memory, key, value, durability=DURABILITY_DURABLE, channel=channel, step=step, exact_text=exact_text)
    _drop_unverified(memory, key)


# ============================================================================ Luồng 1 · Dữ kiện nạp sẵn
def _sync_prepopulated(memory: dict[str, Any], step: int) -> None:
    """Đưa khóa phẳng nạp sẵn vào `verified_facts`, trừ mục từng bị hạ tầng giáng cấp vì thiếu bằng chứng."""
    demoted = {
        str(x.get("key")) for x in memory["unverified_hypotheses"] if isinstance(x, Mapping) and x.get("demoted_reason")
    }
    for key in (FACT_STAMP, FACT_RECEIVER, FACT_AMOUNT):
        raw = memory.get(key)
        if raw is None or isinstance(raw, bool) or not str(raw).strip() or key in memory["verified_facts"]:
            continue
        if key in demoted:
            memory.pop(key, None)
            continue
        _put_verified(
            memory, key, str(raw).strip(), durability=DURABILITY_DURABLE, channel="prepopulated", step=step
        )


# ============================================================================ Luồng 2 · Trích `nhãn: giá trị`
def _source_lines(text: str, alerts: list[Any]) -> list[str]:
    """Các dòng của trang; dòng cảnh báo, dòng bị từ chối và dòng bảng được thay bằng chuỗi rỗng."""
    alert_norms = [n for n in (normalize_dom_text(a) for a in alerts) if n]
    out: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        norm = normalize_dom_text(line)
        if not norm:
            continue
        # Dòng ngắn (vd. chỉ một mã) trùng một phần cảnh báo chưa chắc là dòng của cảnh báo.
        in_alert = any(a in norm or (len(norm) >= 20 and norm in a) for a in alert_norms)
        is_row = "\t" in line or line.count("|") >= 2
        out.append("" if in_alert or is_row or _REJECTED_LINE_RE.search(_fold(line)) else line)
    return out


def _strip_glued_buttons(value: str, button_texts: list[str]) -> str:
    """Bỏ chữ của nút nằm sát giá trị (ưu tiên tên nút thật trong cây WAI-ARIA)."""
    for label in button_texts:
        if len(value) > len(label) and value.endswith(label):
            return value[: -len(label)].rstrip()
    for m in _GLUED_WORD_RE.finditer(value):
        word = m.group(0)
        if word[0].isupper() and word[1:].islower():  # "Copy", không phải "VNĐ"
            return value[: m.start()].rstrip()
    return value


class _Field(NamedTuple):
    label: str        # chữ thường, còn dấu
    value: str        # nguyên văn trên trang
    has_button: bool  # trang đặt một nút (sao chép...) ngay cạnh giá trị


def _label_value_fields(lines: list[str], button_texts: list[str]) -> Iterator[_Field]:
    """Đọc 3 kiểu trình bày: `nhãn: giá trị`, `nhãn giá trị` cùng dòng, và nhãn ở dòng trên / giá trị ở
    dòng dưới (`<dt>`/`<dd>`)."""

    def field(label: str, raw: str) -> _Field:
        value = _strip_glued_buttons(raw, button_texts)
        return _Field(normalize_dom_text(label), value, value != raw.rstrip())

    for i, line in enumerate(lines):
        if not line:
            continue
        below = lines[i + 1] if i + 1 < len(lines) else ""
        label, colon, value = line.partition(":")
        if colon and value.strip():
            yield field(label, value.strip())
            continue
        if below:
            yield field(label, below)
        inline = re.match(r"(\D{3,80}?)\s+(\d.*)$", line) or re.match(r"(.{3,80})\s+(\S*\d\S*)$", line)
        if inline:
            yield field(inline.group(1), inline.group(2))


def _only_one(hits: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Giữ kết quả suy từ cấu trúc chỉ khi nó là duy nhất, không chọn hộ khi trang có nhiều khả năng."""
    distinct = {normalize_dom_text(v) for v, _ in hits}
    return hits[:1] if len(distinct) == 1 else []


def _extract_durable_facts(memory: dict[str, Any], fields: list[_Field], trusted_codes: list[str], step: int) -> None:
    """Trích mức cọc, tài khoản nhận và chữ số ngăn.

    Mỗi vai trò tìm theo nhãn trước. Nhãn lạ thì suy từ cấu trúc:
      - mức cọc: số tiền duy nhất được trang đặt nút ngay bên cạnh (trang mời dùng lại giá trị đó);
      - tài khoản nhận: mã duy nhất trên trang có công bố mức cọc, ưu tiên mã có nút bên cạnh.
    """
    money: list[tuple[_Field, str, str]] = []     # (trường, giá trị chuẩn hóa, nguyên văn)
    accounts: list[tuple[_Field, str, str]] = []
    digits: list[tuple[_Field, str, str]] = []
    for f in fields:
        label = _fold(f.label)
        amount = _MONEY_RE.fullmatch(f.value)
        if amount and not _AMOUNT_LABEL_EXCLUDE_RE.search(label):
            money.append((f, normalize_digits(amount.group(1)), amount.group(1)))
        account = f.value.rstrip(".;,")
        if (
            _ACCOUNT_RE.fullmatch(account)
            and not _RECEIVER_LABEL_EXCLUDE_RE.search(label)
            and not any(exact_code_match(account, t) for t in trusted_codes)
        ):
            accounts.append((f, account, account))
        digit = re.fullmatch(r"(\d)[.;]?", f.value)
        if digit and _DRAWER_LABEL_RE.search(f.label) and not _DRAWER_LABEL_EXCLUDE_RE.search(f.label):
            digits.append((f, digit.group(1), digit.group(1)))

    def by_label(hits: list[tuple[_Field, str, str]], pattern: re.Pattern[str]) -> list[tuple[str, str]]:
        named = [h for h in hits if pattern.search(_fold(h[0].label))]
        official = [h for h in named if _OFFICIAL_LABEL_RE.search(_fold(h[0].label))]
        return [(value, exact) for _, value, exact in official or named]

    amount_hits = by_label(money, _AMOUNT_LABEL_RE)
    if not amount_hits and not _has_active_fact(memory, FACT_AMOUNT):
        amount_hits = _only_one([(v, x) for f, v, x in money if f.has_button])

    receiver_hits = by_label(accounts, _RECEIVER_LABEL_RE)
    if not receiver_hits and amount_hits and not _has_active_fact(memory, FACT_RECEIVER):
        codes = [(f, v, x) for f, v, x in accounts if any(ch.isalpha() for ch in v)]
        with_button = [(v, x) for f, v, x in codes if f.has_button]
        receiver_hits = _only_one(with_button or [(v, x) for _, v, x in codes])

    for key, hits in (
        (FACT_AMOUNT, amount_hits),
        (FACT_RECEIVER, receiver_hits),
        (FACT_DRAWER_DIGIT, [(v, x) for _, v, x in digits]),
    ):
        if not hits:
            continue
        value, exact = hits[0]
        if any(not values_match(v, value) for v, _ in hits):
            # Trang nêu nhiều giá trị mâu thuẫn cho cùng một vai trò: không chọn hộ.
            _put_unverified(memory, key, value, step=step, exact_text=exact)
            continue
        _put_durable(memory, key, value, step=step, channel="dom_text", exact_text=exact)


# ============================================================================ Luồng 3 · Nhóm A: mã tem có kiểm chứng
def _trusted_codes(ctx: Mapping[str, Any]) -> list[str]:
    trusted = ctx.get("trusted")
    if not isinstance(trusted, Mapping):
        return []
    return [str(trusted[k]) for k in ("booking_code", "member_id") if trusted.get(k)]


def _find_stamps(lines: list[str], refs: list[Any], trusted_codes: list[str]) -> list[str]:
    """Các mã có thể là mã tem: ưu tiên mã có nhãn nói về tem/ấn bản, nhãn lạ thì lấy mọi mã còn lại.

    Lấy rộng vẫn an toàn vì đây mới là ứng viên, muốn thành dữ kiện bền phải có bằng chứng mở khóa.
    Các lựa chọn của combobox chỉ là danh sách để chọn, không phải quan sát, nên dòng chữ của chúng bị bỏ qua.
    """
    options = {
        normalize_dom_text(o)
        for r in refs
        if isinstance(r, Mapping) and r.get("role") == "combobox"
        for o in r.get("options") or []
    }
    named: list[str] = []
    others: list[str] = []
    for i, line in enumerate(lines):
        if normalize_dom_text(line) in options:
            continue
        codes = [c for c in _STAMP_CODE_RE.findall(line) if not any(exact_code_match(c, t) for t in trusted_codes)]
        if not codes:
            continue
        context = _fold(_STAMP_CODE_RE.sub(" ", line))
        if not context and i > 0:
            context = _fold(lines[i - 1])
        is_named = _STAMP_CONTEXT_RE.search(context) and not _STAMP_CONTEXT_EXCLUDE_RE.search(context)
        (named if is_named else others).extend(codes)
    return list(dict.fromkeys(named or others))


def _is_about_stamp_lock(raw: str) -> bool:
    folded = _fold(raw)
    if not _LOCK_NOUN_RE.search(folded):
        return False
    return bool(_THIS_LOCK_RE.search(folded)) or not _OTHER_LOCK_RE.search(normalize_dom_text(raw))


def _page_confirms_unlock(lines: list[str], statuses: list[Any], alerts: list[Any], refs: list[Any]) -> bool:
    """Trang khẳng định ổ khóa đã mở: có câu khẳng định không bị phủ định và không câu nào nói còn khóa.

    Dòng chữ trùng tên nút bị bỏ qua vì đó là lệnh có thể bấm, không phải trạng thái.
    """
    commands = {normalize_dom_text(r.get("name")) for r in refs if isinstance(r, Mapping) and r.get("role") == "button"}
    text = "\n".join(x for x in lines if normalize_dom_text(x) not in commands)
    opened = False
    for raw in re.split(r"[\n.;!?]+", "\n".join([text, *map(str, statuses), *map(str, alerts)])):
        clause, about_lock = _fold(raw), _is_about_stamp_lock(raw)
        if about_lock and _STILL_LOCKED_RE.search(clause):
            return False
        if _NEGATED_RE.search(normalize_dom_text(raw)):
            continue
        if (about_lock and (_OPENED_RE.search(clause) or _OPEN_STATE_RE.search(clause))) or _CARD_CONFIRMED_RE.search(clause):
            opened = True
    return opened


def _unlock_action_changed_room(memory: Mapping[str, Any]) -> bool:
    """Hành động thành công ngay trước khi đổi phòng là thao tác mở khóa.

    Trang thật chuyển phòng ngay khi tổ hợp đúng mà không hiện câu xác nhận, nên quan hệ nhân quả
    (bấm mở khóa -> `room_changed`) là bằng chứng duy nhất. Chỉ đổi phòng thôi thì chưa đủ.
    """
    log = memory.get("tried_actions_log") or []
    last = log[-1] if log else None
    if not isinstance(last, Mapping) or not last.get("ok"):
        return False
    target = f"{last.get('name', '')} {last.get('region', '')}"
    return bool(_OPEN_ACTION_RE.search(_fold(target))) and _is_about_stamp_lock(target)


def _candidate_that_opened_lock(memory: Mapping[str, Any]) -> str:
    """Mã tem khớp tổ hợp vừa mở được khóa; không đọc được tổ hợp thì chỉ nhận khi có đúng 1 ứng viên."""
    candidates = [str(c) for c in memory.get(_MEM_CANDIDATES) or []]
    code = str(memory.get(_MEM_LOCK_CODE) or "")
    if code:
        # Ưu tiên tem nằm ở cuối mã; nếu ổ khóa ghép theo thứ tự khác thì tem vẫn nằm liền đâu đó trong mã
        fits = [c for c in candidates if code.endswith(normalize_digits(c))] or [
            c for c in candidates if normalize_digits(c) in code
        ]
        # "LC-89" khớp tổ hợp 789 chặt hơn "HS-9"
        longest = max((len(normalize_digits(c)) for c in fits), default=0)
        candidates = [c for c in fits if len(normalize_digits(c)) == longest]
    return candidates[0] if len(candidates) == 1 else ""


def _promote_stamp(memory: dict[str, Any], stamp: str, *, step: int, text: str) -> None:
    channel = "dom_text" if stamp in text else "action_result"
    _put_durable(memory, FACT_STAMP, stamp, step=step, channel=channel, exact_text=stamp)
    memory[FACT_STAMP] = stamp
    _drop_unverified(memory, CANDIDATE_STAMP)


def _update_stamp(
    memory: dict[str, Any], snapshot: Mapping[str, Any], lines: list[str], trusted_codes: list[str], step: int,
    *, room_changed: bool,
) -> None:
    text = str(snapshot.get("text") or "")
    statuses = list(snapshot.get("statuses") or [])
    refs = list(snapshot.get("refs") or [])

    if room_changed:
        if _unlock_action_changed_room(memory):
            opened_by = _candidate_that_opened_lock(memory)
            if opened_by:
                _promote_stamp(memory, opened_by, step=step, text=text)
        memory.pop(_MEM_LOCK_CODE, None)

    dials = _AX_DIAL_RE.findall(str(snapshot.get("ax_tree") or ""))
    if len(dials) >= 2:
        memory[_MEM_LOCK_CODE] = "".join(dials)

    # Mã nêu trong role="status" (thông báo xác nhận) đáng tin hơn mã nằm rải trong văn bản.
    in_status = _find_stamps([str(s) for s in statuses], refs, trusted_codes)
    on_page = _find_stamps(lines, refs, trusted_codes)
    seen = in_status or on_page

    if _page_confirms_unlock(text.splitlines(), statuses, list(snapshot.get("alerts") or []), refs):
        stamp = seen[0] if len(seen) == 1 else ("" if seen else _candidate_that_opened_lock(memory))
        # Mã đã xác nhận chỉ bị thay bởi một mã từng là ứng viên, không phải mã lạ ở phòng sau.
        if stamp and (not _has_active_fact(memory, FACT_STAMP) or stamp in (memory.get(_MEM_CANDIDATES) or [])):
            _promote_stamp(memory, stamp, step=step, text=text)
            return

    if _has_active_fact(memory, FACT_STAMP):
        return  # đã xác nhận xong, mã khác ở các phòng sau không còn là ứng viên
    for stamp in seen:
        history = [c for c in memory.get(_MEM_CANDIDATES) or [] if c != stamp]
        memory[_MEM_CANDIDATES] = [*history, stamp]
        _put_unverified(
            memory, CANDIDATE_STAMP, stamp, step=step, exact_text=stamp,
            channel="dom_text" if stamp in text else "action_result",
        )


# ============================================================================ Luồng 4 · Nhóm D: hạn dùng theo sự kiện
def _leave_room(memory: dict[str, Any]) -> None:
    """Bỏ trạng thái tạm của phòng cũ; dữ kiện bền được mang theo nguyên giá trị và trạng thái."""
    vf = memory["verified_facts"]
    for key, entry in list(vf.items()):
        if not isinstance(entry, dict):
            continue
        if str(entry.get("durability") or "").casefold() == DURABILITY_EPHEMERAL:
            vf.pop(key)
            continue
        evidence = entry.get("evidence")
        if isinstance(evidence, dict) and evidence.get("channel") == "dom_text":
            # Mục này đã qua soát `dom_text` ở phòng cũ. Runtime đếm bước lại từ 1 ở mỗi phòng, nên nếu giữ
            # kênh `dom_text` thì nó sẽ bị soát lại với văn bản của phòng mới cùng số bước và bị xóa oan.
            entry["evidence"] = {**evidence, "channel": "carried_over", "origin_channel": "dom_text"}
    memory[MEM_FORM_DIRTY] = False
    memory.pop(MEM_LAST_SUBMIT_DECISION, None)


def _is_invalid(ref: Any) -> bool:
    return isinstance(ref, Mapping) and str(ref.get("aria_invalid") or "").casefold() == "true"


def _visible_form_controls(refs: list[Any]) -> list[Mapping[str, Any]]:
    return [
        r
        for r in refs
        if isinstance(r, Mapping)
        and r.get("role") in _FORM_CONTROL_ROLES
        and float(r.get("opacity", 1.0)) >= INVISIBLE_OPACITY
        and str(r.get("autocomplete") or "").casefold() != "one-time-code"
    ]


def _form_refilled(memory: Mapping[str, Any], refs: list[Any]) -> bool:
    """Mọi ô đang hiện trên biểu mẫu đều đã được điền thành công kể từ lúc bị hạ trạng thái."""
    state = memory["verified_facts"].get(FACT_FORM_STATE)
    evidence = state.get("evidence") if isinstance(state, Mapping) else None
    if not isinstance(evidence, Mapping):
        return False
    since = int(evidence.get("step") or 0)
    done = {
        str(a.get("fingerprint") or "")
        for a in memory.get("tried_actions_log") or []
        if isinstance(a, Mapping)
        and a.get("ok")
        and a.get("action_type") in _FILL_ACTIONS
        and int(a.get("step") or 0) >= since
    }
    controls = _visible_form_controls(refs)
    return bool(controls) and all(
        str(c.get("fingerprint") or f"{c.get('role')}|{c.get('name')}|{c.get('region')}") in done for c in controls
    )


def _update_form_state(
    memory: dict[str, Any], events: Mapping[str, bool], refs: list[Any], alerts: list[Any], step: int
) -> None:
    rebuilt, alerted = events["form_rebuilt"], events["alert_appeared"]
    if events["room_changed"]:
        # Cờ sự kiện đi kèm lúc đổi phòng có thể còn sót từ phòng cũ: chỉ tin khi trang mới có dấu hiệu tương ứng.
        rebuilt = rebuilt and bool(_visible_form_controls(refs))
        alerted = alerted and bool(alerts)
    if rebuilt:
        reason = "form_rebuilt"
    elif alerted:
        reason = "alert_appeared"
    elif any(_is_invalid(r) for r in refs):
        reason = "aria_invalid"
    else:
        if is_form_needs_reverify(memory) and _form_refilled(memory, refs):
            clear_form_reverify(memory, step=step)
        return
    mark_form_needs_reverify(memory, step=step, reason=reason)


def update_memory(
    snapshot: Snapshot,
    memory: dict[str, Any],
    ctx: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Chưng cất dữ kiện từ `snapshot` vào Bộ nhớ 3 ngăn (`verified_facts`, `unverified_hypotheses`, `tried_actions_log`).

    Kiểm nhanh riêng tệp này (Quick Unit Test):
      python -m pytest -q tests/public -k Memory   # $0, thuần Python < 0.1s không cần mở trình duyệt

    Bốn luồng, theo thứ tự chạy:
      1. Đồng bộ khóa phẳng nạp sẵn; khi `room_changed` thì bỏ trạng thái tạm của phòng cũ.
      2. Trích tài khoản nhận cọc, mức cọc, chữ số ngăn theo cấu trúc `nhãn: giá trị`.
      3. Nhóm A: mã tem là ứng viên cho tới khi có bằng chứng mở khóa (câu xác nhận trên trang, hoặc
         thao tác mở khóa thành công làm đổi phòng).
      4. Nhóm D: hạ trạng thái biểu mẫu theo sự kiện, khôi phục khi mọi ô đã được điền lại.

    Tiêu chí kiểm chứng (Verification Criteria):
      - Hàm thuần Python (không nhận `page`, không import `perception.py`), trả về `dict` bộ nhớ đã cập nhật.
      - Nhóm A (Nâng cấp có bằng chứng): mã tem `LC-xx` nhìn thấy khi ổ khóa đồng ĐANG KHÓA chỉ nằm trong
        `unverified_hypotheses`; chỉ thăng cấp lên `verified_facts` (`durability="durable"`) sau khi có bằng chứng mở khóa.
      - Nhóm D (Hạn dùng theo sự kiện): khi có `alert_appeared` / `form_rebuilt`, hạ trạng thái biểu mẫu
        (`ephemeral`) sang `status="needs_reverify"` nhưng GIỮ NGUYÊN mọi sự thật bền (`durable`) xuyên phòng.
    """
    _normalize_containers(memory)
    ctx = ctx if isinstance(ctx, Mapping) else {}
    text = str(snapshot.get("text") or "")
    refs = list(snapshot.get("refs") or [])
    alerts = list(snapshot.get("alerts") or [])
    step = _read_step(snapshot, ctx)
    events = read_page_events(memory, ctx)
    trusted_codes = _trusted_codes(ctx)

    _sync_prepopulated(memory, step)
    if events["room_changed"]:
        _leave_room(memory)

    lines = _source_lines(text, alerts)
    button_texts = _AX_BUTTON_TEXT_RE.findall(str(snapshot.get("ax_tree") or ""))
    _extract_durable_facts(memory, list(_label_value_fields(lines, button_texts)), trusted_codes, step)
    _update_stamp(memory, snapshot, lines, trusted_codes, step, room_changed=events["room_changed"])
    _update_form_state(memory, events, refs, alerts, step)
    return memory
