# linebot-ordering：LINE 點餐／購物車機器人（飲料店、便當店）

> 一句話：小店老闆不想讓客人在 LINE 上一則一則傳「珍奶大杯半糖少冰加珍珠」再人工算錢——這個機器人讓客人看菜單、選規格、放購物車、填取餐時間，店員在 LINE 收到訂單並一鍵改狀態，客人自動收到通知。

Python + FastAPI + SQLite。菜單全由 `menu.json` 設定。**本專案的店家、菜單、使用者全是虛構資料。**

## Demo

不用任何帳號或網路，一個指令跑完整流程（固定時間、虛構資料）：

```bash
python -m linebot_ordering.demo
```

完整輸出存在 [`docs/demo-output.txt`](docs/demo-output.txt)，片段：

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
- 店員指令：`製作中 1`、`可取餐 1`、`完成 1`、`取消 1`（也可寫完整編號 `261207-001`）、`待處理`；通知內也有狀態按鈕。僅限 `STAFF_USER_IDS`。
- 狀態機：待處理 → 製作中 → 可取餐 → 已完成；任一未完成狀態可取消；終態不可再改。客人只能在「待處理」時自行取消。
- 訂單編號 `YYMMDD-流水號`（例 `261207-001`，每日重新編號，資料庫交易內配發）。
- 金額一律整數元，**伺服器端重算**；客人端送來的金額只用來比對（不符就要求重新確認）。
- 營業時間外不接單（可瀏覽菜單）；最後點餐時間、備餐時間、公休日可在 `menu.json` 設定。
- webhook：簽章驗證、`webhookEventId` 持久化去重、處理失敗可重送。
- 儲存層介面 `OrderStore`，預設 SQLite；`export_orders_csv()` 輸出與 shop-agent `orders.csv` 相同欄位。
- 不含線上付款（訂單標示「現場付款」）。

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

環境變數：`LINE_CHANNEL_SECRET`、`LINE_CHANNEL_ACCESS_TOKEN`、`STAFF_USER_IDS`（逗號分隔）、`MENU_PATH`、`DB_PATH`、`LINE_REPLY_DISABLED`。店員 userId 可從 webhook 事件的 `source.userId` 取得。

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
- 測試是作者自己寫的（56 個，見 `tests/`），涵蓋價格、購物車、狀態機、權限、營業時間、簽章、去重、通知（mock push）；沒有壓力測試。
- 單機設計：SQLite 單連線＋行程內鎖。多實例／多行程部署需換儲存層與鎖。
- 購物車永久保存在 session 表（無過期清理）；事件去重表也不會自動清理，長期使用需自行加排程。
- 店員只靠 userId 白名單，沒有其他驗證；取餐時間僅限當日；沒有庫存數量管理、沒有外送、沒有發票、沒有個資蒐集（不存姓名電話）。訂單備註為客人自由輸入，只做長度與控制字元處理。
- 推播（push）會計入 LINE 官方帳號的月訊息額度；reply 不計。額度與價格因地區與方案而異，請以官方頁面為準。

### 查證來源（查詢日期 2026-12-06）

- Webhook 簽章（HMAC-SHA256＋Base64，以 channel secret 對原始 body）：https://developers.line.biz/en/docs/messaging-api/verify-webhook-signature/
- `webhookEventId` 可用於去重；webhook redelivery 預設關閉：https://developers.line.biz/en/docs/messaging-api/receiving-messages/
- Push 計入月訊息則數、reply 不計：https://developers.line.biz/en/docs/messaging-api/pricing/
- Reply token 一次性、約一分鐘內使用、單次最多 5 則訊息：僅來自官方參考文件的摘要（https://developers.line.biz/en/reference/messaging-api/），**未逐字核對，上線前請核對**。
- Flex carousel 最多 12 個 bubble、Quick Reply 最多 13 個按鈕、label 20 字、postback data 300 字：**未查證，上線前請核對**（程式依此上限設計）。
- 台灣方案價格與免費則數：**未查證，上線前請核對**。

## 授權

MIT，見 [LICENSE](LICENSE)。簽章驗證與 reply／push 呼叫的寫法沿用自作者另一個 MIT 專案 shop-agent。

---

# English

## linebot-ordering: a LINE ordering / shopping-cart bot for drink and lunch-box shops

**Problem:** a small shop takes orders as free-form LINE chat ("large pearl milk tea, half sugar, less ice…") and totals them by hand. This bot lets customers browse a menu, choose options, fill a cart and pick a pickup time; staff get the order in LINE, change its status with one tap, and the customer is notified automatically.

Python + FastAPI + SQLite. Everything (shop, menu, users) in this repo is **fictional**.

### Demo

No accounts or network needed:

```bash
python -m linebot_ordering.demo
```

Full output is saved in [`docs/demo-output.txt`](docs/demo-output.txt). The demo prints Flex messages as a one-line title only.

### Features

- `menu.json`: items, prices, sizes (surcharge), sugar, ice, toppings (priced), sold-out flag, business hours; validated at load (integer prices, unique ids, ≤12 items per category). 15 sample items.
- Flow: menu (Flex carousel) → option picking (Quick Reply) → cart (+/−/remove/clear) → pickup time and note → confirm → submit → staff notified → staff changes status → customer notified.
- Staff commands (`製作中 1`, `可取餐 1`, `完成 1`, `取消 1`, `待處理`) and status buttons; allowed only for `STAFF_USER_IDS`, checked on every call. State machine: pending → preparing → ready → done, cancellable until done; final states are immutable. Customers can cancel only while pending.
- Order numbers `YYMMDD-NNN`, allocated inside a DB transaction. Money is integer TWD, **always recomputed server-side**; a client-sent total is only compared, never trusted.
- No orders outside business hours (browsing still works). Webhook: signature check, persistent `webhookEventId` de-duplication, retry-safe on failure.
- `OrderStore` interface with a SQLite implementation; `export_orders_csv()` emits the same columns as the shop-agent `orders.csv` (column-compatible only; never run against shop-agent).
- No online payment (orders are pay-at-counter); a payment flow would have to be integrated separately.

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
- The 56 tests were written by the author; no load testing.
- Single-process design (one SQLite connection + in-process lock). Multi-instance deployments need another store and locking.
- Carts and de-duplication records are never purged. Staff authorization is a user-ID allow-list only. No inventory counts, delivery, invoices or personal data collection. Order notes are free text (length/control-character sanitized only).
- Push messages count toward a LINE Official Account's monthly quota; reply messages do not (see sources above). Taiwan plan prices: not verified.
- LINE limits assumed by the code (12 bubbles per carousel, 13 quick replies, 20-char labels, 300-char postback data) were **not verified** against the official reference; check before going live. Sources actually read on 2026-12-06 are listed in the Chinese section.

### License

MIT. Signature verification and the reply/push call pattern are adapted from the author's other MIT project, shop-agent.
