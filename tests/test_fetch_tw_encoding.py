"""2026-12-07: OTC company names were unreadable in the spreadsheet.

TPEx serves its CSV files in Big5. They were stored as received, and the spreadsheet
reads public files as UTF-8, so every OTC name in the screening result was mojibake
(群聯 showed as "¸sÁp", the date line as "¸ê®Æ¤é´Á:115/12/04"). Numbers were fine,
but a screening list nobody can read is not usable.
"""
import datetime as dt

from scripts import fetch_tw

BIG5 = ("上櫃股票個股本益比、殖利率、股價淨值比(依日期查詢)\r\n資料日期:115/12/04\r\n產業類別:全部產業\r\n"
        "股票代號,公司名稱,本益比,每股股利(註),股利年度,殖利率(%),股價淨值比,財報年/季\r\n"
        '"8299","群聯            ","5.08","23.20000000","114","1.32","3.26","115Q3"\r\n'
        '"6488","環球晶          ","18.41","7.00000000","114","1.21","2.12","115Q3"\r\n').encode("cp950")


def test_what_the_spreadsheet_saw_before():
    # Reading the stored Big5 bytes the way the spreadsheet does loses every name.
    as_seen = BIG5.decode("utf-8", errors="replace")
    assert "群聯" not in as_seen and "資料日期" not in as_seen


def test_tpex_files_are_stored_readable():
    for name in ("tpex_pe", "tpex_close"):
        text = fetch_tw.stored_bytes(name, BIG5).decode("utf-8")      # strict: must be valid UTF-8
        assert "群聯" in text and "環球晶" in text and "資料日期:115/12/04" in text


def test_numbers_columns_and_line_breaks_are_untouched():
    text = fetch_tw.stored_bytes("tpex_pe", BIG5).decode("utf-8")
    assert text == BIG5.decode("cp950")
    assert text.count("\r\n") == 6 and '"8299"' in text and '"5.08"' in text


def test_other_sources_are_stored_byte_for_byte():
    utf8 = "日期,證券代號,證券名稱\n1151204,2330,台積電\n".encode("utf-8-sig")
    for name in ("bwibbu_all", "stock_day_all", "mops_rev_L", "mops_rev_O"):
        assert fetch_tw.stored_bytes(name, utf8) == utf8


def test_date_is_still_read_from_the_bytes_as_received():
    assert fetch_tw.parse_data_date("tpex_pe", BIG5)[0] == dt.date(2026, 12, 4)


def test_a_byte_that_is_not_big5_does_not_stop_the_fetch():
    out = fetch_tw.stored_bytes("tpex_pe", BIG5 + b"\xff\xfe\r\n")
    assert "群聯" in out.decode("utf-8")


def test_main_stores_through_this_function():
    import inspect
    assert "write_bytes(stored_bytes(name, body))" in inspect.getsource(fetch_tw.main)
