import csv
import datetime as dt
import json
from pathlib import Path

import pytest

from scripts import fetch_market as market

FIX = Path(__file__).parent / "fixtures/market"
DAY = dt.date(2026, 11, 23)
NOW = dt.datetime(2026, 11, 23, 19, tzinfo=market.TPE)
STAMP = "2026-11-23T11:00:00+00:00"


def fixture(name):
    ext = "csv" if name in market.FRED or name == "tx_oi" else "json"
    return (FIX / f"{name}.{ext}").read_bytes()


def getter(changes=None):
    changes = changes or {}

    def read(url):
        for name in market.COLUMNS:
            template = market.endpoint(name, DAY, DAY)
            if (url.split("?")[0] == template.split("?")[0]
                    and (name not in market.FRED or f"id={name}&" in url)):
                body = changes.get(name, fixture(name))
                if name == "tx_oi" and "queryStartDate=2026/11/23" in url:
                    lines = body.splitlines()
                    body = b"\n".join(lines[:1] + [line for line in lines[1:] if line.startswith(b"2026/11/23")])
                return body, STAMP
        raise AssertionError(url)
    return read


@pytest.mark.parametrize("name,expected", [
    ("tw_index", ["36811.89", "778.60", "1113743193221"]),
    ("otc_index", ["270.9", "7.59", "162025173000"]),
    ("tw_institution", ["-19001143162", "-4154927586", "-28947879995", "-52103950743"]),
    ("otc_institution", ["64548922", "-6588416392", "10883370910", "4359503440"]),
    ("tw_margin", ["8530233", "172957", "433807523"]),
    ("otc_margin", ["1868098", "21933", "127812348"]),
])
def test_official_exchange_totals(name, expected):
    rows = market.parse_exchange(name, fixture(name))
    assert rows[DAY] == tuple(map(market.number, expected))


def test_futures_reads_open_interest_not_turnover():
    rows = market.parse_futures(fixture("tx_oi"))
    assert rows[DAY] == (4472, 3154, 1318, 97312, 3747, 93565, 14599, 118031, -103432)


@pytest.mark.parametrize("name,value", list(zip(market.FRED, ("6910.39", "35.89", "4.92", "3.88", "32.9700"))))
def test_fred_real_observations(name, value):
    rows = market.parse_fred(name, fixture(name))
    assert rows[dt.date(2026, 11, 20)] == (market.number(value),)


def read_status(out):
    with (out / "status.csv").open() as f:
        return {r["source"]: r for r in csv.DictReader(f)}


@pytest.mark.parametrize("fault", ["empty", "changed_header", "wrong_day"])
def test_bad_daily_table_preserves_previous_file_and_fails(tmp_path, fault):
    assert market.daily(tmp_path, NOW, getter()) == 0
    path = tmp_path / "tw_institution.csv"
    previous = path.read_bytes()
    payload = json.loads(fixture("tw_institution"))
    if fault == "empty":
        payload["data"] = []
    elif fault == "changed_header":
        payload["fields"][-1] = "新欄名"
    else:
        payload["date"] = "20261120"
    assert market.daily(tmp_path, NOW, getter({"tw_institution": json.dumps(payload).encode()})) == 1
    status = read_status(tmp_path)["tw_institution"]
    assert status["result"] == "FAIL" and status["error"]
    assert (status["fresh"], status["stale_kept"]) == ("no", "yes")
    assert status["data_date"] == "2026-11-23"
    assert path.read_bytes() == previous
    assert "FAIL" in (tmp_path / "freshness.csv").read_text()


def test_stale_fred_is_independent_of_taiwan_sessions(tmp_path):
    body = fixture("SP500").split(b"2026-11-19")[0]
    # 2026-12-08 起：FRED 落後 5 個交易日以內只記錄、不讓工作失敗（tests/test_fred_minor_lag.py）。
    # 這裡落後 2 個交易日，所以結束碼是 0；判定本身（STALE、日期、freshness）和以前一樣。
    assert market.daily(tmp_path, NOW, getter({"SP500": body})) == 0
    s = read_status(tmp_path)["SP500"]
    assert (s["result"], s["observed_date"], s["expected_date"]) == ("STALE", "2026-11-18", "2026-11-20")
    assert "STALE" in (tmp_path / "freshness.csv").read_text()
    assert (tmp_path / "SP500.csv").exists()
    # 落後 6 個交易日（停在 11/12）就照舊失敗
    older = fixture("SP500").split(b"2026-11-13")[0]
    assert market.daily(tmp_path, NOW, getter({"SP500": older})) == 1
    s = read_status(tmp_path)["SP500"]
    assert (s["result"], s["observed_date"], s["expected_date"]) == ("STALE", "2026-11-12", "2026-11-20")


def test_consensus_holiday_requires_fresh_responses_from_every_tw_source(tmp_path, monkeypatch):
    for name in market.FRED:
        assert market.expected_date(name, NOW) < DAY
    expected = market.expected_date
    monkeypatch.setattr(market, "expected_date", lambda name, now:
                        expected(name, NOW) if name in market.FRED else DAY + dt.timedelta(days=1))
    changes = {}
    for name in market.INDEX:
        p = json.loads(fixture(name))
        t = p.get("tables", [p])[0]
        t["data"] = [row for row in t["data"] if row[0] != "115/11/24"]
        changes[name] = json.dumps(p).encode()
    assert market.daily(tmp_path, NOW, getter(changes)) == 0
    assert "HOLIDAY_SUSPECT" in (tmp_path / "freshness.csv").read_text()
    changes["tx_oi"] = fixture("tx_oi").splitlines()[0]
    assert market.daily(tmp_path, NOW, getter(changes)) == 1
    assert read_status(tmp_path)["tx_oi"]["result"] == "FAIL"


def test_fred_missing_observation_is_not_carried_forward():
    body = fixture("SP500") + b"2026-11-23,.\n"
    assert DAY not in market.parse_fred("SP500", body)
    with pytest.raises(ValueError):
        market.parse_fred("SP500", body.replace(b"SP500", b"renamed"))


def test_unbalanced_futures_groups_are_rejected():
    with pytest.raises(ValueError, match="不完整"):
        market.parse_futures(b"\n".join(fixture("tx_oi").splitlines()[:-1]))


def test_backfill_merges_observed_dates_and_preserves_old_file_on_source_failure(tmp_path):
    start = dt.date(2026, 11, 20)
    # The daily tables were captured on the 23rd. Returning them for the 20th must fail.
    assert market.daily(tmp_path, NOW, getter()) == 0
    price_file = tmp_path / "tw_institution.csv"
    before = price_file.read_bytes()
    problems = market.backfill(tmp_path, start, DAY, getter(), delay=0)
    assert "tw_institution" in problems
    assert price_file.read_bytes() == before
    assert market.daily(tmp_path, NOW, getter(), history_problems=problems) == 1
    status = read_status(tmp_path)["tw_institution"]
    assert status["fresh"] == "no" and "回補失敗" in status["error"]

@pytest.mark.parametrize("day", [24,25,26,27])
def test_R5_lagged_observation_saved(tmp_path,day):
    now=NOW.replace(day=day,hour=18,minute=40)
    market.daily(tmp_path,now,getter())
    assert (tmp_path/'SP500.csv').exists()
    if day==24:
        assert read_status(tmp_path)['SP500']['result']=='NORMAL_LAG'
    if day==27:
        assert read_status(tmp_path)['SP500']['expected_date']=='2026-11-25'

def test_R6_single_day_futures(tmp_path):
    market.daily(tmp_path,NOW,getter())
    url=read_status(tmp_path)['tx_oi']['source_url']
    assert 'queryStartDate=2026/11/23' in url

def test_R7_pending_margin(tmp_path):
    market.daily(tmp_path,NOW,getter({'tw_margin':json.dumps({'stat':'很抱歉，沒有符合條件的資料!'}).encode()}))
    assert read_status(tmp_path)['tw_margin']['result']=='WAITING'


def test_pending_margin_retried_the_following_session(tmp_path):
    pending = json.dumps({'stat':'很抱歉，沒有符合條件的資料!'}).encode()
    market.daily(tmp_path, NOW, getter({'tw_margin':pending}))
    seen = []
    def read(url):
        if 'MI_MARGN' in url:
            seen.append(url)
            p = json.loads(fixture('tw_margin'))
            if 'date=20261124' in url:
                p['date'] = '20261124'
            return json.dumps(p).encode(), STAMP
        return getter()(url)
    market.daily(tmp_path, NOW + dt.timedelta(days=1), read)
    assert len(seen) == 2
    assert set(market.read_series(tmp_path,'tw_margin')) == {DAY, DAY+dt.timedelta(days=1)}
    assert read_status(tmp_path)['tw_margin']['pending_dates'] == ''


@pytest.mark.parametrize('status',[307,429])
def test_download_stops_after_three_rate_limited_attempts(monkeypatch,status):
    import requests
    response = requests.Response()
    response.status_code = status
    calls = []
    monkeypatch.setattr(market.time, 'sleep', calls.append)
    monkeypatch.setattr(requests, 'get', lambda *args, **kwargs: response)
    with pytest.raises(requests.HTTPError):
        market.download('https://wwwc.twse.com.tw/')
    assert calls == [2,5,2,10,2]


def test_friday_close_is_still_expected_over_the_weekend():
    for day in (28,29,30):
        now = NOW.replace(day=day, hour=18, minute=40)
        assert market.expected_date('SP500', now) == dt.date(2026,11,27)


def test_fred_read_timeout_recovers_to_ok(tmp_path, monkeypatch):
    import requests
    waits = []
    attempts = []
    monkeypatch.setattr(market.time, 'sleep', waits.append)
    def get(url, **kwargs):
        attempts.append(kwargs['timeout'])
        if len(attempts) == 1:
            raise requests.ReadTimeout()
        response = requests.Response()
        response.status_code = 200
        response._content = fixture('SP500')
        return response
    monkeypatch.setattr(requests, 'get', get)
    def fetch(url):
        if 'id=SP500&' in url:
            return market.download(url)
        return getter()(url)
    market.daily(tmp_path,NOW,fetch)
    assert read_status(tmp_path)['SP500']['result'] == 'OK'
    assert attempts == [(10,90), (10,90)] and 10 in waits


@pytest.mark.parametrize('limit',[0,2])
def test_trickle_is_bounded_and_isolates_307(tmp_path,monkeypatch,limit):
    import requests
    from scripts import market_sources, r6_backfill as r6
    market.daily(tmp_path,NOW,getter())
    before=read_status(tmp_path)
    calls=[]
    diag=tmp_path/'diagnosis.md'
    def open_source(name,client):
        assert limit
        def fetch(url):
            calls.append((name,url))
            if name=='tw_institution':
                resp=requests.Response()
                resp.url=url
                resp.status_code=307
                resp.headers['Location']='/notice'
                resp._content=b'official notice'
                for hook in client.hooks['response']:
                    hook(resp)
                raise requests.HTTPError(response=resp)
            return getter()(url)
        return fetch
    monkeypatch.setattr(market_sources,'TRICKLE_LIMIT',limit,raising=False)
    monkeypatch.setattr(r6,'session_getter',open_source)
    r6.trickle(tmp_path,diag)
    after=read_status(tmp_path)
    assert all(after[n]['result']==r['result'] for n,r in before.items())
    if limit:
        assert diag.exists() and 'official notice' in diag.read_text()
        assert sum(n=='tw_institution' for n,_ in calls)==1
        assert after['tw_institution']['backfill_result']=='FAIL'
        assert any(n=='tw_margin' for n,_ in calls)
        assert all(sum(n==source for n,_ in calls)<=limit for source in r6.PAGES)
        assert 'dayDate=20261102' in next(u for n,u in calls if n=='tw_institution')
    else:
        assert not calls


@pytest.mark.parametrize('timeout_type', ['ConnectTimeout', 'ReadTimeout'])
def test_exhausted_fred_retry_keeps_last_verified_file(tmp_path,monkeypatch,timeout_type):
    import requests
    market.daily(tmp_path,NOW,getter())
    path=tmp_path/'SP500.csv'
    previous=path.read_bytes()
    waits=[]
    attempts=[]
    monkeypatch.setattr(market.time,'sleep',waits.append)
    def timeout(url, **kwargs):
        attempts.append(kwargs['timeout'])
        raise getattr(requests,timeout_type)()
    monkeypatch.setattr(requests,'get',timeout)
    def fetch(url):
        return market.download(url) if 'id=SP500&' in url else getter()(url)
    assert market.daily(tmp_path,NOW,fetch)==1
    assert read_status(tmp_path)['SP500']['result']=='FAIL'
    assert attempts==[(10,90)]*3 and [s for s in waits if s!=2]==[10,20]
    assert path.read_bytes()==previous


def fred_api_response(name, status=200):
    import requests
    lines = fixture(name).decode().splitlines()[1:]
    obs = [dict(realtime_start="2026-11-23", realtime_end="2026-11-23", date=d, value=v or ".")
           for d, v in (line.split(",") for line in lines)]
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(dict(observations=obs) if status == 200 else
                                    dict(error_code=400, error_message="Bad Request.")).encode()
    return response


def test_fred_api_key_uses_official_api_and_keeps_key_out_of_public_files(tmp_path, monkeypatch):
    import requests
    key = "abcdefghijklmnopqrstuvwxyz123456"
    monkeypatch.setenv("FRED_API_KEY", key)
    monkeypatch.setattr(market.time, "sleep", lambda s: None)
    calls = []

    def get(url, **kwargs):
        calls.append((url, kwargs.get("params")))
        return fred_api_response(kwargs["params"]["series_id"])
    monkeypatch.setattr(requests, "get", get)

    def fetch(url):
        return market.download(url) if "fredgraph" in url else getter()(url)
    market.daily(tmp_path, NOW, fetch)
    status = read_status(tmp_path)
    assert [status[n]["result"] for n in market.FRED] == ["OK"] * 5
    assert {u for u, _ in calls} == {"https://api.stlouisfed.org/fred/series/observations"}
    assert all(p["api_key"] == key and p["file_type"] == "json" for _, p in calls)
    assert sorted(p["series_id"] for _, p in calls) == sorted(market.FRED)
    assert market.read_series(tmp_path, "SP500")[dt.date(2026, 11, 20)]["value"] == "6910.39"
    for path in tmp_path.iterdir():
        assert key not in path.read_text()
    assert "fredgraph.csv?id=SP500&cosd=" in status["SP500"]["source_url"]


@pytest.mark.parametrize("failure", ["connection", "http400"])
def test_fred_api_errors_never_reveal_the_key(monkeypatch, failure):
    import requests
    key = "abcdefghijklmnopqrstuvwxyz123456"
    monkeypatch.setenv("FRED_API_KEY", key)
    monkeypatch.setattr(market.time, "sleep", lambda s: None)

    def get(url, **kwargs):
        if failure == "connection":
            raise requests.ConnectionError(f"Max retries exceeded with url: /fred?api_key={key}")
        return fred_api_response("SP500", status=400)
    monkeypatch.setattr(requests, "get", get)
    with pytest.raises(requests.RequestException) as caught:
        market.download(market.endpoint("SP500", DAY, DAY))
    assert key not in str(caught.value) and key not in repr(caught.value.__cause__)


def test_without_key_fred_still_uses_the_public_csv(monkeypatch):
    import requests
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    monkeypatch.setattr(market.time, "sleep", lambda s: None)
    seen = []

    def get(url, **kwargs):
        seen.append(url)
        response = requests.Response()
        response.status_code = 200
        response._content = fixture("SP500")
        return response
    monkeypatch.setattr(requests, "get", get)
    body, _ = market.download(market.endpoint("SP500", DAY, DAY))
    assert seen[0].startswith("https://fred.stlouisfed.org/graph/fredgraph.csv?id=SP500&")
    assert body == fixture("SP500")


@pytest.mark.parametrize('status',[500,502,503,504,520,522,525])
def test_transient_server_error_is_retried(monkeypatch,status):
    # 2026-12-02 08:14 UTC: TPEx's CDN answered otc_index with HTTP 525 once;
    # the next TPEx request seconds later worked, but the run failed on it.
    import requests
    replies = []
    def get(*args, **kwargs):
        response = requests.Response()
        response.status_code = status if not replies else 200
        response._content = b'{}'
        replies.append(response.status_code)
        return response
    monkeypatch.setattr(market.time, 'sleep', lambda s: None)
    monkeypatch.setattr(requests, 'get', get)
    body, _ = market.download('https://www.tpex.org.tw/www/zh-tw/afterTrading/tradingIndex?date=2026/12/01&response=json')
    assert body == b'{}' and replies == [status, 200]


def test_persistent_server_error_still_fails_after_three_tries(monkeypatch):
    import requests
    replies = []
    def get(*args, **kwargs):
        response = requests.Response()
        response.status_code = 525
        replies.append(525)
        return response
    monkeypatch.setattr(market.time, 'sleep', lambda s: None)
    monkeypatch.setattr(requests, 'get', get)
    with pytest.raises(requests.HTTPError, match='HTTP 525'):
        market.download('https://www.tpex.org.tw/')
    assert len(replies) == 3


def test_connection_reset_is_retried(monkeypatch):
    # 2026-12-08 22:04 UTC (scheduled run 48172117620): TWSE reset the connection once
    # ("Connection aborted. ConnectionResetError(104)"); tw_index went FAIL and the whole run
    # failed and e-mailed JC. A manual rerun 15 minutes later fetched the same page fine.
    import requests
    calls = []
    def get(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise requests.ConnectionError("('Connection aborted.', ConnectionResetError(104, 'Connection reset by peer'))")
        response = requests.Response()
        response.status_code = 200
        response._content = b'{}'
        return response
    monkeypatch.setattr(market.time, 'sleep', lambda s: None)
    monkeypatch.setattr(requests, 'get', get)
    body, _ = market.download('https://wwwc.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date=20261201&response=json')
    assert body == b'{}' and len(calls) == 2


def test_connection_reset_every_time_still_fails_after_three_tries(monkeypatch):
    import requests
    calls = []
    def get(*args, **kwargs):
        calls.append(1)
        raise requests.ConnectionError("Connection reset by peer")
    monkeypatch.setattr(market.time, 'sleep', lambda s: None)
    monkeypatch.setattr(requests, 'get', get)
    with pytest.raises(requests.ConnectionError):
        market.download('https://wwwc.twse.com.tw/')
    assert len(calls) == 3


@pytest.mark.parametrize('error', ['ReadTimeout', 'ConnectTimeout'])
def test_non_fred_timeouts_are_still_not_retried(monkeypatch, error):
    # Unchanged on purpose: a TWSE/TPEx page that hangs is not retried (each try can take 35 s).
    # ConnectTimeout is a subclass of ConnectionError, so this also pins the except-clause order.
    import requests
    calls = []
    def get(*args, **kwargs):
        calls.append(1)
        raise getattr(requests, error)("timed out")
    monkeypatch.setattr(market.time, 'sleep', lambda s: None)
    monkeypatch.setattr(requests, 'get', get)
    with pytest.raises(getattr(requests, error)):
        market.download('https://wwwc.twse.com.tw/')
    assert len(calls) == 1


def test_connection_broken_while_reading_is_retried(monkeypatch):
    import requests
    calls = []
    def get(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise requests.exceptions.ChunkedEncodingError("Connection broken: ConnectionResetError(104)")
        response = requests.Response()
        response.status_code = 200
        response._content = b'{}'
        return response
    monkeypatch.setattr(market.time, 'sleep', lambda s: None)
    monkeypatch.setattr(requests, 'get', get)
    assert market.download('https://www.tpex.org.tw/')[0] == b'{}' and len(calls) == 2


def test_month_end_outage_is_refetched_after_the_month_turns(tmp_path):
    """審查 2026-12-22：只抓當月指數時，12/31 抓失敗、1/4 恢復，12/31 會永遠不在日曆裡，也不算缺日。"""
    from scripts import fetch_market as market
    asked = []

    def getter(url):
        asked.append(url)
        raise market.requests.ConnectionError("offline")

    day = dt.date(2026, 12, 30)
    row = dict(date=day.isoformat(), close=1, change_points=1, turnover_twd=1, source_url="x", fetched_utc="x")
    for name in ("tw_index", "otc_index"):
        market.save_series(tmp_path, name, {}, {day: row})
    now = dt.datetime(2027, 1, 5, 20, tzinfo=dt.timezone(dt.timedelta(hours=8)))
    market.daily(tmp_path, now, getter)
    assert any("FMTQIK" in u and "202612" in u for u in asked)
    assert any("tradingIndex" in u and "2026/12" in u for u in asked)
