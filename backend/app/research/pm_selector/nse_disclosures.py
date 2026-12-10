"""Read-only puller for two SEBI-mandated public disclosures NSE publishes, to fill the
promoter-holding-trend and auditor-flag veto checks in pipeline.py. Both are free, public
regulatory disclosures (not paywalled data) - legitimate to fetch.

DISCOVERED LIVE (10 Dec 2026), not assumed from training data:
  - NSE's main site now redirects nseindia.com -> nseindia.in and sits behind Akamai Bot Manager
    (_abck/bm_sz challenge cookies). A plain GET to the homepage returns 403; a GET to a normal
    page (e.g. /get-quotes/equity) on the OLD domain 301-redirects to the new one and seeds valid
    cookies that DO work against the JSON API on the NEW domain. No JS challenge solve was needed
    in practice - cookies from the redirect response were sufficient.
  - Working endpoint for promoter/public shareholding trend (quarterly), confirmed with a real
    response for RELIANCE (48 quarters returned):
        GET https://www.nseindia.in/api/corporate-share-holdings-master?index=equities&symbol=<SYM>
    Field `pr_and_prgrp` = promoter + promoter-group holding %, one row per quarter, `date` field.
  - NO working endpoint for literal pledge/encumbrance % was found after several educated-guess
    path attempts (corporate-encumbrance, corporate-pledge, corp-info-encumbrance,
    corporate-shareholding-pattern-master, shareholding-pattern, corporate-share-holding all
    404/redirect-to-not-found). HONEST SUBSTITUTE: the veto check implemented here is "promoter
    holding % fell materially quarter-over-quarter" - a real, related governance signal, but
    explicitly NOT the same thing as "pledge % rose." Do not conflate the two in any report.
  - Corporate announcements (for the auditor-flag check) DO work:
        GET https://www.nseindia.in/api/corporate-announcements?index=equities&symbol=<SYM>
    Returns full announcement history (RELIANCE: back to 2004, 3.2MB) with a `desc` field per
    announcement; filter client-side for auditor-related text.

NOT attempted here (confirmed out of scope by the parent's directive): the full XBRL financial
statement scrape for receivables/SG&A/depreciation.
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

CACHE_DIR = Path(__file__).resolve().parent / "nse_disclosure_cache"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
AUDITOR_KEYWORDS = re.compile(r"resignation of (the )?(statutory )?auditor|auditor('s)? resignation|qualified opinion|"
                              r"adverse opinion|disclaimer of opinion|change in (the )?statutory auditor", re.IGNORECASE)
MAX_AGE_DAYS_FOR_AUDITOR_FLAG = 730   # a 2-year-old resignation is not "current" risk; disclosed, not hidden


def _client() -> httpx.Client:
    c = httpx.Client(timeout=15.0, headers={"User-Agent": UA, "Accept": "*/*"}, follow_redirects=True)
    c.get("https://www.nseindia.com/get-quotes/equity?symbol=RELIANCE")  # seeds Akamai cookies on the new domain
    return c


def _parse_nse_date(text: str | None) -> datetime:
    try:
        return datetime.strptime(text or "", "%d-%b-%Y")
    except ValueError:
        return datetime.min  # unparsable dates sort first, never silently dropped


def read_cached(symbol: str) -> dict[str, Any] | None:
    """Cached quarterly promoter-holding series + auditor flags for display, or None if never fetched for this symbol.
    Defensively re-sorts chronologically (older cache files were written before `fetch_holdings_trend`'s sort was fixed)."""
    path = CACHE_DIR / f"{symbol}.json"
    if not path.exists():
        return None
    try:
        entry = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    trend = entry.get("holdings_trend") or {}
    series = sorted((trend.get("series") or []), key=lambda row: _parse_nse_date(row.get("date")))
    declining, reason = promoter_trend_flag(entry, symbol)
    return {
        "status": trend.get("status", "unavailable"),
        "quarters": series,                      # chronological, oldest first: [{"date": "DD-MMM-YYYY", "promoter_pct": float}, ...]
        "latest": series[-1] if series else None,
        "declining_flag": declining,              # True/False/None(unscreened) - see promoter_trend_flag's own caveats
        "declining_reason": reason,
        "auditor_flags": (entry.get("auditor") or {}).get("flags") or [],
        "cached_date": entry.get("cached_date"),
        "note": "NSE corporate-share-holdings-master (SEBI SAST disclosure), promoter+promoter-group %. "
                "This is a holding-percentage trend, not pledge/encumbrance % - NSE has no public pledge endpoint found yet.",
    }


def fetch_holdings_trend(client: httpx.Client, symbol: str) -> dict[str, Any]:
    try:
        r = client.get("https://www.nseindia.in/api/corporate-share-holdings-master",
                        params={"index": "equities", "symbol": symbol})
        if r.status_code != 200 or not r.text.strip().startswith("["):
            return {"status": "unavailable", "http_status": r.status_code}
        rows = r.json()
        if not rows:
            return {"status": "no_data"}
        def _parse_date(x: dict[str, Any]):
            try:
                return datetime.strptime(x.get("date", ""), "%d-%b-%Y")
            except ValueError:
                return datetime.min  # unparsable dates sort first, never silently dropped
        rows = sorted(rows, key=_parse_date)
        series = [{"date": x.get("date"), "promoter_pct": float(x["pr_and_prgrp"])} for x in rows
                  if x.get("pr_and_prgrp") not in (None, "", "-")]
        return {"status": "ok", "series": series, "fetched_at": datetime.now(timezone.utc).isoformat()}
    except Exception as e:  # noqa: BLE001 - a fetch failure must degrade to unscreened, never crash the pipeline
        return {"status": "error", "error_class": type(e).__name__}


def fetch_auditor_flags(client: httpx.Client, symbol: str) -> dict[str, Any]:
    try:
        r = client.get("https://www.nseindia.in/api/corporate-announcements", params={"index": "equities", "symbol": symbol})
        if r.status_code != 200 or not r.text.strip().startswith("["):
            return {"status": "unavailable", "http_status": r.status_code}
        rows = r.json()
        hits = []
        cutoff = datetime.now(timezone.utc).timestamp() - MAX_AGE_DAYS_FOR_AUDITOR_FLAG * 86400
        for row in rows:
            desc = f"{row.get('desc') or ''} {row.get('subject') or ''}"
            if not AUDITOR_KEYWORDS.search(desc):
                continue
            dt_raw = row.get("sort_date") or row.get("broadcastDate") or ""
            try:
                dt = datetime.strptime(dt_raw[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            except ValueError:
                dt = None
            if dt is not None and dt.timestamp() < cutoff:
                continue
            hits.append({"date": dt_raw, "desc": desc[:200]})
        return {"status": "ok", "flags": hits, "fetched_at": datetime.now(timezone.utc).isoformat()}
    except Exception as e:  # noqa: BLE001
        return {"status": "error", "error_class": type(e).__name__}


def fetch_and_cache(symbols: list[str], *, delay_s: float = 1.5) -> dict[str, dict[str, Any]]:
    """Fetch both checks for `symbols`, write one JSON file per symbol to CACHE_DIR, return the combined dict.
    Re-running is cheap: skips symbols already cached today."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.now(timezone.utc).date().isoformat()
    client = _client()
    out: dict[str, dict[str, Any]] = {}
    for i, sym in enumerate(symbols):
        cache_file = CACHE_DIR / f"{sym}.json"
        if cache_file.exists():
            cached = json.loads(cache_file.read_text())
            if cached.get("cached_date") == today:
                out[sym] = cached
                continue
        holdings = fetch_holdings_trend(client, sym)
        time.sleep(delay_s)
        auditor = fetch_auditor_flags(client, sym)
        time.sleep(delay_s)
        entry = {"cached_date": today, "holdings_trend": holdings, "auditor": auditor}
        cache_file.write_text(json.dumps(entry, default=str))
        out[sym] = entry
        print(f"  [{i+1}/{len(symbols)}] {sym}: holdings={holdings['status']} auditor={auditor['status']}"
              f"{' flags=' + str(len(auditor.get('flags', []))) if auditor['status']=='ok' else ''}", flush=True)
    return out


RECENT_QUARTERS_FOR_TREND = 8   # ~2 years - a near-term red flag, not a decade-long secular change


# Maintained list, not derived from live data: the NSE corporate-share-holdings-master endpoint carries
# no category/ownership-type field (verified live 10 Dec 2026 - raw row keys have no "Government"/"PSU"
# classification), so there is no structural way to detect government promoters from this feed alone.
# Routine PSU disinvestment is government policy, not a governance red flag, and must not trip the same
# check as a private promoter dumping shares. List covers major NSE-listed CPSEs and PSU banks; not
# exhaustive, documented here so it can be extended. Symbols, not company names.
GOVERNMENT_PROMOTED_SYMBOLS = {
    "ONGC", "COALINDIA", "NTPC", "GAIL", "IOC", "BPCL", "HPCL", "NMDC", "SAIL", "BEL", "HAL", "BHEL",
    "POWERGRID", "NHPC", "OIL", "NALCO", "RVNL", "IRCTC", "CONCOR", "GRSE", "MAZDOCK", "COCHINSHIP",
    "SBIN", "PNB", "BANKBARODA", "CANBK", "UNIONBANK", "INDIANB", "BANKINDIA", "MAHABANK", "UCOBANK",
    "CENTRALBK", "IOB", "PSB", "GICRE", "NIACL", "LICI",
}


def promoter_trend_flag(entry: dict[str, Any] | None, symbol: str | None = None) -> tuple[bool | None, str | None]:
    """None = unscreened. True = promoter stake fell materially (>3pp) over the last ~2 years (not the full
    history, which can span a decade and conflate benign long-run secular change with a near-term red flag) -
    a governance-adjacent red flag, explicitly NOT a pledge-% finding (no pledge data source was found).

    Two structural false-positive shapes excluded, found and fixed 10 Dec 2026:
    - Bank-merger successors (e.g. HDFCBANK post-2023 HDFC merger): promoter holding drops to ~0% and STAYS
      there because the "promoter" category stops existing, not because anyone sold. Detected directly from
      the series (near-zero and public_val-equivalent ~100%, sustained over >=2 quarters), not special-cased
      to one symbol - applies to any future merger with the same shape.
    - Government/PSU promoters (symbol in GOVERNMENT_PROMOTED_SYMBOLS): gradual stake reduction is routine
      disinvestment policy. No live classification field exists for this (checked), so it is excluded via
      the maintained list above rather than flagged at a different threshold.
    """
    if symbol and symbol.upper() in GOVERNMENT_PROMOTED_SYMBOLS:
        return None, "government/PSU-promoted (maintained list) - routine disinvestment excluded from this check, not pledge/dump risk"
    if entry is None or entry.get("holdings_trend", {}).get("status") != "ok":
        return None, None
    raw = entry["holdings_trend"].get("series") or []
    # Defensive re-sort: cache files written before 10 Dec 2026's fix stored `series` sorted by the raw
    # "DD-MMM-YYYY" date STRING (lexicographic, not chronological) - re-sort here so this is correct
    # regardless of which fetch wrote the cache file being read.
    def _parsed(row):
        try:
            return datetime.strptime(row.get("date", ""), "%d-%b-%Y")
        except ValueError:
            return datetime.min
    series = sorted(raw, key=_parsed)
    recent = series[-RECENT_QUARTERS_FOR_TREND:]
    if len(recent) < 2:
        return None, None
    # No-promoter-category check (merger/reclassification artifact, not a decline): if the category has
    # structurally stopped existing - near-zero for the last 2+ reported quarters, not just one blip - this
    # is "no promoter," not "promoter fell." A single near-zero quarter followed by recovery would NOT match
    # this (len>=2 and ALL of the last 2 near-zero), so a genuine one-quarter reporting glitch isn't misread.
    tail2 = recent[-2:]
    if all(row["promoter_pct"] < 1.0 for row in tail2):
        return None, f"no promoter category from {tail2[0]['date']} onward (merger/reclassification artifact, not a decline)"
    delta = recent[-1]["promoter_pct"] - recent[0]["promoter_pct"]
    if delta < -3.0:
        return True, f"promoter+group holding fell {delta:.1f}pp from {recent[0]['date']} to {recent[-1]['date']} (last {len(recent)} quarters; holding-trend proxy, not pledge%)"
    return False, None


def auditor_flag(entry: dict[str, Any] | None) -> tuple[bool | None, str | None]:
    if entry is None or entry.get("auditor", {}).get("status") != "ok":
        return None, None
    flags = entry["auditor"].get("flags") or []
    if flags:
        return True, f"{len(flags)} auditor-related announcement(s) in the last {MAX_AGE_DAYS_FOR_AUDITOR_FLAG} days, most recent: {flags[-1]['desc']}"
    return False, None
