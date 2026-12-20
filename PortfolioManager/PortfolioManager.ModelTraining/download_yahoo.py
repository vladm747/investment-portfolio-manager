"""Download daily prices from Yahoo Finance, one ticker at a time, into one CSV file per ticker.

The call matches YahooProvider in the math service (app/providers.py): yf.download with
auto_adjust=True, so the model is trained on the same adjusted prices the service will feed it.

Usage (locally or in Colab):
    python download_yahoo.py                       # all tickers from tickers.csv into data/prices/
    python download_yahoo.py --only AAPL,^GSPC     # just these
    python download_yahoo.py --force               # re-download files that already exist
    python download_yahoo.py --check-only          # rebuild manifest.json and quality_report.csv only

Output in --out:
    <SYMBOL>.csv          Date,Open,High,Low,Close,Volume (adjusted for splits and dividends);
                          index symbols are stored as INDEX_<NAME>.csv, e.g. ^GSPC -> INDEX_GSPC.csv
    manifest.json         per file: symbol, rows, first/last date, SHA-256; library versions; download parameters
    quality_report.csv    gaps, extreme moves, flat runs and calendar mismatches against ^GSPC; gate A
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
GATE_A_FIRST_DATE = pd.Timestamp("1995-01-01")  # every stock must have prices on Yahoo by this date
MAX_ABS_DAILY_MOVE = 0.40                        # daily changes beyond +-40% are flagged for a look
LONG_GAP_DAYS = 5                                # missing runs longer than 5 ^GSPC trading days are flagged


def file_name(symbol: str) -> str:
    """^GSPC -> INDEX_GSPC.csv; AAPL -> AAPL.csv (a caret is awkward in shells and Drive paths)."""
    return f"INDEX_{symbol[1:]}.csv" if symbol.startswith("^") else f"{symbol}.csv"


def download_one(symbol: str, start: str, end: str | None, retries: int) -> pd.DataFrame:
    """One ticker, same yf.download parameters as the service; retries with exponential backoff."""
    import yfinance as yf

    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            raw = yf.download(
                tickers=[symbol],
                start=start,
                end=end,
                interval="1d",
                auto_adjust=True,
                actions=False,
                group_by="column",
                multi_level_index=True,
                progress=False,
                threads=False,
            )
            if raw is None or raw.empty:
                raise RuntimeError("Yahoo returned no rows")
            frame = pd.DataFrame({field: raw[field][symbol] for field in ("Open", "High", "Low", "Close", "Volume")})
            index = pd.DatetimeIndex(frame.index)
            if index.tz is not None:
                index = index.tz_localize(None)
            frame.index = index.normalize()
            frame.index.name = "Date"
            frame = frame[~frame.index.duplicated(keep="last")].sort_index()
            frame = frame.dropna(subset=["Close"])
            if frame.empty:
                raise RuntimeError("all closes are empty")
            return frame
        except Exception as error:  # network hiccups and Yahoo rate limits are common; try again
            last_error = error
            if attempt < retries:
                wait = 2 ** (attempt + 1)
                print(f"    {symbol}: {error}; retrying in {wait}s", flush=True)
                time.sleep(wait)
    raise RuntimeError(f"{symbol}: download failed after {retries + 1} attempts: {last_error}")


def write_csv_atomically(frame: pd.DataFrame, path: Path) -> None:
    tmp = path.with_suffix(".csv.tmp")
    frame.to_csv(tmp, float_format="%.10g", date_format="%Y-%m-%d")
    os.replace(tmp, path)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_prices(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, index_col="Date", parse_dates=["Date"])


def longest_run(mask: np.ndarray) -> int:
    best = run = 0
    for flag in mask:
        run = run + 1 if flag else 0
        best = max(best, run)
    return best


def quality_report(out: Path, tickers: pd.DataFrame) -> pd.DataFrame:
    gspc_path = out / file_name("^GSPC")
    calendar = read_prices(gspc_path).index if gspc_path.exists() else None
    rows = []
    for symbol, role in zip(tickers["symbol"], tickers["role"]):
        path = out / file_name(symbol)
        if not path.exists():
            rows.append({"symbol": symbol, "role": role, "status": "missing file"})
            continue
        close = read_prices(path)["Close"]
        changes = close.pct_change().dropna()
        row = {
            "symbol": symbol,
            "role": role,
            "status": "ok",
            "rows": len(close),
            "first_date": close.index[0].date().isoformat(),
            "last_date": close.index[-1].date().isoformat(),
            "nonpositive_prices": int((close <= 0).sum()),
            "moves_over_40pct": int((changes.abs() > MAX_ABS_DAILY_MOVE).sum()),
            "largest_move": float(changes.abs().max()) if len(changes) else np.nan,
            "longest_flat_run": longest_run((changes == 0).to_numpy()),
        }
        if calendar is not None:
            span = calendar[(calendar >= close.index[0]) & (calendar <= close.index[-1])]
            missing = ~span.isin(close.index)
            row["missing_vs_gspc"] = int(missing.sum())
            row["longest_gap_vs_gspc"] = longest_run(missing)
            row["extra_vs_gspc"] = int((~close.index.isin(calendar)).sum())
        if role == "stock":
            row["gate_a_history_by_1995"] = bool(close.index[0] <= GATE_A_FIRST_DATE)
        notes = []
        if row["nonpositive_prices"]:
            notes.append("non-positive prices")
        if row["moves_over_40pct"] and role != "vix":
            notes.append(f"{row['moves_over_40pct']} daily moves over 40%")
        if row["longest_flat_run"] >= 5 and role != "vix":
            notes.append(f"price unchanged {row['longest_flat_run']} days in a row")
        if row.get("longest_gap_vs_gspc", 0) > LONG_GAP_DAYS:
            notes.append(f"gap of {row['longest_gap_vs_gspc']} trading days")
        if role == "stock" and not row["gate_a_history_by_1995"]:
            notes.append("history starts after 1995-01-01 (gate A): replace with a stock from the same sector")
        row["notes"] = "; ".join(notes)
        rows.append(row)
    report = pd.DataFrame(rows)
    report.to_csv(out / "quality_report.csv", index=False)
    return report


def write_manifest(out: Path, tickers: pd.DataFrame, args: argparse.Namespace) -> dict:
    import yfinance as yf

    files = []
    for symbol in tickers["symbol"]:
        path = out / file_name(symbol)
        if not path.exists():
            continue
        close = read_prices(path)["Close"]
        files.append({
            "symbol": symbol,
            "file": path.name,
            "rows": int(len(close)),
            "first_date": close.index[0].date().isoformat(),
            "last_date": close.index[-1].date().isoformat(),
            "sha256": sha256(path),
        })
    manifest = {
        "source": "Yahoo Finance via yfinance.download(auto_adjust=True, interval='1d')",
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "start": args.start,
        "end": args.end,
        "yfinance": yf.__version__,
        "pandas": pd.__version__,
        "python": platform.python_version(),
        "files": files,
        "note": "Yahoo Finance terms do not allow redistributing this data: keep it private, do not commit it to git.",
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tickers", default=str(HERE / "tickers.csv"))
    parser.add_argument("--out", default=str(HERE / "data" / "prices"))
    parser.add_argument("--start", default="1990-01-01")
    parser.add_argument("--end", default=None, help="exclusive end date, default: up to today")
    parser.add_argument("--only", default=None, help="comma-separated symbols to download")
    parser.add_argument("--force", action="store_true", help="re-download files that already exist")
    parser.add_argument("--sleep", type=float, default=1.5, help="pause between tickers, seconds")
    parser.add_argument("--retries", type=int, default=4)
    parser.add_argument("--check-only", action="store_true", help="only rebuild manifest and quality report")
    args = parser.parse_args()

    tickers = pd.read_csv(args.tickers, keep_default_na=False)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    wanted = list(tickers["symbol"])
    if args.only:
        wanted = [s.strip() for s in args.only.split(",") if s.strip()]

    failed = []
    if not args.check_only:
        for i, symbol in enumerate(wanted, 1):
            path = out / file_name(symbol)
            if path.exists() and not args.force:
                print(f"[{i}/{len(wanted)}] {symbol}: already downloaded, skipping (use --force to refresh)")
                continue
            try:
                frame = download_one(symbol, args.start, args.end, args.retries)
                write_csv_atomically(frame, path)
                print(f"[{i}/{len(wanted)}] {symbol}: {len(frame)} days, "
                      f"{frame.index[0].date()} .. {frame.index[-1].date()} -> {path.name}", flush=True)
            except Exception as error:
                failed.append(symbol)
                print(f"[{i}/{len(wanted)}] {symbol}: FAILED: {error}", flush=True)
            if i < len(wanted):
                time.sleep(args.sleep)

    manifest = write_manifest(out, tickers, args)
    report = quality_report(out, tickers)
    print(f"\nmanifest.json: {len(manifest['files'])} files; quality_report.csv written to {out}")
    flagged = report[report.get("notes", pd.Series(dtype=str)).fillna("") != ""]
    for _, row in flagged.iterrows():
        print(f"  check {row['symbol']}: {row['notes']}")
    if "gate_a_history_by_1995" in report:
        stocks = report[report["role"] == "stock"]
        passed = int(stocks["gate_a_history_by_1995"].fillna(False).astype(bool).sum())
        print(f"Gate A: {passed} of {len(stocks)} stocks have prices by 1995-01-01")
    if failed:
        print(f"Failed: {', '.join(failed)}. Run the script again; it skips files that are already there.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
