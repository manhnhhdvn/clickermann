# Windows setup: Discord status for Clickermann

Tài liệu này dành cho agent thao tác trực tiếp trên máy Windows chạy Clickermann. Mục tiêu là cấu hình hai Discord webhook, kiểm tra notifier sáu account độc lập, rồi mới bật tính năng trong automation chính.

## 1. Phạm vi và nguyên tắc an toàn

Automation sử dụng Discord incoming webhook, không cần Discord bot token, application token hoặc Nitro.

Chọn hai channel trong server bạn quản lý, một để gửi status và một để gửi lỗi.

Webhook URL chứa token bí mật. Agent phải tuân thủ các yêu cầu sau:

- Không gửi URL vào chat, terminal output, ảnh chụp màn hình, log hoặc nội dung commit.
- Không ghi URL vào `automation.cms`, `countdown.ini`, README hay bất kỳ file tracked nào.
- Chỉ ghi URL vào `Clickermann\scrips\discord_status.env` trên máy Windows.
- Không commit `discord_status.env`. File này đã được `.gitignore` loại trừ.
- Nếu URL từng bị lộ, xóa webhook đó trong Discord, tạo webhook mới và thay URL local.

`countdown.ini` và `discord_status.env` đều là file local/ignored. Nội dung hai file này trên máy macOS hoặc trong Git không tự động xuất hiện trên máy Windows. Agent phải cấu hình bản nằm cạnh `automation.cms` trên máy Windows.

## 2. Các file liên quan

Trong thư mục `Clickermann\scrips` phải có:

- `automation.cms`: automation chính.
- `countdown.ini`: config runtime local của Clickermann.
- `discord_status.py`: notifier gửi và sửa message Discord.
- `discord_status_hidden.vbs`: launcher ẩn được Clickermann gọi qua `wscript.exe`.
- `discord_status.cmd`: launcher có console, chỉ dùng cho setup và smoke test thủ công.
- `discord_status.env.example`: mẫu config secret.
- `discord_status.env`: config secret local cần tạo, không commit.

Các file runtime được notifier tự tạo và cũng không được commit:

- `discord_status_state.json`
- `discord_status_state.json.tmp`
- `discord_status.lock`
- `discord_status_publish.lock`
- `discord_status.log`
- `discord_status_events_<run_id>.ini`

## 3. Kiểm tra Python trên Windows

Mở Command Prompt, không dùng cửa sổ Clickermann, rồi chạy:

```bat
py -3 --version
```

Nếu lệnh trên không tồn tại, thử:

```bat
python --version
```

Yêu cầu: Python 3.9 trở lên. `discord_status.cmd` ưu tiên `py -3` và tự fallback sang `python`.

Nếu cả hai lệnh đều không chạy:

1. Cài Python 3 từ nguồn tin cậy.
2. Khi cài, bật tùy chọn thêm Python vào `PATH` nếu có.
3. Đóng Command Prompt cũ, mở cửa sổ mới và kiểm tra lại version.

Notifier chỉ dùng Python standard library, không cần chạy `pip install`.

## 4. Tạo webhook trong Discord

Thực hiện bằng tài khoản có quyền `Manage Webhooks`:

1. Mở server Discord.
2. Chọn tên server → **Server Settings** → **Integrations** → **Webhooks**.
3. Chọn **New Webhook**.
4. Tạo webhook thứ nhất, ví dụ tên `Kingshot Status`.
5. Chọn channel status đã chuẩn bị.
6. Chọn **Copy Webhook URL**.
7. Tạo webhook thứ hai, ví dụ tên `Kingshot Errors`.
8. Chọn channel error đã chuẩn bị.
9. Chọn **Copy Webhook URL**.

Nếu dùng cảnh báo Tech Research/Master Skill, tạo thêm webhook riêng trong `#in-game-action-required`; lưu URL trên một dòng trong file local `in-game-action-required.txt` cùng thư mục script. File này được Git ignore. Nếu chưa có file, notifier hỗ trợ key `DISCORD_IN_GAME_ACTION_WEBHOOK_URL` trong `discord_status.env`. Không dùng URL của channel status hoặc lỗi cho mục này.

Nếu không thấy phần Webhooks hoặc không thể tạo webhook, dừng cấu hình và báo rằng tài khoản thiếu quyền `Manage Webhooks`. Không dùng bot token để thay thế.

Nếu agent không có Discord session đã đăng nhập hoặc không được phép xem/copy webhook, agent phải dừng tại đây và nhờ người dùng thao tác trực tiếp trên máy Windows. Người dùng nên paste URL thẳng vào file local; không gửi URL qua chat cho agent.

## 5. Tạo config secret local

Mở Command Prompt tại thư mục `Clickermann\scrips` rồi chạy:

```bat
copy discord_status.env.example discord_status.env
```

Mở `discord_status.env` bằng editor local và điền hai URL. Không bọc URL trong dấu nháy:

```text
DISCORD_STATUS_WEBHOOK_URL=https://discord.com/api/webhooks/...
DISCORD_ERROR_WEBHOOK_URL=https://discord.com/api/webhooks/...
DISCORD_STATUS_DRY_RUN=1
```

Ban đầu phải giữ `DISCORD_STATUS_DRY_RUN=1` để kiểm tra notifier mà không gọi Discord.

Kiểm tra Git thực sự ignore file secret:

```bat
git check-ignore -v discord_status.env
git status --short
```

Kết quả mong đợi:

- `git check-ignore` hiển thị rule dành cho `discord_status.env`.
- `git status --short` không liệt kê `discord_status.env`.

Không in nội dung file bằng `type`, `Get-Content` hoặc lệnh tương tự vì URL có thể lọt vào transcript của agent.

## 6. Dry-run notifier

Trong Command Prompt tại `Clickermann\scrips`, chạy:

```bat
discord_status.cmd start windows-dry-run 1 1 1 1 1 1
discord_status.cmd task windows-dry-run account1 wavebound success
discord_status.cmd task windows-dry-run account2 wavebound skipped
discord_status.cmd task windows-dry-run account3 wavebound success
discord_status.cmd task windows-dry-run account6 wavebound success
```

Vì đang dùng `DISCORD_STATUS_DRY_RUN=1`, Discord không nhận message. Kiểm tra các file sau đã xuất hiện:

- `discord_status_state.json`
- `discord_status.lock`
- `discord_status_publish.lock`
- `discord_status.log`
- `discord_status_events_<run_id>.ini`

Agent được phép đọc `discord_status.log`, nhưng không được đọc/in `discord_status.env`. Dry-run log không chứa webhook URL.

Trong `discord_status.log` phải có các dòng `DRY RUN POST` hoặc `DRY RUN PATCH` và không có dòng bắt đầu bằng `ERROR`.

Nếu dry-run thất bại, chưa được bật automation chính.

## 7. Live smoke test

Sau khi dry-run thành công:

1. Đổi `DISCORD_STATUS_DRY_RUN=1` thành `DISCORD_STATUS_DRY_RUN=0` trong `discord_status.env`.
2. Dùng run ID mới để tránh tái sử dụng state của dry-run.
3. Chạy từ `Clickermann\scrips`:

```bat
discord_status.cmd start windows-live-test-1 1 1 1 1 1 1
discord_status.cmd task windows-live-test-1 account1 wavebound success
discord_status.cmd task windows-live-test-1 account2 wavebound skipped
discord_status.cmd task windows-live-test-1 account3 wavebound success
discord_status.cmd task windows-live-test-1 account6 wavebound success
```

Kết quả mong đợi trong channel status:

- Chỉ có một message mới cho run `windows-live-test-1`.
- Message chứa sáu checklist: Account 1 đến Account 6.
- Dòng Wavebound của Account 1, Account 3 và Account 6 chuyển sang dấu hoàn thành.
- Dòng Wavebound của Account 2 chuyển sang trạng thái bỏ qua.
- Ba lệnh `task` sửa message ban đầu, không tạo thêm message status.

Để test webhook lỗi, chạy đúng một lần:

```bat
discord_status.cmd town-error windows-live-test-1 account1 before wavebound none 0 setup_test
```

Kết quả mong đợi: channel error nhận một message test `TOWN VIEW CHECK FAILED`. Đây là lỗi giả phục vụ setup, không phải lỗi game. Có thể xóa message test sau khi xác nhận.

Sau smoke test, kiểm tra `discord_status.log`. Không được có lỗi HTTP hoặc lỗi Python.

## 8. Bật trong Clickermann

Chỉ thực hiện sau khi cả status channel và error channel đã nhận đúng smoke test.

Trong file `Clickermann\scrips\countdown.ini` trên máy Windows, thêm hoặc cập nhật đúng một section:

```ini
[accounts]
account1_enabled=1
account1_slot=4
account2_enabled=1
account2_slot=5
account3_enabled=1
account3_slot=6
account4_enabled=1
account4_slot=1
account5_enabled=1
account5_slot=2
account6_enabled=1
account6_slot=3

[discord_status]
enabled=1
```

Mỗi cờ trong `[accounts]` bật (`1`) hoặc tắt (`0`) riêng account tương ứng. Account 1/2 mặc định bật còn Account 3–6 mặc định tắt khi key thiếu. `accountN_slot` chọn một trong sáu thumbnail BlueStacks; mapping mẫu phía trên là cấu hình hiện tại. Account 4–6 bắt buộc có slot `1–6`, nếu không script block account để tránh click nhầm cửa sổ. Không tạo section `[accounts]` hoặc `[discord_status]` thứ hai.

Giữ `DISCORD_STATUS_DRY_RUN=0` trong `discord_status.env`, sau đó chạy `automation.cms` bình thường.

## 9. Kết quả mong đợi khi chạy automation

Mỗi vòng lặp automation:

- Tạo một message status mới.
- Cập nhật cùng message đó khi 19 task của mỗi account thay đổi trạng thái.
- Không tạo một message mới cho mỗi task.
- Lưu mỗi thay đổi vào state local trước khi gọi Discord; PATCH lỗi tạm thời sẽ được event sau tự đồng bộ lại.
- Sau khi mỗi account chạy xong, không còn mục `pending` hoặc `running`; mục chưa có kết quả cuối được chốt thành `skipped`.
- Gửi lỗi Town view sang channel error riêng.
- Gọi notifier ẩn, không mở popup console và không giành focus của game.

Town view được kiểm tra bằng:

- Account 1: `(493, 1015)` phải có màu `16777215`.
- Account 2: `(1093, 1015)` phải có màu `16777215`.
- Account 3: `(1693, 1015)` phải có màu `16777215`.
- Account 4 dùng cùng điểm với Account 1: `(493, 1015)`.
- Account 5 dùng cùng điểm với Account 2: `(1093, 1015)`.
- Account 6 dùng cùng điểm với Account 3: `(1693, 1015)`.
- `⚠️` chỉ dùng khi action thực sự hoàn tất, post-check phát hiện chưa ở Town và recovery sau action thành công. Recovery trước action nhưng action sau đó kết thúc bình thường vẫn là `✅`. Channel error chỉ nhận thông báo khi recovery thất bại hoàn toàn.
- Trường hợp hợp lệ như không còn march queue, không có hero group phù hợp hoặc điều kiện action không thỏa mãn giữ `⏭️ skipped`, kể cả khi script cần recovery để quay lại Town. `❌` chỉ dành cho lỗi action/Town thực sự hoặc recovery thất bại.

Town detector dùng `GETSCREEN` toàn màn hình vì regional capture không cập nhật pixel ổn định trên build Clickermann đang chạy. Kết quả post-check được dùng lại cho action kế tiếp nếu chưa quá `2500 ms`, nên các action liền nhau không chụp lại ngay.

Khi Town check thất bại, recovery chạy theo thứ tự:

1. Switch World/Town.
2. Back.
3. Back lần hai.
4. Switch World/Town lần nữa.

Nếu recovery vẫn thất bại, account hiện tại bị block đến hết vòng lặp; các account đang bật còn lại tiếp tục.

## 10. Troubleshooting

### Không có message nào trên Discord

Kiểm tra theo thứ tự:

1. `[discord_status] enabled=1` trong đúng file `countdown.ini` cạnh script.
2. `DISCORD_STATUS_DRY_RUN=0`.
3. Python 3 chạy được bằng `py -3` hoặc `python`.
4. Hai webhook vẫn tồn tại và đang trỏ đúng channel.
5. Máy Windows có thể truy cập `discord.com` qua HTTPS.
6. Xem `discord_status.log` để tìm dòng `ERROR`.

Không in URL webhook trong quá trình kiểm tra.

### HTTP 401 hoặc 404

Webhook đã sai, bị xóa hoặc token không còn hợp lệ. Xóa webhook lỗi trong Discord, tạo webhook mới và thay URL trong `discord_status.env`.

### HTTP 429

Discord đang rate-limit. Notifier đã tự đọc `retry_after` và retry. Nếu lỗi vẫn lặp lại, báo lại nội dung lỗi nhưng phải xóa mọi URL/token khỏi báo cáo.

### Message status bị tạo mới thay vì được sửa

Kiểm tra `discord_status_state.json` có quyền ghi và không bị phần mềm khác khóa. Không xóa state khi automation đang chạy.

Nếu cần reset state:

1. Dừng Clickermann.
2. Đảm bảo không còn tiến trình `discord_status.py` đang chạy.
3. Xóa `discord_status_state.json`, `discord_status_state.json.tmp`, `discord_status.lock`, `discord_status_publish.lock` và các file `discord_status_events_*.ini`.
4. Chạy lại live smoke test với run ID mới.

### Script game vẫn chạy nhưng Discord không cập nhật

Đây là hành vi fail-safe có chủ ý: lỗi notifier không được phép dừng automation game. Kiểm tra `discord_status.log`, Python và kết nối mạng.

## 11. Definition of done cho agent Windows

Chỉ báo setup hoàn tất khi có đủ bằng chứng sau, không để lộ webhook URL:

- Python 3 đã được xác nhận.
- `discord_status.env` tồn tại và được Git ignore.
- Dry-run không có lỗi.
- Channel status nhận đúng một message và hai lệnh task edit message đó.
- Channel error nhận đúng một message test.
- `countdown.ini` có đúng một `[discord_status]` với `enabled=1`.
- `DISCORD_STATUS_DRY_RUN=0`.
- Chạy automation không xuất hiện popup console và game không bị mất focus.
- `git status --short` không chứa file secret hoặc runtime state.

Agent báo lại trạng thái pass/fail của từng mục, nhưng tuyệt đối không báo lại webhook URL.
