# AGENTS.md — 給 Codex（與任何非 Claude 的 AI 代理）的工作說明

建立：2026-12-21。**這份是摘要與入口，不是規則本身。** 規則的唯一來源是本 repo 的 `CLAUDE.md`、`README.md` 與 `scripts/check_public.py`。
不一致時以那些檔案為準，並在你的交付裡寫出哪一句不一致。

整個專案的完整說明（目的、三個 repo 的分工、所有排程、規則位置、工作方式、你能做與不能做的事）寫在私有 repo `JC0303/jc-investing-data` 的 `AGENTS.md`。
你有權限就先讀那一份；**那份裡的內容一個字都不可以搬進這個 repo**。

## 1. 這個 repo 是公開的

任何人都讀得到這裡的每一個檔案和每一筆歷史紀錄。推上來就是公開，刪掉也還留在歷史裡。
這裡只放**官方公開的市場資料**和抓資料的程式，讓試算表可以用公開網址（`IMPORTDATA`）讀取。

**絕對不可以放進來的東西**（包含檔案、commit 訊息、分支名、註解、測試資料、PR 文字）：
任何個人的部位、股數、成本、金額、投資決定與規則、待辦清單、券商或銀行資訊、任何 API 金鑰、token、密碼。
這些只屬於私有 repo。待辦清單也在那邊，不要在這裡另開清單或 Issues。

## 2. 資料與排程（GitHub Actions，台北時間）

| workflow | 觸發 | 產出 |
|---|---|---|
| `tw.yml` | 排程寫週一至五 18:05、每月 12 日 18:35，實際約隔天 01:05–04:40；改到抓價程式時 | `data/tw/`（TWSE／TPEx 日行情與本益比、MOPS 月營收）、`freshness.csv`、`status.csv` |
| `market.yml` | 排程寫週一至五 18:40，實際約隔天 01:20–05:10 | `data/market/`（指數、法人、信用交易、台指期未平倉、FRED 序列）、`status.csv`、`freshness.csv`；`results/market_gap_weekly.csv`（每週缺日數，2026-12-22 起自動寫） |
| `sec.yml` | 排程寫週一 05:17，實際約 08:20–10:45（12/14 拖到 17:30）；改到相關程式時 | `data/sec_revenue.csv`、`data/sec_revenue_status.csv`（最近一次有沒有更新成功、指數成分股缺哪幾家）、`data/us/`（S&P 500／400／600、Nasdaq-100 名單）、`data/fin/`（台股、美股每家公司的財報，讀法見 README「全部公司的財報」；先看 `data/fin/status.csv`） |
| `guard.yml` | 每次 push／PR | `scripts/check_public.py` ＋ 全部測試 |

GitHub 免費排程會晚 3–10 小時（上表為 2026-12-17 到 2027-01-02 的紀錄）；資料新不新鮮看 `freshness.csv`／`status.csv`，不要看排程時間。
**不要新增排程，也不要改任何 workflow 的排程時間**（要改就寫成建議）。

## 3. 判斷標準

抓不到或檢查不過的資料：保留上一份，並在 `status.csv`／`freshness.csv` 寫明原因。
不可以用舊資料、推估值、內插值或往前帶的數字去填，也不可以把失敗寫成正常。

刻意設計、不是錯誤的行為（不要「修」掉）：FRED 序列在容忍的發布時差內寫 NORMAL_LAG；同一個 STALE 只讓工作失敗一次；
落後在 5 個交易日內（DEXTAUS 10 個）只寫 STALE 不失敗（門檻 `scripts/market_sources.py` 的 `FRED_FAIL_AFTER`）。台股來源沒有這個寬限。
第一次抓取沒成功、同一輪補抓到當天資料時，`scripts/recheck.py` 會改記 OK 並註明；當天仍缺就照舊失敗（2026-12-25）。
涓流回補每來源每次最多 `TRICKLE_LIMIT`（預設 20），首個 307／429 就停並寫進 `results/r6_307_diagnosis.md`（允許的輸出）。細節見 `README.md`。

## 4. 改程式的規則

1. 先在 `tests/` 寫一個「修之前會失敗」的測試。
2. 修。
3. 推之前兩個都要過（和 `guard.yml` 一樣）：
   ```sh
   pip install --quiet pytest requests holidays==0.109
   python scripts/check_public.py
   python -m pytest tests -q
   ```
   沒裝 `holidays==0.109` 時有 5 個測試模組會在收集階段失敗，那不是程式壞了。
   `check_public.py` 沒過就停下來。**不可以改它的允許清單或關鍵字來讓它通過**；先弄清楚是什麼東西不該出現在這裡。
4. 推到 `codex/<主題>-<YYYYMMDD>` 分支，不要推 `main`、不要合併、不要強推。合併由 Claude 驗證後做。

## 5. 不可以做

- 在你的環境直接抓 twse.com.tw、tpex、MOPS、TAIFEX、FRED 等來源來產生要 commit 的資料。抓資料只能透過 GitHub Actions 驗證。
- 讀取、要求或寫出任何金鑰（`FRED_API_KEY`、`SEC_UA` 只存在 Actions secrets）。
- 新增檔案到 `data/` 而沒有經過 `check_public.py` 的允許清單（允許清單的變更由 Claude 審查）。
- 開 GitHub Issues 或在公開位置留下任何關於使用者本人的資訊。

## 6. 溝通

你的報告寫給會驗證你的 Claude 看，繁體中文（台灣），每項發現附檔名與行號、會出錯的具體情境、怎麼重現、跑過的指令與測試結果。
