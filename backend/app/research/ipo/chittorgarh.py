"""Day-wise category bids of past issues from Chittorgarh's free subscription articles, used only to learn how bids build up over the bidding days.

Chittorgarh's own day-wise table is behind a login (IPOMatrix) and is not used. Its free news articles ("... IPO Subscribed 0.83x on Day 1", "... Ahead of
Closing", "... on Final Day") state the category figures in their text with the time they were last updated. Each article is read by rule:

* the time comes from its "Updated" (else "Published") stamp, in IST; the bidding day follows from the issue's own dates (bidphase.phase);
* a figure is the first "N times" or "Nx" after a category's name (QIB, NII, big or small NII, retail, employee, and the issue as a whole);
* an article is dropped when the whole-issue figure is not inside the range of the QIB, NII and retail figures it gives (a sign the text mixes two readings);
* an issue's articles are kept only when its final-day article agrees with the closing numbers stored from NSE (QIB and total within 5%, or 0.05x when small).
  Issues without a final-day article, or without NSE's closing numbers, keep nothing.

Kept readings are stored as bid snapshots with source "chittorgarh_news" (never as closing numbers; NSE's stay the closing numbers). Nothing here signs in, and
every page fetched is kept on disk, so a second run reads from disk. One request every 3 seconds or more; stops after 5 failures in a row."""
from __future__ import annotations

import hashlib
import html as htmllib
import logging
import re
import time as _time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session, defer

from app.models.ipo import IpoIssue, IpoSubscriptionSnapshot
from app.research.ipo import bidphase as BP, parse as P, store

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
BASE = "https://www.chittorgarh.com"
SOURCE = "chittorgarh_news"
AGREE_PCT = 5.0
AGREE_ABS = 0.05

# category -> name patterns, most specific first (big and small NII before NII)
_CAT_PATTERNS: list[tuple[str, str]] = [
    ("bnii", r"\bbig\s+NIIs?\b|\bbNIIs?\b|NIIs?\s+(?:bidding|applying)\s+above\s+(?:Rs\.?|₹)\s*10\s*lakhs?"),
    ("snii", r"\bsmall\s+NIIs?\b|\bsNIIs?\b|NIIs?\s+(?:bidding|applying)\s+(?:up\s*to|below)\s+(?:Rs\.?|₹)\s*10\s*lakhs?"),
    ("qib", r"Qualified\s+Institutional\s+Buyers?|\bQIBs?\b"),
    ("nii", r"Non[-\s]Institutional\s+Investors?|\bNIIs?\b|\bHNIs?\b"),
    ("retail", r"Retail\s+(?:Individual\s+)?Investors?|\bRIIs?\b|\bretail\b"),
    ("employee", r"\bEmployees?\b"),
    ("total", r"(?:IPO|issue|offer)\s+(?:has\s+been|was|is|got|stands?)\s+(?:\w+\s+){0,2}subscribed|overall\s+subscription|subscribed\s+overall"),
]
_FIGURE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(?:times|x\b)", re.I)
_STAMP = re.compile(r"(Updated|Published)\s*(?:on|:)?\s*[:\-]?\s*([A-Z][a-z]{2,8}\.?\s+\d{1,2},?\s+\d{4}),?\s*(\d{1,2}:\d{2}\s*[AP]M)", re.I)
_SYMBOL = re.compile(r"NSE\s+(?:Symbol|Code|Script\s+Code)\s*[:|]?\s*([A-Z][A-Z0-9&\-]{1,19})\b")
_IPO_LINK = re.compile(r"/ipo/([a-z0-9-]+-ipo)/(\d+)/")
_NEWS_LINK = re.compile(r"(?:https://www\.chittorgarh\.com)?(/news-detail/ipo/(?:ipo-subscription|closed-ipo)/([a-z0-9-]+)/(\d+)/?)")


def text_of(page_html: str) -> str:
    """The visible text of a page, one line per block."""
    s = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", page_html)
    s = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h[1-6]|td|th)>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = htmllib.unescape(s)
    return "\n".join(re.sub(r"[ \t\xa0]+", " ", line).strip() for line in s.splitlines() if line.strip())


_END = re.compile(r"\n(?:Related|Also Read|Read More|Latest (?:IPO )?News|Disclaimer|More News|Similar News|Recent News|Tags?:)", re.I)


def article_body(page_html: str) -> str:
    """The article's own text: the <article> element when the page has one, else from the first Published/Updated stamp to the first block that starts
    another list (Related, Also Read, Latest News ...), at most 6000 characters. Menus and side lists are left out, so their figures are never read."""
    m = re.search(r"(?is)<article\b[^>]*>(.*?)</article>", page_html)
    t = text_of(m.group(1)) if m else text_of(page_html)
    st = _STAMP.search(t)
    title = ""
    h1 = re.search(r"(?is)<h1\b[^>]*>(.*?)</h1>", page_html)
    if h1:
        title = text_of(h1.group(1))
    if not m and st:
        t = t[st.start():]
    end = _END.search(t)
    if end:
        t = t[:end.start()]
    t = t[:6000]
    return (title + "\n" + t) if title and title not in t[:400] else t


def article_figures(text: str) -> dict[str, float]:
    """Category -> times subscribed, as the article's text states them. A name counts only for the first figure after it, within 160 characters and before
    the next category's name."""
    hits: list[tuple[int, int, str]] = []
    taken: list[tuple[int, int]] = []
    for cat, pat in _CAT_PATTERNS:
        for m in re.finditer(pat, text, flags=re.I):
            if any(a < m.end() and m.start() < b for a, b in taken):
                continue
            taken.append((m.start(), m.end()))
            hits.append((m.start(), m.end(), cat))
    hits.sort()
    out: dict[str, float] = {}
    for i, (_s, e, cat) in enumerate(hits):
        if cat in out:
            continue
        stop = min(e + 160, hits[i + 1][0] if i + 1 < len(hits) else len(text))
        m = _FIGURE.search(text, e, stop)
        if m:
            out[cat] = float(m.group(1))
    return out


def article_time(text: str) -> datetime | None:
    found: dict[str, datetime] = {}
    for m in _STAMP.finditer(text):
        try:
            d = datetime.strptime(f"{m.group(2).replace('.', '').replace(',', '')} {m.group(3).upper().replace(' ', '')}", "%b %d %Y %I:%M%p")
        except ValueError:
            try:
                d = datetime.strptime(f"{m.group(2).replace('.', '').replace(',', '')} {m.group(3).upper().replace(' ', '')}", "%B %d %Y %I:%M%p")
            except ValueError:
                continue
        found.setdefault(m.group(1).lower(), d.replace(tzinfo=IST))
    return found.get("updated") or found.get("published")


def consistent(fig: dict[str, float]) -> bool:
    """The whole-issue figure lies within the range of the QIB, NII and retail figures (with a little rounding room)."""
    parts = [fig[c] for c in ("qib", "nii", "retail") if c in fig]
    if "total" not in fig or len(parts) < 2:
        return False
    return min(parts) - 0.02 <= fig["total"] <= max(parts) + 0.02


def agrees(a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return False
    return abs(a - b) <= max(AGREE_ABS, abs(b) * AGREE_PCT / 100)


def categories(fig: dict[str, float]) -> dict[str, dict[str, Any]]:
    return {c: {"times": v, "offered": None, "bid": None, "applications": None} for c, v in fig.items()}


@dataclass
class Article:
    url: str
    at: datetime | None
    figures: dict[str, float]
    ok: bool
    title: str = ""


@dataclass
class IssueResult:
    issue_key: str
    page: str
    articles: list[Article] = field(default_factory=list)
    kept: int = 0
    reason: str = ""


class Polite:
    """One request every ``min_interval`` seconds or more, pages kept on disk, stops after ``max_errors`` failures in a row."""

    def __init__(self, raw_dir: str | Path, *, min_interval: float = 3.0, max_errors: int = 5, budget: int = 2000, get: Callable[[str], str] | None = None) -> None:
        self.dir = Path(raw_dir) / "chittorgarh"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.min_interval, self.max_errors, self.budget = min_interval, max_errors, budget
        self._last = 0.0
        self._errors = 0
        self._get = get
        self._client: Any = None

    def _fetch(self, url: str) -> str:
        if self._get is not None:
            return self._get(url)
        import httpx
        if self._client is None:
            self._client = httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) FinByteNexus-research/1.0"})
        r = self._client.get(url)
        r.raise_for_status()
        return r.text

    def page(self, url: str, *, fresh: bool = False) -> str | None:
        path = self.dir / (hashlib.sha256(url.encode()).hexdigest()[:24] + ".html")
        if path.exists() and not fresh:
            return path.read_text(encoding="utf-8", errors="replace")
        if self.budget <= 0 or self._errors >= self.max_errors:
            return None
        wait = self.min_interval - (_time.monotonic() - self._last)
        if wait > 0 and self._get is None:
            _time.sleep(wait)
        self._last = _time.monotonic()
        self.budget -= 1
        try:
            body = self._fetch(url)
        except Exception as exc:  # noqa: BLE001 - logged and counted; a missing page is skipped
            self._errors += 1
            logger.info("chittorgarh: %s failed (%s)", url, type(exc).__name__)
            return None
        self._errors = 0
        path.write_text(body, encoding="utf-8")
        return body

    @property
    def stopped(self) -> bool:
        return self._errors >= self.max_errors

    def close(self) -> None:
        if self._client is not None:
            self._client.close()


def ipo_pages_for_year(c: Polite, year: int) -> dict[str, str]:
    """slug -> IPO page URL from the mainboard list for one year (whatever the server's page carries), plus the subscription and closed-issue news lists."""
    out: dict[str, str] = {}
    for url in (f"{BASE}/report/ipo-in-india-list-main-board-sme/82/mainboard/?year={year}",):
        body = c.page(url)
        for m in _IPO_LINK.finditer(body or ""):
            out.setdefault(m.group(1), f"{BASE}/ipo/{m.group(1)}/{m.group(2)}/")
    return out


def news_links(body: str) -> list[str]:
    seen: list[str] = []
    for m in _NEWS_LINK.finditer(body or ""):
        u = BASE + m.group(1).rstrip("/") + "/"
        if u not in seen:
            seen.append(u)
    return seen


def match_issue(db: Session, page_text: str, slug: str) -> IpoIssue | None:
    m = _SYMBOL.search(page_text)
    if m:
        hit = store.find_issue(db, symbol=m.group(1), company_name=m.group(1))
        if hit is not None:
            return hit
    name = re.sub(r"-ipo$", "", slug).replace("-", " ")
    want = P.slug(name)
    for i in db.scalars(select(IpoIssue).options(defer(IpoIssue.raw)).where(IpoIssue.board == "mainboard")):
        if P.slug(i.company_name).startswith(want) or want.startswith(P.slug(i.company_name)):
            return i
    return None


def import_issue(db: Session, c: Polite, issue: IpoIssue, page_url: str, page_body: str, *, write: bool = True) -> IssueResult:
    """Reads one issue's subscription articles and stores the day-wise ones when its final-day article agrees with NSE's closing numbers."""
    res = IssueResult(issue.issue_key, page_url)
    final_snap = db.scalar(select(IpoSubscriptionSnapshot).where(IpoSubscriptionSnapshot.issue_id == issue.id, IpoSubscriptionSnapshot.is_final.is_(True),
                                                                IpoSubscriptionSnapshot.source.like("nse%")).order_by(IpoSubscriptionSnapshot.taken_at.desc()).limit(1))
    for url in news_links(page_body):
        body = c.page(url)
        if not body:
            continue
        t = article_body(body)
        fig = article_figures(t)
        res.articles.append(Article(url, article_time(t), fig, consistent(fig), title=t.splitlines()[0][:160] if t else ""))
    if final_snap is None:
        res.reason = "NSE's closing numbers are not stored for this issue"
        return res
    nse = {k: ((final_snap.categories or {}).get(k) or {}).get("times") for k in ("qib", "total")}
    days = BP.bidding_days(issue.open_date, issue.close_date)
    finals = [a for a in res.articles if a.ok and a.at is not None and days and a.at.date() >= days[-1]]
    if not finals:
        res.reason = "no final-day article"
        return res
    last = max(finals, key=lambda a: a.at)          # type: ignore[arg-type,return-value]
    if not (agrees(last.figures.get("qib"), nse["qib"]) and agrees(last.figures.get("total"), nse["total"])):
        res.reason = (f"final-day article (QIB {last.figures.get('qib')}x, total {last.figures.get('total')}x) does not match NSE "
                      f"(QIB {nse['qib']}x, total {nse['total']}x)")
        return res
    for a in res.articles:
        if not a.ok or a.at is None or a is last:
            continue
        ph = BP.phase(issue.open_date, issue.close_date, a.at, is_final=False)
        if ph is None or ph["closing"] or a.at.date() not in days:
            continue
        if write and store.record_snapshot(db, issue, categories(a.figures), source=SOURCE, taken_at=a.at, is_final=False, raw={"url": a.url, "figures": a.figures}):
            res.kept += 1
        elif not write:
            res.kept += 1
    if res.kept == 0 and not res.reason:
        res.reason = "only the final-day article was usable"
    return res


def run(db: Session, c: Polite, *, years: list[int], log: Callable[[str], None] = print, write: bool = True) -> dict[str, int]:
    """Imports day-wise readings for the stored mainboard issues that closed in the given years. Returns counts."""
    counts = {"pages_found": 0, "matched": 0, "issues_kept": 0, "readings_kept": 0, "rejected": 0}
    stored = {i.id for i in db.scalars(select(IpoIssue).where(IpoIssue.board == "mainboard", IpoIssue.close_date.is_not(None)))
              if i.close_date and i.close_date.year in years}
    for year in years:
        pages = ipo_pages_for_year(c, year)
        counts["pages_found"] += len(pages)
        log(f"== {year}: {len(pages)} Chittorgarh IPO pages found")
        for slug, url in pages.items():
            if c.stopped:
                log("== stopped: Chittorgarh failed 5 times in a row; run again later to carry on")
                return counts
            body = c.page(url)
            if not body:
                continue
            issue = match_issue(db, text_of(body), slug)
            if issue is None or issue.id not in stored:
                continue
            counts["matched"] += 1
            res = import_issue(db, c, issue, url, body, write=write)
            if res.kept:
                counts["issues_kept"] += 1
                counts["readings_kept"] += res.kept
            else:
                counts["rejected"] += 1
            log(f"   {issue.issue_key}: {len(res.articles)} articles, {res.kept} kept" + (f" ({res.reason})" if res.reason and not res.kept else ""))
            if write:
                db.commit()
    return counts


def probe(c: Polite, year: int, *, log: Callable[[str], None] = print) -> None:
    """What Chittorgarh's pages give from this server: the year's IPO pages found, and for the first one its articles as read."""
    pages = ipo_pages_for_year(c, year)
    log(f"{year}: {len(pages)} IPO pages found on the mainboard list" + (f", e.g. {next(iter(pages.values()))}" if pages else ""))
    for _slug, url in list(pages.items())[:2]:
        body = c.page(url) or ""
        t = text_of(body)
        sym = _SYMBOL.search(t)
        links = news_links(body)
        log(f"{url}: NSE symbol {sym.group(1) if sym else 'not found'}, {len(links)} subscription articles")
        for u in links[:4]:
            at = article_body(c.page(u) or "")
            fig = article_figures(at)
            log(f"   {u}: time {article_time(at)}, figures {fig}, consistent {consistent(fig)}")
