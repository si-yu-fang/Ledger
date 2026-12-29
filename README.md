# 旅行與日常記帳：FastAPI 版

記帳當下就記清楚「誰付的」「算誰的」「屬於哪一類」，結束後自動算出誰要轉給誰。

`projects/ledger/` 是完整的子專案，放進主程式的 `projects/` 就能用。`app.py`、`dev.py` 和 Docker 檔案只用來單獨執行，不用帶過去。Node 版在 `dev-node` 分支。

## 在這裡執行

需要 Python 3.13。第一次先安裝：

```bash
python3.13 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt
```

啟動：

```bash
.venv/bin/python dev.py
```

畫面會印出兩個 demo 連結，一個給這台電腦，一個給同一個 WiFi 的手機。打開就會用 `demo@example.com` 登入，不用收信。有連結的人都能看和改 demo 的帳，所以不要公開。

`.env` 填了 `LEDGER_ADMIN_EMAIL` 時，還會印出用管理員登入的 You 連結。這個連結也不要給別人。

網頁在 `http://localhost:3000/tool/ledger/`，資料存在 `data/ledger.duckdb`。

## 開啟寄信

登入碼用 Gmail 寄。先到 https://myaccount.google.com/apppasswords 建立應用程式密碼（Google 帳號要先開兩步驟驗證），再執行：

```bash
.venv/bin/python dev.py mail
```

它會問 Gmail 地址和應用程式密碼，先寄一封測試信給自己，成功才把設定存進 `.env`，並把這個地址設成管理員和備份信箱（已經填過的不會改）。`.env` 不會進 git。設定完要重開 `dev.py`，每日備份才會開始。

要讓別人登入，把他的 email 加進 `.env` 的 `LEDGER_ALLOWED_EMAILS`，或直接在帳本的 Settings 裡填他的 email。

## 拍收據

1. 記帳時自己填總額，再加一張收據照片。
2. 照片先放在伺服器，每晚 22:00（丹麥時間）依序讀出明細。那時伺服器沒開，開機後會補讀。
3. 明細加總和自己填的總額相同就通過。不同時保留自己填的總額，並標出 Check receipt 和差額。
4. 有連接 Google Drive 時，讀完的照片會移到 Drive，再從伺服器刪除。

打開那一筆就能看到明細、折扣和照片。管理員在帳本列表可以看到等待中的張數，也可以按 Read now 馬上開始讀。

- 台灣電子發票先讀 QR code，總額是發票上的原始資料。
- 其他收據用 PP-OCRv6 small 讀文字，支援繁中、英文、日文和用拉丁字母的歐洲語言。不支援韓文、俄文、希臘文、泰文。
- 模型在自己的伺服器上跑，照片只會傳到自己的 Google Drive。
- 每次只讀一張，另開一個程式，讀完就結束，平常不佔記憶體。
- 照片在伺服器上最多佔 500 MB。沒有連接 Drive 時照片會一直留在伺服器，而且不在備份裡。
- 刪除一筆帳會刪掉伺服器上的照片，不會刪掉 Drive 上的。
- `LEDGER_READ_AT=now` 會改成拍完馬上讀，並自動填好金額、店名和時間。
- `models/` 的授權是 Apache 2.0，來自 [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR)，ONNX 版來自 [RapidOCR](https://github.com/RapidAI/RapidOCR)。

## 連接 Google Drive

只有管理員要做一次。程式只看得到它自己建立的檔案，看不到 Drive 裡其他東西。

1. 到 https://console.cloud.google.com/projectcreate 建立一個專案，名稱填 `ledger`。
2. 到 https://console.cloud.google.com/apis/library/drive.googleapis.com 確認上方選的是這個專案，按 Enable。
3. 到 https://console.cloud.google.com/auth/overview/personal 用 Personal 模式設定，平台選 Desktop app。這個模式只有自己的帳號能授權，不用審核，授權也不會七天就過期。
4. 複製 Client ID 和 Client secret。secret 只會完整顯示這一次。
5. 執行下面的指令，貼上這兩個值，再到瀏覽器按同意：

```bash
.venv/bin/python dev.py drive
```

成功後 Drive 會多一個 `Ledger receipts` 資料夾，設定會存進 `.env`。重開程式後生效。超過六個月沒用到，Google 會取消授權，再執行一次就好。

## 用 Docker 執行

```bash
docker compose up -d --build
```

網頁在 `http://127.0.0.1:8001/tool/ledger/`，只有這台機器連得到，對外要經過 Caddy 之類的 HTTPS 代理。資料存在 `ledger_data` volume。

| 資源 | 上限 |
|---|---|
| CPU | 0.75 顆，忙的時候讓其他容器優先 |
| RAM | 450 MB，不用 swap |
| Storage | 映像檔約 560 MB，照片最多 500 MB，紀錄檔最多 10 MB |

容器用一般使用者執行，除了資料夾和 32 MB 的暫存區都不能寫入。

## 放進主程式

1. 把 `projects/ledger/` 複製到主程式的 `projects/ledger/`。
2. 主程式的 `requirements.txt` 加這幾行。`tzdata` 補上正式環境缺少的時區舊名，其他三個用來讀收據：

```text
tzdata==2026.6
onnxruntime==1.32.0
pillow==13.0.0
zxing-cpp==3.2.2
```

3. 讓容器讀得到設定，在 `docker-compose.yml` 的 `siyu` 底下加：

```yaml
    env_file: [{path: .env, required: false}]
```

主程式會自動掛上這兩個網址：

| 網址 | 內容 |
|---|---|
| `/tool/ledger/` | 網頁，由 `original.py` 決定 |
| `/api/ledger/` | API |

主程式要做到三件事：掛載 `router` 並執行它的 `lifespan`、提供 `original.py` 裡的網頁、只跑一個 worker。

## 設定

| 環境變數 | 說明 |
|---|---|
| `LEDGER_ADMIN_EMAIL` | 管理員的 email，可以登入、看到等待中的收據、按 Read now |
| `LEDGER_ALLOWED_EMAILS` | 其他可以登入的 email，用逗號分隔。被加進帳本的人自動可以登入 |
| `LEDGER_SMTP_URL` | 寄信用，例如 `smtps://me%40gmail.com:應用程式密碼@smtp.gmail.com:465`。沒填時登入碼只會出現在伺服器紀錄 |
| `LEDGER_MAIL_FROM` | 寄件人，沒填就用上面的帳號 |
| `LEDGER_BACKUP_TO` | 每天收備份的信箱，沒填就不寄 |
| `LEDGER_READ_AT` | 幾點讀收據，預設 `22:00 Europe/Copenhagen`。填 `now` 會馬上讀 |
| `LEDGER_DRIVE_CLIENT_ID`、`LEDGER_DRIVE_CLIENT_SECRET`、`LEDGER_DRIVE_REFRESH_TOKEN` | 由 `dev.py drive` 填好 |
| `DATA_DIR` | 資料夾，帳存在裡面的 `ledger.duckdb`。沒填時用 `projects/ledger/.runtime/` |

## 檔案

| 檔案 | 內容 |
|---|---|
| `router.py` | API、登入、權限、開關資料庫 |
| `models.py` | 檢查每個欄位，錯誤訊息也在這裡 |
| `store.py` | DuckDB 資料表和交易 |
| `backup.py` | 每日備份信和還原指令 |
| `mail.py`、`times.py` | 寄信、時區計算 |
| `receipt.py` | 讀發票 QR code，從文字找出金額、幣別、日期、店名和明細 |
| `photos.py` | 存照片，排隊，晚上讀收據 |
| `drive.py` | 把照片傳到 Google Drive |
| `ocr.py`、`models/` | 把照片變成文字 |
| `original.py` | 網頁的網址 |
| `web/` | 畫面。結算在 `web/core.js`，由瀏覽器計算 |
| `test_ledger.py`、`test_receipt.py`、`test_core.mjs` | 測試，不需要主程式 |

## 測試

需要 Node 22 以上，只用來測網頁的計算。

```bash
.venv/bin/python -m pytest -q
```

## 在伺服器上試跑

不會動到網站和帳本。它用假收據測速度，同時每 0.3 秒開一次網站，看有沒有變慢。跑完會刪掉自己的映像檔。

```bash
bash server-test/run.sh
```

## 備份與還原

每天把所有帳本寄到 `LEDGER_BACKUP_TO`，附件是 `ledger-日期.json.gz`。沒有變動的日子不寄，寄失敗會每小時重試。備份包含收據明細和 Drive 連結，不包含登入狀態和照片。

還原只能放進空的資料庫，不會蓋掉現有的帳。先停掉網站，在主程式的資料夾執行：

```bash
docker compose run --rm -T siyu python -m projects.ledger.backup < ledger-2026-12-25.json.gz
```

Node 版的 `duck.db` 是較新的 DuckDB 寫的，這裡打不開，要用它的備份檔還原。兩版的備份格式相同。

## 記帳規則

### 設定

- **Trip**：選預設貨幣、結算貨幣、旅行人數與成員
- **Daily**：選預設貨幣、結算貨幣、平常所在時區
- 開始日期可以不填，之後也能在帳本列表直接改
- 成員填了 email，就能用那個 email 登入同一本帳
- 結算貨幣預設台幣，帳本建立後不能改，因為每筆匯率都是換算成它

### 每一筆

| 欄位 | 說明 |
|---|---|
| 名稱 | 可以中英文混寫 |
| 金額、貨幣 | 記原幣，自動帶入預設貨幣 |
| 類別 | 可以不填，會列在 Uncategorized |
| 誰付的 | 一個人時自動填自己。可以選好幾個人，再填各自付多少，留空的人自動補足剩下的金額 |
| 算誰的 | 所有人平分，或只算某一個人 |
| 匯率 | 依消費日期自動帶入，可以手改 |
| 時間 | 同時記消費地時間和平常所在時區的時間，後者用來對照信用卡 |

### 匯率

來源是 [Frankfurter](https://frankfurter.dev)，每筆都標明來源與日期。這是參考匯率，不是銀行牌告價。台灣銀行的牌告沒有 DKK、PLN、CZK、HUF，所以沒有用它。想要和信用卡帳單一致，就在那一筆改成銀行實際的匯率，來源會標成 Manual。

### 結算

- **已付**：這個人先付出去的錢加總
- **應負擔**：個人支出算全額，共同支出除以人數
- **差額** = 已付 − 應負擔。正數要收錢，負數要付錢
- 轉帳付清後可以勾 **Paid**，同一本帳的人都看得到。之後帳目有變，已付的金額會先扣掉，只列出還差多少
- 除不盡的 0.01 會寫明算在誰身上
- 共同支出除以帳本裡的所有人，中途加人會連之前的共同支出一起重新平分

波羅的海那趟的實際數字，也是自動測試的一部分：

```text
第一步：各自付了多少
  F 已付    12635.65
  Y 已付    10869.01
  合計      23504.66

第二步：除以人數
  23504.66 ÷ 2 = 11752.33

第三步：已付減應負擔
  F  12635.65 − 11752.33 = +883.32
  Y  10869.01 − 11752.33 = −883.32

結果：Y 轉給 F 883.32 DKK
```

### 個人實際花費

自己的個人支出，加上共同支出中自己分攤的部分。誰先墊錢不影響這個數字。

### 類別

一條規則可以把一筆帳按比例拆到多個類別，例如 Supermarket 是 50% Food、50% Drinks。改規則會套用到同一本帳裡已經記的帳。

## 還沒做

- AI 自動歸類
- 同時並列多種結算貨幣
- 沒有網路時記帳
- 每一筆各自選擇由哪幾個人平分
