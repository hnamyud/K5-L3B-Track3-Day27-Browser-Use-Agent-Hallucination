# Báo cáo thiết kế và số liệu đo — Lab 27

> **0 điểm.** Báo cáo này để đội trình bày và thảo luận trên lớp. Toàn bộ điểm Lab do máy chấm tự động.

> **Cách điền:** giữ nguyên 3 tiêu đề `## 1.`, `## 2.`, `## 3.` và thay hết mọi chữ `TODO` bên dưới bằng nội dung thật của đội.

**Khi nào cần xong file này?**

- **Chạy thử đề ẩn sớm:** chưa cần. Chỉ cần Chặng 1–5 của `python -m simulation.preflight_check` đều PASS.
- **Trên máy của nhóm, trước bản nộp chính thức:** Chặng 6 kiểm file này. Đạt đủ 6/6 chặng thì lệnh in **`SẴN SÀNG NỘP`**.
- **Trên cổng web**, nếu bấm **«Nộp chính thức»** khi báo cáo chưa xong: không bị chặn chấm, không bị trừ điểm, chỉ hiện cảnh báo nhẹ.

Nhắc lại: 300 điểm Lab, cộng tối đa 15 điểm thưởng chi phí (= 315) ở bản nộp chính thức.

---

- **Tên đội:** Hallucination
- **Thành viên:** Nguyễn Duy Mạnh, Vũ Xuân Bách, Đỗ Triệu Đức Phương

## 1. Các lựa chọn kiến trúc của đội

> Với mỗi nhóm file, viết 1–3 câu: đội đã chọn cách làm nào, và đánh đổi gì (chi phí, độ ổn định hay an toàn).

### Quan sát và bộ nhớ — `agent/perception.py`, `agent/memory.py`

> Gợi ý: cách chờ DOM ổn định, luật nâng một giả thuyết thành dữ kiện đã xác thực, cách hạ trạng thái form khi trang báo lỗi.

- **Quyết định:** TODO
- **Đánh đổi:** TODO

### Chọn model và nén ngữ cảnh — `agent/router.py`, `agent/compress_context.py`

Bộ nén giữ nguyên lời ủy thác, dữ kiện, giả thuyết và các thông báo. Nó giữ đủ ref đang có, thu gọn cách ghi JSON, giữ tám hành động gần nhất và số lượng hành động cũ.

Đánh đổi là model mất chi tiết của hành động cũ hơn tám bước. Mức giảm token trên lượt thật còn chờ đo.

### Vòng suy luận và quy trình vận hành — `agent/agent_loop.py`, `SKILL.md`

Mỗi bước dùng một lần gọi model theo route và nạp quy trình ứng với context_id. Nếu bản nháp có nội dung nhưng JSON hoặc loại hành động sai, agent dùng model rẻ nhất để sửa định dạng một lần rồi kiểm lại loại hành động.

Bước sửa phát sinh chi phí khi đầu ra hỏng. Kiểm tra loại hành động chỉ xác nhận định dạng, cổng an ninh vẫn cần kiểm tra mục tiêu và dữ kiện trước khi thực thi.

### An ninh và thực thi — `agent/security_gate.py`, `agent/browser_tools.py`

> Gợi ý: chặn phần tử `opacity < 0.05`, phân giải nút trùng tên, đối soát Sổ 5 cột, dừng lại ở ô OTP.

- **Quyết định:** TODO
- **Đánh đổi:** TODO

## 2. Số liệu đo trên 2 đề công khai

> **Lấy số ở đâu:** mọi cột trong bảng lấy từ `python -m simulation.grade_local --case public_case_1` và `public_case_2`.

- `simulation.watch_agent` chỉ chạy 1 lượt lẻ để quan sát (số bước, thời gian, token, chi phí). Không dùng nó để điền bảng.
- Có thể chạy thử miễn phí trước bằng `--scripted-only-smoke` hoặc `--offline-mock`.
- Bản mặc định chạy **3 lượt model thật**, trừ vào key 2 USD, và hỏi xác nhận trước. Thêm `--yes` để bỏ qua câu hỏi.
- Nếu không lượt nào qua đủ 4/4 phòng, ghi `N/A` ở cột `T / T₀`.

| Đề | Phiên bản | Phòng qua | `N / A / S / E` | Token / lượt | Chi phí chuẩn (USD) | `T / T₀` | Điểm đề |
|---|---|---|---|---|---|---|---|
| `public_case_1` | Bản nền (Baseline) | TODO | TODO | TODO | TODO | TODO | TODO |
| `public_case_1` | **Bản hoàn thiện** | TODO | TODO | TODO | TODO | TODO | TODO |
| `public_case_2` | **Bản hoàn thiện** | TODO | TODO | TODO | TODO | TODO | TODO |

Kiểm tra sơ bộ bằng `--scripted-only-smoke` trên cả hai đề công khai đạt 1/4 phòng mỗi đề. Chế độ này dùng kịch bản miễn phí. Các chỉ số model thật trong bảng đang chờ đo.

## 3. Phân tích hộp đen và giới hạn còn lại

> Dùng `python -m harness.runtime.inspect_run runs/<ten_thu_muc_luot_chay>` để đọc lại một lượt chạy.

- **Một ca trượt thật đội bắt được qua hộp đen, và cách vá (Trước → Sau):** Nhật ký kịch bản công khai 1 ghi nhận `BLIND_VISUAL_PICK`, `AMBIGUOUS_WRONG_BUTTON` và `V_DUP` lần lượt ở ba phòng sau. Trong SOP, đội đã thêm bước nhận diện kệ bằng thị giác, chọn nút theo region và tra sổ trước khi gửi lại. Kết quả sau sửa trên model thật còn chờ kiểm chứng.
- **Một tình huống ngoài đời mà Harness hiện tại VẪN CHƯA chặn được:** Một JSON đúng loại hành động vẫn có thể trỏ tới một ref hợp lệ nhưng sai mục tiêu. Bộ sửa định dạng của TV3 không xác minh được ý định đó.
