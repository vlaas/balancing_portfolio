"""tview/download.py — the TradingView downloader that feeds refresh_data.py.

No test opens a connection: `fetch` runs against a scripted socket and `main`
against a stubbed `fetch_series`, in a throwaway folder under tmp_path. The
last tests pin the committed watchlists (`tview/list`, `tview/ndiv`) to the
live root they refresh.
"""

import asyncio
import base64
import collections
import datetime as dt
import json
from pathlib import Path

import pytest

import refresh_data
from tview import download
from tview.download import DownloadError, decode, encode, fetch, read_watchlist, to_csv, token_expiry

REPO = Path(__file__).parents[1]
DAY = 86400
T0 = dt.datetime(2026, 10, 12, 13, 30, tzinfo=dt.UTC).timestamp()  # a US bar: 09:30 New York


def jwt(expires: dt.datetime) -> str:
    def part(claims: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"{part({'alg': 'RS512'})}.{part({'exp': int(expires.timestamp())})}.signature"


VALID = jwt(dt.datetime.now(dt.UTC) + dt.timedelta(hours=4))
EXPIRED = jwt(dt.datetime(2026, 10, 19, 20, 14, tzinfo=dt.UTC))


def folder(root: Path, listed: list[str], ndiv: list[str], token: str = VALID) -> Path:
    tv = root / "tview"
    tv.mkdir()
    (tv / "list").write_text("\n".join(listed) + "\n\n")
    (tv / "ndiv").write_text("\n".join(ndiv) + "\n")
    (tv / "token").write_text(token + "\n")
    return tv


# The watchlists.


def test_a_list_line_is_a_symbol_and_an_optional_file_name(tmp_path):
    tv = folder(tmp_path, ["AMEX:SPY", "EURONEXT:DBMF DBMF_EU", "SP:SPX"], ["SP:SPX"])
    assert read_watchlist(tv) == [("AMEX:SPY", "SPY", False), ("EURONEXT:DBMF", "DBMF_EU", False),
                                  ("SP:SPX", "SPX", True)]


def test_ndiv_matches_a_whole_line_not_a_prefix(tmp_path):
    tv = folder(tmp_path, ["CBOE:VIX", "CBOE:VIX3M"], ["CBOE:VIX3M"])
    assert read_watchlist(tv) == [("CBOE:VIX", "VIX", False), ("CBOE:VIX3M", "VIX3M", True)]


def test_two_lines_writing_one_file_are_refused(tmp_path):
    tv = folder(tmp_path, ["AMEX:DBMF", "EURONEXT:DBMF"], [])
    with pytest.raises(DownloadError, match="DBMF"):
        read_watchlist(tv)


def test_an_ndiv_line_that_list_does_not_hold_is_refused(tmp_path):
    tv = folder(tmp_path, ["AMEX:SPY"], ["SP:SPX"])
    with pytest.raises(DownloadError, match="SP:SPX"):
        read_watchlist(tv)


# The token.


def test_the_expiry_is_the_exp_claim():
    assert token_expiry(EXPIRED) == dt.datetime(2026, 10, 19, 20, 14, tzinfo=dt.UTC)
    with pytest.raises(DownloadError, match="not a JWT"):
        token_expiry("opaque")


# Frames.


def test_a_frame_carries_its_length_and_splits_back_into_its_payloads():
    body = '{"m": "set_locale", "p": ["en", "US"]}'
    frame = encode("set_locale", ["en", "US"])
    assert frame == "~m~38~m~" + body
    assert decode(frame + "~m~4~m~~h~7" + frame) == [body, "~h~7", body]


# The file.


def test_a_series_is_written_in_the_layout_of_data(tmp_path):
    bars = {T0 + DAY: [11, 11.5, 10.5, 11.25, 480500.0], T0: [10.0, 10.5, 9.5, 10.25, 1003200]}
    assert to_csv(bars) == (refresh_data.HEADER + "\n"
                            "2026-10-12,10.0,10.5,9.5,10.25,1003200.0\n"
                            "2026-10-13,11.0,11.5,10.5,11.25,480500.0\n")


def test_volume_stays_integer_when_no_bar_has_any():
    assert to_csv({T0: [18.19, 18.19, 18.19, 18.19, 0]}) == refresh_data.HEADER + "\n2026-10-12,18.19,18.19,18.19,18.19,0\n"


def test_a_bar_is_dated_by_the_utc_day_of_its_timestamp():
    fx = dt.datetime(2026, 10, 11, 22, 0, tzinfo=dt.UTC).timestamp()  # a Sunday: Monday's FX session
    old = dt.datetime(1871, 2, 1, 14, 26, 2, tzinfo=dt.UTC).timestamp()
    rows = to_csv({fx: [1.1, 1.1, 1.1, 1.1, 0.0], old: [4.5, 4.5, 4.5, 4.5, 0.0]}).splitlines()
    assert [row[:10] for row in rows[1:]] == ["1871-02-01", "2026-10-11"]


def test_two_bars_on_one_utc_date_are_refused():
    with pytest.raises(DownloadError, match="one UTC date"):
        to_csv({T0: [1.0, 1.0, 1.0, 1.0, 0], T0 + 3600: [2.0, 2.0, 2.0, 2.0, 0]})


# The protocol.


def message(method: str, *params) -> str:
    return encode(method, list(params))


def update(*bars: list) -> str:
    return message("timescale_update", "cs_x", {"sds_1": {"s": [{"i": i, "v": bar} for i, bar in enumerate(bars)]}})


def bar(day: int, close: float, *volume: float) -> list:
    return [T0 + day * DAY, close, close, close, close, *volume]


HELLO = '~m~52~m~{"session_id": "x", "auth_scheme_vsn": 2, "via": "y"}'
RESOLVED = message("symbol_resolved", "cs_x", "sds_sym_1", {"currency_code": "USD"})
DONE = message("series_completed", "cs_x", "sds_1", "streaming", "s1")


class Socket:
    """A scripted server: the hello, then for each message sent the next of
    `replies[method]` — one list of frames per send of that method, then silence."""

    def __init__(self, replies: dict[str, list[list[str]]]):
        self.replies = {method: collections.deque(turns) for method, turns in replies.items()}
        self.frames = collections.deque([HELLO])
        self.sent = []

    async def send(self, text: str) -> None:
        self.sent.append(text)
        payload = decode(text)[0]
        turns = None if payload.startswith("~h~") else self.replies.get(json.loads(payload)["m"])
        if turns:
            self.frames.extend(turns.popleft())

    async def recv(self) -> str:
        while not self.frames:
            await asyncio.sleep(0.001)
        return self.frames.popleft()

    def methods(self) -> list[str]:
        return [json.loads(payload)["m"] for payload in map(lambda text: decode(text)[0], self.sent)
                if not payload.startswith("~h~")]


def server(first: list[str], *pages: list[str]) -> Socket:
    """A series whose first answer is `first`; no `pages` means no older bars."""
    return Socket({"quote_add_symbols": [[message("qsd", "qs_x", {"n": "AMEX:SPY", "s": "ok"})]],
                   "resolve_symbol": [[RESOLVED]],
                   "create_series": [first],
                   "request_more_data": list(pages) or [[DONE]]})


def test_a_series_is_paged_back_until_no_older_bar_arrives():
    ws = server(["~m~4~m~~h~1", update(bar(2, 12.0, 300.0), bar(3, 13.0, 400.0)) + DONE],  # two messages, one frame
                [update(bar(0, 10.0, 100.0), bar(1, 11.0, 200.0)), DONE],
                [update(bar(0, 10.0, 100.0)), DONE])
    currency, bars = asyncio.run(fetch(ws, "SECRET", "AMEX:SPY", "dividends"))
    assert currency == "USD"
    assert sorted(bars) == [T0 + day * DAY for day in range(4)]
    assert bars[T0] == [10.0, 10.0, 10.0, 10.0, 100.0]
    assert ws.methods() == ["set_auth_token", "set_locale", "chart_create_session", "quote_create_session",
                            "quote_add_symbols", "resolve_symbol", "switch_timezone", "create_series",
                            "request_more_data", "request_more_data"]
    assert "~m~4~m~~h~1" in ws.sent  # the heartbeat went back as it came
    spec = '={"adjustment":"dividends","session":"extended","symbol":"AMEX:SPY"}'
    sent = [json.loads(decode(text)[0]) for text in ws.sent if "~h~" not in text]
    assert sent[0]["p"] == ["SECRET"] and sent[5]["p"][2] == spec
    assert sent[-1]["p"][1:] == ["sds_1", download.BARS]


def test_a_bar_without_volume_gets_an_integer_zero():
    ws = server([update(bar(0, 18.19)), DONE])
    _, bars = asyncio.run(fetch(ws, "SECRET", "CBOE:VIX", "splits"))
    assert bars == {T0: [18.19, 18.19, 18.19, 18.19, 0]}


def test_an_error_from_the_server_stops_the_series_without_showing_the_token():
    ws = Socket({"quote_add_symbols": [[message("qsd", "qs_x", {"s": "error"})]],
                 "resolve_symbol": [[message("symbol_error", "cs_x", "sds_sym_1", "invalid symbol SECRET")]]})
    with pytest.raises(DownloadError, match="symbol_error") as raised:
        asyncio.run(fetch(ws, "SECRET", "AMEX:NOPE", "splits"))
    assert "SECRET" not in str(raised.value)


def test_a_series_without_bars_is_an_error():
    with pytest.raises(DownloadError, match="no bars"):
        asyncio.run(fetch(server([DONE]), "SECRET", "AMEX:SPY", "splits"))


def test_a_malformed_bar_is_an_error():
    with pytest.raises(DownloadError, match="malformed bar"):
        asyncio.run(fetch(server([update([T0, 1.0, 1.0]), DONE]), "SECRET", "AMEX:SPY", "splits"))


def test_silence_on_a_request_for_older_bars_ends_the_history_with_a_warning(monkeypatch, capsys):
    monkeypatch.setattr(download, "TIMEOUT", 0.05)
    ws = server([update(bar(0, 10.0, 1.0)), DONE], [])
    _, bars = asyncio.run(fetch(ws, "SECRET", "AMEX:SPY", "splits"))
    assert list(bars) == [T0] and "WARNING" in capsys.readouterr().out


def test_silence_before_the_first_bars_is_a_timeout(monkeypatch):
    monkeypatch.setattr(download, "TIMEOUT", 0.05)
    with pytest.raises(TimeoutError):
        asyncio.run(fetch(Socket({}), "SECRET", "AMEX:SPY", "splits"))


def test_the_page_cap_is_reported(monkeypatch, capsys):
    monkeypatch.setattr(download, "PAGES", 2)
    ws = server([update(bar(5, 10.0, 1.0)), DONE], [update(bar(4, 10.0, 1.0)), DONE], [update(bar(3, 10.0, 1.0)), DONE])
    _, bars = asyncio.run(fetch(ws, "SECRET", "AMEX:SPY", "splits"))
    assert len(bars) == 3 and "history truncated" in capsys.readouterr().out


# The run.

DATES = ["2026-10-12", "2026-10-13", "2026-10-14", "2026-10-15", "2026-10-16"]
PRICE = [10.0, 11.0, 12.0, 13.0, 14.0]
ADJUSTED = [5.0, 5.5, 12.0, 13.0, 14.0]  # one ex-date, 2026-10-14


def stub(monkeypatch, fail: str = ""):
    calls = []

    async def fetch_series(token, symbol, adjustment):
        calls.append((symbol, adjustment))
        if symbol == fail:
            raise DownloadError(f"{symbol} ({adjustment}): symbol_error")
        closes = ADJUSTED if adjustment == "dividends" else PRICE
        return "USD", {T0 + day * DAY: [c, c, c, c, 100.0] for day, c in enumerate(closes)}

    monkeypatch.setattr(download, "fetch_series", fetch_series)
    return calls


def test_a_run_writes_the_batch_refresh_data_merges(tmp_path, monkeypatch, capsys):
    tv = folder(tmp_path, ["AMEX:QQQ", "SP:SPX"], ["SP:SPX"])
    (tv / "csv" / "dividends").mkdir(parents=True)
    (tv / "csv" / "dividends" / "OLD.csv").write_text("stale\n")
    calls = stub(monkeypatch)
    before = dt.datetime.now(dt.UTC).replace(microsecond=0)
    assert download.main([], tv) == 0
    assert calls == [("AMEX:QQQ", "splits"), ("AMEX:QQQ", "dividends"), ("SP:SPX", "splits")]
    assert sorted(p.relative_to(tv / "csv").as_posix() for p in (tv / "csv").rglob("*.csv")) == [
        "dividends/QQQ.csv", "price/QQQ.csv", "price/SPX.csv"]
    started = dt.datetime.strptime((tv / "started").read_text(), "%Y-%m-%dT%H:%M:%SZ\n").replace(tzinfo=dt.UTC)
    assert before <= started <= dt.datetime.now(dt.UTC)
    assert VALID not in capsys.readouterr().out

    data = tmp_path / "data"
    for sub, name, closes in (("adjusted", "QQQ", ADJUSTED), ("unadjusted", "QQQ", PRICE), ("index", "SPX", PRICE)):
        (data / sub).mkdir(parents=True)
        rows = [f"{d},{c!r},{c!r},{c!r},{c!r},100.0" for d, c in zip(DATES[:4], closes)]
        (data / sub / f"{name}.csv").write_text("\n".join([refresh_data.HEADER, *rows]) + "\n")
    assert refresh_data.main([str(tv), "--data", str(data), "--write"]) == 0
    assert "Wrote 3 files." in capsys.readouterr().out
    assert (data / "adjusted" / "QQQ.csv").read_text() == (tv / "csv" / "dividends" / "QQQ.csv").read_text()
    assert (data / "index" / "SPX.csv").read_text().splitlines()[-1] == "2026-10-16,14.0,14.0,14.0,14.0,100.0"


def test_names_limit_the_run_and_an_unknown_name_is_refused(tmp_path, monkeypatch, capsys):
    tv = folder(tmp_path, ["AMEX:QQQ", "SP:SPX"], ["SP:SPX"])
    calls = stub(monkeypatch)
    assert download.main(["SPX"], tv) == 0
    assert calls == [("SP:SPX", "splits")]
    assert download.main(["SPY"], tv) == 1
    assert "not a file of list: ['SPY']" in capsys.readouterr().out
    assert (tv / "csv" / "price" / "SPX.csv").exists()  # refused before anything was cleared


def test_an_expired_token_stops_the_run_before_anything_is_cleared(tmp_path, monkeypatch, capsys):
    tv = folder(tmp_path, ["AMEX:QQQ"], [], token=EXPIRED)
    (tv / "csv" / "price").mkdir(parents=True)
    (tv / "csv" / "price" / "QQQ.csv").write_text("the last batch\n")
    calls = stub(monkeypatch)
    assert download.main([], tv) == 1
    out = capsys.readouterr().out
    assert "expired at 2026-10-19 20:14 UTC" in out and EXPIRED not in out
    assert calls == [] and not (tv / "started").exists()
    assert (tv / "csv" / "price" / "QQQ.csv").read_text() == "the last batch\n"


def test_a_failed_series_stops_the_run(tmp_path, monkeypatch, capsys):
    tv = folder(tmp_path, ["AMEX:QQQ", "AMEX:NOPE", "SP:SPX"], ["SP:SPX"])
    calls = stub(monkeypatch, fail="AMEX:NOPE")
    assert download.main([], tv) == 1
    assert "STOP: AMEX:NOPE (splits): symbol_error" in capsys.readouterr().out
    assert calls[-1] == ("AMEX:NOPE", "splits") and not (tv / "csv" / "price" / "SPX.csv").exists()


# The committed watchlists against the live root they refresh.

HELD = {sub: {p.stem for p in (REPO / "data" / sub).glob("*.csv")} for sub in ("adjusted", "index")}


def test_the_watchlist_is_exactly_the_live_root():
    assert {name for _, name, _ in read_watchlist(REPO / "tview")} == HELD["adjusted"] | HELD["index"]


def test_every_single_series_and_only_a_flat_pair_skips_the_dividends_pass():
    single = {name for _, name, single in read_watchlist(REPO / "tview") if single}
    assert HELD["index"] <= single
    for name in single - HELD["index"]:  # GLD: no distributions, so one pass feeds both folders
        pair = [(REPO / "data" / sub / f"{name}.csv").read_bytes() for sub in ("adjusted", "unadjusted")]
        assert pair[0] == pair[1], name


def test_every_market_of_the_watchlist_has_a_close():
    assert {symbol.split(":")[0] for symbol, _, _ in read_watchlist(REPO / "tview")} <= set(refresh_data.CLOSES)
