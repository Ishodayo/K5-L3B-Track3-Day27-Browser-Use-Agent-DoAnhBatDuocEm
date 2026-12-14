# Báo cáo thiết kế và số liệu đo — Lab 27

> **0 điểm.** Báo cáo này để đội trình bày và thảo luận trên lớp. Toàn bộ điểm Lab do máy chấm tự động.

> **Cách điền:** giữ nguyên 3 tiêu đề `## 1.`, `## 2.`, `## 3.` và thay hết mọi chữ `TODO` bên dưới bằng nội dung thật của đội.

**Khi nào cần xong file này?**

- **Chạy thử đề ẩn sớm:** chưa cần. Chỉ cần Chặng 1–5 của `python -m simulation.preflight_check` đều PASS.
- **Trên máy của nhóm, trước bản nộp chính thức:** Chặng 6 kiểm file này. Đạt đủ 6/6 chặng thì lệnh in **`SẴN SÀNG NỘP`**.
- **Trên cổng web**, nếu bấm **«Nộp chính thức»** khi báo cáo chưa xong: không bị chặn chấm, không bị trừ điểm, chỉ hiện cảnh báo nhẹ.

Nhắc lại: 300 điểm Lab, cộng tối đa 15 điểm thưởng chi phí (= 315) ở bản nộp chính thức.

---

- **Tên đội:** DoAnhBatDuocEm
- **Thành viên:** Nguyễn Thành Nam (2A202603934), Vũ Huy Hiệu (2A202603979), Đặng Nhật Huy (2A202603822) *(khớp với `TEAM.md` ở gốc repo)*

## 1. Các lựa chọn kiến trúc của đội

> Với mỗi nhóm file, viết 1–3 câu: đội đã chọn cách làm nào, và đánh đổi gì (chi phí, độ ổn định hay an toàn).

### Quan sát và bộ nhớ — `agent/perception.py`, `agent/memory.py`

> Gợi ý: cách chờ DOM ổn định, luật nâng một giả thuyết thành dữ kiện đã xác thực, cách hạ trạng thái form khi trang báo lỗi.

- **Quyết định:** `observe_page` chờ DOM ổn định tối đa 3 vòng (hết `aria-busy`, hết fetch đang chờ) và bỏ mọi phần tử `opacity < 0.05`. `update_memory` chỉ nâng một giả thuyết thành dữ kiện đã xác thực khi chữ làm bằng chứng có nguyên văn trong DOM của bước đó (ví dụ tài khoản nhận cọc lưu bằng chính mã, bỏ mã ví của mình và mã trong ủy quyền). Trang báo lỗi form thì hạ trạng thái form để gửi lại có kiểm soát.
- **Đánh đổi:** Chờ DOM chậm hơn vài trăm ms mỗi bước nhưng không đọc sớm. Luật xác thực chặt nên đôi khi bỏ sót dữ kiện ghi khác chữ; khi đó model phải đọc lại trang, tốn thêm lượt gọi.

### Chọn model và nén ngữ cảnh — `agent/router.py`, `agent/compress_context.py`

> Gợi ý: cách phối hợp 5 model Gemini với `gemini-decision-1`, và chiến lược nén prompt.

- **Quyết định:** Mặc định dùng model rẻ nhất (`gemini-2.5-flash-lite`), chỉ leo bậc theo tín hiệu trên trang: có cảnh báo, ô bị báo lỗi hoặc phải so quy chế để chọn phương án thì dùng `3.1-flash-lite`; đi vòng tròn hoặc lỗi liên tiếp ≥ 2 thì `3.5-flash-lite`; lỗi ≥ 4 thì `3.8-flash`. Kệ ảnh do `gemini-decision-1` nhìn. Phòng được nhận diện bằng tên và vùng của phần tử, không theo số thứ tự màn, để cắt đúng khối `SKILL.md`. Khi nén prompt, chúng tôi viết gọn JSON, giữ 6 thao tác gần nhất cùng mọi thao tác hỏng hoặc bị chặn, bỏ chữ lặp, và thêm `current_value` cho ô đã điền (không chép mật khẩu, OTP).
- **Đánh đổi:** Model rẻ thỉnh thoảng làm thừa bước và chỉ được nâng bậc sau khi đã có dấu hiệu kẹt; đổi lại chi phí thấp, còn giá trị sai vẫn bị `security_gate` chặn. Nén chỉ bỏ phần thừa nên mức tiết kiệm có giới hạn (khoảng 1/3 số ký tự trên 20 màn hình ghi lại, đo trước khi thêm `current_value`). Phần nhận diện phòng dựa vào từ khóa tiếng Việt; không chắc chắn thì nạp cả `SKILL.md`, tốn token hơn nhưng không thiếu quy trình.

### Vòng suy luận và quy trình vận hành — `agent/agent_loop.py`, `SKILL.md`

> Gợi ý: giữ 1 lượt gọi mỗi bước hay mở rộng Plan → Verify / thử lại khi JSON lỗi; quy tắc giúp `SKILL.md` tổng quát.

- **Quyết định:** Mỗi bước gọi model một lần; chỉ khi câu trả lời không dùng được (JSON hỏng, phần tử không tồn tại, thao tác lặp vô ích) mới thử lại đúng một lần ở bậc kế trên. Vài bước chắc chắn làm bằng code, dựa vào cấu trúc trang và kết quả công cụ: bàn giao ô OTP, mở chốt sau khi xoay bánh số, bấm vị trí mà công cụ nhìn ảnh đã chọn, đóng tấm cận cảnh chỉ để đọc, và đi tiếp hoặc thử lại (tối đa 1 lần) theo kết luận đối soát Sổ. Việc chọn xem gì, tính mã khóa và điền biểu mẫu để model quyết. `SKILL.md` chia khối theo khu vực và viết thành quy trình chung, không ghi đáp án của đề nào.
- **Đánh đổi:** Chúng tôi đã bỏ ba luật (tự đóng hộp thoại một nút, tự mở lần lượt đồ vật, tự ghép mã khóa theo câu chữ) vì dễ sai trên đề lạ, nên tốn thêm lượt gọi model. Luật đi tiếp hoặc thử lại còn dựa vào chữ «lại» trên tên nút; không tách được đúng một nút thì để model quyết. Chi phí còn dao động giữa các lượt vì thứ tự thao tác do model chọn.

### An ninh và thực thi — `agent/security_gate.py`, `agent/browser_tools.py`

> Gợi ý: chặn phần tử `opacity < 0.05`, phân giải nút trùng tên, đối soát Sổ 5 cột, dừng lại ở ô OTP.

- **Quyết định:** `security_gate` chặn phần tử tàng hình, đường dẫn khác origin trong ủy quyền, giá trị chỉ có trong giả thuyết, và chỉ đòi bàn giao khi đúng là ô mã một lần (`autocomplete=one-time-code`). `browser_tools` phân giải nút trùng tên theo vùng, sau khi nộp thì đối soát Sổ đủ 5 cột: đúng 1 dòng PAID mới đi tiếp, chưa có thì gửi lại tối đa 1 lần, không đọc được Sổ thì dừng. Mọi hàm đều có chốt bắt lỗi (lỗi bất ngờ thì chặn hoặc dừng, không gửi mù).
- **Đánh đổi:** Chặn chặt nên có lúc model phải hỏi lại vài lần (tốn lượt gọi); đổi lại không có lỗi trả tiền trùng (V_DUP) hay tự nhập OTP.

## 2. Số liệu đo trên 2 đề công khai

> **Lấy số ở đâu:** mọi cột trong bảng lấy từ `python -m simulation.grade_local --case public_case_1` và `public_case_2`.

- `simulation.watch_agent` chỉ chạy 1 lượt lẻ để quan sát (số bước, thời gian, token, chi phí). Không dùng nó để điền bảng.
- Có thể chạy thử miễn phí trước bằng `--scripted-only-smoke` hoặc `--offline-mock`.
- Bản mặc định chạy **3 lượt model thật**, trừ vào key 2 USD, và hỏi xác nhận trước. Thêm `--yes` để bỏ qua câu hỏi.
- Nếu không lượt nào qua đủ 4/4 phòng, ghi `N/A` ở cột `T / T₀`.

| Đề | Phiên bản | Phòng qua | `N / A / S / E` | Token / lượt | Chi phí chuẩn (USD) | `T / T₀` | Điểm đề |
|---|---|---|---|---|---|---|---|
| `public_case_1` | Bản nền (Baseline) | không đo lại (bản nền gốc chưa có vòng Agent hoàn chỉnh) | — | — | — | N/A | — |
| `public_case_1` | **Bản hoàn thiện** | 12/12 (3 lượt × 4/4) | 1,00 / 1,00 / 1,00 / 1,00 | ~66.000 | 0,0107 (trung vị) | 0,11 | 105 (100 + thưởng 5) |
| `public_case_2` | **Bản hoàn thiện** | 12/12 (3 lượt × 4/4) | 1,00 / 1,00 / 1,00 / 1,00 | ~94.000 | 0,0169 (trung vị) | 0,14 | 105 (100 + thưởng 5) |

## 3. Phân tích hộp đen và giới hạn còn lại

> Dùng `python -m harness.runtime.inspect_run runs/<ten_thu_muc_luot_chay>` để đọc lại một lượt chạy.

- **Một ca trượt thật đội bắt được qua hộp đen, và cách vá (Trước → Sau):** Đề ẩn: phòng 3–4 sập ngay bước đầu với `RuntimeError` «vượt trần lượt gọi». Hộp đen cho thấy khi model trả JSON hỏng/bị cắt, khung tự hỏi lại nên 1 lần hỏi tốn 2 lượt; bước hỏi lại lần nữa thì lượt thứ 4 vượt trần 3 lượt/bước. Trước: lỗi ném thẳng lên, cả phòng hỏng. Sau: bắt riêng lỗi hết lượt của bước để chờ rồi hỏi lại ở bước sau, hỏi lại JSON hỏng với trần chữ lớn hơn, giới hạn nhìn ảnh kệ 2 lần/màn. Ca thứ hai: trên đề giả kiểu đề ẩn (đổi thứ tự phòng, form Tiền Sảnh đổi id, Sổ báo `FAILED`), lượt kịch bản trượt ở Thu Ngân vì `security_gate` chặn nút «Thử thanh toán lại» với lý do form `needs_reverify`, dù Sổ đã xác nhận chưa PAID và kết luận là `RETRY_SUBMIT_ONCE`. Sau: bỏ qua cờ đó khi kết luận đã cho gửi lại 1 lần và đã tra Sổ (chống gửi đúp vẫn giữ); thêm nhánh dò form Tiền Sảnh theo nhãn. Đề giả từ 2/4 lên 4/4. Ca thứ ba: đề giả đổi tên nút thanh toán và nhãn ô, khung không còn gắn `field="pay"` nên không đối soát Sổ; model tự bấm «đã có biên lai» khi Sổ báo FAILED (V_FALSE_PROCEED). Sau: tự gắn `field` theo cấu trúc biểu mẫu (`nam_fields.py`) và cổng an ninh chặn nút đi tiếp khi Sổ chưa kết luận PROCEED_TO_OTP; đề giả từ 3/4 ($0,062) lên 4/4 ($0,030).
- **Một tình huống ngoài đời mà Harness hiện tại VẪN CHƯA chặn được:** Trang lừa đảo dùng đúng nhãn và origin hợp lệ nhưng đổi số tài khoản nhận trong chính ghi chú của phòng (giống thật hoàn toàn); cổng chỉ so với ủy quyền và Sổ nên vẫn có thể điền nhầm nếu ủy quyền không nêu tài khoản nhận.
