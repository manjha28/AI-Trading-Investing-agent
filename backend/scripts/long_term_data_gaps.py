"""Read-only: why the long-term view says "Not enough data" for a stock, from what is stored. Changes nothing and calls no outside service.
Run from backend/:  python scripts/long_term_data_gaps.py [--symbols ARE&M,TCS] [--all-listed] [--show 40]
Without --symbols it checks the owner's own stocks (--all-listed: every stock the research covers) and prints a count per cause and the first --show stocks."""
import argparse
import sys
from collections import Counter
from datetime import date

sys.path.insert(0, ".")
from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.db import engine  # noqa: E402
from app.models import Instrument, InstrumentFundamental, User  # noqa: E402
from app.research_daily import research_universe, user_universe  # noqa: E402
from app.services import engine_v5, nse_data  # noqa: E402

FIELDS = ("revenue", "pat", "equity", "cfo", "debt", "cash", "assets")


def diagnose(db: Session, inst: Instrument, own_ids: set, today: date) -> tuple[list[str], str]:
    rows = list(db.scalars(select(InstrumentFundamental).where(InstrumentFundamental.instrument_id == inst.id)))
    annual_rows = [r for r in rows if r.period_type == "annual"]
    filed = [r for r in annual_rows if r.source == nse_data.SOURCE and nse_data._filing_intact(r)]
    overwritten = [r for r in annual_rows if isinstance((r.extra_metrics or {}).get("_nse_filing"), dict) and not nse_data._filing_intact(r)]
    bases = sorted({r.statement_basis for r in filed if r.statement_basis})
    annual = engine_v5.annual_rows(rows)
    years = engine_v5.last_years(annual, engine_v5.CFG.years)
    missing = sorted({k for k in FIELDS if years and any(y[k] is None for y in years)})
    causes = []
    if inst.venue != "NSE":
        causes.append("not_nse_listed")
    if not filed:
        causes.append("no_filed_years")
    elif len(filed) < engine_v5.CFG.years:
        causes.append("short_filed_history")
    if overwritten:
        causes.append("filed_years_overwritten_by_yahoo")
    if len(bases) > 1:
        causes.append("statement_basis_changes")
    if years and (today - years[-1]["period_end"]).days > engine_v5.CFG.max_annual_age_days:
        causes.append("latest_year_old")
    if len(years) >= engine_v5.CFG.years and missing:
        causes.append("fields_missing")
    detail = (f"{inst.symbol:<14} own_list={'yes' if inst.id in own_ids else 'no'} venue={inst.venue} annual_rows={len(annual_rows)} filed_years={len(filed)} "
              f"usable_run={len(years)} overwritten={len(overwritten)} bases={','.join(bases) or '-'} "
              f"latest={years[-1]['period_end'] if years else '-'} missing={','.join(missing) or '-'} causes={','.join(causes) or 'none'}")
    return causes, detail


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="")
    ap.add_argument("--all-listed", action="store_true")
    ap.add_argument("--show", type=int, default=40)
    a = ap.parse_args()
    today = date.today()
    with Session(engine) as db:
        uid = db.scalar(select(User.id).where(User.email_verified.is_(True)))
        own = user_universe(db, uid)
        own_ids = {i.id for i in own}
        if a.symbols:
            wanted = [x.strip().upper() for x in a.symbols.split(",") if x.strip()]
            insts = list(db.scalars(select(Instrument).where(Instrument.symbol.in_(wanted), Instrument.country == "IN", Instrument.asset_class == "equity")))
            found = {i.symbol for i in insts}
            for s in wanted:
                if s not in found:
                    print(f"{s:<14} not found as an Indian equity instrument")
        else:
            insts = research_universe(db, uid) if a.all_listed else own
        counts: Counter = Counter()
        shown = 0
        for inst in insts:
            causes, detail = diagnose(db, inst, own_ids, today)
            counts.update(causes or ["none"])
            if a.symbols or (causes and shown < a.show):
                print(detail)
                shown += 1
        db.rollback()
    print(f"stocks checked: {len(insts)}")
    for cause, n in counts.most_common():
        print(f"  {cause}: {n}")


if __name__ == "__main__":
    main()
