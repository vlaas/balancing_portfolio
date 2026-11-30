# Market data

This is the live root. Every frozen root under `tests/data/` is a dated copy of
it and shares its layout (`docs/DATA_LAYOUT_V2_SPEC.md` §2), so each folder below
means the same thing in every root:

| path | source | dividends | the simulator reads it |
|---|---|---|---|
| `adjusted/<SYM>.csv` | TradingView export | **ON** — total return, gross of withholding | **yes** — the traded series |
| `unadjusted/<SYM>.csv` | TradingView, same session | **OFF** — price only | no; reference for the adjustment ratio |
| `index/<SYM>.csv` | TradingView export | — (no toggle: the indices and the FX singles) | **yes** — signal symbols; FX only by `make_usd.py` |
| `fred/` | FRED API (`fetch_fred.py`) | — (macro series) | **never** — quarantined |
| `dividends/` | Polygon reference API, plus `pre_polygon/` from SEC filings | the distribution records themselves | no; reference for the implied distributions |
| `fx_lines.json` | operator | — | no; `make_usd.py`'s line map |

`adjusted/`, `unadjusted/` and `index/` hold daily bars exported from **TradingView**;
with `fred/` they form four file classes (ROTATION_SPEC §3.2–§3.3,
EU_SUBSTITUTE_SPEC §3):

| class | files | loader reads |
|---|---|---|
| **Paired ETF** (57) | `adjusted/<SYM>.csv` — the **dividend-adjusted (total-return) export**, the traded series; `unadjusted/<SYM>.csv` — the unadjusted export from the **same session**, reference only. 48 US lines plus the nine EU lines of the 2026-09-02 batch (see "EU lines" below); the eight accumulating EU classes have a byte-identical pair, `R ≡ 1` | `adjusted/<SYM>.csv` |
| **Single-series index** (SPX, XNDX, VIX, VIX3M, NDX) | `index/<SYM>.csv` only — indices have no adjustment toggle (XNDX embeds dividends by construction, SPX and NDX exclude them; VIX/VIX3M are cash vol indices), so no `unadjusted/` twin. XNDX before 2010-01-04 is stamped one day late and must not be used as a reference there (SYNTHETIC_HISTORY_SPEC §2.6). NDX is the Nasdaq-100 **price** index: documentation only, never a TR seed, never a gate or vol basis | `index/<SYM>.csv`, signal-only |
| **FX single** (EURUSD, GBPUSD) | `index/<SYM>.csv` only — spot closes, no toggle, no `unadjusted/` twin. Read by `make_usd.py` to build a `-usd` root; never traded, never a strategy input | never by a strategy |
| **Macro** (`fred/`: UNRATE, RRSFS, INDPRO, DTB3) | quarantined FRED series — see "Macro series" below | **never** |

The loader resolves every read — traded, `extra`, or indicator `inputs` —
to exactly one of `adjusted/<SYM>.csv` and `index/<SYM>.csv` (both is an
error) and never looks inside `unadjusted/`, `fred/` or `dividends/`; the
`unadjusted/` twin exists so the adjustment is verifiable (see "The adjustment
ratio" below). No CSV sits at the top level of any root.

## Layout

Both files of a pair use the same export layout:

```
time,open,high,low,close,Volume
1993-01-29,24.13552346,24.13562776,24.01541892,24.11861661,1003200.0
```

`time` is `YYYY-MM-DD`, one row per trading day, ascending and unique. The
paired files of a symbol have identical `time` columns (asserted by the tests);
files across symbols may end on different dates.

## What the simulator reads

**Only `time` and `close`, from `adjusted/<SYM>.csv` or `index/<SYM>.csv`.** `prices.py::_read_symbol`
whitelists those two columns; everything else in the file is ignored at
runtime. The engine trades and values on the total-return close, so results
include distributions reinvested at the ex-date close (gross of withholding).

## Where the SMA verification fixture went

Exports up to the 2026-08 batch carried Pine overlay columns
(`SMA50,SMA100,SMA200,SMA15`) proving `indicators.sma(n)` reproduces
TradingView. That proof is **permanently discharged by the frozen snapshots**,
which keep their SMA columns and stay in scope of
`tests/test_indicators.py::test_sma_matches_the_tradingview_column` — the
test collects only files whose header carries the columns, with the count
pinned so a silent scope shrink is loud. The overlay is no longer part of the
export procedure (a two-pass export of 48 paired symbols with a chart overlay
attached per pass is exactly the operator burden that produces mismatched
sessions); live-data guard duty transferred to the pair invariants and
per-symbol yield bands of `tests/test_total_return.py` (ROTATION_SPEC
§3.1/§3.5). The overlay's Pine source survives in git history (this README
before the 2026-08 batch).

`Volume` is exported but unused.

## The adjustment ratio

For a paired symbol let `R_t = adjusted_t / price_t`. Under TradingView's
multiplicative back-adjustment (`tests/test_total_return.py` asserts all of
this, on this directory as well as on the frozen snapshot):

- `0 < R ≤ 1` everywhere and `R` is non-decreasing — flat between ex-dates,
  jumping up at each one.
- `R = 1` on the last bar: the adjusted series is anchored at the latest price.
- Splits are adjusted identically in both exports (the toggle controls
  dividends only), so `R` is split-invariant.
- The implied per-share distribution at a jump,
  `D = price_{t−1} · (1 − R_{t−1}/R_t)`, matches published amounts — the pinned
  spot checks sit in `tests/test_total_return.py` with their sources. Amounts
  are stated in the current split basis: TQQQ split 2:1 on 2025-11-20, so
  earlier published amounts are twice today's per-share figures.
- The cumulative implied yield `y = −ln(R_first) / years` per symbol sits in
  the per-symbol bands of the tests; `y ≈ 0` means the toggle was off — the
  most likely operator error, and a loud test failure.

**An adjusted export is not append-stable**: every new ex-date rescales the
entire history, and integer shares plus fixed dollar contributions are not
scale-invariant, so a run on live `data/` can move in the cents between
refreshes even over an identical window. Pinned numbers only ever come from
frozen snapshots, which is already the rule.

**Live signal note**: to reproduce a signal on a TradingView chart, turn
dividend adjustment **on** — the chart then shows the series the simulator
trades.

Measured tolerances are pinned per snapshot: `tests/data/2026-08-20/README.md`
(SMA parity ≤ 2.0e-12, implied distributions within $0.000011 of published
amounts) and `tests/data/2026-08-24/README.md` (48 pairs: flat-segment noise
≤ 4.3e-8, smallest genuine jump 1.247e-5, the full yield table behind the
live-pair bands).

## Export settings (tview)

Live `data/` comes from the TradingView websocket downloader `tview/download.py`
(in this repo since 2026-11-30; before that `dl.sh` in `~/code/tview`) and is merged
in by `refresh_data.py` (`docs/DATA_REFRESH_SPEC.md`), which never drops a row this
directory holds. The 2026-09-02 batch was already a tview batch; the manual *Export
chart data…* procedure this section used to describe is retired.

1. `tview/token` holds a TradingView auth token — git-ignored, never printed. It
   is a JWT that lives four hours; the downloader refuses an expired one before it
   clears anything.
2. `uv run tview/download.py` clears `tview/csv/`, writes its UTC start to
   `tview/started`, and for each line of `tview/list` (`MARKET:TICKER [RENAME]`,
   e.g. `EURONEXT:DBMF DBMF_EU`) downloads the full daily history twice: an
   `adjustment=splits` pass into `csv/price/<SYM>.csv` and, unless the line is in
   `tview/ndiv`, an `adjustment=dividends` pass into `csv/dividends/<SYM>.csv`,
   both in this directory's file layout. It prints one line per series (symbol,
   pass, currency, bars, first and last date) and stops with exit status 1 on a
   series that fails; a full run takes about five minutes.
3. `uv run refresh_data.py` — a dry run: one line per symbol with every trim,
   revision and stop.
4. `uv run refresh_data.py --write [--accept SYM ...]` — `--accept` takes a
   symbol's reported revisions, or the rows it serves before this directory's
   first bar.
5. `uv run pytest -q`, then commit `data/` with the report in the message.

| tview output | goes to |
|---|---|
| `csv/dividends/<SYM>.csv` | `adjusted/<SYM>.csv` |
| `csv/price/<SYM>.csv`, paired ETF | `unadjusted/<SYM>.csv` |
| `csv/price/GLD.csv` (GLD is in `ndiv`) | `adjusted/GLD.csv` and `unadjusted/GLD.csv`, byte-identical |
| `csv/price/<SYM>.csv`, SPX XNDX VIX VIX3M NDX EURUSD GBPUSD | `index/<SYM>.csv` |

- A symbol's class is the folder it already has here. Adding a symbol is a manual
  step: add its line to `tview/list` (and to `tview/ndiv` for a single series),
  copy its files into that folder and move the pins of `tests/test_layout.py`
  and `tests/test_total_return.py` in the same commit; `tests/test_tview_download.py`
  holds the watchlist to this directory.
- Run `download.py` any time: bars that had not closed at `started` are trimmed (US
  16:00 ET, Cboe 16:15 ET, LSE 16:35 London, Xetra and Euronext 17:35 CET, and an
  `FX_IDC` bar at 22:00 UTC the day after its label, so a weekday batch always
  ends in an open FX bar). A start after 16:15 ET keeps the day's bars: 23:15
  Tallinn time, 22:15 in the weeks between the US and EU daylight-saving switches.
- A mid-session pass is what broke the pair tests twice in the 2026-09-02 batch
  (`R_last ≠ 1`); the trim and the tool's pass checks now catch it.
- Symbol: the ETF's primary listing (an EU line: the listing named in the line
  registry below); interval 1D; `session=extended`, which makes no difference to
  daily bars.
- A **single-series symbol** (index, FX) has one pass, into `index/`: it has no
  toggle, and an `unadjusted/` copy would re-create the drift trap of
  ROTATION_SPEC §3.4.
- No indicator columns (see "Where the SMA verification fixture went").
- The full available history is downloaded, so files start at different dates
  (SPY 1993, QQQ 1999, TQQQ 2010, BTAL 2011, DBMF 2019, KMLM 2020) and may end on
  different dates.

## EU lines — line registry (EU_SUBSTITUTE_SPEC §3.5)

The 2026-09-02 batch added the PRIIPs-compliant substitutes the EU spec
evaluates. **Naming rule:** an EU line whose ticker collides with an existing
repo symbol takes the `_EU` suffix (`DBMF_EU`); a non-colliding EU ticker keeps
its exchange ticker. The trading currency is operator-recorded from the chart
(2026-09-02), not inferred; a non-USD line is converted by `make_usd.py`
through the map `fx_lines.json` in this directory, never used raw. Where a
genuine USD line exists on an IBKR-tradable exchange, a re-export of that line
is preferred to conversion (§3.5) — none has been requested yet, so every
non-USD line below converts. Spreads are the §6.4 **placeholders** until the
operator records a 5-session median at the London close in the last column.

| symbol | instrument | TradingView symbol | exchange | currency | class / pair | first bar | conversion | spread bp (placeholder) | measured |
|---|---|---|---|---|---|---|---|---|---|
| QQQ3 | WisdomTree NASDAQ 100 3x Daily Leveraged (IE00BLRPRL42) | `LSE:QQQ3` | LSE | USD | MECHANICAL, P1 | 2012-12-17 | none | 15 | — |
| QQL3 | Leverage Shares 3x Long Nasdaq 100 (XS2472197065) | `LSE:QQL3` | LSE | USD | MECHANICAL, P2 | 2022-06-09 | none | 20 | — |
| LQQ | Amundi Nasdaq-100 2x Leveraged UCITS (FR0010342592) | `EURONEXT:LQQ` | Euronext Paris | EUR | PARAMETRIC, P7 | 2006-06-28 | × EURUSD | 15 (`*`) | — |
| CNDX | iShares Nasdaq 100 UCITS Acc (IE00B53SZB19) | `LSE:CNDX` | LSE | USD | MECHANICAL, P5 — the EU signal symbol | 2010-09-15 | none | 4 | — |
| CSPX | iShares Core S&P 500 UCITS Acc (IE00B5BMR087) | `LSE:CSPX` | LSE | USD | MECHANICAL, P4 — the holdable benchmark | 2010-09-15 | none | 2 | — |
| IB01 | iShares $ Treasury Bond 0-1yr UCITS Acc (IE00BGSF1X88) | `LSE:IB01` | LSE | USD | MECHANICAL, P3 | 2019-02-22 | none | 2 | — |
| MVEA | iShares Edge MSCI USA Min Vol UCITS (IE00BKVL7331) | `XETR:MVEA` | Xetra | EUR | SYNTHESIS leg (SYNB long) | 2020-04-23 | × EURUSD | 12 | — |
| XSPS | Xtrackers S&P 500 Inverse Daily Swap 1C (LU0322251520) | `LSE:XSPS` | LSE | GBX (pence) | SYNTHESIS leg (SYNB short) | 2008-02-08 | × 0.01 × GBPUSD | 12 | — |
| DBMF_EU | iMGP DBi Managed Futures UCITS (Euronext ticker `DBMF`) | `EURONEXT:DBMF` | Euronext Paris | USD (corrected 2026-11-30, was recorded EUR) | FUNCTIONAL, P6 | 2025-03-17 | none | 15 | — |
| NDX | Nasdaq-100 price index | `NASDAQ:NDX` | — | USD | index, documentation only | 1985-01-31 | none | — | — |
| EURUSD | euro spot | `FX_IDC:EURUSD` | — | — | FX single | 1971-01-03 | — | — | — |
| GBPUSD | sterling spot | `FX_IDC:GBPUSD` | — | — | FX single | 1971-01-03 | — | — | — |

**FX bar stamps.** TradingView labels an `FX_IDC` daily bar by its 17:00 New
York *open* — the files carry Sunday-to-Thursday labels and no Fridays, and
the bar labelled 2016-06-23 holds the Brexit-vote crash of Friday the 24th
(open 1.5006, close 1.3675). The bar that closes at 17:00 New York on date D
is therefore labelled D − 1, and `make_usd.py` joins the latest FX bar
labelled **strictly before** the symbol's date: ~5.5 h after the London close
(~6 h after Xetra's), the same-day offset the spec accepts. A same-date join
would take the bar closing on D + 1 — a day of look-ahead.

**DBMF_EU is a USD line.** It was recorded as EUR on 2026-09-02 and mapped to
EURUSD in `fx_lines.json`; the downloader's `symbol_resolved` answer for
`EURONEXT:DBMF` says `USD` (2026-11-30), as does its launch price of 100.1, so
the entry was removed. The frozen `2026-09-02-net15-usd` root and its `-hc`
derivative were built with the old map and still carry `DBMF_EU × EURUSD`;
EU_SUBSTITUTE_SPEC §12 erratum 16 lists what that touches. `download.py` prints
each line's currency on every run — the check for the next EU line.

The TradingView symbol column carries the expected exchange prefixes; the
operator confirms each exact string from the chart when the FX exports land.
LQQ is the one distributing EU line (one early distribution, 0.066 %/yr over
20 years, French-source): it stays **gross** in every net derivative
(`make_net_tr.py --rate-override LQQ=0`, EU_SUBSTITUTE_SPEC §9).

## Macro series (`fred/`) — quarantined, never loaded

`UNRATE.csv`, `RRSFS.csv`, `INDPRO.csv`, `DTB3.csv` are FRED series, **not
price series**, and the loader does not and must not read `fred/`.
UNRATE/RRSFS/INDPRO are monthly observations stamped at the observation month
(UNRATE from 1948-01-01) whose values are published ~1–5 weeks *after* that
stamp and then revised; DTB3 is daily on its own calendar. Loading any of them
through `load_prices` would forward-fill a value from a date on which it was
not yet knowable — a silent look-ahead in every macro-gated backtest. They
stay inert until a `MACRO_DATA_SPEC` pins the availability-date shift, the
monthly-to-daily carry rule and the revised-vintage caveat (ROTATION_SPEC
§3.3); GTT/LAA remain blocked on that spec.

Live `fred/` is fetched from the FRED API by `fetch_fred.py`
(`FRED_API_KEY=… uv run --with fredapi fetch_fred.py`, DATA_LAYOUT_V2_SPEC §5):
`time,close`, ISO dates, FRED's missing observations (bank holidays, the 2025-10
shutdown months) dropped, latest vintage. Units are FRED's own — RRSFS in
millions of dollars. The frozen `fred/` of `tests/data/2026-08-24/` and
`2026-09-02/` are the earlier TradingView `FRED:` exports in the six-column
layout, kept byte-identical: there RRSFS is ×10⁶. Against them, the first
fetch (2026-10-19) matched DTB3 and UNRATE on every shared date; RRSFS was
revised from 2015-01 on (up to 4.9 %) and INDPRO's last five months (up to
0.21 %).

## Dividend records (`dividends/`) — reference only

Per-ticker dividend records from Polygon's reference endpoint
(`fetch_dividends.py`, needs `POLYGON_API_KEY`), one parquet per symbol: BIL,
BTAL, DBMF, KMLM, QQQ, SPY, TQQQ. Polygon returns nothing for QQQ before
2011-03-18, so `pre_polygon/QQQ.csv` carries the 2003–2010 record from the
trust's SEC filings (its README holds the sources), and `extend_dividends.py`
merges it into `QQQ.parquet` with a `source` column. The simulator never reads
these files; `tests/test_cash_sleeve.py` checks BIL's coverage and pinned
distributions against them. They sat at the repo root until DATA_LAYOUT_SPEC;
the existing frozen snapshots predate the move and carry no `dividends/`.

## Frozen snapshots

Every test that asserts a number reads from a frozen snapshot under
`tests/data/`, so refreshing `data/` can never move a pinned result. Snapshots
are **append-only** — never overwrite one; add `tests/data/<newdate>/` for a
new one, where `<newdate>` is the last bar of its TQQQ export.

- `tests/data/2026-08-14-unadjusted/` — the 2026-08-14 **price-only**
  snapshot (dividends OFF; it has no `adjusted/`, so the loader reads its
  `unadjusted/`; flat in `tests/data/` until DATA_LAYOUT_SPEC), kept byte-identical as the gross-of-distribution
  regression anchor (`GOLDEN`, `COST_GOLDEN`, committed sweep artefacts).
- `tests/data/2026-08-20/` — the first **total-return** snapshot: both series,
  copied verbatim from the export, plus a README pinning the measured
  tolerances. A dated snapshot holds `adjusted/<SYM>.csv`,
  `unadjusted/<SYM>.csv` and `index/<SYM>.csv`; a price-only root (no
  `adjusted/`) takes the `-unadjusted` suffix (DATA_LAYOUT_V2_SPEC §4).
- `tests/data/2026-08-20-net15/` — the **net-of-withholding** derivative of
  the snapshot above, generated by `make_net_tr.py` (`docs/NET_TR_SPEC.md`):
  each distribution jump reinvests `(1−w)·D` at `w = 0.15`, flat rows are
  untouched. `adjusted/<SYM>.csv` carries `time,close` only; `unadjusted/` and
  `index/` are byte-copied from the parent. This is the **decision series**; live `data/` stays gross —
  a net twin of any root is one invocation away
  (`uv run make_net_tr.py <ROOT>`).
- `tests/data/2026-08-24/` — the ROTATION_SPEC Phase 0 snapshot: the full
  2026-08 batch (48 pairs, four single-series indices, `fred/` carried for
  provenance), no SMA columns.
- `tests/data/2026-08-24-net15/` — its net-of-withholding derivative, the
  **decision series for all rotation runs**. `fred/` is deliberately absent
  (no generator copies it).
- `tests/data/2026-08-24-syn/`, `tests/data/2026-08-24-syn-net15/` — the
  **synthetic-extended** derivatives of the two above, generated by
  `make_synthetic.py` (`docs/SYNTHETIC_HISTORY_SPEC.md`). See below.

- `<date>-net15-usd/` — the **USD-converted** derivative of a net root,
  generated by `make_usd.py` from `fx_lines.json` (EU_SUBSTITUTE_SPEC §3.5):
  each mapped non-USD line's close × the close of the FX bar ending on its
  date (the bar labelled the day before — see "FX bar stamps") × line scale,
  the FX series read from the root's own `index/`; converted files carry `time,close` and no
  `unadjusted/` twin, everything else is byte-copied. The currency suffix comes
  **after** the convention suffix (`-net15-usd`), a new position in the naming
  grammar. This is the **decision root for every EU lane**. A `-hc` suffix
  after it names the haircut derivative of `make_haircut.py` (§6.3).

Live `data/` runs the bundle-loading smoke test plus the live-pair lane of
`tests/test_total_return.py` — pair invariants and the committed per-symbol
implied-yield bands over all 57 pairs — so a bad refresh fails the suite the
day it lands.

## Synthetic roots (`-syn`, `-syn-net15`)

`make_synthetic.py` extends a frozen root backward past its funds' inceptions
(`docs/SYNTHETIC_HISTORY_SPEC.md`). A daily-rebalanced 3× fund is modelled as
`r = 3·s − 2·y·d/360 − c·d/365` on QQQ's real total return, and a T-bill fund
as `r = (1−w)·y·d/360 − c_b·d/365`, with `y` the 3-month bill (`fred/DTB3`)
forward-filled onto the bar calendar and lagged one row and `d` calendar days
since the previous bar. Each constant is fitted on the parent's own real
segment, so a root's synthetic bars are in its own withholding convention.

The modelled series is **spliced strictly before the real first bar** and
scaled so the two meet there multiplicatively, so TQQQ reaches 1999-03-10 and
BIL 1993-01-29 while the real segments (from 2010-02-11 and 2007-05-30) are
copied value-for-value. `adjusted/TQQQ.csv` and `adjusted/BIL.csv` carry a third column,
`source ∈ {synthetic, real}` — the loader whitelists `time,close` and ignores
it. `unadjusted/TQQQ.csv` and `unadjusted/BIL.csv` are deliberately absent: a modelled
segment has no unadjusted twin, so no pair test runs on a synthetic root.
`fred/` is not copied.

**The no-contamination invariant**: any run whose window starts on or after
the real inception reads only real bars and reproduces the parent root's
numbers exactly, bit for bit.

**A synthetic root is a falsifier, never a fitting lane**: no parameter is
adopted from a window that contains synthetic bars. It exists to test the
machine chosen on 2012–2026 against the two bears that era does not contain.

## Index series (SPX, XNDX, VIX, VIX3M, NDX)

Single-series indices have no adjustment toggle, so they live in `index/` with
no `unadjusted/` twin; every generator byte-copies `index/`, and `make_net_tr.py`
lists them in a net snapshot as
`| SYM | index | — | — |`. All five are **signal symbols**, never traded, and
NDX (the Nasdaq-100 price index, from 1985-01-31) is reference only. The
2026-09-02 batch dropped a second copy of each index into `unadjusted/` — the drift
trap ROTATION_SPEC §3.4 removed — and left the top-level copies stale; the
fresh exports were promoted to the top level and the twins deleted
(EU_SUBSTITUTE_SPEC §3.3).
`XNDX` (Nasdaq-100 TR) starts 2006-11-08 on TradingView; `SPX` excludes
dividends by construction and must never seed a TR sim. **XNDX rows before
2010-01-04 are stamped one trading day late relative to every ETF export**
(same-day correlation with QQQ ≈ 0, next-day 0.97–0.99;
SYNTHETIC_HISTORY_SPEC §2.6): the file is signal-only and no strategy reads
it, but it must not be used as a reference before 2010. Shifting the stretch
back one row still leaves a 58.6 bp daily residual, so it is not a clean lag
and the stretch is unusable rather than repairable here. `VIX.csv` and
`VIX3M.csv` are cash volatility indices; VIX carries values on US market
holidays that VIX3M (and every traded symbol) lacks — TradingView artefacts,
kept out of every rolling window by the cross-symbol loader's intersection
rule (`docs/REGIME_SPEC.md` §2–§3). The 2026-08 refresh revised VIX history:
1,285 closes changed against the pre-batch export (all since 2021-05-21, four
beyond 0.05, worst 0.28 on 2023-06-07); VIX3M was untouched
(ROTATION_SPEC §3.4 errata). `regime_report.py` is the standing tool for
reading a signal like this on its own calendar before running any lane.
