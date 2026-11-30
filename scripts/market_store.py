#!/usr/bin/env python3
"""Downloaded market data, kept on the VM so it is never fetched twice: /opt/nexus/data/market/<source>/<SYMBOL>/<resolution>.csv.gz

Owner rule (30 Nov 2026): every data run saves what it downloads here, per coin or scrip.
    from market_store import save, push, pull          # run research with PYTHONPATH=scripts
    save("delta", "BTCUSD", "15m", df); push()         # df has a `t` column (UTC time or epoch seconds); rows merge with what is already stored
    df = pull("delta", "BTCUSD", "15m")                # None when the VM has nothing: only then download
CLI: market_store.py push | list [source] | pull <source> <symbol> <resolution>
Public and broker market data only: no account data, keys or portfolio rows."""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

import pandas as pd

VM = os.environ.get("NEXUS_VM", "nexus@34.14.221.23")
SSH = f"ssh -i {Path.home() / '.ssh' / 'nexus_vm'} -o BatchMode=yes"
REMOTE = "/opt/nexus/data/market"
LOCAL = Path(os.environ.get("MARKET_STORE_LOCAL", "/tmp/market_store"))
NAME = re.compile(r"^[\w&.\-]+$")          # some Binance symbols are not ASCII


def _rel(source: str, symbol: str, resolution: str) -> str:
    if not all(NAME.match(p) and p not in (".", "..") for p in (source, symbol, resolution)):
        raise ValueError(f"unsafe name in {source}/{symbol}/{resolution}")
    return f"{source}/{symbol}/{resolution}.csv.gz"


def _read(path: Path) -> pd.DataFrame:
    d = pd.read_csv(path)
    d["t"] = pd.to_datetime(d["t"], utc=True, format="ISO8601")
    return d


def _write(path: Path, d: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    d.to_csv(part, index=False, date_format="%Y-%m-%dT%H:%M:%SZ", compression={"method": "gzip", "compresslevel": 5})
    part.replace(path)


def merge(old: pd.DataFrame | None, new: pd.DataFrame) -> pd.DataFrame:
    """One row per time; the newer download wins."""
    both = new if old is None else pd.concat([old, new], ignore_index=True)
    return both.drop_duplicates("t", keep="last").sort_values("t", ignore_index=True)


def save(source: str, symbol: str, resolution: str, frame: pd.DataFrame) -> Path:
    d = frame.copy()
    d["t"] = pd.to_datetime(d["t"], utc=True, unit="s" if pd.api.types.is_numeric_dtype(d["t"]) else None)
    path = LOCAL / _rel(source, symbol, resolution)
    _write(path, merge(_read(path) if path.exists() else None, d))
    return path


def _rsync(files: list[str], source: str, target: str, extra: tuple[str, ...] = ()) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".txt") as listing:
        listing.write("\n".join(files) + "\n")
        listing.flush()
        subprocess.run(["rsync", "-a", "--files-from", listing.name, "-e", SSH, *extra, source, target], check=True)


def push() -> int:
    """Upload everything saved locally. A file the VM already has is merged with it first, never overwritten blind."""
    return push_files(sorted(str(p.relative_to(LOCAL)) for p in LOCAL.rglob("*") if p.is_file() and p.suffix != ".part"))


def push_files(files: list[str]) -> int:
    """The same for a chosen list of paths relative to the local store."""
    if not files:
        return 0
    subprocess.run([*shlex.split(SSH), VM, f"mkdir -p {REMOTE}"], check=True)
    with tempfile.TemporaryDirectory(dir=LOCAL.parent) as tmp:
        _rsync(files, f"{VM}:{REMOTE}/", tmp, ("--ignore-missing-args",))
        for rel in files:
            theirs = Path(tmp) / rel
            if theirs.exists() and rel.endswith(".csv.gz") and theirs.read_bytes() != (LOCAL / rel).read_bytes():
                _write(LOCAL / rel, merge(_read(theirs), _read(LOCAL / rel)))
    _rsync(files, f"{LOCAL}/", f"{VM}:{REMOTE}/")
    return len(files)


def pull(source: str, symbol: str, resolution: str) -> pd.DataFrame | None:
    rel = _rel(source, symbol, resolution)
    LOCAL.mkdir(parents=True, exist_ok=True)
    _rsync([rel], f"{VM}:{REMOTE}/", str(LOCAL), ("--ignore-missing-args",))
    return _read(LOCAL / rel) if (LOCAL / rel).exists() else None


if __name__ == "__main__":
    command, args = (sys.argv[1] if len(sys.argv) > 1 else ""), sys.argv[2:]
    if command == "push":
        print("uploaded", push(), "files")
    elif command == "list":
        where = f"{REMOTE}/{args[0]}" if args and NAME.match(args[0]) else REMOTE
        subprocess.run([*shlex.split(SSH), VM, f"cd {where} && find . -name '*.csv.gz' | sort && du -sh ."], check=True)
    elif command == "pull" and len(args) == 3:
        got = pull(*args)
        print("nothing stored" if got is None else f"{len(got)} rows, {got.t.min()} to {got.t.max()}: {LOCAL / _rel(*args)}")
    else:
        sys.exit(__doc__)
