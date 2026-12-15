"""Build the IPO analyser's history on the server, then train the apply-or-skip model.

Run from backend/ (deploy/vm/build-ipo-history.sh runs it on the server in the background):
    python scripts/build_ipo_history.py --out /out/ipo_model.json [--start-year 2012] [--end-year 2026] [--no-documents] [--train-only]
    python scripts/build_ipo_history.py --probe [SYMBOL]          # one call to each NSE IPO endpoint; prints what each returned (use this first)
    python scripts/build_ipo_history.py --refresh-open            # open and upcoming issues now: issue pages (lot, size, documents, latest bids) and their offer documents
    python scripts/build_ipo_history.py --listings                # listing prices of every stored listed issue again, as traded (NSE's daily file), then retrain
    python scripts/build_ipo_history.py --read-drafts 100         # NSE's offer-document list again, then read up to 100 unread drafts (DRHPs), newest filing first
    python scripts/build_ipo_history.py --chittorgarh-probe 2025  # what Chittorgarh's free pages give from this server (IPO pages found, articles as read); use this first
    python scripts/build_ipo_history.py --chittorgarh 2023-2026   # day-wise bids of past issues from Chittorgarh's free subscription articles (kept only where the
                                                                  # final-day article matches NSE's closing numbers), for the day weighting; no sign-in

What it does, per past mainboard issue in NSE's past-issues list: closing category bids (the NSE issue page, else the Basis of Allotment notice), the red herring
prospectus read by code (no AI unless --ai), and the listing-day and day-30 prices: the trading days from Dhan (the owner's Dhan connection, through the app's
own history path) and the prices as traded from NSE's daily file for those days (Dhan's history is adjusted for later splits and bonuses).
Polite to NSE (one request every 2.2 s or more, stops after 5 failures in a row) and every download is kept under IPO_RAW_DIR, so running it again carries on where it
stopped. Needs IPO_NSE_ENABLED=true (the wrapper sets it for this one run). Writes the ipo_* tables and the model file; places no orders and applies for nothing."""
import argparse
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, ".")
from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.config import settings  # noqa: E402
from app.db import engine  # noqa: E402
from app.models import User  # noqa: E402
from app.research.ipo import history, model as M, service as SV, sources as S  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
ap = argparse.ArgumentParser()
ap.add_argument("--out", default="", help="where to write the model file (the server reads /opt/nexus/var/ipo_model.json)")
ap.add_argument("--start-year", type=int, default=2012)
ap.add_argument("--end-year", type=int, default=0)
ap.add_argument("--no-documents", action="store_true", help="skip reading offer documents (bids and outcomes only)")
ap.add_argument("--ai", action="store_true", help="also ask the AI reader on past documents (uses the Gemini key; off by default for history)")
ap.add_argument("--train-only", action="store_true", help="skip fetching; train on what is stored")
ap.add_argument("--probe", nargs="?", const="", default=None, metavar="SYMBOL", help="report what each NSE IPO endpoint returns, then stop")
ap.add_argument("--refresh-open", action="store_true", help="only the open and upcoming issues: calendar, issue pages, latest bids and their offer documents, then stop")
ap.add_argument("--listings", action="store_true", help="only the listing prices of stored listed issues, as traded (NSE's daily file), then train")
ap.add_argument("--read-drafts", type=int, default=0, metavar="N",
                help="only drafts: NSE's offer-document list, then read up to N unread DRHPs, newest filing first (the AI reader too when AI is on), then stop")
ap.add_argument("--chittorgarh", default="", metavar="YEARS", help="e.g. 2023-2026: day-wise bids from Chittorgarh's free articles for issues that closed in those years, then stop")
ap.add_argument("--reread", default="", metavar="SYMBOL", help="read one issue's offer documents again now (the kept file) and print what was found, then stop")
ap.add_argument("--chittorgarh-probe", type=int, default=0, metavar="YEAR", help="report what Chittorgarh's free pages give for one year, then stop")
args = ap.parse_args()


def log(msg: str) -> None:
    print(msg, flush=True)


if args.probe is not None:
    c = S.client(budget=20)
    try:
        print(json.dumps(S.probe(c, args.probe or None), indent=1))
    finally:
        c.close()
    sys.exit(0)

if args.chittorgarh_probe or args.chittorgarh:
    from app.research.ipo import chittorgarh as CH
    ch = CH.Polite(settings.ipo_raw_dir)
    try:
        if args.chittorgarh_probe:
            CH.probe(ch, args.chittorgarh_probe, log=log)
        else:
            a, _, b = args.chittorgarh.partition("-")
            years = list(range(int(a), int(b or a) + 1))
            with Session(engine) as db:
                log("== Chittorgarh day-wise bids: " + json.dumps(CH.run(db, ch, years=years, log=log)))
    finally:
        ch.close()
    sys.exit(0)

if args.reread:
    c = S.client()
    try:
        with Session(engine) as db:
            for r in SV.reread(db, c, args.reread):
                log(f"== {args.reread.upper()} {r['kind']}: {r['status']} ({r['pages']} pages){' - ' + r['error'] if r['error'] else ''}")
                log("   chapters found: " + (", ".join(f"{k} {v}" for k, v in r["chapters"].items()) or "none"))
                log("   chapters read by keywords instead: " + (", ".join(r["chapters_by_keywords"]) or "none"))
                log("   restated rows (page): " + (json.dumps(r["rows"]) if r["rows"] else "none"))
                log("   ratios: " + (json.dumps(r["derived"]) if r["derived"] else "none"))
                log(f"   reader answers checked on their page: {r['answers_verified']} of {r['answers_asked']}")
    finally:
        c.close()
    sys.exit(0)

if args.refresh_open:
    c = S.client()
    try:
        with Session(engine) as db:
            log("== calendar: " + json.dumps(SV.refresh_calendar(db, c)))
            log("== issue pages: " + json.dumps(SV.refresh_open_details(db, c)))
            log("== offer documents read: " + json.dumps(SV.read_pending_documents(db, c, limit=6, open_only=True)))
    finally:
        c.close()
    sys.exit(0)

if args.read_drafts:
    c = S.client(budget=max(200, args.read_drafts * 4))
    try:
        with Session(engine) as db:
            log("== offer-document list: " + json.dumps(history.refresh_drafts(db, c)))
            log("== drafts read: " + json.dumps(history.read_drafts(db, c, limit=args.read_drafts, log=log)))
    finally:
        c.close()
    sys.exit(0)

with Session(engine) as db:
    owner = db.scalar(select(User.id).where(User.email_verified.is_(True)).order_by(User.created_at).limit(1))
    if args.listings:
        if owner is None:
            sys.exit("No verified user, so Dhan's trading days cannot be read.")
        c = S.client()
        try:
            n = SV.record_outcomes(db, owner, limit=100000, nse=c)
            log(f"== listing prices stored for {n} issues ({c.requests} NSE requests)")
        finally:
            c.close()
    elif not args.train_only:
        if not settings.ipo_nse_enabled:
            sys.exit("IPO_NSE_ENABLED is off; run through deploy/vm/build-ipo-history.sh, which turns it on for this run only.")
        c = S.client()
        try:
            log("== drafts: " + json.dumps(history.refresh_drafts(db, c)))
            log("== calendar: " + json.dumps(SV.refresh_calendar(db, c)))
            stats = history.build(db, c, owner, start_year=args.start_year, end_year=args.end_year or None, read_documents=not args.no_documents, log=log)
            log("== history: " + json.dumps(stats))
            if args.ai:
                n = SV.read_pending_documents(db, c, limit=50)
                log("== documents read with the AI reader: " + json.dumps(n))
        finally:
            c.close()
        if owner is None:
            log("No verified user, so no listing prices were fetched from Dhan.")
    from app.research.ipo import track as TRK
    rebuilt = TRK.rebuild(db, log=log)
    log(f"== verdict record: {rebuilt} rebuilt for past listings, {TRK.score(db)} scored against the listing")
    df = SV.dataset(db)
    log(f"== training on {len(df)} listed issues with closing bids and a listing price")
    doc = M.train(df)
    log(json.dumps({k: doc.get(k) for k in ("state", "reason", "rows", "listed_higher", "data_range")}, default=str))
    for y in (doc.get("validation") or {}).get("years", []):
        log("   " + json.dumps(y, default=str))
    if args.out:
        M.save(doc, Path(args.out))
        log(f"model saved to {args.out}")
