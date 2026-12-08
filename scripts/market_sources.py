"""官方統計的來源網址與公開 CSV 欄位。"""
FRED = ("SP500", "VIXCLS", "DGS10", "DFF", "DEXTAUS")
GROUPS = ("dealer", "trust", "foreign")
INDEX = ("tw_index", "otc_index")
DAILY = ("tw_institution", "otc_institution", "tw_margin", "otc_margin")
COLUMNS = {
    **dict.fromkeys(INDEX, ("close", "change_points", "turnover_twd")),
    **dict.fromkeys(DAILY[:2], ("dealer_net_twd", "trust_net_twd", "foreign_net_twd", "total_net_twd")),
    **dict.fromkeys(DAILY[2:], ("financing_units", "short_units", "financing_thousand_twd")),
    "tx_oi": tuple(f"{group}_{side}" for group in GROUPS for side in ("long", "short", "net")),
    **dict.fromkeys(FRED, ("value",)),
}
def endpoint(name, start, end):
    tw = "https://wwwc.twse.com.tw/rwd/zh/"
    otc = "https://www.tpex.org.tw/www/zh-tw/"
    day = start.strftime("%Y%m%d")
    slash = start.strftime("%Y/%m/%d")
    if name in FRED:
        return f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={name}&cosd={start}"
    return {
        "tw_index": tw + f"afterTrading/FMTQIK?date={day}&response=json",
        "otc_index": otc + f"afterTrading/tradingIndex?date={slash}&response=json",
        "tw_institution": tw + f"fund/BFI82U?dayDate={day}&type=day&response=json",
        "tw_margin": tw + f"marginTrading/MI_MARGN?date={day}&selectType=MS&response=json",
        "otc_institution": otc + f"insti/summary?date={slash}&response=json",
        "otc_margin": otc + f"margin/balance?date={slash}&response=json",
        "tx_oi": ("https://www.taifex.com.tw/cht/3/futContractsDateDown?"
                  f"queryStartDate={slash}&queryEndDate={end:%Y/%m/%d}&commodityId=TXF"),
    }[name]

# 容忍值是本系統的檢查政策，以美國發布營業日計。
# SP500/VIXCLS 為收盤序列；FRED 隔日取得資料仍可能晚於台北晚間排程。
# https://fred.stlouisfed.org/series/SP500  https://fred.stlouisfed.org/series/VIXCLS
# H.15 每營業日、EFFR 次營業日發布；H.10 每週首個營業日發布前週資料。
# https://www.federalreserve.gov/releases/h15/  https://www.newyorkfed.org/markets/reference-rates/effr
# https://www.federalreserve.gov/releases/h10/
FRED_GRACE = {"SP500": 1, "VIXCLS": 1, "DGS10": 1, "DFF": 1, "DEXTAUS": 1}


# 幾個交易日以內的 FRED 落後只記錄、不讓整個工作失敗（2026-12-08）。
# 這五個系列是研究用的背景資料，不進任何買賣判斷；FRED 本身常晚一兩天，而 GitHub 排程的
# 啟動時間每天不同，一落在 FRED 更新前就整個工作失敗、寄一封失敗信（12/02、12/03、12/04、12/08 共四封）。
# 超過這個天數才代表「真的壞了、要換來源」，那時照舊失敗。
# DEXTAUS 一週才發布一次、預期日每週一次跳 5 個交易日：10 代表錯過第三次發布（最後一筆觀測約三週後）時失敗。
FRED_FAIL_AFTER = {"SP500": 5, "VIXCLS": 5, "DGS10": 5, "DFF": 5, "DEXTAUS": 10}

# 每個來源每輪最多補幾個交易日；0 關閉。
TRICKLE_LIMIT = 20

# 期交所三大法人期貨表只提供近三年；更早的日期回傳非 CSV 頁面，永遠補不到。
# 證據：2026-11-25 回補 2023-11-01..23 全部失敗，2023-11-24 起有資料。
SOURCE_YEARS = {"tx_oi": 3}


def oldest_servable(name, today):
    """來源還提供的最早日期；沒有保存期限的來源回 None。"""
    years = SOURCE_YEARS.get(name)
    if years is None:
        return None
    try:
        return today.replace(year=today.year - years)
    except ValueError:  # 2/29
        return today.replace(year=today.year - years, day=28)
