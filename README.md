# linebot-ordering：LINE 點餐／購物車機器人（飲料店、便當店）

> 一句話：小店老闆不想讓客人在 LINE 上一則一則傳「珍奶大杯半糖少冰加珍珠」再人工算錢——這個機器人讓客人看菜單、選規格、放購物車、填取餐時間，店員在 LINE 收到訂單並一鍵改狀態，客人自動收到通知。

Python + FastAPI + SQLite。菜單全由 `menu.json` 設定。**中文／English 雙語**：客人用哪種語言說話，機器人就用那種語言回。**本專案的店家、菜單、使用者全是虛構資料。**

## Demo

不用任何帳號或網路，一個指令跑完整流程（固定時間、虛構資料）：

```bash
python -m linebot_ordering.demo
```

English 版：`python -m linebot_ordering.demo en`。完整輸出存在 [`docs/demo-output.txt`](docs/demo-output.txt)（中）與 [`docs/demo-output-en.txt`](docs/demo-output-en.txt)（英），片段：

```text
客人 ▶ a=confirm&t=150
  📣 推播給店員：🔔 新訂單 261207-001
  Bot: ✅ 訂單已送出！編號 261207-001，店家確認後會通知你。
店員 ▶ 製作中 1
  📣 推播給客人：訂單 261207-001 開始製作了，請稍候。
客人 ▶ 完成 1
  Bot: 此指令僅限店員使用。
```

（demo 把 Flex 訊息只印成一行標題；實際 Flex JSON 可由 `linebot_ordering/flex.py` 產生，並貼到 LINE 官方的 Flex Message Simulator 預覽——我們沒有做過這項預覽驗證。）

## 功能

- 菜單 `menu.json`：品項、價格、尺寸（加價）、甜度、冰塊、加料（各自加價）、售完旗標、營業時間；載入時驗證（價格必須整數、id 不可重複等）。範例 15 項。
- 流程：看菜單（Flex carousel）→ 選規格（Quick Reply 逐步詢問）→ 購物車（＋／－／刪除／清空）→ 填取餐時間與備註 → 確認 → 送出 → 店員收到新訂單通知 → 店員改狀態 → 客人收到通知。
- 店員指令：`製作中 1`、`可取餐 1`、`完成 1`、`取消 1`（也可寫完整編號 `261207-001`）、`待處理`，英文 `preparing 1`、`ready 1`、`done 1`、`cancel 1`、`pending` 也行；通知內也有狀態按鈕。僅限 `STAFF_USER_IDS`。
- 狀態機：待處理 → 製作中 → 可取餐 → 已完成；任一未完成狀態可取消；終態不可再改。客人只能在「待處理」時自行取消。
- 訂單編號 `YYMMDD-流水號`（例 `261207-001`，每日重新編號，資料庫交易內配發）。
- 金額一律整數元，**伺服器端重算**；客人端送來的金額只用來比對（不符就要求重新確認）。
- 雙語（中／英）：指令、回覆、Flex 按鈕、金額與時間格式（中文 `$55`／`15:30`，英文 `NT$55`／`3:30 PM`）都跟著語言走，見下方「雙語支援」。
- 營業時間外不接單（可瀏覽菜單）；最後點餐時間、備餐時間、公休日可在 `menu.json` 設定。
- webhook：簽章驗證、`webhookEventId` 持久化去重、處理失敗可重送。
- 儲存層介面 `OrderStore`，預設 SQLite；`export_orders_csv()` 輸出與 shop-agent `orders.csv` 相同欄位。
- 不含線上付款（訂單標示「現場付款」）。

## 雙語支援（中文／English）

**客人不用設定任何東西**：第一句話含中文字就回中文，純英文就回英文，之後記住每個人的偏好（存在 session 裡）。

```text
客人 ▶ 菜單
Bot  ▶ 晴天飲品（虛構範例店）
       營業時間 10:00–21:00
客人 ▶ 結帳
Bot  ▶ 請輸入取餐時間（24 小時制，例如 15:30），或按「盡快」。
```

```text
Customer ▶ menu
Bot      ▶ Sunny Day Drinks (fictional sample shop)
            Open 10:00 AM–9:00 PM
Customer ▶ checkout
Bot      ▶ What time would you like to pick up? e.g. 3:30 PM (or 15:30), or tap "ASAP".
```

- **切換語言**：輸入 `English` 或 `中文`，或按「看不懂」提示、說明訊息上的語言按鈕。手動切換後就固定，不會再被自動偵測改掉。
- **偵測規則**：含中文字 → 中文；沒有中文字但有英文字母 → 英文；空白、純數字、emoji → 維持原本語言。結帳時填的取餐時間與備註不拿來判斷語言。
- **指令不分大小寫、容忍空白與標點**：`Menu`、`  MENU `、`my orders`、`My Order`、`CANCEL`、`check out` 都認得；整句比對，不是子字串，所以「今天菜單有什麼好喝的」「what's on the menu today?」這類閒聊不會被誤判。
  英文可用：`menu`／`order`、`cart`、`checkout`、`clear cart`、`my orders`／`status`、`cancel`、`confirm`、`help`、`asap`（結帳時）。完整別名表在 `linebot_ordering/locales/*.json` 的 `alias.*`。
- **看不懂時**：一句中文＋一句英文，加上「看菜單／購物車／我的訂單／English／中文」按鈕（LINE Quick Reply）。
- **店家固定單一語言**：`.env` 設 `LANG_AUTO_DETECT=0` 與 `DEFAULT_LANG=zh_TW`（或 `en`）。此時不偵測、不接受切換，提示也只用該語言；英文指令仍然認得。
- **店員與客人各用各的語言**：推播給客人的狀態通知用客人的語言，給店員的新訂單通知用店員的語言。
- **文案在 `linebot_ordering/locales/zh_TW.json` 與 `en.json`**，程式裡沒有寫死的回覆文字；缺 key 時退回中文，再不行就顯示 key 本身，不會當掉。`tests/test_i18n.py` 檢查兩個檔案的 key 與 `{佔位符}` 完全對齊。
- **菜單英文名**：`menu.json` 裡加 `name_en`、`desc_en`、`shop_name_en`，分類在 `categories` 裡對照（範例已附）；沒寫就顯示中文原文。訂單與 `orders.csv` 仍以中文名稱存檔。
- **新增語言**（例如日文）：複製 `en.json` 成 `ja.json` 翻譯，菜單加 `name_ja`／`desc_ja`。切換用 `alias.switch` 裡列的詞。自動偵測目前只分中文與英文；其他語言靠手動切換或把 `DEFAULT_LANG` 設成該語言。

### 聽不懂才問語言模型（選用，預設關閉）

預設完全不用，也不需要金鑰。要開的話，用**你自己的** OpenAI 相容 API 帳號（費用由你的帳號負擔）：

```bash
LLM_FALLBACK_ENABLED=1
LLM_BASE_URL=https://api.openai.com/v1   # 任何 OpenAI 相容端點，程式會呼叫 {base_url}/chat/completions
LLM_MODEL=你的小模型名稱
LLM_API_KEY=你自己的金鑰                  # 只放 .env，不進版控
```

運作方式：

1. 先走關鍵字與按鈕。**只有規則比對失敗**（而且不是在填取餐時間／備註）才問模型。
2. 模型**只做意圖分類＋語言偵測**，必須回傳 `{"intent": …, "lang": …}`。意圖白名單只有 `menu`、`cart`、`checkout`、`my_orders`、`cancel`、`help`、`unknown`；多一個欄位、不在白名單、不是合法 JSON 都視為無效。
3. 合法結果交回**原本的流程**處理，回覆文字一律來自語言檔。模型不能自己回覆、報價、改價、確認下單、清空購物車，也碰不到店員功能。
4. 逾時（預設 5 秒）、連線錯誤、HTTP 非 2xx、輸出無效、被限流 → 退回中英雙語提示與按鈕，模型原文不會給客人看。
5. 防護：訊息最多送 200 字（`LLM_MAX_INPUT_CHARS`）、去控制字元、固定 system prompt 並把客人訊息當 JSON 資料、每位客人每分鐘最多 5 次（`LLM_RATE_PER_MIN`）；log 只記意圖與錯誤型別，不記訊息內容與金鑰。
6. 呼叫在 webhook 的背景執行緒進行，不會卡住其他客人。

注意：開啟後，**客人那句沒被規則認出的話會被送到你設定的 API 服務**，請在隱私權政策說明。最後每月費用取決於你的模型與訊息量，本專案沒有估算。測試全部用假的 provider，**沒有連過任何真實的模型服務**。

### 常見問題

- **英文說了 `menu` 但機器人回中文？** 你可能手動切換過（輸入 `English` 切回），或店家設了 `LANG_AUTO_DETECT=0`。
- **想讓整家店只講中文／英文？** `LANG_AUTO_DETECT=0` 加 `DEFAULT_LANG=zh_TW` 或 `en`。
- **開了語言模型備援，但客人總是看到雙語提示？** 看 log：`語言模型備援失敗（…）` 後面是錯誤型別（逾時、HTTP 401／400 等）。常見原因：金鑰或 `LLM_BASE_URL` 錯、模型不接受 `max_tokens`（把 `LLM_TOKEN_PARAM` 改成 `max_completion_tokens` 或 `none`）、模型不接受 `temperature: 0`（這時請換一個一般聊天模型）。
- **語言模型備援會花多少錢？** 只有規則沒接住的訊息才會呼叫，每次是一則很短的請求；實際費用看你的供應商，本專案沒有估算。

## 怎麼跑

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q                          # 跑測試（不連網）
python -m linebot_ordering.demo    # 跑 demo

cp .env.example .env               # 填入你自己的 LINE 憑證與店員 userId（.env 不進版控）
set -a; source .env; set +a       # 或用你習慣的方式載入環境變數
uvicorn linebot_ordering.main:app --port 8000
```

本機試跑（不真的呼叫 LINE）：`.env` 設 `LINE_REPLY_DISABLED=1`。Webhook 網址為 `https://你的網域/webhook/line`，健康檢查 `GET /healthz`。

環境變數：`LINE_CHANNEL_SECRET`、`LINE_CHANNEL_ACCESS_TOKEN`、`STAFF_USER_IDS`（逗號分隔）、`MENU_PATH`、`DB_PATH`、`LINE_REPLY_DISABLED`；雙語與語言模型備援的變數見下方，完整說明在 [`.env.example`](.env.example)。店員 userId 可從 webhook 事件的 `source.userId` 取得。

### 疑難排解

- **啟動時顯示「❌ 缺少 LINE_CHANNEL_SECRET」**：`.env` 沒載入。照上面 `set -a; source .env; set +a` 再啟動；只是本機試跑可填自訂的任意字串（不可是 `.env.example` 的範例值）並設 `LINE_REPLY_DISABLED=1`。
- **「❌ 菜單載入失敗」**：訊息會指出哪個欄位有問題（JSON 語法、價格非整數、id 重複、營業時間格式等）；`MENU_PATH` 預設是目前目錄的 `./menu.json`，請在專案目錄啟動。
- **LINE 後台 Verify 失敗／回 403**：`LINE_CHANNEL_SECRET` 與該 channel 不符，或前面的反向代理改動了請求內容（簽章是對原始 body 計算）。
- **客人收不到回覆、log 出現「LINE API 呼叫失敗」或「ACCESS_TOKEN 未設定」**：檢查 `LINE_CHANNEL_ACCESS_TOKEN`，以及是否誤設 `LINE_REPLY_DISABLED=1`。
- **店員沒收到新訂單通知**：`STAFF_USER_IDS` 沒設或 userId 打錯（啟動時有警告）；店員需先加官方帳號為好友。
- **想用 `--workers 2`？** 不支援，請維持單一 worker（見「限制」）。

### 改成你的店

只需改 `menu.json`：`items[].options` 決定該品項問哪些規格（`size`／`sugar`／`ice`／`toppings`），便當店可以不用甜度冰塊，只放品項與加料（如加蛋、加飯）。每個分類最多 12 項（LINE carousel 限制，載入時會檢查）。

### 接進既有的 FastAPI（例如 shop-agent）

```python
from linebot_ordering.config import env
from linebot_ordering.flow import Flow
from linebot_ordering.line_client import LineClient
from linebot_ordering.main import create_router
from linebot_ordering.menu import Menu
from linebot_ordering.store import SQLiteStore

line = LineClient()
flow = Flow(Menu.load("menu.json"), SQLiteStore("data/ordering.db"), line)
app.include_router(create_router(flow, env("LINE_CHANNEL_SECRET"), line))  # 另開一個 webhook 路徑，或自行在既有 webhook 先呼叫 flow.handle()
```

一個 LINE 官方帳號只能設一個 webhook URL，所以實務上有兩種接法：(a) 在既有 webhook 裡，遇到「菜單／購物車／postback」就轉給 `flow.handle(user_id, kind, data)`，其餘走 AI 客服；(b) 兩個服務分開部署。`orders.csv` 欄位相容：用 `export_orders_csv(store.list_orders(...))` 輸出，欄位同 shop-agent（`order_id,customer_name,phone_last4,items,total,paid,status,shipped_at,carrier,tracking_no,updated_at`），但 `status` 是本模組的中文狀態、沒有物流資料、`customer_name` 固定「LINE 顧客」。這只是欄位相容，**沒有實際接進 shop-agent 跑過**。

### 換儲存層（例如 Google Sheets）

實作 `linebot_ordering/store.py` 的 `OrderStore` 介面（8 個方法）即可，`Flow` 不需改。兩個契約必須守住：`create_order` 要原子配發編號（Sheets 沒有交易，需自行加鎖或改用 Apps Script／資料庫），`set_status` 要是 compare-and-set（狀態不符就回 `False`）。**Sheets 版本沒有實作，也沒有測試。**

### 接金流

本模組不收款。若要線上付款，可在「確認送出」之後接另一個 repo `payment-sandbox` 的流程（建立付款連結、收到付款 callback 後再把訂單設為已付款）；本 repo 沒有整合，需自行開發。

## 怎麼部署

任何能跑 Python 並提供 HTTPS 的主機皆可（LINE webhook 需 HTTPS）。簡要步驟：在 LINE Developers 建立 Messaging API channel → 取得 channel secret 與 access token → 設為環境變數 → 把 webhook URL 指到 `/webhook/line` 並啟用。若用 Cloud Run，可參考另一個 repo `cloud-run-linebot` 的做法。**本專案沒有實際部署過，也沒有 Dockerfile。** SQLite 檔需放在持久化磁碟，容器檔案系統重啟會消失。

## 限制與沒驗證的地方

- **沒有連過真實 LINE。** 所有測試用假 LINE 物件與 `httpx.MockTransport`；Flex／Quick Reply 的 JSON 結構是依官方格式手寫，未用 LINE 官方模擬器或真機驗證，實機可能需微調（例如版面）。
- 測試是作者自己寫的（256 個，見 `tests/`），涵蓋價格、購物車、狀態機、權限、營業時間、簽章、去重、通知（mock push）、雙語指令與語言檔對齊、語言模型備援（假 provider，含提示注入情境）；沒有壓力測試。
- 英文文案由作者撰寫，沒有請母語者校對；自動偵測只分中文與英文；沒有讀 LINE 個人檔案的語言欄位（不另外呼叫 API）。
- 單機設計：SQLite 單連線＋行程內鎖；併發測試只涵蓋單一行程內多執行緒，**沒有測過多 worker／多實例**，部署請用單一 worker。
- 重送與失敗語意：去重以 `webhookEventId` 為鍵（缺 id 的事件改以整份 body 雜湊＋序號為鍵）。事件處理成功但 LINE reply 失敗時，業務結果（如訂單）已保留、該事件不會被重做，客人可能沒收到回覆；狀態變更後通知客人的 push 失敗時只記 log，沒有自動補送或 outbox，店員可再查 `待處理` 確認狀態。
- 購物車永久保存在 session 表（無過期清理），長期使用需自行加排程；事件去重紀錄保留 7 天後自動清除。
- 店員只靠 userId 白名單，沒有其他驗證；取餐時間僅限當日；沒有庫存數量管理、沒有外送、沒有發票、沒有個資蒐集（不存姓名電話）。訂單備註為客人自由輸入，只做長度與控制字元處理。
- 語言模型備援：只在假 provider／`httpx.MockTransport` 測過；沒有對真實服務試過，不同供應商對 `temperature`、`max_tokens` 的支援不同（見 FAQ）。限流（每人每分鐘 5 次、全站每分鐘 60 次）是單行程記憶體內，多實例各自計算。
- 推播（push）會計入 LINE 官方帳號的月訊息額度；reply 不計。額度與價格因地區與方案而異，請以官方頁面為準。

### 查證來源（查詢日期 2026-12-06）

- Webhook 簽章（HMAC-SHA256＋Base64，以 channel secret 對原始 body）：https://developers.line.biz/en/docs/messaging-api/verify-webhook-signature/
- `webhookEventId` 可用於去重；webhook redelivery 預設關閉：https://developers.line.biz/en/docs/messaging-api/receiving-messages/
- Push 計入月訊息則數、reply 不計：https://developers.line.biz/en/docs/messaging-api/pricing/
- Reply token 一次性、約一分鐘內使用、單次最多 5 則訊息：僅來自官方參考文件的摘要（https://developers.line.biz/en/reference/messaging-api/），**未逐字核對，上線前請核對**。
- Flex carousel 最多 12 個 bubble、Quick Reply 最多 13 個按鈕、label 20 字、postback data 300 字：**未查證，上線前請核對**（程式依此上限設計）。
- 台灣方案價格與免費則數：**未查證，上線前請核對**。
- OpenAI 相容的 Chat Completions：`POST /chat/completions`、`model`／`messages`／`temperature` 欄位；`max_tokens` 已標示為過時、改用 `max_completion_tokens`（且不相容 o 系列模型）：https://developers.openai.com/api/reference/resources/chat（原 platform.openai.com 轉址至此，2026-12-06 讀取）。回應路徑 `choices[0].message.content` 與 `Authorization: Bearer` 標頭只讀到摘要，**未逐字核對，開啟前請核對**。其他「OpenAI 相容」供應商的行為各不相同，未查證。

## 安全性

已做並以自動化測試驗證（`tests/test_security_*.py`，只打本機 TestClient 與假物件）：

- **簽章**：缺標頭、空值、他人金鑰、body 被改動一律 403，且不產生任何回覆；先驗簽才解析 JSON。
- **請求大小**：超過 1 MB 的請求在驗簽前就拒絕（先看 `Content-Length`，分塊傳輸則邊讀邊計數），未驗證者無法逼伺服器緩衝大 body。
- **占位金鑰**：`LINE_CHANNEL_SECRET` 是範例值或明顯可猜的字串（含 `your`／`example` 字樣、純數字、重複字元、`<…>` 等）時拒絕啟動。
- **重放／重送**：事件以 `webhookEventId` 去重（缺 id 時改用 body 雜湊）；處理失敗會釋放，允許 LINE 重送。去重紀錄 7 天後清除。**不檢查事件時間戳**。
- **權限與金額**：非店員無法改訂單狀態；金額由伺服器依菜單重算，客人傳來的金額不符就不建單。
- **顧客輸入**：備註壓成單行純文字（控制字元、換行、tab、零寬／方向控制字元移除，連續空白合併）；SQL 皆參數化。
- **灌單**：每人同時最多 3 筆待處理訂單、每小時最多 10 筆（含已取消），超過回友善提示且不推播店員；推播發生例外時訂單照常保留、不會因 LINE 重送而重複建立。
- **資料檔**：SQLite 檔建立時權限設為 `0600`（只有擁有者可讀寫）。
- **其他**：關閉 `/docs`、`/redoc`、`/openapi.json`；語言模型備援只接受白名單意圖，另有全站每分鐘呼叫上限。

**沒做或沒測**：沒有第三方滲透測試；多個帳號各自灌單（每人上限擋不住大量小號）；全站語言模型呼叫上限可被少量帳號用盡（功能退回雙語提示）；備註在真實 LINE 客戶端的顯示未驗證；沒有對真實 LINE／語言模型服務測試；沒測反向代理、TLS、多實例；請在反向代理層另設請求大小上限；店員身分僅靠 userId 白名單。

**Security (English):** Signature verification, pre-auth body size limits, placeholder-secret refusal, event de-duplication, server-side price recomputation, staff-only status changes and single-line sanitised notes are covered by automated tests against a local test client and mocks only. There was no third-party penetration test, no real LINE/LLM service was contacted, and proxy/TLS/multi-instance setups were not tested. Per-user caps (3 pending orders, 10 orders/hour) and `0600` database permissions are tested; many throw-away accounts, event-timestamp replay, and real-client rendering of notes are not covered.

## 授權

MIT，見 [LICENSE](LICENSE)。簽章驗證與 reply／push 呼叫的寫法沿用自作者另一個 MIT 專案 shop-agent。

---

# English

## linebot-ordering: a LINE ordering / shopping-cart bot for drink and lunch-box shops

**Problem:** a small shop takes orders as free-form LINE chat ("large pearl milk tea, half sugar, less ice…") and totals them by hand. This bot lets customers browse a menu, choose options, fill a cart and pick a pickup time; staff get the order in LINE, change its status with one tap, and the customer is notified automatically.

Python + FastAPI + SQLite. **Chinese / English**: the bot answers in whichever language the customer writes in. Everything (shop, menu, users) in this repo is **fictional**.

### Demo

No accounts or network needed:

```bash
python -m linebot_ordering.demo
```

English run: `python -m linebot_ordering.demo en`. Full output is saved in [`docs/demo-output.txt`](docs/demo-output.txt) (Chinese) and [`docs/demo-output-en.txt`](docs/demo-output-en.txt). The demo prints Flex messages as a one-line title only.

### Features

- `menu.json`: items, prices, sizes (surcharge), sugar, ice, toppings (priced), sold-out flag, business hours; validated at load (integer prices, unique ids, ≤12 items per category). 15 sample items.
- Flow: menu (Flex carousel) → option picking (Quick Reply) → cart (+/−/remove/clear) → pickup time and note → confirm → submit → staff notified → staff changes status → customer notified.
- Staff commands (`製作中 1`, `可取餐 1`, `完成 1`, `取消 1`, `待處理`) and status buttons; allowed only for `STAFF_USER_IDS`, checked on every call. State machine: pending → preparing → ready → done, cancellable until done; final states are immutable. Customers can cancel only while pending.
- Order numbers `YYMMDD-NNN`, allocated inside a DB transaction. Money is integer TWD, **always recomputed server-side**; a client-sent total is only compared, never trusted.
- No orders outside business hours (browsing still works). Webhook: signature check, persistent `webhookEventId` de-duplication, retry-safe on failure.
- `OrderStore` interface with a SQLite implementation; `export_orders_csv()` emits the same columns as the shop-agent `orders.csv` (column-compatible only; never run against shop-agent).
- No online payment (orders are pay-at-counter); a payment flow would have to be integrated separately.

### Bilingual support (Chinese / English)

**Customers configure nothing.** If the first message contains Chinese characters the bot replies in Chinese; plain English gets English. The choice is remembered per user.

```text
Customer ▶ MY ORDERS          Bot ▶ You have no orders yet.
Customer ▶ checkout           Bot ▶ Your cart is empty.
Customer ▶ what's good here?  Bot ▶ (bilingual hint + buttons: Menu / Cart / My orders / English / 中文)
```

- **Switching:** type `English` or `中文`, or tap the language buttons (on the help message and the "didn't catch that" hint). A manual choice is sticky.
- **Detection:** Chinese characters → Chinese; Latin letters only → English; empty / digits / emoji → keep the current language. Pickup time and notes typed during checkout are not used for detection.
- **Commands** are case-insensitive and tolerate extra spaces and punctuation (`Menu`, `  MENU `, `my orders`, `CANCEL`, `check out`). Matching is whole-message, so chat such as "what's on the menu today?" is not mistaken for a command. English staff commands: `preparing 1`, `ready 1`, `done 1`, `cancel 1`, `pending`.
- **Fixed single language:** `LANG_AUTO_DETECT=0` plus `DEFAULT_LANG=zh_TW` or `en`. No detection, no switching, hints in that language only.
- **Staff and customers use their own languages:** status notifications go out in the customer's language, new-order alerts in the staff member's.
- **All copy lives in `linebot_ordering/locales/zh_TW.json` and `en.json`.** A missing key falls back to Chinese, then to the key itself — never a crash. `tests/test_i18n.py` checks that both files have identical keys and placeholders.
- **Menu translations:** add `name_en`, `desc_en`, `shop_name_en` and a `categories` map to `menu.json` (see the sample). Orders and `orders.csv` keep the Chinese names.
- **Adding a language:** copy `en.json` to e.g. `ja.json`, translate, and add `name_ja` / `desc_ja` to the menu. Auto-detection only distinguishes Chinese from English; other languages are reached by switching or `DEFAULT_LANG`.
- Formats: Chinese `$55` and `15:30`; English `NT$55` and `3:30 PM`. Pickup time accepts `15:30`, `3:30pm`, `3 PM`.

#### Ask a language model only when the rules don't understand (optional, off by default)

Off by default; no key needed. To turn it on, use **your own** OpenAI-compatible API account (you pay for usage):

```bash
LLM_FALLBACK_ENABLED=1
LLM_BASE_URL=https://api.openai.com/v1   # the bot calls {base_url}/chat/completions
LLM_MODEL=your-small-model
LLM_API_KEY=your-own-key                 # .env only, never commit it
```

- It runs **only when keyword rules fail** (and not while the customer is typing a pickup time or note).
- The model **only classifies intent and language** and must return strict JSON `{"intent": …, "lang": …}`. Allowed intents: `menu`, `cart`, `checkout`, `my_orders`, `cancel`, `help`, `unknown`. Anything else is discarded. The result is handed back to the normal flow; replies always come from the locale files. The model cannot reply, quote, change prices, place or clear orders, or reach staff features.
- Timeout (5 s default), connection error, non-2xx, invalid output, or rate limit → the bilingual hint with buttons. Model text is never shown to customers.
- Guards: input capped at 200 characters and stripped of control characters, fixed system prompt with the customer's message passed as JSON data, 5 calls per customer per minute, logs carry only the intent / error type.
- **Privacy:** messages the rules don't recognise are sent to the API you configure — mention it in your privacy policy. Tests use a fake provider only; **no real model service was ever called.** If your provider rejects `max_tokens`, set `LLM_TOKEN_PARAM=max_completion_tokens` (or `none`).

### Run

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q
python -m linebot_ordering.demo
cp .env.example .env   # fill in your own LINE credentials and staff user IDs
uvicorn linebot_ordering.main:app --port 8000   # webhook: POST /webhook/line
```

Set `LINE_REPLY_DISABLED=1` to run locally without calling LINE. See the Chinese section for mounting into an existing FastAPI app (`create_router`) and for swapping the storage layer (implement `OrderStore`; keep `create_order` atomic and `set_status` compare-and-set).

### Deploy

Any HTTPS-capable host works (LINE webhooks require HTTPS). Create a Messaging API channel, set the channel secret / access token as environment variables, and point the webhook to `/webhook/line`. **Never deployed; no Dockerfile.** Keep the SQLite file on persistent storage.

### Limitations / not verified

- **Never tested against the real LINE platform.** Tests use a fake LINE object and `httpx.MockTransport`. Flex / Quick Reply payloads follow the documented shapes but were not checked in LINE's simulator or on a device.
- The 256 tests were written by the author (including bilingual commands, locale-file alignment and the model fallback with a fake provider, prompt-injection cases included); no load testing. English copy was written by the author and not reviewed by a native speaker.
- Single-process design (one SQLite connection + in-process lock). Concurrency is tested only with threads inside one process; multi-worker / multi-instance is **untested and unsupported**.
- Retry semantics: de-duplication applies only to events carrying `webhookEventId` (real LINE events do). If handling succeeds but the LINE reply fails, the business result (e.g. the order) is kept and the event is not redone, so the customer may miss the reply. A failed status-change push is only logged; there is no outbox or automatic resend.
- Carts and de-duplication records are never purged. Staff authorization is a user-ID allow-list only. No inventory counts, delivery, invoices or personal data collection. Order notes are free text (length/control-character sanitized only).
- Push messages count toward a LINE Official Account's monthly quota; reply messages do not (see sources above). Taiwan plan prices: not verified.
- LINE limits assumed by the code (12 bubbles per carousel, 13 quick replies, 20-char labels, 300-char postback data) were **not verified** against the official reference; check before going live. Sources actually read on 2026-12-06 are listed in the Chinese section.

### License

MIT. Signature verification and the reply/push call pattern are adapted from the author's other MIT project, shop-agent.
