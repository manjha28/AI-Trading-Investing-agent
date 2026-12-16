"""Source adapters and persistence for public news and NSE filings."""
from __future__ import annotations

import hashlib
import json
import logging
import time
import tempfile
import re
import threading
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.models import Instrument, InstrumentProviderIdentifier, MarketBar, NewsIngestionFailure, NewsItem, NewsSourcePoll, WatchlistInstrument
from app.services.source_registry import _reserve_host_request
from app.services.isin_links import payload_isin
from app.services.nse_coverage import ANNOUNCEMENTS, record_window

logger = logging.getLogger(__name__)
FILINGS_STALE_HOURS = 24

IST = ZoneInfo("Asia/Kolkata")
GOOGLE_COMPANIES_PER_POLL = 4
_SOURCE_LOCK = threading.Lock()
_SOURCE_COOLDOWN_UNTIL: dict[str, float] = {}
_SOURCE_USER_AGENT = "FinByteNexusNews/1.0 (public RSS/API metadata; contact: local deployment)"


def _reserve_source_request(url: str) -> None:
    host = urlsplit(url).hostname or ""
    with _SOURCE_LOCK:
        now = time.monotonic()
        if _SOURCE_COOLDOWN_UNTIL.get(host, 0.0) > now:
            raise RuntimeError("rate_limited_cooldown_active")
    # Share the research source host queue so concurrent source polling follows
    # the same per-host request schedule.
    _reserve_host_request(host)


def _story_key(headline: str, published: datetime) -> str:
    normalized = re.sub(r"[^a-z0-9]+", " ", headline.casefold()).strip()
    day = published.date().isoformat()
    return hashlib.sha256(f"{day}:{normalized}".encode()).hexdigest()


def _resolve_nse_instrument(db: Session, symbol: str | None, isin: str | None = None) -> Instrument | None:
    """The one NSE instrument this filing belongs to: by the filing's ISIN (issuer key, so a renamed or split company still matches), else by symbol.
    A symbol match is refused when both ISINs are known and differ (a reused symbol). Ambiguous matches stay unlinked."""
    from app.services.isin_links import issuer_key, key_bounds
    key = issuer_key(isin)
    if key:
        lo, hi = key_bounds(key)
        by_isin = db.scalars(select(Instrument).where(Instrument.venue == "NSE", Instrument.isin >= lo, Instrument.isin <= hi)).all()
        by_isin = [i for i in by_isin if issuer_key(i.isin) == key]
        if len(by_isin) == 1:
            return by_isin[0]
        if len(by_isin) > 1:
            return None
    if not symbol:
        return None
    matches = db.scalars(select(Instrument).where(
        func.upper(Instrument.symbol) == symbol.upper(), Instrument.venue == "NSE"
    )).all()
    if len(matches) != 1:
        return None
    if key and matches[0].isin and issuer_key(matches[0].isin) != key:
        return None
    return matches[0]


def _parse_rss(body: bytes, *, source: str) -> list[dict[str, Any]]:
    root = ET.fromstring(body)
    entries = root.findall(".//item")
    if not entries:
        entries = root.findall(".//{http://www.w3.org/2005/Atom}entry")
    parsed = []
    for entry in entries:
        def value(name: str) -> str | None:
            node = entry.find(name)
            if node is None:
                node = entry.find(f"{{http://www.w3.org/2005/Atom}}{name}")
            return node.text.strip() if node is not None and node.text else None
        link_node = entry.find("{http://www.w3.org/2005/Atom}link")
        link = value("link") or (link_node.get("href") if link_node is not None else None)
        stamp = _stamp(value("pubDate") or value("published") or value("updated"))
        title = value("title")
        if title and link and stamp:
            source_node = entry.find("source")
            parsed.append({"title": title, "url": link, "published_at": stamp,
                           "description": value("description") or value("summary"),
                           "publisher": (source_node.text.strip() if source_node is not None and source_node.text else None),
                           "id": value("guid") or value("id"), "source": source})
    return parsed


def _get_source(url: str) -> bytes:
    _reserve_source_request(url)
    response = httpx.get(url, headers={"User-Agent": _SOURCE_USER_AGENT}, timeout=12.0,
                         follow_redirects=True)
    if response.status_code == 429:
        with _SOURCE_LOCK:
            _SOURCE_COOLDOWN_UNTIL[urlsplit(url).hostname or ""] = time.monotonic() + 900
        raise RuntimeError("rate_limited")
    if response.status_code in (401, 403):
        raise RuntimeError("access_denied")
    if response.status_code >= 400:
        raise RuntimeError(f"upstream_http_{response.status_code}")
    return response.content


def _fetch_google_news(query: str) -> list[dict[str, Any]]:
    url = "https://news.google.com/rss/search?" + urlencode({"q": query, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
    items = _parse_rss(_get_source(url), source="google_news")
    for item in items:
        item["publisher"] = item["publisher"] or "Google News"
        item["category"] = "market_news"
        item["raw_symbols"] = []
    return items


def _fetch_gdelt() -> list[dict[str, Any]]:
    query = '(stock OR company OR earnings OR merger OR regulation OR order) sourcecountry:india sourcelang:english'
    url = "https://api.gdeltproject.org/api/v2/doc/doc?" + urlencode({"query": query, "mode": "ArtList", "format": "json", "sort": "DateDesc", "maxrecords": "50"})
    payload = json.loads(_get_source(url))
    items = []
    for row in payload.get("articles", []):
        stamp = _stamp(row.get("seendate"))
        title, link = row.get("title"), row.get("url")
        if not title or not link or not stamp:
            continue
        items.append({"id": row.get("url"), "title": title, "url": link, "published_at": stamp,
                      "description": row.get("snippet"), "publisher": row.get("domain"),
                      "category": row.get("tone") and "market_news" or "market_news",
                      "raw_symbols": [], "source": "gdelt", "published_time_kind": "gdelt_seen_at", "gdelt": row})
    return items


def _stamp(value: Any, *, ist: bool = False) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc)
    if isinstance(value, datetime):
        parsed = value
    else:
        raw = str(value).strip()
        parsed = None
        for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y", "%Y-%m-%d %H:%M:%S"):
            try:
                parsed = datetime.strptime(raw, fmt)
                break
            except ValueError:
                pass
        if parsed is None:
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                try:
                    parsed = parsedate_to_datetime(raw)
                except (TypeError, ValueError, OverflowError):
                    # GDELT uses compact UTC date strings such as 20261105T120000Z.
                    try:
                        parsed = datetime.strptime(raw, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
                    except ValueError:
                        return None
    if parsed.tzinfo is None:
        if not ist:
            return None
        parsed = parsed.replace(tzinfo=IST)
    return parsed.astimezone(timezone.utc)


def _external_id(source: str, value: Any, payload: dict) -> str:
    if value:
        return f"{source}:{value}"[:256]
    encoded = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")).encode()
    return f"{source}:sha256:{hashlib.sha256(encoded).hexdigest()}"


def _store(db: Session, *, source: str, external_id: str, payload: dict, published: datetime,
           headline: str, symbol: str | None, url: str | None = None, publisher: str | None = None,
           category: str | None = None, body: str | None = None, isin: str | None = None) -> int:
    instrument = _resolve_nse_instrument(db, symbol, isin)
    payload = {**payload, "story_key": _story_key(headline, published),
               "full_text_status": "unavailable", "body_kind": "feed_description" if body else None}
    stmt = insert(NewsItem).values(
        external_id=external_id, source=source, source_url=url, instrument_id=instrument.id if instrument else None,
        symbol_raw=symbol, isin=isin, published_at=published, retrieved_at=datetime.now(timezone.utc), publisher=publisher,
        category=category, headline=headline[:1000], body=body, raw_payload=payload,
    ).on_conflict_do_nothing(index_elements=["source", "external_id"])
    result = db.execute(stmt.returning(NewsItem.id))
    return int(result.first() is not None)


def _failure(db: Session, source: str, detail: str, symbol: str | None = None) -> None:
    db.add(NewsIngestionFailure(source=source, symbol_raw=symbol, attempted_at=datetime.now(timezone.utc), detail=detail[:1000]))
    db.commit()


def _in_source_cooldown(db: Session, source: str, now: datetime) -> bool:
    poll = db.get(NewsSourcePoll, source)
    if poll is None or not poll.rate_limited:
        return False
    attempted = poll.last_attempted_at
    if attempted.tzinfo is None:
        attempted = attempted.replace(tzinfo=timezone.utc)
    return now - attempted < timedelta(minutes=15)


def _link_nse_news(db: Session) -> None:
    """Attach unlinked NSE filings to their company: first by the filing's ISIN (issuer key, so filings made under an old symbol or before a split still
    match), then by symbol for filings whose ISIN matched no instrument, refusing a symbol whose instrument has a different known ISIN. Resolved once per
    ISIN and per symbol (the former correlated subquery scanned the instruments table for every unmapped item: 13 s per run on the VM). An ambiguous
    match stays unlinked."""
    from app.services.isin_links import issuer_key, key_bounds
    waiting = (NewsItem.source == "nse", NewsItem.instrument_id.is_(None))
    isins = [i for i in db.scalars(select(NewsItem.isin).where(*waiting, NewsItem.isin.is_not(None)).distinct())]
    if isins:
        by_key: dict[str, list[Any]] = {}
        for iid, isin in db.execute(select(Instrument.id, Instrument.isin).where(Instrument.venue == "NSE", Instrument.isin.is_not(None))):
            by_key.setdefault(issuer_key(isin), []).append(iid)
        groups: dict[str, list[str]] = {}
        for isin in isins:
            groups.setdefault(issuer_key(isin), []).append(isin)
        for key, members in groups.items():
            ids = by_key.get(key) or []
            if len(ids) == 1:
                db.execute(update(NewsItem).where(*waiting, NewsItem.isin.in_(members)).values(instrument_id=ids[0]))
        db.commit()
    wanted: dict[str, list[str]] = {}
    for raw in db.scalars(select(NewsItem.symbol_raw).where(*waiting, NewsItem.symbol_raw.is_not(None)).distinct()):
        wanted.setdefault(raw.upper(), []).append(raw)
    if not wanted:
        return
    found: dict[str, list[tuple[Any, str | None]]] = {}
    for instrument_id, symbol, isin in db.execute(select(Instrument.id, Instrument.symbol, Instrument.isin).where(
            Instrument.venue == "NSE", func.upper(Instrument.symbol).in_(list(wanted)))):
        found.setdefault(symbol.upper(), []).append((instrument_id, isin))
    for symbol, matches in found.items():
        if len(matches) != 1:          # an ambiguous symbol stays unlinked
            continue
        iid, isin = matches[0]
        cond = [*waiting, NewsItem.symbol_raw.in_(wanted[symbol])]
        key = issuer_key(isin)
        if key:                        # the instrument's ISIN is known: only filings without an ISIN, or with the same issuer, take the symbol match
            lo, hi = key_bounds(key)
            cond.append(or_(NewsItem.isin.is_(None), and_(NewsItem.isin >= lo, NewsItem.isin <= hi)))
        db.execute(update(NewsItem).where(*cond).values(instrument_id=iid))
    db.commit()


def ingest(db: Session, filings_days: int = 30, news_days: int = 2) -> dict[str, Any]:
    """Ingest only source-dated items; source failures are persisted and isolated."""
    now = datetime.now(timezone.utc)
    counts = {"nse": 0, "yfinance": 0, "google_news": 0, "gdelt": 0}
    discovered = {source: 0 for source in counts}
    duplicates = {source: 0 for source in counts}
    successful = {source: False for source in counts}
    source_failures = {source: 0 for source in counts}
    source_attempted = {source: True for source in counts}
    failures = 0
    start = date.today() - timedelta(days=filings_days)
    # Per-instrument EXISTS (uses the instrument/interval/time index). The previous form (id IN watchlist OR id IN (market_bars subselect)) made Postgres re-run a 6.7M-row subselect for every
    # instrument, which took many minutes per cycle (8 seconds now, same 359 instruments).
    has_bars = exists().where(MarketBar.instrument_id == Instrument.id, MarketBar.interval.in_(["1d", "1m"]))
    instruments = db.scalars(select(Instrument).where(Instrument.id.in_(select(WatchlistInstrument.instrument_id)) | has_bars)).all()
    try:
        from nse import NSE
        from nse import MemoryCookieStore
        nse = NSE(download_folder=tempfile.gettempdir() + "/trading-copilot-nse-news", cookie_store=MemoryCookieStore())
        methods = (
            ("announcements", nse.announcements, {"from_date": start, "to_date": date.today()}, "seq_id", "exchdisstime", "attchmntText", "desc"),
            ("board_meetings", nse.board_meetings, {}, "bm_id", "bm_timestamp", "bm_desc", "bm_purpose"),
            ("financial_results", nse.financial_results, {"from_date": start, "to_date": date.today()}, "seqNumber", "exchdisstime", "desc", "subject"),
            ("actions", nse.actions, {}, "caBroadcastDate", "caBroadcastDate", "subject", "subject"),
        )
        for endpoint, method, kwargs, id_key, time_key, title_key, category_key in methods:
            try:
                records = method(**kwargs) or []
                successful["nse"] = True
                discovered["nse"] += len(records)
                for row in records:
                    data = dict(row)
                    symbol = data.get("symbol") or data.get("bm_symbol") or data.get("sm_symbol") or None
                    stamp = _stamp(data.get(time_key), ist=True)
                    headline = data.get(title_key) or data.get(category_key)
                    if stamp is None or not headline:
                        continue
                    if stamp < now - timedelta(days=filings_days):
                        continue
                    eid = _external_id("nse:" + endpoint, data.get(id_key), data)
                    inserted = _store(db, source="nse", external_id=eid, payload=data, published=stamp,
                        headline=str(headline), symbol=symbol, url=data.get("attchmntFile") or data.get("xbrl"), category=str(data.get(category_key) or endpoint),
                        isin=payload_isin(data))
                    counts["nse"] += inserted
                    duplicates["nse"] += int(not inserted)
                db.commit()
                if endpoint == "announcements":          # the market-wide feed's window was read in full: V5's governance coverage counts it
                    record_window(db, ANNOUNCEMENTS, start, date.today(), True, records=len(records))
            except Exception as exc:
                db.rollback()
                failures += 1
                source_failures["nse"] += 1
                _failure(db, "nse", f"{endpoint}: {type(exc).__name__}: {exc}")
                if endpoint == "announcements":
                    record_window(db, ANNOUNCEMENTS, start, date.today(), False, error=f"{type(exc).__name__}: {exc}")
            time.sleep(1.0)
    except Exception as exc:
        failures += 1
        source_failures["nse"] += 1
        _failure(db, "nse", f"library unavailable: {type(exc).__name__}: {exc}")

    no_news: list[str] = []
    from app.provider_adapters import YahooFinanceProvider
    yahoo = YahooFinanceProvider()
    yahoo_rate_limited = False
    if _in_source_cooldown(db, "yfinance", now):
        source_attempted["yfinance"] = False
        yahoo_rate_limited = True
    from app import yahoo_guard
    if not yahoo_guard.allowed():
        source_attempted["yfinance"] = False
    for instrument in instruments if source_attempted["yfinance"] else []:
        if not yahoo_guard.allowed():
            break
        ids = db.scalars(select(InstrumentProviderIdentifier).where(InstrumentProviderIdentifier.instrument_id == instrument.id)).all()
        provider_id = next((r for r in ids if r.provider.lower() in {"yahoo", "yfinance"}), None)
        ticker = provider_id.provider_symbol if provider_id else (instrument.symbol + (".NS" if instrument.venue.upper() == "NSE" else ".BO" if instrument.venue.upper() == "BSE" else ""))
        try:
            rows = yahoo.get_news(ticker)
            yahoo_guard.record(True)
            successful["yfinance"] = True
            if not rows:
                no_news.append(instrument.symbol)
            discovered["yfinance"] += len(rows)
            for item in rows:
                data = dict(item)
                content = data.get("content") if isinstance(data.get("content"), dict) else data
                stamp = _stamp(content.get("pubDate") or content.get("providerPublishTime") or content.get("displayTime") or content.get("published_at"))
                title = content.get("title") or content.get("headline")
                if not stamp or not title or stamp < now - timedelta(days=news_days):
                    continue
                related = content.get("relatedTickers") or data.get("relatedTickers") or []
                explicit = any(str(x).upper() == ticker.upper() for x in related) if isinstance(related, list) else False
                named_symbol = instrument.symbol if explicit else None
                url = (content.get("canonicalUrl") or {}).get("url") if isinstance(content.get("canonicalUrl"), dict) else content.get("link") or data.get("link")
                publisher = content.get("publisher") or (content.get("provider") or {}).get("displayName") if isinstance(content.get("provider"), dict) else content.get("publisher")
                inserted = _store(db, source="yfinance", external_id=_external_id("yfinance", data.get("id") or content.get("id"), data), payload=data, published=stamp, headline=str(title), symbol=named_symbol, url=url, publisher=publisher)
                counts["yfinance"] += inserted
                duplicates["yfinance"] += int(not inserted)
            db.commit()
        except Exception as exc:
            failures += 1
            source_failures["yfinance"] += 1
            code = getattr(exc, "code", None) or str(exc)
            category = "rate_limited" if any(token in str(code).casefold() for token in ("rate", "429")) else "upstream_failure"
            _failure(db, "yfinance", f"{category}: {type(exc).__name__}: {exc}", instrument.symbol)
            # Yahoo is optional. Throttling ends this source's poll (continuing would amplify it);
            # any other per-ticker failure skips only that ticker.
            yahoo_guard.record(False)
            if category == "rate_limited":
                yahoo_rate_limited = True
                break
            db.rollback()
            continue
        time.sleep(0.25)

    # One broad query plus a small deterministic company batch per poll keeps RSS
    # volume bounded. Subsequent polls naturally revisit the same stories safely.
    discovery_items: dict[str, list[dict[str, Any]]] = {"google_news": [], "gdelt": []}
    google_queries: list[Any] = ['India stock market earnings merger regulation corporate order']
    company_instruments = [row for row in instruments if row.country == "IN" and row.asset_class == "equity"]
    company_instruments.sort(key=lambda row: row.symbol)
    # Rotate through the whole tracked universe (a stateless, deterministic window per 30-minute slot) so every stock is queried over time.
    if company_instruments:
        slot = int(now.timestamp() // 1800)
        offset = (slot * GOOGLE_COMPANIES_PER_POLL) % len(company_instruments)
        rotated = company_instruments[offset:] + company_instruments[:offset]
    else:
        rotated = []
    for instrument in rotated[:GOOGLE_COMPANIES_PER_POLL]:
        name = instrument.display_name.strip()
        if len(name) >= 5:
            google_queries.append((f'"{name}" (India stock OR earnings OR merger OR order OR regulation)', instrument))
    normalized_queries = [(query, None) if isinstance(query, str) else query for query in google_queries]
    if _in_source_cooldown(db, "google_news", now):
        source_attempted["google_news"] = False
    else:
        for query, queried_instrument in normalized_queries:
            try:
                rows = _fetch_google_news(query)
                if queried_instrument is not None:
                    for row in rows:
                        row["company_refs"] = [queried_instrument.display_name]
                        row["raw_symbols"] = [queried_instrument.symbol]
                        text = f"{row['title']} {row.get('description') or ''}".casefold()
                        if queried_instrument.display_name.casefold() in text:
                            row["resolved_symbol"] = queried_instrument.symbol
                discovery_items["google_news"].extend(rows)
                successful["google_news"] = True
            except Exception as exc:
                failures += 1
                source_failures["google_news"] += 1
                _failure(db, "google_news", f"{type(exc).__name__}: {exc}")
                if "rate_limit" in str(exc).casefold() or "429" in str(exc):
                    break
    if _in_source_cooldown(db, "gdelt", now):
        source_attempted["gdelt"] = False
    else:
        try:
            discovery_items["gdelt"] = _fetch_gdelt()
            successful["gdelt"] = True
        except Exception as exc:
            failures += 1
            source_failures["gdelt"] += 1
            _failure(db, "gdelt", f"{type(exc).__name__}: {exc}")

    for source, items in discovery_items.items():
        seen_urls: set[str] = set()
        for item in items:
            url = item["url"]
            if url in seen_urls:
                continue
            seen_urls.add(url)
            stamp = item["published_at"]
            if stamp < now - timedelta(days=news_days):
                continue
            discovered[source] += 1
            payload = {key: value for key, value in item.items() if key != "published_at"}
            inserted = _store(db, source=source, external_id=_external_id(source, item.get("id") or url, payload),
                payload=payload, published=stamp, headline=item["title"], symbol=item.get("resolved_symbol"), url=url,
                publisher=item.get("publisher"), category=item.get("category"), body=item.get("description"))
            counts[source] += inserted
            duplicates[source] += int(not inserted)
        db.commit()
    # Persist the last observed state, including successful empty polls. Failures
    # remain append-only in news_ingestion_failures for audit history.
    for source in counts:
        poll = db.get(NewsSourcePoll, source)
        if poll is None:
            poll = NewsSourcePoll(source=source, last_attempted_at=now)
            db.add(poll)
        if source_attempted[source]:
            poll.last_attempted_at = now
        if successful[source]:
            poll.last_successful_at = now
        if source_attempted[source]:
            poll.articles_discovered = discovered[source]
            poll.articles_inserted = counts[source]
            poll.duplicates = duplicates[source]
            poll.failure_count = int(db.scalar(select(func.count()).select_from(NewsIngestionFailure).where(
                NewsIngestionFailure.source == source)) or 0)
        latest_failure = db.scalar(select(NewsIngestionFailure).where(
            NewsIngestionFailure.source == source).order_by(NewsIngestionFailure.attempted_at.desc()).limit(1))
        failure_time = latest_failure.attempted_at if latest_failure else None
        if failure_time is not None and failure_time.tzinfo is None:
            failure_time = failure_time.replace(tzinfo=timezone.utc)
        if source_attempted[source] and source_failures[source] and failure_time is not None:
            detail = latest_failure.detail.casefold()
            poll.rate_limited = "rate_limited" in detail or "429" in detail
            poll.last_error_category = ("rate_limited" if poll.rate_limited else
                "access_denied" if "access_denied" in detail else "parsing_error" if "parse" in detail else "upstream_failure")
        elif source_attempted[source]:
            poll.rate_limited = False
            poll.last_error_category = None
        if source_attempted[source]:
            poll.last_article_at = db.scalar(select(func.max(NewsItem.published_at)).where(NewsItem.source == source))
    db.commit()

    _link_nse_news(db)
    unmapped = db.scalars(select(NewsItem.symbol_raw).where(
        NewsItem.symbol_raw.is_not(None), NewsItem.instrument_id.is_(None), NewsItem.source == "nse"
    ).distinct().order_by(NewsItem.symbol_raw)).all()
    return {"inserted": counts, "discovered": discovered, "duplicates": duplicates, "failures": failures,
            "yahoo_rate_limited": yahoo_rate_limited, "symbols_without_news": sorted(set(no_news)),
            "unmapped_nse_symbols": unmapped}


def check_filings_freshness(db: Session, now: datetime | None = None, max_hours: int = FILINGS_STALE_HOURS) -> dict[str, Any]:
    """Warn in the logs when the NSE filings feed has not succeeded for ``max_hours`` (it was silently failing for 17 days: the library still used NSE's old domain). Returns the status; never raises."""
    now = now or datetime.now(timezone.utc)
    try:
        poll = db.get(NewsSourcePoll, "nse")
        last = None if poll is None else poll.last_successful_at
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        age_h = None if last is None else (now - last).total_seconds() / 3600
        stale = last is None or age_h > max_hours
        if stale:
            logger.warning("nse_filings_stale last_success=%s age_hours=%s last_error=%s; the event calendar and corporate-event gate are unreliable until it recovers",
                           None if last is None else last.isoformat(), None if age_h is None else round(age_h, 1), None if poll is None else poll.last_error_category)
        return {"stale": stale, "last_successful_at": None if last is None else last.isoformat(), "age_hours": age_h, "last_error": None if poll is None else poll.last_error_category}
    except Exception as exc:  # noqa: BLE001 - a monitoring check must never break ingestion
        logger.warning("nse_filings_freshness_check_failed error_class=%s", type(exc).__name__)
        return {"stale": None, "error": type(exc).__name__}


async def news_ingest_loop() -> None:
    """Scheduled news and filings ingestion, so per-stock news no longer depends on someone calling POST /news/ingest."""
    import asyncio
    import logging
    from app.config import settings
    from app.db import engine
    log = logging.getLogger(__name__)
    await asyncio.sleep(90)
    while True:
        try:
            def cycle() -> dict[str, Any]:
                with Session(engine) as db:
                    return ingest(db)
            result = await asyncio.to_thread(cycle)
            log.info("news_ingest_cycle %s", {k: v for k, v in result.items() if isinstance(v, (int, str, bool))})
        except Exception as exc:  # noqa: BLE001 - the loop must survive any single failure
            log.warning("news_ingest_cycle_failed error_class=%s", type(exc).__name__)
        try:                                   # every cycle, success or not: warn when the NSE feed has not succeeded for 24 hours
            def freshness() -> dict[str, Any]:
                with Session(engine) as db:
                    return check_filings_freshness(db)
            await asyncio.to_thread(freshness)
        except Exception as exc:  # noqa: BLE001
            log.warning("nse_filings_freshness_failed error_class=%s", type(exc).__name__)
        await asyncio.sleep(settings.news_ingest_interval_seconds)
