"""2026-12-09: the spreadsheet's 上櫃行情 tab went #N/A.

Google's IMPORTDATA refuses files above about 2 MB ("Resource at url contents exceeded
maximum size"). tpex_close.csv for 2026-12-08 was 2,007,952 bytes (12/07: 1,993,825, just
under). About 12,750 of its ~13,800 rows are warrants (six-character codes starting with 7, e.g. 700123 or 72572U),
which no screen uses; they were 1.85 MB of the file. With the tab broken, all 897 OTC stocks
showed up as "no trading data" in the screen, three days before the monthly scan.

The public copy now leaves out warrant rows. Every other row (stocks, ETFs, ETNs,
preferreds), the title and date lines, the header and the footer stay as received.
"""
import datetime as dt

from scripts import fetch_tw

HEAD = ('上櫃股票行情(含等價、零股、盤後、鉅額交易)\r\n資料日期:115/12/08\r\n'
        '"代號","名稱","收盤","漲跌","開盤","最高","最低","均價","成交股數","成交金額(元)","成交筆數",'
        '"最後買價","最後買量(千股)","最後賣價","最後賣量(千股)","發行股數","次日參考價","次日漲停價","次日跌停價"\r\n')
KEEP = [
    '"006201","元大富櫃50","31.18","+0.18","29.79","31.50","29.79","30.90","1","1","1","1","1","1","1","1","1","1","1"\r\n',
    '"020018","統一微波 ETN","10.10","0.00","10.10","10.10","10.10","10.10","1","1","1","1","1","1","1","1","1","1","1"\r\n',
    '"8299","群聯","1,000.00","+5.00","995.00","1,005.00","990.00","1,000.00","1","1","1","1","1","1","1","1","1","1","1"\r\n',
    '"6206","飛捷","113.00","-1.00","114.00","114.00","112.00","113.00","1","1","1","1","1","1","1","1","1","1","1"\r\n',
    '"00687B","國泰20年美債","30.00","0.00","30.00","30.00","30.00","30.00","1","1","1","1","1","1","1","1","1","1","1"\r\n',
]
WARRANT = ('"7{:05d}","群聯元大5A購01","1.23","+0.01","1.20","1.25","1.20","1.22","10,000","12,200","5",'
           '"1.22","10","1.24","20","5,000,000","1.23","2.50","0.01"\r\n')
FOOT = ('\r\n"註：ETF證券代號第六碼為K、C者，表示該ETF以外幣交易。"\r\n上櫃家數,"900",\r\n'
        '總成交金額,"153,104,777,036",\r\n')


def source(n_warrants):
    rows = KEEP[:2] + [WARRANT.format(i) for i in range(n_warrants)] + KEEP[2:]
    return (HEAD + "".join(rows) + FOOT).encode("cp950")


GOOGLE_IMPORT_LIMIT = 2_000_000  # observed: 1,993,825 bytes imported, 2,007,952 did not


def test_a_day_like_2026_12_08_stays_far_below_the_import_limit():
    # 12/08 had 12,753 warrant rows; real rows are longer than this sample, so use more of them
    body = source(16_000)
    assert len(body.decode("cp950").encode("utf-8")) > GOOGLE_IMPORT_LIMIT   # what was stored before
    stored = fetch_tw.stored_bytes("tpex_close", body)
    assert len(stored) < GOOGLE_IMPORT_LIMIT // 4


def test_only_warrant_rows_are_left_out():
    text = fetch_tw.stored_bytes("tpex_close", source(3)).decode("utf-8")
    assert "購01" not in text and '"700000"' not in text
    assert "72572U" not in fetch_tw.stored_bytes("tpex_close", source(0) + WARRANT.format(0).replace('"700000"', '"72572U"').encode("cp950")).decode("utf-8")
    for row in KEEP:
        assert row in text
    assert text.startswith(HEAD) and text.endswith(FOOT)


def test_date_and_freshness_still_come_from_the_bytes_as_received():
    assert fetch_tw.parse_data_date("tpex_close", source(3))[0] == dt.date(2026, 12, 8)


def test_four_digit_codes_starting_with_7_are_stocks_and_stay():
    row = '"7703","銳澤","12.00","0","12","12","12","12","1","1","1","1","1","1","1","1","1","1","1"\r\n'
    body = (HEAD + row).encode("cp950")
    assert row in fetch_tw.stored_bytes("tpex_close", body).decode("utf-8")


def test_pe_file_is_not_filtered():
    body = (HEAD + WARRANT.format(1)).encode("cp950")
    assert "購01" in fetch_tw.stored_bytes("tpex_pe", body).decode("utf-8")
