"""Download a TradingView batch for `refresh_data.py` (data/README.md, "Export settings").

For every line of `list` (`MARKET:TICKER [RENAME]`) the full daily history is
downloaded over the TradingView websocket: an `adjustment=splits` pass into
`csv/price/<SYM>.csv` and, unless the line is in `ndiv`, an
`adjustment=dividends` pass into `csv/dividends/<SYM>.csv`, both in the file
layout of `data/`. The UTC start of the run goes to `started`. That folder —
`list`, `ndiv`, `started`, `csv/` — is the batch `refresh_data.py` validates
and merges (DATA_REFRESH_SPEC §3.1); this program never touches `data/`.

`token` (untracked) holds the TradingView auth token, a JWT that lives a few
hours. It is never printed. An expired token stops the run before anything is
cleared; a series that fails three times stops it with exit status 1.

Run: uv run tview/download.py [NAME ...]

NAME limits the run to those files of `list` — a smoke test: the merge refuses
a partial batch.
"""

import argparse
import asyncio
import base64
import collections
import datetime as dt
import json
import random
import re
import string
import sys
import time
from pathlib import Path

import polars as pl
import websockets

HERE = Path(__file__).resolve().parent

URI = "wss://prodata.tradingview.com/socket.io/websocket"
ORIGIN = "https://www.tradingview.com"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
              " (KHTML, like Gecko) Chrome/58.0.3029.110 Safari/537.3")
HEADERS = {"Accept-Language": "en-US,en;q=0.9", "Pragma": "no-cache", "Cache-Control": "no-cache"}

BARS = 1000   # bars per request
PAGES = 40    # requests for older bars after the first: 41,000 daily bars at most
TIMEOUT = 30  # seconds to wait for one answer
ATTEMPTS = 3  # connections tried per series

HEADER = ["time", "open", "high", "low", "close", "Volume"]
EPOCH = dt.datetime(1970, 1, 1)
FRAME = re.compile(r"~m~\d+~m~")
ERRORS = {"symbol_error", "series_error", "critical_error", "protocol_error"}


class DownloadError(Exception):
    pass


def read_watchlist(folder: Path) -> list[tuple[str, str, bool]]:
    """(TradingView symbol, file name, single pass) per line of `list`.

    A line is `MARKET:TICKER [RENAME]`; a line of `ndiv` names a `list` symbol
    that gets no dividends pass."""
    ndiv = {line.strip() for line in (folder / "ndiv").read_text().splitlines() if line.strip()}
    entries = []
    for line in (folder / "list").read_text().splitlines():
        if not line.strip():
            continue
        symbol, *rename = line.split()
        entries.append((symbol, rename[0] if rename else symbol.split(":")[1], symbol in ndiv))
    names = [name for _, name, _ in entries]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        raise DownloadError(f"list: two lines write {repeated}")
    unlisted = sorted(ndiv - {symbol for symbol, _, _ in entries})
    if unlisted:
        raise DownloadError(f"ndiv: not in list: {unlisted}")
    return entries


def token_expiry(token: str) -> dt.datetime:
    """The `exp` claim of the auth token."""
    try:
        claims = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))
        return dt.datetime.fromtimestamp(claims["exp"], dt.UTC)
    except (IndexError, KeyError, TypeError, ValueError):
        raise DownloadError("token is not a JWT with an exp claim") from None


def encode(method: str, params: list) -> str:
    body = json.dumps({"m": method, "p": params})
    return f"~m~{len(body)}~m~{body}"


def decode(frame: str) -> list[str]:
    """The payloads of one websocket frame: JSON messages and `~h~N` heartbeats."""
    return FRAME.split(frame)[1:]


def to_csv(bars: dict[float, list]) -> str:
    """Bars keyed by their UTC timestamp, as a `data/` file: one row per UTC
    date, ascending. `Volume` is integer when every bar's is (an index without
    volume writes `0`), else float."""
    times = sorted(bars)
    dates = [(EPOCH + dt.timedelta(seconds=t)).date() for t in times]
    if any(a >= b for a, b in zip(dates, dates[1:])):
        raise DownloadError("two bars on one UTC date")
    *prices, volume = zip(*(bars[t] for t in times))
    if not all(isinstance(v, int) for v in volume):
        volume = [float(v) for v in volume]
    columns = [dates, *([float(v) for v in column] for column in prices), list(volume)]
    return pl.DataFrame(dict(zip(HEADER, columns))).write_csv()


async def fetch(ws, token: str, symbol: str, adjustment: str) -> tuple[str, dict[float, list]]:
    """One full daily series over an open connection: its currency and its
    bars, `{time: [open, high, low, close, volume]}`."""
    bars: dict[float, list] = {}
    inbox: collections.deque[str] = collections.deque()

    async def send(method: str, *params) -> None:
        await ws.send(encode(method, list(params)))

    def collect(message: dict) -> None:
        for section in message["p"][1:]:
            if not isinstance(section, dict):
                continue
            for key, entry in section.items():
                if not key.startswith("sds_"):
                    continue
                for item in entry.get("s", []):
                    when, *values = item["v"]
                    if len(values) == 4:
                        values.append(0)
                    if len(values) != 5 or not all(isinstance(v, (int, float)) for v in values):
                        raise DownloadError(f"malformed bar {item['v']}")
                    bars[when] = values

    async def wait(method: str) -> dict:
        """Read until `method` arrives, answering heartbeats and collecting bars."""
        async with asyncio.timeout(TIMEOUT):
            while True:
                while not inbox:
                    inbox.extend(decode(await ws.recv()))
                payload = inbox.popleft()
                if payload.startswith("~h~"):
                    await ws.send(f"~m~{len(payload)}~m~{payload}")
                    continue
                message = json.loads(payload)
                name = message.get("m") or ("hello" if "auth_scheme_vsn" in message else None)
                if name in ERRORS:
                    raise DownloadError(f"{name} {message.get('p')}".replace(token, "<token>"))
                if name == "timescale_update":
                    collect(message)
                if name == method:
                    return message

    def session(prefix: str) -> str:
        return prefix + "".join(random.choice(string.ascii_lowercase) for _ in range(12))

    chart, quote = session("cs_"), session("qs_")
    spec = "=" + json.dumps({"adjustment": adjustment, "session": "extended", "symbol": symbol},
                            separators=(",", ":"))
    await wait("hello")
    await send("set_auth_token", token)
    await send("set_locale", "en", "US")
    await send("chart_create_session", chart, "")
    await send("quote_create_session", quote)
    await send("quote_add_symbols", quote, spec)
    await wait("qsd")
    await send("resolve_symbol", chart, "sds_sym_1", spec)
    resolved = await wait("symbol_resolved")
    await send("switch_timezone", chart, "UTC")
    await send("create_series", chart, "sds_1", "s1", "sds_sym_1", "1D", BARS, "")
    await wait("series_completed")
    if not bars:
        raise DownloadError("no bars")
    for _ in range(PAGES):
        earliest = min(bars)
        await send("request_more_data", chart, "sds_1", BARS)
        try:
            await wait("series_completed")
        except TimeoutError:
            print(f"WARNING: {symbol} ({adjustment}): no answer to a request for older bars"
                  " — taken as the end of its history")
            break
        if min(bars) >= earliest:
            break
        await asyncio.sleep(random.uniform(0.01, 0.2))
    else:
        print(f"WARNING: {symbol} ({adjustment}): still older bars after {PAGES} requests"
              " — history truncated, raise PAGES")
    return resolved["p"][2].get("currency_code") or "-", bars


async def fetch_series(token: str, symbol: str, adjustment: str) -> tuple[str, dict[float, list]]:
    """`fetch` over its own connection, tried ATTEMPTS times."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            async with websockets.connect(URI, origin=ORIGIN, user_agent_header=USER_AGENT,
                                          additional_headers=HEADERS) as ws:
                return await fetch(ws, token, symbol, adjustment)
        except (DownloadError, OSError, TimeoutError, websockets.WebSocketException) as error:
            failure = f"{symbol} ({adjustment}): {type(error).__name__} {error}"
            print(f"attempt {attempt} failed — {failure}")
    raise DownloadError(failure)


async def run(folder: Path, names: list[str]) -> None:
    token = (folder / "token").read_text().strip()
    started = dt.datetime.now(dt.UTC)
    expires = token_expiry(token)
    if expires <= started:
        raise DownloadError(f"the token expired at {expires:%Y-%m-%d %H:%M} UTC"
                            f" — put a fresh one in {folder / 'token'}")
    entries = read_watchlist(folder)
    unknown = sorted(set(names) - {name for _, name, _ in entries})
    if unknown:
        raise DownloadError(f"not a file of list: {unknown}")
    if names:
        entries = [entry for entry in entries if entry[1] in names]
    print(f"{len(entries)} symbols; the token is valid for another"
          f" {(expires - started) // dt.timedelta(minutes=1)} min")

    # Stale output must never pass for fresh: clear first, then stamp the start
    # the merge trims unclosed bars against.
    for source in ("price", "dividends"):
        (folder / "csv" / source).mkdir(parents=True, exist_ok=True)
        for stale in (folder / "csv" / source).glob("*.csv"):
            stale.unlink()
    (folder / "started").write_text(f"{started:%Y-%m-%dT%H:%M:%SZ}\n")

    clock, files = time.monotonic(), 0
    for symbol, name, single in entries:
        for source, adjustment in (("price", "splits"), ("dividends", "dividends")):
            if single and source == "dividends":
                continue
            currency, bars = await fetch_series(token, symbol, adjustment)
            try:
                text = to_csv(bars)
            except DownloadError as error:
                raise DownloadError(f"{symbol} ({adjustment}): {error}") from None
            (folder / "csv" / source / f"{name}.csv").write_text(text)
            files += 1
            rows = text.splitlines()
            print(f"{symbol:16} {adjustment:9} {currency:4} {len(bars):6} bars"
                  f"  {rows[1][:10]} .. {rows[-1][:10]}")
    print(f"{files} files in {(time.monotonic() - clock) / 60:.1f} min.")
    print("A partial batch: the merge will refuse it." if names
          else "Next: uv run refresh_data.py")


def main(argv: list[str] | None = None, folder: Path = HERE) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("names", nargs="*", metavar="NAME", help="only these files of list")
    args = parser.parse_args(argv)
    try:
        asyncio.run(run(folder, args.names))
    except DownloadError as error:
        print(f"STOP: {error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
