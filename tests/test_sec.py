"""SEC fetch must survive a temporary refusal and say why it stopped (2026-11-30)."""
import gzip
import importlib.util
import io
import json
import pathlib
import urllib.error

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("sec_revenue", ROOT / "scripts/sec_revenue.py")
sec = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sec)


class Resp(io.BytesIO):
    def __init__(self, body, encoding=None):
        super().__init__(body)
        self.headers = {"Content-Encoding": encoding} if encoding else {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def refused(url, code=403, text=gzip.compress(b"<h1>Your Request Originates from an Undeclared Automated Tool</h1>")):
    return urllib.error.HTTPError(url, code, "Forbidden", {}, io.BytesIO(text))


@pytest.fixture
def waits(monkeypatch):
    slept = []
    monkeypatch.setattr(sec.time, "sleep", slept.append)
    return slept


def test_refusal_then_gzip_success_is_recovered(monkeypatch, waits):
    payload = {"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}}
    calls = []

    def fake(req, timeout):
        calls.append(req)
        if len(calls) < 3:
            raise refused(req.full_url)
        return Resp(gzip.compress(json.dumps(payload).encode()), "gzip")

    monkeypatch.setattr(sec.urllib.request, "urlopen", fake)
    assert sec.get("https://www.sec.gov/files/company_tickers.json") == payload
    assert calls[0].get_header("Accept-encoding") == "gzip, deflate"
    assert "@" in calls[0].get_header("User-agent")
    assert waits[:2] == [30, 90]  # long waits after a refusal, not 2-4-6 s


def test_network_error_is_retried(monkeypatch, waits):
    calls = []

    def fake(req, timeout):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.URLError("connection reset")
        return Resp(b'{"ok": 1}')

    monkeypatch.setattr(sec.urllib.request, "urlopen", fake)
    assert sec.get("https://data.sec.gov/x.json") == {"ok": 1}
    assert waits[0] == 5


def test_permanent_refusal_names_the_reason(monkeypatch, waits, capsys):
    def fake(req, timeout):
        raise refused(req.full_url)

    monkeypatch.setattr(sec.urllib.request, "urlopen", fake)
    with pytest.raises(SystemExit) as e:
        sec.get("https://www.sec.gov/files/company_tickers.json")
    assert "HTTP 403" in str(e.value) and "Undeclared Automated Tool" in str(e.value)
    assert "::error::" in capsys.readouterr().out
    assert sum(waits) < 30 * 60


def test_404_returns_none(monkeypatch, waits):
    def fake(req, timeout):
        raise refused(req.full_url, 404, b"")

    monkeypatch.setattr(sec.urllib.request, "urlopen", fake)
    assert sec.get("https://data.sec.gov/missing.json") is None
