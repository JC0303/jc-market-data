# jc-market-data

Public copies of official market data, refreshed by GitHub Actions:

- `data/tw/` — TWSE / TPEx daily quotes and P/E, MOPS monthly revenue (weekdays; set for 18:05 Taipei, GitHub usually starts it 01:05-04:40 the next morning). `freshness.csv` says whether each day's files are current: `INCOMPLETE` means the last run stopped half way; `HOLIDAY_SUSPECT` is only used when a single session is missing (published closures are in `scripts/tw_calendar.py`).
- `data/fin/` — full statements (income, balance sheet, cash flow) of every listed Taiwan and US company (Mondays; see below).
- `data/sec_revenue.csv` — latest-quarter revenue and net income from the SEC XBRL frames API (Mondays). Read `data/sec_revenue_status.csv` first: whether the last attempt worked (`OK`, `REFUSED`, `FAIL`), when the file was last updated, and which index members have no figure. A company whose full revenue cannot be read is left out and named there, never filled in.
  Since 2026-12-24 `revenue` is the company's whole revenue or the company is left out: the largest revenue tag that can be compared with last year; for banks net interest plus other income. Companies the frames API leaves out, or shows only in part, are taken from `data/fin/us_periods.csv` of the previous weekly run (`revenue_concept` ends with `(full statements)`).

Only public market data lives here. `scripts/check_public.py` runs before every commit and blocks anything else, including any API key, token or password (`scripts/secret_scan.py`, added 2026-11-28).

## 大盤日資料

GitHub Actions 每週一至五更新 `data/market/`（排程寫台北 18:40，實際約隔天 01:20–05:10）。每列保留官方觀測日 `date`、來源網址 `source_url` 及抓取時間 `fetched_utc`。金額以欄名指定幣別及單位。

| 檔案（.csv） | 資料內容 |
|---|---|
| tw_index、otc_index | 加權指數、櫃買指數的收盤點位、漲跌點數及成交金額（新臺幣元） |
| tw_institution、otc_institution | 上市、上櫃的自營商、投信、外陸資與官方合計買賣超（元）。自營商包含避險，外陸資排除外資自營商 |
| tw_margin、otc_margin | 上市、上櫃的融資餘額、融券餘額及融資金額（仟元）。數量沿用官方交易單位，上櫃以張計 |
| tx_oi | 臺股期貨 TX 三類法人各自的多方、空方、多空淨未平倉口數 |
| SP500、VIXCLS | FRED 的 S&P 500 與 VIX 收盤指數 |
| DGS10、DFF | 美國十年期公債固定到期殖利率與有效聯邦基金利率（百分比） |
| DEXTAUS | 每一美元兌新臺幣元數 |
| status | 各來源的檔內最新日、本次實際觀測日、預期日、是否新鮮、保留舊檔、錯誤原因、歷史起日及列數。台灣法人、信用與期貨另列相對指數檔的缺日數 |
| freshness | 本次整體判定及異常來源 |

使用資料時先讀 `freshness.csv` 和 `status.csv`。INCOMPLETE 代表這次執行中途停掉，FAIL 代表請求或解析失敗，STALE 代表觀測日落後。這兩種情況保留該來源原檔，排程以非零狀態結束。唯一例外（2026-12-07）：FRED 序列的同一個 STALE（觀測日、預期日都和上一輪相同）在排程執行時只讓工作失敗一次，之後 status.csv 與 freshness.csv 仍寫 STALE、執行紀錄留一則警告，但不再以非零結束；落後擴大、變成 FAIL、手動執行，都照舊非零。2026-12-08 再加一條，和怎麼啟動無關（排程與手動都適用，所以上面「手動執行照舊非零」只指重複警示那一條）：FRED 五個序列（研究用背景資料，不進買賣判斷）落後在 5 個交易日以內（DEXTAUS 10 個，約等於錯過第三次每週發布）時，狀態照樣寫 STALE、執行紀錄留警告，但不以非零結束；超過才失敗。門檻在 scripts/market_sources.py 的 FRED_FAIL_AFTER。台股來源沒有這個寬限。已知行為：一個系列如果一直在更新、只是長期晚幾天，不會失敗，只會每天在狀態檔寫 STALE。台灣各來源都成功回應且一致停在同一較早日，列為 HOLIDAY_SUSPECT；美國各序列另依紐約時區檢查。可用 `python scripts/fetch_market.py --backfill-from 2023-11-01` 依官方日期回補。各檔實際涵蓋日期、缺口及發布時差見[端點實測報告](docs/market_overview_report.md)。

2026-11-25 更新：FRED 已驗證的觀測會寫入原始資料日。NORMAL_LAG 表示在該序列容忍的發布時差內，超過才列 STALE。各序列政策與官方發布依據在 `scripts/market_sources.py`。上市信用交易官方回覆當日尚無資料會列 WAITING；未公布日列在 status.csv 的 pending_dates，下次執行會再查。當日狀態與三年歷史缺日數分開記錄。

每次每日抓取寫出狀態後，涓流回補會從各來源最早的缺日開始，處理上市法人、上市融資融券與台指期。三者各自受 `market_sources.TRICKLE_LIMIT` 限制，預設 20，設為 0 則不發送回補請求。首個 307 或 429 會停止該來源，並把診斷附在 `results/r6_307_diagnosis.md`。請以 status.csv 的 result 判讀每日資料；backfill_result、backfill_attempted、backfill_added、backfill_error 分別記錄本輪回補狀態、已查日期數、新增日期數及原因。2026-11-26 起：repo secret `FRED_API_KEY` 存在時，五個 FRED 序列改走官方 API（api.stlouisfed.org），金鑰只在執行時讀取，公開資料的 source_url 與錯誤訊息都只記公開的 fredgraph.csv 網址；沒有金鑰時沿用 fredgraph.csv。FRED 的連線與讀取逾時最多重試兩次，各等候 10 秒與 20 秒，單次讀取上限 90 秒。

2026-12-25 起：涓流回補之後由 `scripts/recheck.py` 重新判定，工作成敗改在這一步決定。第一次請求沒成功、但同一輪補抓真的拿到預期交易日那一列（官方當日網址、這一輪抓取、數值驗證通過）時，`status.csv` 改記 OK，`error` 留下第一次沒成功的原因，`freshness.csv` 的 note 也會註明。當天仍缺、上市信用交易還有待補日、或有其他來源沒過，照舊 FAIL／STALE 並以非零結束。上櫃與指數不在涓流回補範圍，不適用。

2026-12-22 起：每次涓流回補後，`scripts/gap_log.py` 會更新 `results/market_gap_weekly.csv`，每週每個來源一列（該週最後一次的缺日數、和上一次有紀錄的週相差多少、回補結果）。整週沒有紀錄、或指數日曆當天沒更新，都寫「量不到」，不填數字。出現新缺日（該週內持續顯示）、讀不到缺日數、或回補連續 3 次以上沒成功時，`freshness.csv` 的 note 會多一段「歷史缺日 FAIL」，verdict 不變。11/23 到 12/21 各週是從當時已提交的 `status.csv` 逐版重播得到的實測值。

## 美股名單（data/us）

2026-12-07 起：`data/us/sp500.csv`、`sp400.csv`、`sp600.csv` 是 S&P 500／中型 400／小型 600 的成分股名單（代號、名稱、GICS 產業等五欄），每週一隨 SEC 工作更新。來源是維基百科三個清單頁的成分股表（二手來源；官方名單屬 S&P Dow Jones Indices，沒有免費版）。原因：試算表原本直接用 IMPORTHTML 讀維基百科，S&P 400 那一頁長大到超過 Google 的匯入上限後整份讀不到，美股初篩少了 400 檔卻沒有任何警示。抓不到或檢查不過（列數不在合理範圍、代號重複或格式不對、產業不是 GICS 11 類）時保留上一份，原因寫在 `data/us/status.csv`；上一份超過 35 天才讓工作失敗。

2026-12-09 起另有 `data/us/ndx.csv`：Nasdaq-100 成分股（約 101 列，Alphabet 兩種股票都列）。美股初篩原本只涵蓋 S&P 1500，不在裡面的 Nasdaq-100 大型股（ASML、ARM 等外國公司與新加入的成分股）從來沒被篩過。來源是維基百科 Nasdaq-100 頁的成分股表；那張表用 ICB 產業分類（不是 GICS），所以這個檔的欄位是 Symbol、Security、Sector、Sub-Industry、Classification，最後一欄註明是 ICB 還是 GICS。檢查與保留上一份的規則和另外三份相同。

## 全部公司的財報（data/fin，2026-12-22 起）

每週一隨 SEC 工作更新，台股、美股**每一家**上市公司的損益表、資產負債表、現金流量表重點數字。只放官方申報的數字，或同一個科目申報數字的相加減（例如全年減前三季，欄位 `derived` 會列出是哪幾欄）。量不到就留空白，不推估、不沿用舊值。

| 檔案 | 內容 |
|---|---|
| status.csv | **先讀這個。** 每個市場一列：這次有沒有成功、上市公司幾家、有數字幾家、最新一期已到幾家、落後幾家、完全沒有幾家 |
| tw_latest.csv、us_latest.csv | 每檔一列，最新一期加近十二個月合計（`_ttm`）。`status`：OK＝已是最新一期；BEHIND＝公司已申報更新的財報，但這裡還沒有；LATE＝公司自己很久沒有公布新財報（季報超過 200 天、年報超過 550 天），數字是舊的；NO_DATA＝沒有可用的財報；`missing`＝重要但量不到的欄位 |
| tw_periods.csv、us_periods.csv | 每家最近 9 季（Q）、興櫃的上半年（H）與最多 4 個會計年度（FY） |

- 金額是原幣的「元」（台股新台幣；美股看 `currency`，外國公司可能是歐元、人民幣等，不可直接相加或排名）。
- `basis`＝FY 的公司（多半是只交年報的外國公司）那一列的營收、獲利是**全年**，不是一季。
- `revenue_yoy_pct` 只在兩期用同一個營收科目、而且去年同期大於零時才算。
- `diluted_shares` 是該季申報的稀釋加權平均股數；最新一季剛好是會計年度最後一季時，公司只申報全年平均，這裡放的就是全年平均。台股沒有這個欄位，一律空白。
- `capex` 是正數；`free_cash_flow_ttm`＝近十二個月營業現金流減資本支出。
- 美股來源：SEC 的 companyfacts 與 submissions 兩個整包檔；整包檔漏掉的 10-Q／10-K（公用事業、REIT 常見）直接讀那份申報。範圍是在交易所掛牌的公司，不含 OTC；外國公司多數只有年報（`basis`＝FY），少數自願用標準格式申報季報的才有單季。只採用財務報表類的申報（10-Q、10-K、20-F、40-F、6-K、8-K），不採用股東會委託書裡的薪酬表。
- 台股來源：公開資訊觀測站每季的 iXBRL 整包檔。上市、上櫃為主，興櫃另外列（只交半年報，上半年那期 `basis`＝H，營收與獲利是**半年**合計）。金融業沒有存貨、資本支出、借款這類欄位，空白不列入 `missing`；銀行與金控的 `revenue` 是「淨收益」，保險公司是「保險收入」。興櫃與申報期限前的公司，OK 指依法應該已公布的最新一期。
- `debt_current`＋`debt_noncurrent` 是分開申報的有息負債；公司只申報一個長期負債總數時看 `long_term_debt_total`（已含一年內到期的部分，不可再加 `debt_current`）。台股負債表上沒有借款那幾行的公司，這幾欄是空白。
- 2026-12-23 起補的欄位（只用公司申報的數字，不推估）：
  - `total_liabilities`：很多大公司不印負債總額。沒有申報時用「總資產 − 全部權益 −（可贖回的）暫時權益」算出，`derived` 會列 `total_liabilities`（latest 檔也有這一欄）。用有申報負債總額的約 1,180 家大型公司對過，約 99% 差距在 1% 以內；其餘因特別股或權益標籤不標準，可能偏高也可能偏低。
  - `pretax_income`、`interest_expense`（近十二個月是 `_ttm`）：嬌生、默克、IBM 等公司不公布營業利益。需要營業獲利時可用「稅前利益＋利息費用」當息稅前利益，但它**包含投資損益和一次性項目，不等於營業利益**，不可和別家的 `operating_income` 直接混比。利息費用曾用負數申報（正負號不一致）時 `interest_expense_ttm` 留空白；這兩欄空白不會列在 `missing`。單季 `interest_expense` 出現負數就不可用。台股沒有 `pretax_income`，一律空白。
  - `capex`：公司只申報一種資本支出科目時才採用較窄的科目（禮來、Verizon）；同時申報好幾種的（石油公司、航空公司等）仍空白，因為加起來可能重複或漏算。採較窄科目的公司可能另有軟體等支出沒算到，自由現金流可能偏高，要據以行動前核對財報。
  - 近十二個月合計：年報和季報用不同標籤申報同一行時，至少兩期數字完全相同、而且從來沒有不一致，才接起來。
- `shares_vs_newest`（在 periods 檔）：有數字代表那一列的每股盈餘與股數和最新一期**不是同一個基準**（股票分割，或大量增發、註銷），例如 BKNG 24.33 是 25 比 1 分割加上買回。數字是股數變動的倍數，不一定全是分割。這些列的每股數字不可直接和最新一期比較；這裡只標示、不換算。**空白不代表基準一定相同**：單次變動小於 1.45 倍（例如 5 比 4 分割）或股數空白的列不會標示。
- `split_factor`、`eps_diluted_adj`、`diluted_shares_adj`（在 us_periods.csv，2026-12-24 起）：**跨期比較每股盈餘或股數時用 `_adj` 這兩欄**，它們已換成和公司最新一份財報同一個股數基準。`split_factor`＝那一列的 1 股等於現在的幾股（1＝沒有分割要換算，10＝1 拆 10，0.05＝20 併 1）。換算倍數只取自公司自己的申報：同一期間在分割前後各申報一次，兩個數字相除。**`_adj` 空白＝量不到**：沒有這一期的股數與每股盈餘，或申報裡看不出兩期是不是同一個基準（例如配股 10%、兩次分割分不開），這時不可拿原始數字和最新一期比。最新一份財報之後才分割的，這裡還看不到，今天的股價可能已是另一個基準。台股沒有做這個換算，三欄一律空白。
- `debt_status`、`debt_at_least`、`debt_note`（在 latest 檔，2026-12-24 起）：**看負債先看這三欄。** `FILED`＝一年內到期與長期兩個數字都有申報；`PARTIAL`＝只找到一部分，`debt_at_least` 是「至少這麼多」，不是總額；`UNKNOWN`＝找不到負債數字，**不是零負債**，`debt_at_least` 直接寫 UNKNOWN（不留空白，避免被當成 0）；`FINANCIAL`＝銀行保險，不和一般公司比。`debt_note` 寫缺哪一塊，或數字取自哪個其他標籤。
- `long_term_debt_total` 照公司的標籤放，少數公司（例如 ADBE）填的數字其實不含一年內到期的部分，跨公司比負債前要核對財報。
- 財報新聞稿已出、10-Q／10-K 還沒送件的公司（例如 12 月中的 ADBE）在這裡仍是上一季，`status` 會是 OK，因為這裡以正式送件為準。
- 公司事後重編（賣掉事業、合併、換會計準則；台股 2026-12-23 起也檢查，差 0.5% 以上才算重編）而兩期基礎不同時，不相減，留空白；`missing` 出現 `revenue_basis_conflict` 表示全年與四季加總對不起來（多半是賣掉或分割事業），這時近十二個月營收、營業利益留空白，也不可直接比歷史。公司換了申報主體（例如改成新控股公司）時，舊主體的歷史不會接上，近十二個月合計是空白。
- 同一家公司有多檔股票（GOOG、GOOGL）時，`us_latest.csv` 每檔一列，`us_periods.csv` 只存一份，用 `company_id` 對。
- 應收帳款讓售、可轉債條件、客戶集中度等寫在附註文字裡的事，不在這些檔案裡，仍要讀財報本文。
- `net_income` 是歸屬母公司股東的淨利；公司有申報這個數但算不出該期時留空白，不會改放含少數股權的淨利。明顯標錯期間或單位（差 500 倍以上）的申報值不採用。
- status.csv 一開始就先寫 FAIL，全部做完才改成 OK，所以中途當掉或被中斷都看得出來。只有整個工作被 GitHub 中止時狀態檔不會更新，因此另外要看 `last_ok_utc` 是否超過 14 天。
- 不到九成的公司拿到最新一期，或 SEC 的申報清單超過 10 天沒更新，也算失敗。
- 任何一個來源失敗：保留上一份檔案、status.csv 寫 FAIL 與原因、工作以失敗結束。檔數比上一份明顯變少也算失敗。
