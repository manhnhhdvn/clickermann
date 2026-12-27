# Clickermann automation

- `automation.cms`: script Clickermann chính.
- `countdown.ini`: trạng thái/bộ đếm runtime được script sử dụng trên máy chạy Clickermann; file này không được commit.
- `countdown.example.ini`: cấu hình mẫu đầy đủ để copy thành `countdown.ini`.

Đây là phần tự động hóa giao diện game, độc lập với bot redeem gift code Python.

## Sáu account trên ba vị trí cửa sổ

Ba vị trí game được xếp ngang, mỗi vị trí rộng `600` pixel. Sáu account dùng chung ba bộ tọa độ:

- Account 1 và 4: shift `0`.
- Account 2 và 5: shift `600`.
- Account 3 và 6: shift `1200`.

Trước khi thao tác, script click `(455,1060)` để mở nhóm BlueStacks trên Windows, chờ `1` giây, chọn slot cấu hình tại một trong sáu tọa độ `(200/300/400/500/600/700,975)`, rồi chờ `2` giây cho cửa sổ lên foreground. Ví dụ dưới đây đặt Account 1/2/3 tại slot 4/5/6 và Account 4/5/6 tại slot 1/2/3:

Bật hoặc tắt từng account trong `countdown.ini`:

```ini
[accounts]
account1_enabled=1
account1_slot=4
account1_is_r4=0
account2_enabled=1
account2_slot=5
account2_is_r4=0
account3_enabled=1
account3_slot=6
account3_is_r4=0
account4_enabled=1
account4_slot=1
account4_is_r4=0
account5_enabled=1
account5_slot=2
account5_is_r4=0
account6_enabled=1
account6_slot=3
account6_is_r4=0
```

- `1`: account tham gia toàn bộ flow, bao gồm Wavebound, rally, task thường, gathering, Town recovery và Discord status.
- `0`: không thực hiện UI action, task hay Discord task event cho account đó; Discord hiển thị account là `OFF`. Daily reset vẫn cập nhật quota local của account OFF để nếu bật lại giữa chu kỳ, account dùng quota hiện tại thay vì state cũ.
- Nếu section `[accounts]` chưa tồn tại, Account 1 và Account 2 mặc định bật; Account 3–6 mặc định tắt. Account 1–3 được phép thiếu slot hoặc đặt `0` để giữ tương thích layout ba cửa sổ cũ.
- Account 4–6 bắt buộc dùng slot `1–6`; thiếu, đặt `0` hoặc đặt giá trị không hợp lệ sẽ block account đó trong vòng hiện tại để không thao tác nhầm cửa sổ Account 1–3.
- `accountN_is_r4=1` đánh dấu account R4; key thiếu, `0` hoặc giá trị khác `1` được xem là non-R4.
- Các key trạng thái dùng tiền tố `account1_` đến `account6_`. Script vẫn đọc fallback từ key `left_` và `right_` cũ cho Account 1/2, sau đó ghi trạng thái mới bằng tên `accountN_*`.

## Discord status và Town guard

Hướng dẫn cài đặt và smoke test chi tiết trên máy chạy Clickermann: [`DISCORD_STATUS_WINDOWS_SETUP.md`](DISCORD_STATUS_WINDOWS_SETUP.md).

Mỗi action chính đều xác nhận Town view bằng vùng chữ trắng `World`/`郊外` ở góc dưới. Script giữ hai điểm cũ `(493, 1015)` và `(520, 1015)` để ghi nhận màu, đồng thời đối chiếu nét trắng và khoảng trống trong chữ với mẫu EN hoặc JA, kể cả khi hai điểm cũ không khớp. Chỉ dùng một `GETSCREEN` toàn màn hình và PXL theo shift vật lý `0/600/1200`. Nhớ vị trí và ngôn ngữ khớp gần nhất ở cùng viewport để ưu tiên kiểm lại đủ 26 điểm trên ảnh mới. Không phụ thuộc màu hoặc hình biểu tượng bản đồ, không gọi OpenCV. `town_view_latest.ini` lưu kết quả kiểm tra lỗi hoặc fallback gần nhất của từng account. Cache, trạng thái blocked, previous action và luồng recovery cũ được giữ độc lập cho sáu account dù Account 1/4, 2/5 và 3/6 dùng chung tọa độ.

Nếu chuỗi recovery cũ `Switch → Back → Back → Switch` thất bại, script mới gọi `town_recovery_scan.py` qua `town_recovery_scan_hidden.vbs` để phân loại ảnh của đúng cửa sổ. Nếu nhận ra World, chuyển Town; nếu nhận ra mũi tên Back ở góc trên trái, bấm Back và kiểm tra lại. Tối đa bốn click bổ sung, mỗi click phải khớp account/slot, request và các pixel của nút trên ảnh hiện tại. Dừng nếu account bị tắt, màn không rõ, tiêu đề không đổi sau Back hoặc helper lỗi. Merchant vẫn Back trước khi sử dụng nhánh này và không gọi chuỗi Switch/Back chung. Cập nhật đồng bộ `automation.cms`, `town_recovery_scan.py`, `town_window.py`, `discord_status.py`, VBS và thư mục `town_recovery_templates` trên Windows. Dùng lại OpenCV và Pillow trong môi trường Python hiện có; không gọi Python ở các lần kiểm Town thông thường. Các ảnh mẫu chỉ gồm nút hoặc chữ, được cắt từ ảnh EN/JA người dùng cung cấp.

Khi ảnh EN/JA xác nhận account bị đăng xuất vì thiết bị khác đăng nhập, macro ghi thời điểm quét đầu vào `reconnect_state.ini`. Lần quét từ sau một giờ chỉ bấm Reconnect nếu cảnh báo vẫn còn. Sau khi bấm, macro xóa mốc chờ, đợi 10 giây rồi kiểm tra TownView bằng pixel. Nếu chưa về Town, macro thử nút Town tối đa ba lần, mỗi lần đợi 4 giây, rồi dùng nhánh khôi phục Back hoặc World có sẵn. Webhook lỗi nhận thông báo kết quả và ảnh game mới nếu thất bại. Macro tự tạo file trạng thái, không cần thêm mục vào `countdown.ini`.

Lệnh Discord `/reconnect` kiểm tra tất cả account đang bật ở lần quét tiếp theo của từng account. Dùng `/reconnect account:1` để chỉ kiểm tra Account 1, theo số account trong `countdown.ini`. Nếu có đúng cảnh báo, macro bấm Reconnect ngay. Nếu account chạy bình thường, macro ghi `not_needed` vào `reconnect_state.ini` và kết thúc yêu cầu cho account đó. Cảnh báo mới vẫn bắt đầu một giờ chờ, hoặc có thể xử lý ngay bằng lệnh mới. Phần lệnh slash cần tích hợp Discord riêng. Tự reconnect sau một giờ hoạt động trong macro.


Khi gặp `smart_no_progress`, mở `town_recovery_<request>.ini` theo mã Request trong thông báo hoặc trường `evidence_request` của `town_view_latest.ini`. Mục `[result]` ghi `no_progress_reason`. Mục `[diagnostics]` ghi trạng thái cửa sổ tại vùng game, PID và HWND. Nếu Windows nhận diện một cửa sổ BlueStacks bao phủ vùng game trước và sau khi chụp, cảnh báo có thể kèm đúng ảnh dùng để phân loại. Các trạng thái `mixed`, `changed`, `other` và `unavailable` chỉ có thông tin văn bản. Cảnh báo có mã Request được gửi một lần cho từng account, slot và loại lỗi trong chu kỳ.

Trên Windows, nếu hai account dùng chung vị trí cùng mắc kẹt, chọn lần lượt từng slot trong trình giả lập và đối chiếu tên nhân vật với cấu hình `[accounts]`. Khi lỗi tái diễn, so sánh PID/HWND của hai request cùng vị trí. Nếu vẫn là cùng cửa sổ dù hai slot phải mở hai instance khác nhau, kiểm tra thứ tự cửa sổ trên thanh tác vụ và ứng dụng đang che vùng game.

Nếu không ở Town, script lần lượt thử `Switch` → `Back` → `Back` → `Switch`, kiểm tra lại sau từng bước. Recovery thành công được đánh dấu `⚠️` trên checklist và không gửi sang channel lỗi. Chỉ khi recovery cuối cùng thất bại, script mới gửi error và chặn account hiện tại đến hết vòng lặp; các account khác vẫn tiếp tục.

Để gửi checklist và lỗi lên Discord:

1. Trong channel status, tạo webhook rồi copy URL.
2. Trong channel lỗi, tạo một webhook khác rồi copy URL.
3. Trên máy Windows, copy `discord_status.env.example` thành `discord_status.env`, sau đó điền hai URL:

```text
DISCORD_STATUS_WEBHOOK_URL=https://discord.com/api/webhooks/...
DISCORD_ERROR_WEBHOOK_URL=https://discord.com/api/webhooks/...
```

4. Bật tính năng trong `countdown.ini`:

```ini
[discord_status]
enabled=1
```

Máy chạy Clickermann cần Python 3 dùng được qua lệnh `py -3` hoặc `python`. File `discord_status.env`, trạng thái message và log notifier đều đã được ignore khỏi Git. Không gửi webhook URL qua chat và không commit các URL này.

Mỗi vòng normal tạo một message checklist cho sáu account rồi chỉ edit message đó. Vòng riêng Intel/Merchant không tạo checklist normal; thông báo lỗi vẫn hoạt động theo cấu hình hiện tại. Account bị tắt được đánh dấu `OFF` và toàn bộ task của account đó là `skipped`. Clickermann ghi đồng bộ kết quả task vào snapshot INI của từng run trước khi gọi notifier bất đồng bộ; vì vậy `finalize-account` vẫn khôi phục được kết quả nếu Windows làm rơi riêng một lần chạy WScript/Python. Trạng thái notifier cũng được lưu local theo từng run trước khi gọi Discord, nên event trễ của run cũ không thể ghi đè run mới và một lần PATCH timeout không làm mất kết quả.

`⚠️` chỉ dùng khi action thực sự hoàn tất, post-check phát hiện chưa ở Town và recovery sau action thành công. Recovery trước action nhưng action sau đó hoàn tất và về Town bình thường vẫn là `✅`. Wilderness không còn march queue, không có hero group hợp lệ, hoặc điều kiện nghiệp vụ không thỏa mãn là `⏭️ skipped`; recovery thành công không được đổi một valid skip thành warning. `❌` chỉ dành cho lỗi action/Town thực sự hoặc recovery Town thất bại.

## Nhật ký thao tác theo ngày

Clickermann tự ghi `action_trace_YYYY-MM-DD.log` trong thư mục `Clickermann/scrips`, theo ngày và giờ địa phương của máy Windows. Log nối tiếp vào file hiện có khi khởi động lại và tự chuyển sang file mới khi qua ngày.

Mỗi dòng chứa thời điểm, thứ tự thao tác, phiên chạy, account đang chọn, slot, shift, task, tên subroutine và sự kiện. Các thao tác click, nhấn/kéo/thả chuột, cuộn, chuyển account, bắt đầu/kết thúc vòng, trạng thái task, thông báo chẩn đoán, lần gọi helper và lần lưu ảnh hiện có đều được ghi. Ví dụ một dòng nhận Conquest Reward:

```text
2026-12-23 17:03:51 | tick=2748000000 | session=1797984000_2747900000 | seq=150 | run=1797984000_2747900000_1 | account=2 | slot=2 | shift=600 | task=conquest | routine=conquest_claim_button | event=LCLICK | x=1077; y=757
```

Tọa độ là tọa độ tuyệt đối của desktop. Dòng `LCLICK` ghi sau khi Clickermann gửi lệnh input. Kết quả task và xác nhận UI được ghi qua các sự kiện riêng. Script dùng `STRWRITELN` có sẵn của Clickermann để append nội dung, không khởi động thêm tiến trình ghi log. Các lần đọc PXL, thao tác nhận diện chi tiết và vòng poll không được log từng lần. Nhật ký lưu cục bộ, không được gửi tự động lên Discord.

## Wavebound Voyage theo mỗi vòng lặp

Thêm section sau vào `countdown.ini`:

```ini
[wavebound_voyage]
is_wavebound_voyage_enable=1
; 1=slot 1, 2=slot 2, 3=slot 3
event_tab_slot=2
```

- `1`: chạy chuỗi Wavebound Voyage một lần cho từng account ở đầu mỗi vòng lặp, bao gồm vòng đầu tiên khi script khởi động.
- `event_tab_slot` chọn vị trí tab Event của Wavebound Voyage: slot 1 `(100,145)`, slot 2 `(245,145)`, slot 3 `(415,145)`. Nếu thiếu hoặc không hợp lệ, script dùng slot 1 để tiếp tục chạy, đánh dấu Wavebound là lỗi trên checklist và gửi chi tiết tới error channel; script không dừng.
- Trạng thái Wavebound Voyage không còn ảnh hưởng thời gian chờ của vòng lặp chính.
- Khi không ở Force Rally mode, script chờ `60` giây giữa các vòng lặp.
- `0` hoặc giá trị không hợp lệ: bỏ qua chuỗi này.

## Tọa độ training theo cấp nâng cấp

Mỗi account cấu hình riêng trạng thái max của Infantry, Cavalry và Archer:

```ini
[training]
account1_enabled=1
account1_infantry_is_max=0
account1_cavalry_is_max=0
account1_archer_is_max=0
account2_enabled=1
account2_infantry_is_max=1
account2_cavalry_is_max=1
account2_archer_is_max=1
account3_enabled=1
account3_infantry_is_max=1
account3_cavalry_is_max=1
account3_archer_is_max=1
account4_enabled=0
account4_infantry_is_max=0
account4_cavalry_is_max=0
account4_archer_is_max=0
; thêm account5/account6 theo cùng mẫu
```

- `is_max=0`: dùng nút training tại tọa độ tương đối `(380,610)` của cửa sổ account.
- `is_max=1`: dùng nút training tại tọa độ tương đối `(330,630)`.
- Có thể đổi riêng từng loại binh chủng mà không ảnh hưởng hai loại còn lại.
- Nếu key bị thiếu hoặc không phải đúng một ký tự `0`/`1`, Account 1 mặc định chưa max; Account 2–6 mặc định đã max. Config hiện tại đã ghi rõ giá trị cho cả sáu account.

### Dấu đỏ Training và kỹ năng Master Barracks

- Mỗi vòng chạy, account được bật Training sẽ mở Arrow Town và chụp màn hình một lần để kiểm tra ba dấu đỏ ở `(328+shift,462)`, `(328+shift,520)` và `(328+shift,574)`. Script xác minh tab Town và bố cục đầu danh sách trước khi bấm bất kỳ hàng Training nào. Nếu chưa đúng bố cục, thử cuộn lên một lần và chụp lại; vẫn không rõ thì giữ lượt Training chờ vòng sau. Nếu cả ba chưa sẵn sàng, đóng Arrow sau kiểm tra cảnh báo bên dưới.
- Chỉ vào các loại quân đang có dấu đỏ trong ảnh kiểm tra. Khi một lần huấn luyện cần chuyển sang màn hình khác, mở lại Arrow Town nếu còn hàng cần xử lý và kiểm tra lại dấu đỏ của hàng đó trước khi bấm. Không mở lại Arrow chỉ để đọc đồng hồ khi hết các hàng cần xử lý.
- Trong lần ghé Training đầu tiên mỗi chu kỳ 09:00 giờ Windows, script mở Infantry dù còn đang training, thử kỹ năng Master Barracks một lần tại `(283+shift,375)` rồi mở lại Arrow Town để kiểm tra dấu đỏ. Key `accountN_master_barracks_attempt_cycle` trong `[training]` được script tự ghi sau click để tránh lặp khi restart. Đây là mốc đã thử, kể cả khi kỹ năng đã được dùng bằng tay. Kỹ năng Pan vẫn chạy theo logic riêng.
- Helper `training_scan_hidden.vbs` / `training_scan.py` vẫn có thể chạy thủ công để chẩn đoán đồng hồ. Macro Training sử dụng dấu đỏ trực tiếp và không gọi helper hoặc lưu deadline. Với `--debug`, helper lưu ảnh crop ba hàng và INI chẩn đoán tại `training_debug_accountN.ini` cùng ảnh PNG được chỉ định trong key `debug_image`. Không lưu ảnh toàn desktop.
- Kiểm tra thực tế trên Windows rằng dấu đỏ, tọa độ nút training và kỹ năng khớp với bố cục cửa sổ game hiện có. Không cần thêm cấu hình.

### Cảnh báo Tech Research và Master Skill

- Trong lượt Training, dùng lại ảnh đầu danh sách để kiểm tra Tech Research tại `(329+shift,666)`: màu `2039551` là idle. Sau khi cuộn cuối Arrow Town đủ lượt và chụp ảnh mới, kiểm tra Master Skill tại `(66+shift,690)`: màu `9099789` là đang học, màu khác là idle. Hai phép kiểm cảnh báo dùng đúng màu đã xác định trên Windows; nếu mất context hoặc không hoàn thành cuộn, không phát kết quả Master. Không tự bắt đầu nghiên cứu/học kỹ năng và không suy diễn hàng Truegold thứ hai.
- Sau kiểm tra cuộn lại đầu danh sách. Khi có quân cần training, chụp và xác minh lại bố cục trước click; không dùng ảnh đáy. Khi không có quân cần training, đóng Arrow một lần.
- Tạo webhook riêng trong `#in-game-action-required` và lưu URL trên một dòng trong `in-game-action-required.txt` cùng thư mục script. File này đã được Git ignore. Nếu file chưa tồn tại, notifier vẫn hỗ trợ key `DISCORD_IN_GAME_ACTION_WEBHOOK_URL` trong `discord_status.env`. Cảnh báo EN/JA ghi logical account và slot, chạy riêng khỏi checklist. Khi webhook thiếu hoặc lỗi, không gửi sang channel status/error.
- Trạng thái tự lưu trong `[in_game_action_required]`, các key `accountN_tech_state` và `accountN_master_state`. Mỗi đợt idle gửi một lần, kể cả khi restart; xác nhận active rồi mới có thể báo đợt idle tiếp theo. Worker lưu ID đã gửi trong `discord_in_game_actions.json`. Không cần sửa `countdown.ini` thủ công. Khuyến nghị kiểm tra tọa độ và bố cục EN/JA trên Windows lần đầu.

## Giới hạn Free Hero Recruitment

Mỗi account có bộ đếm riêng trong `countdown.ini`:

```ini
[hero_recruitment]
account1_remaining=7
account2_remaining=7
account3_remaining=7
account4_remaining=7
account5_remaining=7
account6_remaining=7
```

- Mỗi chu kỳ ngày `09:00–08:59`, từng account chỉ mở màn hình Hero Recruitment tối đa `7` lần.
- Mỗi lần thực sự vào và kiểm tra màn hình Recruitment sẽ trừ một lượt, kể cả khi không có lượt miễn phí để nhận.
- Nếu Town recovery thất bại và script không vào được Recruitment thì không trừ lượt.
- Khi bộ đếm về `0`, các vòng sau bỏ qua Recruitment. Reset ngày lúc `09:00` đưa cả sáu account về `7`.
- Config cũ chưa có section này bắt đầu với `7` lượt cho mỗi account và sẽ tự ghi trạng thái sau lần chạy đầu tiên.

## Khoảng nghỉ giữa các action định kỳ

Timestamp gần nhất của từng action được lưu riêng cho từng account trong section `[action_last_run]` của `countdown.ini`. Key có dạng `accountN_<action>_last_action_at` và giá trị là Unix timestamp.

| Action | Key `<action>` | Khoảng nghỉ |
| --- | --- | --- |
| Bank Deposit | `bank_deposit` | 1 giờ |
| Pet Skills | `pet_skills` | 1 giờ |
| Mail Rewards | `mail` | 1 giờ |
| Daily Reward | `daily_reward` | 1 giờ |
| Governor Orders | `governor_orders` | 1 giờ |
| Alliance Actions | `alliance` | 1 giờ |
| Conquest Reward | `conquest` | 1 giờ |

- Mỗi account và mỗi action có timestamp độc lập; chạy action này không làm thay đổi lịch của action khác.
- File cũ chưa có key được hiểu là chưa từng chạy, nên action đến hạn ngay. Sau lần kiểm tra thực tế đầu tiên, script tự tạo key tương ứng.
- Timestamp chỉ được ghi sau khi Town recovery cho phép bắt đầu action. Recovery thất bại không làm lùi lịch retry.
- Một lần đã vào kiểm tra được tính là một lần chạy dù trong game không có phần thưởng để nhận.
- Nếu đồng hồ máy bị chỉnh lùi thấp hơn timestamp đã lưu, action được phép chạy một lần và cập nhật lại timestamp thay vì bị khóa lâu dài.

Collect Resources không dùng timestamp. Mỗi vòng, script mở menu Arrow, chuyển sang tab Wilderness rồi mới đọc pixel `(320 + shift, 500)`. Sau khi đọc, script đóng menu; pixel khác trắng `16777215` thì chạy logic gathering, còn pixel trắng thì đánh dấu `skipped`.

## Reset Gathering Speed buff

Thêm section sau vào `countdown.ini`:

```ini
[reset_buff_gathering_speed]
account1_enabled=1
account2_enabled=0
account3_enabled=0
account4_enabled=0
account5_enabled=0
account6_enabled=0
```

- Bật/tắt reset Gathering Speed buff **theo từng account** (sau Free Hero Recruitment).
- Mặc định khi key thiếu: Account 1 = `1`, Account 2–6 = `0`.
- `0` hoặc giá trị không hợp lệ: bỏ qua chuỗi buff cho account đó.
- Key cũ `enable_reset_buff_gathering_speed` (global) không còn được đọc; chuyển sang `accountN_enabled` như trên.

## Idle Realm Journey

Thêm section sau vào `countdown.ini`:

```ini
[journey_supplies]
account1_idle_realm_journey=0
account2_idle_realm_journey=0
account3_idle_realm_journey=0
account4_idle_realm_journey=0
account5_idle_realm_journey=0
account6_idle_realm_journey=0
```

- Mỗi account bật/tắt Idle Realm Journey độc lập.
- `1`: xử lý Realm Journey khi nhận diện được icon, hoặc sau khi nhận Journey Supplies. Script chờ `10` giây, thực hiện chuỗi xác nhận rồi Back về Town.
- `0`, thiếu key hoặc giá trị không hợp lệ: bỏ qua Realm Journey, bất kể số lượt tích lũy. Journey Supplies vẫn được nhận.

## Reset Auto Join Rally

Thêm flag sau vào `countdown.ini` trên máy Windows:

```ini
[auto_join_rally]
reset_enabled=1
```

- `reset_enabled=1`: chạy block reset Auto Join Rally trong full logic bình thường.
- `reset_enabled=0` hoặc giá trị không hợp lệ: bỏ qua block reset.
- Khi một vòng lặp bắt đầu trong force rally mode, block reset luôn bị bỏ qua, kể cả khi `reset_enabled=1`.

## Auto collect resources

Chỉ định loại tài nguyên của điểm Alliance trong `countdown.ini`:

```ini
[resource_gathering]
; 0=not specified, 1=bread, 2=wood, 3=stone, 4=iron
alliance_resource_type=4
; 0=legacy, 1=shifted layout, 2=rightmost layout
account1_is_new_formation=2
account2_is_new_formation=1
account3_is_new_formation=1
account4_is_new_formation=2
account5_is_new_formation=2
account6_is_new_formation=2
; 0=false, 1=true
enable_collect_all_resources=1
; 0=false, 1=true
force_collect_resource_enable=0
```

- `enable_collect_all_resources=1`: mỗi account thử thu thập lần lượt bread, wood, stone và iron trong mỗi full flow (mặc định).
- `enable_collect_all_resources=0`: chỉ thu thập điểm Alliance ứng với `alliance_resource_type`; nếu loại Alliance đang là `0` thì bỏ qua gathering. Lượt resource ngẫu nhiên bằng rally heroes cũng không chạy trong chế độ này.
- Nếu config cũ chưa có `enable_collect_all_resources`, script tự ghi giá trị `1` để giữ hành vi hiện tại.
- Nếu `alliance_resource_type` trùng loại đang xử lý, script ưu tiên điểm Alliance thay cho điểm tài nguyên mặc định.
- Với điểm Alliance, ngay sau click tìm điểm `(278 + shift,985)` và đợi bốn giây, R4 soi `(283 + shift,1008)`, non-R4 soi `(380 + shift,962)`. Khi kết quả cho phép, script mới click `(345 + shift,945)` rồi mở đội; nếu không thì back hai lần. R4 được phép khi màu khác `15726077`, còn non-R4 được phép khi màu bằng `15726077`.
- Giá trị ngoài khoảng `0–4` được xem như `0`.
- Reset chu kỳ lúc `09:00` tự tăng `alliance_resource_type` theo vòng `1 → 2 → 3 → 4 → 1`. Giá trị `0` hoặc không hợp lệ sẽ bắt đầu lại từ `1` (Bread).
- Trước khi bắt đầu gathering, script đồng bộ lại chu kỳ ngày để một full flow kéo qua `09:00` không dùng cấu hình Alliance hoặc quota rally của chu kỳ cũ.
- `force_collect_resource_enable=1`: từ 02:00 theo giờ máy Windows, khi không ở Force Rally mode và account đã hoàn thành khung Intel hiện tại (nếu bật) và hết quota Terror Rally trong ngày, dùng group hero rally để thu thập thêm một loại tài nguyên ngẫu nhiên tại điểm resource mặc định. Lượt bổ sung này không bao giờ dùng điểm Alliance, kể cả khi loại ngẫu nhiên trùng `alliance_resource_type`. Ba ô hero vẫn phải vượt qua bước kiểm tra màu trước khi dispatch. Nếu Intel đang bật và account chưa hoàn tất khung Intel hiện tại, giữ group hero rally cho Intel và bỏ riêng lượt thu thập bổ sung; các group thu thập thông thường vẫn chạy.
- Khi Force Rally mode đang bật, mỗi account luôn chỉ dispatch bốn group resource chính; group rally được giữ lại cho đến khi thoát force mode.
- `force_collect_resource_enable=0`: tắt lượt thu thập bổ sung này (mặc định).
- `accountN_is_new_formation=0`: dùng trực tiếp các preset cũ tại X=`45/105/165/225` cho Bread/Wood/Stone/Iron.
- `accountN_is_new_formation=1`: sau khi mở màn hình chọn đội, kéo hàng preset từ `(400 + shift,130)` về `(100 + shift,130)` hai lần rồi chọn Bread/Wood/Stone/Iron tại X=`205/265/325/385`.
- `accountN_is_new_formation=2`: kéo hàng preset hai lần như loại `1`, rồi chọn Bread/Wood/Stone/Iron tại X=`265/325/385/440`, Y=`130`.
- Nếu key đội hình bị thiếu hoặc không phải `1` hay `2`, script dùng đội hình cũ. Đội hero Rally bổ sung vẫn chọn `(400 + shift,130)` và không kéo ở cả ba loại đội hình. Khi cập nhật config Windows theo bố cục mới, đặt account 1, 4, 5, 6 thành `2` và giữ giá trị thực tế của account 2, 3.

## Quota Terror Rally thường

Khi bắt đầu chu kỳ mới lúc `09:00` theo giờ máy Windows, script đặt
`[rally] account1_remaining` đến `account6_remaining` thành `10`. Nếu nạp lại
script giữa chu kỳ, số dư hiện tại vẫn được giữ đến lần reset kế tiếp.
Giữ file `countdown.ini` đang dùng khi cập nhật `automation.cms`.

Khi quota Terror thường về `0`, account vẫn vào Search và mở Reward Details
qua `(425 + shift, 267)` để đối chiếu số Special Rewards thực tế. Scanner đọc số
trong popup EN/JA và dùng màu số (đỏ hoặc trắng) làm fallback. Số `0` hoặc màu đỏ
đánh dấu `[rally] accountN_quota_confirmed=1` cho ngày hiện tại. Số dương được
lưu vào `accountN_remaining`; nếu OCR không đọc được nhưng chữ trắng, hoặc cả số
và màu đều không đọc được trong popup đã xác minh, dùng tạm `1` và tiếp tục Rally.
Trường hợp cả số và màu không đọc được gửi Discord kèm ảnh. Chỉ kết quả xác nhận
hết lượt mới đặt cờ thành `1`; mọi lần Rally dương vẫn giữ cờ `0` và kiểm tra lại
khi quota về `0`. Config chưa có key được khởi tạo `0` cho cả sáu account; reset
09:00 đặt lại tất cả về `0`. Đội Rally bổ sung dành cho gathering chỉ được dùng
sau khi xác nhận hết quota thực tế.

Giữ `rally_reward_scan.py`, `rally_reward_scan_hidden.vbs`, `rally_reward_templates/`,
`recognition_evidence.py`, `discord_status.py` và `automation.cms` cùng phiên bản.
Tesseract `eng` hỗ trợ OCR chữ số cả hai ngôn ngữ; nếu không có thì dùng màu.
Log theo ngày chứa `RALLY_QUOTA_INIT`, `RALLY_QUOTA_RESET`, `RALLY_QUOTA_CONFIRM`,
`RALLY_QUOTA_UNVERIFIED`, `RALLY_FINAL_CLICK` và `RALLY_DISPATCH` (lượt bấm dispatch, trước/sau, chu kỳ, nguồn số). Các ảnh crop
Reward Details theo request được giữ trong `recognition_evidence/` tối đa 48 giờ để đối chiếu.
Lượt dispatch là số lần script gửi đội; số Special Rewards trong game phản ánh
trận thắng và có thể giảm sau khi Rally kết thúc.

## Khung giờ cấm rally

Cấu hình giờ bắt đầu và kết thúc trong section `[rally]` của `countdown.ini`:

```ini
[rally]
blackout_start_hour=20
blackout_start_minute=30
blackout_end_hour=23
blackout_end_minute=15
```

- Mốc bắt đầu được tính inclusive và mốc kết thúc exclusive. Ví dụ trên cấm từ `20:30` đến trước `23:15`.
- Giờ phải nằm trong `0–23`, phút phải nằm trong `0–59`; hỗ trợ số có zero đầu như `05`.
- Hỗ trợ khung qua nửa đêm, ví dụ `23:30` → `06:15`, và khung trong cùng một giờ như `20:15` → `20:45`.
- Nếu thiếu key phút, script dùng phút `0` để giữ tương thích config cũ. Nếu key giờ thiếu, giá trị không đọc được, ngoài phạm vi hoặc hai mốc trùng nhau, script giữ mặc định `20:00` → `23:00`.
- Cấu hình áp dụng cho Elite Rebel, Terror Rally thường và Force Terror Rally. Script đọc lại cấu hình ở mỗi lần kiểm tra, kể cả ngay trước lần click dispatch cuối cùng.

## Force Terror Rally

Thêm các giá trị sau vào `countdown.ini` trên máy Windows:

```ini
[force_terror_rally]
account1_countdown=0
account2_countdown=0
account3_countdown=0
account4_countdown=0
account5_countdown=0
account6_countdown=0
```

- Giá trị `> 0`: số lần force Terror Rally còn lại của account tương ứng.
- Giá trị `0` hoặc `< 0`: tắt force và chạy logic bình thường.
- Mỗi lần force rally thực sự chạy, script giảm `force_terror_rally` countdown của account đó đi `1`.
- Cùng lúc, `accountN_remaining` trong section `[rally]` cũng giảm `1` nếu còn lớn hơn `0`; giá trị này không bị giảm xuống số âm.
- Mỗi lượt Rally theo lịch đi lần lượt các account đang bật, còn nhiệm vụ và đủ điều kiện. Mỗi account chỉ chạy tối đa một lần Rebel, Force Terror hoặc Terror trong lượt đó.
- Ưu tiên Rebel trước. Account vẫn còn force countdown sẽ dùng Force Terror khi không còn Rebel cần chạy và không bị giữ preset cho Intel. Khi force countdown về `0`, account có thể dùng quota Rally thường trong lượt Rally sau.
- Trong Force Rally mode, Elite Rebel còn quota của các account đủ điều kiện được ưu tiên trước force Terror Rally. Elite đang chờ Intel của account khác không chặn Terror của account đã hoàn thành Intel.
- Khung giờ cấm rally trong `[rally]` áp dụng cả khi force đang bật. Trong thời gian này script không chạy Elite Rebel, Force Terror hay rally thường và không giảm các bộ đếm rally.

Ví dụ với `[rally] account1_remaining=10`:

- `account1_countdown=10`: sau 10 lượt force thành công theo lịch, cả hai bộ đếm về `0`.
- `account1_countdown=6`: hết countdown sau 6 lượt force thành công và còn 4 lượt rally thường.
- `account1_countdown=15`: quota Rally thường về `0` sau 10 lượt force thành công. Countdown Force về `0` sau 15 lượt force thành công.

Trạng thái hoàn thành Elite Rebel được lưu riêng cho sáu account:

```ini
[elite_rebel]
account1_is_done=0
account2_is_done=0
account3_is_done=0
account4_is_done=0
account5_is_done=0
account6_is_done=0
```

Khi `accountN_remaining` chạm `0` lần đầu, `accountN_is_done` tương ứng chuyển thành `1`. Từ đó script giữ cả remaining chính và daily remaining ở `0`, không tự reset lại ở ngày sau.

Trong flow Rally thường, ưu tiên Elite được quyết định riêng cho từng account:

- Account còn cả `remaining` và `daily_remaining` sẽ thử Elite Rebel trước.
- Elite dispatch thành công thì account đó không chạy thêm Terror trong cùng vòng.
- Account đã hết daily Elite quota, hoặc Elite bị skip hợp lệ vì không còn march slot/hero group, được fallback sang Terror ngay trong cùng vòng nếu `[rally] accountN_remaining > 0`.
- Blackout hoặc lỗi Town/recovery nghiêm trọng không fallback sang Terror. Lỗi của một account không chặn các account tiếp theo.
- Elite success chỉ giảm quota `[elite_rebel]`. Chỉ Terror dispatch thành công mới giảm `[rally] accountN_remaining`.

Checklist Discord giữ dòng `Rally` tổng hợp và bổ sung hai dòng `Elite Rebel Rally`/`Terror Rally`, giúp phân biệt Elite đã dispatch với Terror đã dispatch và giảm quota. Không cần migrate state Discord; state cũ tự nhận hai task mới ở lần đọc tiếp theo.

Log `automation.cms` ghi `account`, `shift` và Elite outcome (`0` hết quota, `1` dispatch thành công, `2` skip hợp lệ có thể fallback, `3` blackout, `4` lỗi Town/recovery). Các dòng này dùng để khoanh nguyên nhân một account lặp `rally:error` mà không biến lỗi thành success hoặc skip giả.

## Pan Master skill

Script lưu một lượt dùng riêng cho từng account:

```ini
[pan_master_skill]
account1_remaining=1
account2_remaining=1
account3_remaining=1
account4_remaining=1
account5_remaining=1
account6_remaining=1
```

- Giá trị `1` cho phép account đó chạy một lần trong khung `02:00` đến `08:59`; giá trị `0` nghĩa là lượt hôm đó đã dùng.
- Sau khi chuỗi thao tác hoàn tất, script chuyển `remaining` của account tương ứng về `0`.
- Reset ngày lúc `09:00` đưa cả sáu giá trị về `1`, chuẩn bị sẵn cho khung `02:00` đến `08:59` của chu kỳ kế tiếp.
- Script lưu `cycle_start_time` cho chu kỳ `09:00–08:59`, nên vẫn reset đúng khi bị tắt qua thời điểm 09:00 rồi khởi động lại trước 09:00 ngày hôm sau.
- Trước rally thường, Elite Rebel và force Terror Rally, script kiểm tra Gourmet Feast theo điều kiện thể lực/giờ, sau đó tới Pan Master Skill.
- Sau các action trên, script kiểm tra lại khung cấm rally đã cấu hình; nếu đã bước vào khung cấm thì rally không chạy và bộ đếm không giảm.

## Daily task automation

Daily dùng `daily_scan.py`, `daily_scan_hidden.vbs` và thư mục template đi kèm.
Macro dùng lại nút mở Arrow và chọn tab Daily ở tọa độ cố định của luồng
cũ. Checkbox Hide after mission completion được kiểm tra bằng màu
`10021174` tại `(327+shift,690)` và chỉ bật một lần bằng tọa độ cũ
`(326+shift,686)` nếu cần. Scanner đối chiếu lại điểm cố định này, nhận diện
icon và nút thao tác của từng hàng bằng ảnh mẫu EN/JA. Tọa độ checkbox do
scanner phát hiện không điều khiển thao tác.

Mỗi lượt xử lý đầy đủ gồm hai ảnh danh sách:

1. Dùng vị trí đầu mặc định khi mở Daily, lưu các hàng còn hiện và xử lý từ dưới lên trên.
2. Cuộn xuống cuối, lưu danh sách mới và xử lý từ trên xuống dưới.

Sau mỗi action, mở lại cùng vị trí cuộn và dùng tọa độ đã lưu với kiểm tra
pixel tại icon/nút. Khi hàng dịch chuyển, dừng các tọa độ cũ trên trang đó.
Nếu scanner lỗi hoặc không nhận diện được hàng nào, đóng Arrow bằng nút cũ,
kiểm tra lại chấm đỏ rồi thử lại tối đa một lần. Nếu vẫn lỗi, đóng Arrow
và gửi cảnh báo Discord (kèm ảnh native khi scanner có bằng chứng).
Chỉ mở Arrow để xử lý Daily khi chấm thông báo đỏ tại `(24+shift,431)`
đang hiện. Nếu không có chấm đỏ thì bỏ qua Daily, kể cả bước chụp ảnh OpenCV.
Online Reward, Journey Supplies, Fountain of Life và Pet Adventure giữ
chuỗi thao tác claim hiện có sau khi đã xác định đúng hàng.
Forest of Life, Alliance Contribution, Arena và Watchtower Intel được bỏ qua
trong Daily. Alliance và Intel có luồng xử lý riêng.

### Gourmet Feast

Chỉ nhận trong giờ `08:00-08:59` và `20:00-20:59`, hoặc khi kiểm tra thể lực
ngay trước Rally/Intel cho thấy cần bổ sung. Vòng Daily thường không mở popup
thể lực. Nếu Rally/Intel đã nhận Gourmet Feast, kiểm tra lại thể lực trước khi
điều quân. Khi nhận diện được hàng Gourmet Feast có thể nhận, macro đóng Arrow,
xác nhận Home và nhận từ popup thể lực ở góc trên.
Các key `[gourmet_feast]` cũ có thể được giữ trong file INI; chúng không còn
điều khiển lịch nhận bữa ăn.

### Truegold Crucible và cảnh báo Daily

Thêm hoặc cập nhật trong `countdown.ini`:

```ini
[daily]
alert_start_hour=20

[truegold_crucible]
enabled=1
refine_clicks=7
```

- `enabled=1` cho phép Refine thường khi hàng Truegold Crucible còn xuất hiện.
  Cấu hình cũ `enabled=0` cần được sửa thành `1` nếu muốn bật lại.
- `refine_clicks` điều khiển số lần bấm Refine thường trong một lượt.
- OpenCV xác minh màn hình Truegold từ biểu tượng và bố cục. UI có Super Refine
  dùng nút thường phía trên tại khoảng `(280,640)`. UI cơ bản đã xác minh dùng
  nút thường phía dưới tại khoảng `(280,945)`. Tọa độ được cộng shift cửa sổ.
  Khi đã xác minh màn hình nhưng chưa phân biệt được bố cục, chỉ dùng vị trí
  phía trên; tuyệt đối không nhấn các nút Super Refine.
- Khi cả bảy lượt đã hết và checkbox được chọn, hàng Truegold tự biến mất khỏi
  Daily. Các quota Truegold cũ không còn điều khiển tính năng.
- Từ giờ cài đặt `alert_start_hour` đến `08:59` sáng hôm sau, Discord gửi
  cảnh báo nếu vẫn thấy Super Refinement Discount hoặc Ancient Trial. Mỗi
  account nhận tối đa một cảnh báo cho từng nhiệm vụ trong chu kỳ 09:00.
  Cảnh báo hoạt động độc lập với việc bật/tắt Refine thường.

Section `[alliance_daily]` cũ không còn được sử dụng và có thể xóa khỏi `countdown.ini`.

## Intel Mission automation

Intel is optional. When Intel is enabled for the current window, each account must complete that window before dispatching normal Terror, Elite Rebel or Force Terror rallies. A pending Intel window preserves that account’s rally quotas and preset. Other eligible accounts can continue, and disabled Intel windows do not delay rallies.

Install Python 3 (with the Windows Python launcher), then run
from the `Clickermann/scrips` directory:

```powershell
py -3 -m pip install -r intel_requirements.txt
```

Stop the running macro before updating its files. Keep the existing
`countdown.ini`, including account slots, rally quotas and other runtime state.
Keep the enabled accounts and slot mapping in its existing `[accounts]`
section as configured for the actual BlueStacks instances. When all six
accounts are enabled, use distinct explicit slots 1 through 6.

Add or update this section in `countdown.ini`:

```ini
[intel]
enabled=1
window1_enabled=1
window2_enabled=1
window3_enabled=1
crop_x=0
crop_y=32
crop_width=550
crop_height=978
debug_capture=0
account1_can_auto=1
account2_can_auto=1
account3_can_auto=0
account4_can_auto=1
account5_can_auto=1
account6_can_auto=1
```

The crop values above are starting estimates from the fixed game coordinates.
Before running, verify that the **physical** game viewport for account 1 is
exactly the specified rectangle, including the top and bottom of the game
content and excluding BlueStacks chrome. Its aspect ratio should be
approximately 816:1452. Account 2/5 uses the same rectangle shifted 600 pixels
right, and 3/6 uses 1200 pixels. Use Windows display scaling and BlueStacks
positions consistent with the existing macro. The crop must contain the game
viewport for correct icon coordinates. The fixed action coordinates still
require the original game layout.

For a non-clicking detector check, manually open the Intel map of account 1
and run the following with the actual slot number (example slot 4):

```powershell
py -3 intel_scan.py 123_1 1 4 0 1 0 32 550 978 scan none 0 0 --debug
Get-Content intel_scan_123_1.ini
```

Expect status `ok` or `uncertain`, with detected pin types and physical
screen coordinates. `error` means the capture or processing failed and
requires investigation. Read the `[diagnostics]` section for the virtual
desktop rectangle, capture size, requested physical crop rectangle and
completed count. The detector does not classify the map or other game screens.

With `--debug` or `debug_capture=1`, the helper saves a PNG of the **requested
game crop only**, named `intel_debug_<request_id>.png` next to its INI result.
Open the PNG to check whether the title bar, right toolbar or taskbar is
included, or whether the back arrow or energy bar is cut off. Measure the
game-content rectangle on the actual Windows desktop using physical pixel
coordinates, then put its left, top, width and height in the command and
the INI. A screenshot viewed or resized on another computer is not a
physical coordinate reference. Repeat the non-clicking scan until the
whole game content is visible and the icon coordinates match. Enable diagnostics
during testing, then set `debug_capture=0`. The helper retains up to 60 recent
debug crops for at most 24 hours; it never saves a full desktop image.

The helper runs hidden on demand via `intel_scan_hidden.vbs`; it
does not need a server or a Discord bot restart.

Load the updated `automation.cms` in Clickermann and start it from the script
directory. The scheduler repeats the following separate passes in Windows local time.
Daily includes City Battle and Claim VIP Point before the two-pass Daily list scan.
The full script includes Wavebound, Bank, recruitment, training, Alliance,
Conquest, gathering and the other normal tasks, excluding Daily and Rally.

| Time | Repeating sequence |
| --- | --- |
| 09:00-10:59 | Daily ×5, Intel, Rally, Full |
| 11:00-16:59 | Intel, Daily, Full, Rally |
| 17:00-17:59 | Intel, Rally, Daily, Full, Intel, Rally |
| 18:00-02:59 | Merchant, Intel, Rally, Daily, Full, Intel, Rally |
| 03:00-08:59 | Intel, Rally, Daily, Intel, Rally, Merchant, Full |

After each Daily pass, the script refreshes Alliance Mobilization if both
Mobilization flags are enabled. Rally gives eligible Rebel priority and visits
each account at most once, including Force Terror when configured. Intel,
Rally and Merchant skip accounts whose quota or completion marker is done;
Merchant also requires its configured window. Blackout and account flags
continue to apply. At a time-band or enabled-account change, the next pass
starts the new schedule. No in-flight pass is interrupted.

One Discord checklist covers the Daily, Rally and full-script phases of a
schedule cycle. Intel, Merchant and Mobilization have separate error alerts.
The persisted `script.run_count` increments only after a full-script pass.
The scheduler rereads configuration and current eligibility before each pass.
When every account is OFF, the macro polls once per second without starting a
new checklist. Check the macro log for phase, skip and resource progress events.

Each verified Town capture reads the VIP notification at `(554+shift,88)`.
The priority Town pass uses the same frame as City Battle, or its fresh
post-action frame. When the indicator is red, it clicks `(515+shift,95)`
once, `(490+shift,255)` twice and `(460+shift,685)` twice, then returns to
Town. Each click requires the same selected account and slot. Each priority
pass can retry the claim if the red dot is still visible, regardless of any
existing `[vip_points]` markers in the runtime INI.

OpenCV detects the three mission icon types and completed badges. After
selecting a mission, Clickermann clicks the estimated overlap of the one-
and two-reward-row buttons (Y=750 for all three mission types) and checks
the two Intel Map pixels. If it is still on the map, it reopens the same
pin and tries the upper position (Y=726) once. If still on the map, the mission stays
pending, the cached queue is discarded, and the macro clicks Back then
Town once each. If Town is not confirmed, the account is blocked for this
loop. With `debug_capture=1`, `intel_confirm_latest.ini` records the latest
confirmation positions, map-check results and raw pixel colors for each
account. A value of -1 means that click or pixel read was not attempted.
The same setting saves two game-crop BMPs per account,
`intel_confirm_accountN_before.bmp` and `intel_confirm_accountN_after.bmp`,
from immediately before the default click and the capture used to assess
it. Files are overwritten for each new attempt. If the default click is
not attempted before the window closes, the after image can be from an
earlier attempt. The existing stamina,
hero-pixel and between-mission color checks are retained.

Windows local time determines the windows: 09:00–16:59, 17:00–00:59 and
01:00–08:59. Each `windowN_enabled` accepts 0 or 1. Completion is persisted
as `accountN_windowM_done_cycle` after a successful empty scan of the
requested game crop, the existing two-pixel Intel Map check on both the scan
snapshot and live screen, and normal exit verified in Town. The snapshot
colors are recorded only for fresh successful empty scans, without another
Python capture. An empty map
is exited with one Back to world, then the world/Town switch. If verification fails,
the existing recovery runs and the window remains pending. These markers use the
09:00 daily cycle, survive restarts and do not reset at midnight. Do not
initialize or clear them during an ordinary update. Low stamina, unavailable
heroes, unknown pins and failed captures leave the window eligible to retry. When the
stamina pixel is not confirmed, Intel checks Town after closing the popup and
uses the ordinary Town recovery only if required. The per-account
`intel_pending` entry in `town_view_latest.ini` records the last pending reason
and relevant native pixel/context values. It records `reason=completed` after
verifying the persisted done marker. When debug capture is enabled, an Intel
mission failure can save the existing failed frame to `intel_failure_accountN.bmp`
for that account, without another screen capture. The existing smart recovery is only
used after the normal recovery fails.

Each Intel special loop repeats passes of accounts 1–3 together, then 4–6
together, so each batch has at most one account per physical window. Each eligible account
verifies a fresh Town frame after the stamina check. If that check fails, it
waits 1.5 seconds and checks again, then performs ordinary Town recovery when
necessary. A successful retry or recovery continues the same visit. It
switches to World and waits six seconds before opening Intel. If Town is still visible, it stops
and retries on the next Intel visit. It checks the Intel map before performing
two Claim All clicks separated by three seconds. Accounts with a failed Town check or low stamina are
skipped. Once the eligible maps are open, a single helper invocation takes
one desktop snapshot for the accounts that need a fresh scan and crops
those windows independently. Cached queues can reuse their candidate list,
but each candidate must pass a fresh target verification.
Each pass processes each opened account in order without reopening
its initial Intel map or claiming again. An individual crop or response error leaves the corresponding account
pending, while the other opened accounts continue. A failed shared desktop
capture returns the prepared accounts in that group to Town; a later group
may still proceed. A window expiry, disable, or changed account-slot mapping
returns prepared accounts to Town and skips unopened accounts until the next loop.
For six accounts needing new lists, the initial batch phase uses at most two
desktop captures and helper invocations instead of six. Each cached target
uses one Clickermann `GETSCREEN` and at most eight `PXL` checks before each
mission click. OpenCV runs again only when a fresh mission list is needed. Green check badges
identify completed, unclaimed missions and are excluded from the actionable
list even when still visible. Orange crown markers are also excluded.
The result reports `completed_count` separately. In overlapping groups, a
nearby pin may hide the completion badge. The detector accepts the foreground
pin only when its upper-right colored and dark rim remains visible. Covered
or ambiguous badges still keep the scan uncertain.

Each scan result supplies a prioritized list for one logical account and window.
Process all swords and tents from that list, then attempt at most one monster.
For the next cached mission, open Intel directly from World and verify the
eight saved native pixels against a fresh Clickermann capture before
clicking. On a genuine pixel mismatch on the Intel map, wait one second and verify the
same signature again. If it still changed on a verified Intel map, verify just
that target once using the current account's fresh Intel crop. The response
must match the original mission kind and identify a target within 10 pixels.
Recheck its fresh eight-pixel signature and the map before clicking. A failed
verification may use the existing one fresh batch scan per account in the same
special loop, provided it has returned directly to verified Town. Later
mismatches stay pending until the next scheduled Intel loop. Invalid metadata, unread pixels and unconfirmed maps
cannot authorize this retry. A missing monster hero gets one fresh pixel check
after one second, without selecting the preset again.
This check also applies to first missions and confirmation retries. After
reopening between missions, check the green
pixel at (109,999) plus shift, or the white pixel at (325,992) plus shift.
If neither matches, discard the cache, stop the current visit and recover
Town. Do not claim or return to Town between successful missions. Each mission
gets an eight-pixel check and a map-color check before confirmation. Sword
actions wait six seconds with `can_auto=1`, otherwise 30 seconds.
Return to Town after the list ends, a monster attempt or an interrupted action.
Retain the scan file and next index separately for each enabled logical
account while the macro runs. Each visit claims twice and resumes remaining
coordinates for the same slot, crop and window. Missing heroes leave that
monster at the same index. A failed action or Town exit invalidates the
cache. Once the list is exhausted after progress, the next pass of the same special
loop scans again to discover formerly covered pins and verify an empty map.
An account with an error, low stamina, missing heroes or no new actionable
mission stops for that special loop, without a completion marker. Other
accounts continue, each with at most one monster attempt per pass. Pins
already dispatched during the same special loop are skipped if the kind matches
and both coordinates are within six pixels of the dispatched target. For a
freshly verified target that moves, retain both the original and the confirmed
coordinate after a successful mission. This avoids
repeating an outstanding march when its pin remains visible in the same location. A repeat-only board remains pending for the next
scheduled Intel loop. Restarting the macro takes fresh scans. Use Clickermann
Stop, then Play, whenever manually intervening. The application Pause/Play
resumes the suspended instruction; Stop/Play initializes the script again
and discards in-memory queues while retaining the daily INI state. No Intel
action changes Terror or Elite quota. If Town recovery fails, the existing
per-account block prevents later actions during that loop. Failed accounts
remain pending and their configured taskbar slot is selected again on the
next eligible Intel visit. Healthy accounts still receive a fresh Town and
stamina check on each eligible Intel visit without unnecessary taskbar selection.

Set `enabled=1` in `[intel]` to enable the scheduled Intel visits. Regular and
forced rallies still reserve an account’s preset while its enabled Intel window
is pending. Set `enabled=0` to disable Intel while the normal automation continues.
Stop and reload the macro when installing a new version. The INI flags are
read at the start of each loop.

## Nomadic Merchant (放浪商人)

The optional Merchant pass has scheduled slots from 18:00 through 08:59 the
following morning, in Windows local time.
Set `start_hour` (0 to 23) and `start_minute` (0 to 59) in `[nomadic_merchant]`.
An omitted hour defaults to 18 and an omitted minute to 0. An invalid value
resets the effective start to 18:00. The configured window can narrow the
scheduled hours. Use `start_hour=18` and `start_minute=0` for the full
18:00 through 08:59 schedule. The macro rechecks the window before opening
shops, scanning and transacting. At the daily
reset or a change to the effective start, open shops return to Town and incomplete
accounts stay pending for the next permitted pass. It processes
logical accounts in two groups (1–3 and 4–6), using one desktop capture and one
hidden Python process per scan of the open windows. It purchases every
eligible card from that snapshot once per account before scanning the group
again. A refill in a purchased slot is only considered after the next scan.
Each purchase uses the approved snapshot and checks three native colors for
the shop header and the card. This assumes only the purchased slot changes.
A sampled color mismatch stops the remaining purchases for that account until
the next group scan; siblings continue. A modal that does not close triggers
Town recovery and reopening if possible. Each account can refresh or complete
independently when its own board has no eligible purchases or unresolved offers.
Free refresh checks the shop and refresh controls; paid refresh and daily completion
also check the small scanned price region rather than the entire board.
Responses first observed after the batch deadline
are ignored. Each planned purchase adds up to ten seconds to the group snapshot
execution budget, so later accounts can finish their approved lists; stale
card evidence, clock changes or account/config changes still stop purchases.
If the purchase budget expires with the same shop still open, the remaining
list is discarded and the account can continue from one fresh batch scan.
Known eligible gem offers follow the original two confirmation clicks with waits, even when balance OCR is uncertain. Account, slot, cycle and snapshot expiry checks remain in effect. A probe for unresolved currency uses a fresh popup scan before any gem confirmation.
City Battle, Online Reward, VIP, Rally, Training and gathering retain their
normal-loop order and settings; Intel remains a separate scheduled visit.

Stop the macro and add this block to the existing `countdown.ini`. Keep the
rest of the file and existing account slots. The feature ships disabled.
The example uses the current Windows game crop and price limits.

```ini
[nomadic_merchant]
; Enable shopping for the accounts enabled in [accounts].
enabled=0
start_hour=13
start_minute=0
; Inclusive diamond price limits for non-healing speedups per logical account.
account1_speedup_max=600
account2_speedup_max=100
account3_speedup_max=100
account4_speedup_max=100
account5_speedup_max=100
account6_speedup_max=100
; Independent Hero XP gem price limit. If absent, inherits that account's speedup limit.
account1_hero_xp_max=600
account2_hero_xp_max=100
account3_hero_xp_max=100
account4_hero_xp_max=100
account5_hero_xp_max=100
account6_hero_xp_max=100
; Inclusive paid refresh limit. At 499, a 500-diamond refresh is not bought.
refresh_max=499
; Physical game content, base slot. The other shifts add 600/1200 to x.
crop_x=0
crop_y=32
crop_width=550
crop_height=978
; Optional, overwrite one game crop per account for local diagnostics.
debug_capture=0
; accountN_done_cycle is written automatically after verified daily completion.
```

Use `enabled=1` to run the daily Merchant pass for the accounts enabled in
`[accounts]`. The daily marker follows the existing local
Windows 09:00 cycle, including restart. The configured Windows time zone should
match JST. Missing price caps use the shown defaults. Invalid numeric values
hold the affected account or the merchant pass. Never paste the example over
the current runtime file.

Use the existing Python requirements for the capture and detector.

```powershell
py -3 -m pip install -r intel_requirements.txt
```

Update `automation.cms`, `merchant_scan.py`, `merchant_scan_hidden.vbs` and the
whole `merchant_templates` directory. The helper reuses `intel_scan.py` for the
physical desktop capture and atomic INI output. No new Python dependencies are
required. No bot changes are involved.

Purchasing rules

- Random Teleporter (yellow question mark on land) is excluded for every currency.
  A possible Random Teleporter that cannot be confirmed stays pending.
- Other available offers paid with bread, wood, stone or iron are eligible regardless
  of item or discount, including resource-paid healing speedups, provided
  the currency is recognized and its balance is not definitely insufficient.
  An unreadable resource price still permits an attempt; the remaining budget
  of that currency becomes unknown until the next scan.
- Diamond offers require a recognized item and an exact positive integer
  price. General, training, construction, research and learning speedups are
  eligible up to `accountN_speedup_max`. Healing speedups are excluded. Hero XP
  is eligible up to its separate `accountN_hero_xp_max`; if the key is absent,
  Hero XP inherits the current speedup limit for that account. VIP XP and
  verified teleport items other than Random Teleporter are exempt from both limits. Skill books, VIP activation time, other items and resource
  commodities paid with diamonds are skipped if recognized.
- Price bands are recognized separately from the item glyph and quantity.
  Each scan reads the diamond balance and all four resource balances together
  with the card prices. Compact K, M and B values with decimals are interpreted
  conservatively: prices reserve the upper possible amount and balances use
  the lower possible amount, within one displayed unit. Plain integers and
  comma-separated integers use the exact amount. Every approved purchase
  reserves its cost in that currency before considering the next card, without
  counting the purchased item's proceeds. An unreadable gem price keeps a potentially eligible offer pending. A recognized
  excluded gem item is skipped regardless of its price. Healing speedups are
  excluded for gems regardless of duration, and other speedups retain their cap. An unreadable or overlapping balance permits an attempt at the
  recognized price; only a definite shortage skips it as unaffordable. With
  an uncertain balance for a known eligible gem offer, the macro uses the
  usual two clicks at `(288+shift,666)`, with no extra popup detector. After
  two actual attempted slots are still unchanged on a fresh scan, temporarily
  hold that currency for the visit. Other currencies continue. Changed slots
  or a newly sufficient balance release the failure count. A held currency
  with possible purchases prevents refresh and completion. Only a complete, reliable
  board with no affordable eligible offers can refresh or complete the day.
  A clipped or unexplained card blocks that decision.
- If only unresolved currencies remain after all verified purchases in the
  group, take another full group scan before acting. If a currency still
  cannot be read, the macro may click one available non-Random cell and
  capture its screen. Another unresolved cell can be probed after a fresh scan
  confirms that the previously attempted tile changed. A returned shop is scanned again;
  a recognized Buy popup must show one item, a verified allowed gem item
  and its exact price. The ordinary gem cap and definite-shortage rules
  still apply. Unknown or incompatible popups leave the account pending.
  The supported popup evidence is the provided English Buy form; unsupported
  forms are held. The rare probe uses additional native price/quantity
  samples, not a capture between normal purchases.
- When an individual account has no approved purchases or unresolved offers, a verified free refresh
  or a confirmed paid refresh at or below the limit is attempted when the
  corresponding diamond balance is sufficient. Free refresh needs no diamonds.
  A refresh price that cannot be read on a complete board gets one fresh
  group scan. If it is still unread, the existing error webhook receives
  `unknown_refresh` for that account and the account exits pending. A paid
  price within the limit with unknown or overlapping diamond funds gets one fresh
  group scan and a recognition warning if still unresolved. A verified paid
  price beyond the limit or definitely beyond available funds permits daily
  completion after direct Back and verified Town view. The free indicator uses native color `PXL(536+shift,215)=2039551`
  together with the independently scanned refresh button. If they disagree,
  the account stays pending. Other accounts may purchase or refresh from the same snapshot.
- A complete shop with unread card data stays open for one more fresh group scan.
  If the card is still unresolved, the account exits pending and the existing
  `DISCORD_ERROR_WEBHOOK_URL` receives its account, slot, row, column and unread
  data. This warning is independent of the regular checklist and is deduplicated
  for the same cell signature and daily cycle. Capture errors and definite
  shortages do not trigger the unread-card warning.
- Shopping continues while the account has eligible offers or permitted refreshes.
  Unchanged refresh evidence stops that account, including small rendering shifts.
  Unchanged attempted offers use the bounded per-currency retry above. Newly confirmed funds allow one additional
  attempt series until the affected offer changes. Each unread category gets one fresh retry
  until the account attempts a purchase or refresh, even if unread card and
  refresh results alternate. UI, timeout, date, configuration and account mapping
  failures also keep the marker pending. Other accounts can continue. The next
  loop rechecks pending accounts and reselects failed windows.

### Recognition error screenshots

Merchant, Town recovery and Intel can attach the exact game crop used by the
OpenCV helper to the existing Discord error webhook. The standalone Training
scanner also retains its evidence support for manual diagnostics. The normal
checklist does not need to be enabled. No extra desktop capture is made. The
helper writes a lossless PNG only for a recognition failure or a candidate
that may later reach the existing retry limit. All control responses for a
batch are published before encoding an error crop. The asynchronous Discord
worker waits up to two seconds for the correlated image and sends the text
warning if that image is unavailable. A popup failure uses its own captured
frame, not the preceding merchant board.

The error artifacts are kept under `recognition_evidence/` with up to 48
images per helper and a 24-hour retention limit, cleaned on subsequent error
writes. Each image is associated with its request, account, slot, crop and
SHA256. Successful scans, verified empty Intel maps, reconnect screens,
and confirmed insufficient funds do not create recognition error alerts.
Normal Training checks the red indicators without launching an OpenCV helper
or producing timer recognition alerts.
The existing Merchant retry and price-cap policies remain in force. Update
`recognition_evidence.py` together with the four scan helpers, `automation.cms`
and `discord_status.py`. The existing `DISCORD_ERROR_WEBHOOK_URL` is reused;
no new dependencies or runtime configuration are needed.

The template atlas is based on the supplied EN/JA desktop/mobile screenshots,
including free, 50, 100, 200 and 500 refreshes, and the user-provided VIP/teleporter
inventory art. The [item catalog](https://ks-toolkit.com/data/items/) provides
reference glyphs for additional categories, including Hero XP and speedups.
The [official teleporter guide](https://centurygames.helpshift.com/hc/ja/140-kingshot/faq/9015-what-are-the-teleporters-available-in-the-game-what-is-the-difference-between-them-and-how-to-obtain-them/)
confirms Random and Advanced Teleporter availability from the merchant.
The supplied merchant images verify the `Left: 1` and `残り: 1` states, including
the clipped selected tab in both languages on the actual 550×978 Windows capture.
The Japanese Windows label and price samples use the same physical crop as
the English Windows samples. Other
remaining displays, sold-out visuals, unusual prices and ref-only items need
actual Windows evidence and are held when uncertain. From Town, the merchant
entry clicks `(330+shift,1000)`, waits two seconds, then clicks
`(80+shift,1010)` directly and waits two seconds. The diamond purchase and
paid refresh confirmation coordinates follow the user's instructions. Confirmation screens and click effects have only been modeled in
local tests, so supervise the first actual Windows run. If an account stalls,
`debug_capture=1` retains its latest cropped `merchant_debug_accountN.png`
and correlated `merchant_scan_*.ini` responses for diagnosis. The `[view]`
section records header and tab match scores, color differences and matched
template names, including on rejected views. The `[balance_*]` sections and
individual card sections record the row, column, unread data, recognized amounts, conservative budget,
price, and affordability decisions; the result detail states why a refresh is
held. Clickermann also writes `merchant_runtime_latest.ini` with bounded latest
entries for each account, including response correlation, eligibility and budget
checks, the first failed pixel or region guard, refresh price-region sample count
and elapsed time, and the Town exit. Each entry
includes its request ID; compare only entries for the relevant request. A stale
card stops the remaining purchases for that account and allows one fresh batch
scan before leaving the account pending if the guard still fails.
On a shop or menu error, Merchant
checks Town first; if the shop or menu remains open, uses one Back and verifies
Town. If this fails, the macro tries the classified smart recovery. The account
remains pending if Town cannot be confirmed or if completion required a direct Back.
The last verified shop header is retained for the same account/slot so a white
bottom tab cannot be mistaken for Town during that retry. The generic bottom-button Town recovery is not
used by Merchant. Up to 240 recent response files are retained for a maximum of
24 hours.

## Alliance Mobilization (同盟総動員)

The event supports optional personal-only mission automation. The two exclusive
cards are visited before Intel, Rally, Training and resource gathering so those
actions can contribute toward an accepted mission. Shared-board policy and
geometry tools remain read-only. Shared refresh, cooldown, R4 confirmation and
cost still require live verification. Both personal automation and alliance
reset policy are disabled by default.

The [Toolkit mission catalog](https://ks-toolkit.com/data/events/alliance-mobilization/)
(checked 2026-12-19 JST) provided 58 objective/quantity combinations with base,
120% and 200% points. The [WIN guide](https://kingshotwin.com/events/alliance-mobilization/)
describes shared-board refresh by officers and the [Kingshot Wiki](https://kingshot.wiki/events/alliance-mobilization)
describes separate exclusive mission bonuses. These are community references.
Actual shared-board availability and refresh terms need in-game confirmation.
Specific acceleration missions use item acceleration (construction, training or
research, excluding gem acceleration); hero-shard objectives exclude general
shards. The local display labels are descriptive translations.

**Temporary live-test branch:** the macro entry point runs personal Mobilization
only. The regular scheduler and all other missions are paused on this branch.
Enable Mobilization in the INI to start testing; turn `enabled` off to idle.
The normal entry point must be restored before merging this branch.

### Configure the two independent keep-lists

Use the same absolute alliance file as the bot's `MOBILIZATION_ALLIANCE_POLICY_PATH`,
and the same Discord guild ID. Create a separate personal file by hand. Use
paths outside the checkout or under the ignored `Clickermann/scrips/policy` directory.
For example, add the following to the existing `countdown.ini` when ready.
The shipped example is disabled, and the actual runtime file is not replaced.

```ini
[mobilization]
enabled=0
personal_auto_enabled=0
event_tab_slot=2
alliance_reset_enabled=0
guild_id=<same Discord server ID>
alliance_policy_path=C:/Clickermann/policy/alliance.json
personal_policy_path=C:/Clickermann/policy/personal.json
account1_has_master_skill=1
account2_has_master_skill=1
account3_has_master_skill=0
account4_has_master_skill=1
account5_has_master_skill=1
account6_has_master_skill=1
```

`enabled=1` permits policy evaluation for enabled logical accounts. Set
`personal_auto_enabled=1` as well to enable the optional personal visits.
`event_tab_slot` selects the Mobilization trophy after two leftward event-tab
swipes. Use `1` (100,145), `2` (245,145, default) or `3` (415,145).
The trophy must be recognized within the configured slot before clicking it.
An invalid slot holds the visit. Missing or blank values use slot 2.
`alliance_reset_enabled` defaults to `0`. The read-only checker also reads
`[accounts] accountN_is_r4`; only exact `1` can authorize a hypothetical shared
reset candidate. Leave reset disabled until the shared-board flow is measured
and approved.

Both pools keep three exact objectives. Increase troop power by 120,000,
defeat 10 Terror, and gather 30,000,000 resources. Update only the
`keep` array in the existing personal file, preserving its schema and pool.

```json
{
  "schema": 1,
  "pool": "personal",
  "keep": [
    "mission:training_power_120000",
    "mission:terror_10",
    "mission:gathering_30000000"
  ]
}
```

The separately configured alliance file uses the same three entries. An
authorized `/mobilization add` creates or updates it in Discord. For example,
the desired file has the following shape (replace the illustrative guild ID
with the existing configured Discord guild ID):

```json
{
  "schema": 1,
  "pool": "alliance",
  "guild_id": "123456789012345678",
  "keep": [
    "mission:training_power_120000",
    "mission:terror_10",
    "mission:gathering_30000000"
  ]
}
```

Use `/mobilization list`, then add any missing exact entries and remove other
entries with `/mobilization remove` if the desired list is exactly these three.
Keep the existing guild binding and file path. Category entries protect the
whole family. Exact mission entries protect the requested quantities. An empty,
missing, unreadable, wrong pool or wrong guild file holds all missions. Paths pointing to the same file
(including links) also hold. Discord can edit the alliance file
only. See the bot README for guild and role configuration.

### Enable the separate post-Daily Mobilization pass

Keep the actual `countdown.ini` and configured absolute policy paths. Install
Python dependencies from `intel_requirements.txt` if needed, and install
Tesseract OCR for the current Windows user with English (`eng`) and Japanese
(`jpn`) language data. Confirm `tesseract --list-langs` includes both and that
`tesseract` can be resolved from the PATH available to Clickermann. The scanner
uses trusted UI templates plus objective text and quantity recognition.

With the exact three personal selectors shown above, verify each enabled account
has its existing unique slot and its actual Master Skill layout flag. Set
`[mobilization] enabled=1`, `personal_auto_enabled=1`, `event_tab_slot=2`
(or the actual trophy slot), then reload the updated
`automation.cms`. Leave `alliance_reset_enabled=0`.

After each completed Daily pass, the macro rereads account enables and
Mobilization flags. It runs one independent Mobilization pass when both event
flags are enabled and at least one account is enabled. This refresh does not
advance the schedule position or increment the full-script counter.

Enabled accounts are processed in groups 1–3 and 4–6, since the two groups
share the same three physical window positions. Each scan round captures the
desktop once and recognizes the requested stage of every ready window from
that frame. Each account retains its own visit and response ID. Before input,
the macro checks the account/slot, request age and six live guard pixels.

Each visit checks both exclusive cards. A verified Completed reward is claimed
directly even with zero remaining attempts. That card is left until the next
loop, and the other card is checked independently. An available card is opened
once, a verified exact keep mission is preserved by closing its detail, and a
verified excluded mission may receive its free refresh. Accept requires manual
interaction. A recognized active or cooling card is left for the next loop.
Long cooldowns without the 500-gem button mean that slot's daily missions are
exhausted. When both slots are verified exhausted, the account's
`accountN_daily_done_cycle` in `[mobilization]` records the current 09:00
daily cycle and all subsequent visits are skipped until the next reset. If
an active card's timer is unreadable and the gold card panel is identifiable,
the scanner can inspect its upper icon once. A localized Give Up or Go label on
an active detail is checked before objective recognition and only its close X
is clicked. No paid refresh, Retire, shared-board card or attempt purchase is clicked. A confirmed
zero remaining attempt count skips available cards. A detail whose heading is obscured by an in-game notification is scanned
once more after a 1.5-second pause. Persistent uncertainty holds or skips
the affected card and reports its screenshot using the existing Discord error
channel. A failed return to Town blocks that account for the rest
of the loop.

The updated automation requires `mobilization_personal_scan.py`,
`mobilization_personal_scan_hidden.vbs` and the supplied `mobilization_templates`
folder. The Windows game path still requires a live test with a verified
account and event board; the offline tests simulate the click sequence.

### Reference board geometry

Accounts 1, 2, 4, 5 and 6 show the Master Skill row. Account 3 uses the
layout without that row. `accountN_has_master_skill` controls this geometry
with exactly `0` or `1`. Missing keys use the reference values. Screen
recognition uses the selected trophy on its white tab or the localized event
title to identify the Mobilization board. Card recognition uses the configured
Master Skill layout. Existing account enable and R4 policy checks remain in
the policy evaluator.

```powershell
py -3 mobilization_geometry.py --account 1 --config countdown.ini
py -3 mobilization_geometry.py --account 3
```

The JSON positions are approximate native screen coordinates (within about
three pixels in the supplied screenshots), with physical horizontal shift 0,
600 or 1200 applied. Rectangles use left, top, right and bottom coordinates.
The two exclusive cards and three fully visible first-row shared cards move up
42 px when the Master Skill row is absent. The second shared row is partially
visible in both layouts, and no usable card center is returned for that row.
The available mission popup remains at the same position for both layouts.
The exclusive cards have the same boundaries in the available, active and
cooling states. The active card shows progress (for example 0/120K) and a timer.
The cooling card shows a countdown and an instant refresh costing 500 gems in
the observed screenshot. Active-right and cooling-left details were measured
on the no-Master board. The opposite-card positions and the Master Skill
variants are estimates, flagged `estimated` in the output. Never perform the
paid instant refresh automatically.

The active mission detail has separate description, progress and timer regions.
Its left button is Retire, its right button is Go, and the close X has the same
position as the available popup. Use the known Back return to the board for an
active mission. Retire must never be used automatically. Active controls must
not be treated as the available popup's Refresh or Accept. The geometry output
therefore separates `available_popup` and `active_popup` (the latter marked
`back_only`), and supplies no action routine. These positions do not confirm
current mission state, refresh readiness or cost. No gathering detail popup has
been measured.

### Analyze a screenshot crop

Use Python with the existing `intel_requirements.txt` dependencies. Obtain a
roughly 4:3 image surrounding only the mission glyph on a personal card, leaving
a small margin and omitting its score, label and other cards. For the supplied
432px screenshots the reference crop is 72x54 px. The tool can also extract a
specified rectangle from a source image without writing a new image.

```powershell
py -3 mobilization_scan.py icon.png
py -3 mobilization_scan.py icon.png --points 600 --multiplier 200
py -3 mobilization_scan.py screenshot.png --crop 55 179 72 54
```

The 12 seed families were derived from exclusive-card screenshots.
The result is a family hint with a similarity score and separation margin. Optional
manually read points only narrow `candidate_ids`; even a unique ID is not verified.
A generic blue acceleration glyph might represent four distinct objectives, and
860 points at 200% can be troop power or governor gear. No rarity, card state,
amount, score, event status or shared board location is inferred by the classifier.
The bundled recognition templates are small image crops.

### Check a verified observation offline

For a separate manually verified shared mission, create a local observation JSON.
The following example describes a hypothetical board.

```json
{
  "pool": "alliance",
  "guild_id": "123456789012345678",
  "event_active": true,
  "state": "available",
  "exact_mission_id": "terror_10",
  "points": 300,
  "multiplier": 100,
  "exact_verified": true,
  "refresh_ready": true
}
```

Replace the illustrative guild ID with the actual configured guild ID. Set
`exact_verified` only after independently verifying the shared objective, target
and points, and `refresh_ready` only when the officer refresh is confirmed
ready. An icon result cannot supply these fields. For personal observations use
`pool: "personal"`, omit `guild_id`, and use the confirmed multiplier. The shared
policy accepts catalog base points only until a different shared-board score
format is verified. With the read-only evaluator enabled, run:

```powershell
py -3 mobilization_check.py --account 1 --observation observation.json
```

Possible actions are `keep`, `hold` and `reset_candidate`. Only a nonempty policy,
verified available shared mission, matching guild, enabled event/account,
confirmed R4, explicit reset enable and independently confirmed refresh readiness
can produce `reset_candidate` for a mission
outside the keep-list. This output is a diagnostic, not an instruction to click.
Cooldown, claimed, active, unknown or conflicting evidence holds. The offline evaluator returns keep/hold for personal observations. Even an authorized R4 cannot reset anything
through the Discord command group or this tool.
