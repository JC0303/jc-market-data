# CLAUDE.md — jc-market-data

這份檔案每次在這個 repo 開工都會自動載入。

## 這個 repo 是公開的

任何人都讀得到這裡的每一個檔案和每一筆歷史紀錄。這裡只放官方公開的市場資料和抓資料的程式，
讓試算表可以用公開網址讀取。

**絕對不可以放進來的東西**（包含 commit 訊息、註解、測試資料、這份檔案）：
個人的部位、股數、成本、金額、投資決定與規則、待辦清單、券商或銀行資訊、任何 API 金鑰、token、密碼。
這些只屬於私有的 `jc-investing-data`。待辦清單也在那邊，不要在這裡另開清單。

2026-12-10 起這個 repo 掛在 claude.ai「JC Investing」專案上，討論串可以直接推送到這裡。
推上來就是公開，刪掉也還留在歷史裡，所以推之前一定要先檢查。

## 修東西的規則

1. 先寫一個「修之前會失敗」的測試，放在 `tests/`。沒有這個測試就不算修好。
2. 修。
3. 推之前兩個都要過（和 `.github/workflows/guard.yml` 跑的一樣）：
   ```sh
   pip install --quiet pytest requests holidays==0.109
   python scripts/check_public.py
   python -m pytest tests -q
   ```
   `check_public.py` 沒過就停下來，不可以改它的清單或關鍵字來讓它通過；先弄清楚是什麼東西不該出現在這裡。
4. 全過才合併進 main 並推上去（專案擁有者 2026-12-10 同意；GitHub Actions 只跑 main）。
   推之前先 `git pull origin main`；排程每天會寫入 main，推送被拒就重拉再合併，不要強推。

## 判斷標準

抓不到或檢查不過的資料，保留上一份並在 `status.csv`／`freshness.csv` 寫明原因。
不可以用舊資料、推估值、內插值或往前帶的數字去填，也不可以把失敗寫成正常。

## 絕對不做

- 在 Claude 的終端機直接抓 twse.com.tw 等資料來源（代理會擋）。抓資料只能透過 GitHub Actions 驗證。
- 新增 Claude 排程。修改 workflow 的排程時間之前先跟專案擁有者確認。

## 溝通

一律白話繁體中文（台灣）。不貼程式輸出，不用 GitHub Issues。
