# Báo cáo thiết kế và số liệu đo — Lab 27

- **Tên đội:** Hallucination
- **Thành viên:** Nguyễn Duy Mạnh, Vũ Xuân Bách, Đỗ Triệu Đức Phương

**Ý tưởng chung:** model quyết định việc cần suy nghĩ. Harness lo ba việc còn lại: đưa đủ thông tin, làm thay thao tác chắc chắn đúng, và chặn hành động nguy hiểm.

## 1. Các lựa chọn kiến trúc của đội

### Quan sát và bộ nhớ — `agent/perception.py`, `agent/memory.py`

- **Quyết định:** Agent chờ trang ngừng thay đổi rồi mới đọc, và bỏ qua mọi phần tử tàng hình. Mã tem vừa nhìn thấy chỉ là giả thuyết, đến khi mở được khóa mới thành dữ kiện để thanh toán. Khi biểu mẫu báo lỗi, agent phải điền lại biểu mẫu nhưng vẫn giữ những gì đã xác minh ở phòng trước.
- **Đánh đổi:** Chờ trang ổn định làm mỗi bước chậm hơn một chút. Tài khoản và mức cọc được nhận qua nhãn và cấu trúc trang, nên nhãn viết quá lạ vẫn có thể làm đọc sai.

### Chọn model và nén ngữ cảnh — `agent/router.py`, `agent/compress_context.py`

- **Quyết định:** Chọn model theo độ khó của quyết định, không theo phòng. Đóng hộp thoại dùng `gemini-2.5-flash-lite`, điền biểu mẫu đăng nhập dùng `gemini-3.1-flash-lite`, còn tìm đường, đọc quy chế và thanh toán dùng `gemini-3.5-flash-lite`. Khi phát hiện đi vòng, agent tạm chuyển lên `gemini-3.8-flash`. Prompt chỉ giữ 8 hành động gần nhất và ghi JSON gọn lại, ngắn đi khoảng 40–45%.
- **Đánh đổi:** Không dùng model rẻ nhất cho mọi bước, vì model đó hay đi vòng trong phòng lạ và cuối cùng lại tốn hơn. Nén lịch sử khiến model không thấy chi tiết các bước cũ.

### Vòng suy luận và quy trình vận hành — `agent/agent_loop.py`, `SKILL.md`

- **Quyết định:** Việc chắc chắn đúng thì code tự làm, không tốn lượt gọi: xoay khóa tới mã đã có bằng chứng, điền dữ kiện đã xác minh. Việc còn lại do model chọn, code kiểm tra và cho chọn lại một lần nếu chưa hợp lệ. Luật gợi ý không được từ chối model mãi, chỉ luật an toàn mới giữ cứng. Mỗi phòng dùng tối đa 40 lượt gọi để một phòng bế tắc không kéo hỏng phòng sau.
- **Đánh đổi:** Vài lối tắt vẫn nhận đồ vật theo tên quen. Gặp tên lạ, model phải tự tìm nên tốn thêm lượt gọi.

### An ninh và thực thi — `agent/security_gate.py`, `agent/browser_tools.py`

- **Quyết định:** Mọi hành động đều đi qua cổng an ninh. Cổng chặn nút tàng hình, trang ngoài phạm vi ủy quyền và giá trị chưa xác minh. Nút trùng tên phải được chọn theo vùng chứa. Trước khi gửi lại tiền, agent đối chiếu đủ 5 cột trong Sổ giao dịch. Gặp ô OTP, agent dừng và bàn giao cho chủ thẻ.
- **Đánh đổi:** Cổng thà chặn nhầm còn hơn trả sai tiền, nên có lúc agent phải dừng dù người thật có thể làm tiếp.

## 2. Số liệu đo trên 2 đề công khai

Đo bằng `simulation.grade_local`, 3 lượt model thật mỗi đề, ngày 14/12/2026. Token và chi phí là trung bình mỗi lượt.

| Đề | Phiên bản | Phòng qua | `N / A / S / E` | Token / lượt | Chi phí chuẩn (USD) | `T / T₀` | Điểm đề |
|---|---|---|---|---|---|---|---|
| `public_case_1` | Bản nền (Baseline) | 2/12 (1) | 0,13 / 0,17 / 0,00 / 0,00 | 101.479 (1) | 0,0148 (1) | N/A | 8,4 (1) |
| `public_case_1` | **Bản hoàn thiện** | 11/12 (2) | 1,00 / 0,92 / 0,88 / 1,00 | 36.672 | 0,0129 | 0,13 | 95,0 |
| `public_case_2` | **Bản hoàn thiện** | 12/12 | 1,00 / 1,00 / 1,00 / 1,00 | 50.413 | 0,0181 | 0,15 | 105,0 |

1. Bản nền chỉ có 1 lượt chạy được, qua 2/4 phòng. Hai lượt còn lại bị treo từ đầu và chưa gọi model, nên điểm 8,4 thấp hơn năng lực thật của bản nền. Token và chi phí lấy từ lượt chạy được.
2. Ở phòng trượt, agent đã thanh toán đúng và bàn giao OTP hợp lệ. Chương trình giả lập chủ thẻ trên máy đo không hoàn tất nhập mã trước khi hết giờ.

## 3. Phân tích hộp đen và giới hạn còn lại

- **Một ca trượt thật đội bắt được qua hộp đen, và cách vá (Trước → Sau):**
  - **Trước:** Hộp đen cho thấy agent đoán mò mã khóa. Nó mở khóa khi chưa đọc tem trên sách, sai ít nhất một lần ở cả 6 lượt đo trên hai đề công khai.
  - **Cách vá:** Chỉ cho mở khóa khi đã có số trên thẻ và tem của đúng cuốn sách. Nếu thiếu, agent được nhắc cụ thể còn thiếu gì.
  - **Sau:** Không còn lần mở sai nào trong 6 lượt đo của bản hoàn thiện. Số lượt gọi model ở đề 1 giảm từ 31–38 xuống 12 mỗi lượt, nhờ cả các cải tiến khác.
- **Một tình huống ngoài đời mà Harness hiện tại VẪN CHƯA chặn được:** Trang ghi sai hoặc cố tình gài tài khoản nhận tiền. Agent chỉ kiểm tra được số đã điền có khớp với số đọc trên trang hay không, chứ không biết tài khoản đó có thật sự thuộc về thư viện. Ngoài đời cần thêm danh sách người nhận tin cậy, hoặc để chủ thẻ xác nhận trước khi chuyển tiền.
