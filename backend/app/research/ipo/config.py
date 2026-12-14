"""Frozen settings of the IPO apply-or-skip model. The label, the tests and the pass mark are fixed BEFORE any training run; changing them after seeing a result needs a
written reason in docs/ipo-analyser-methodology.md."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

VERSION = "ipo-model-0.2.0"

# Rule changes that alter what the numbers mean; each becomes a 0/1 feature from the issue's opening date.
NII_SPLIT = date(2022, 4, 4)          # SEBI: NII split into small (Rs 2-10 lakh) and big (above Rs 10 lakh) bidders, small ones allotted by lottery
ANCHOR_LOCKIN_SPLIT = date(2022, 4, 1)   # anchor lock-in: half at 30 days, half at 90 days
T3_LISTING = date(2023, 12, 1)        # listing three working days after close becomes mandatory
ANCHOR_40 = date(2025, 11, 30)        # anchor portion raised to 40% (from 30 Nov 2025); a dated switch only


@dataclass(frozen=True)
class Label:
    listed_higher: str = "listing-day close above the issue price"
    withdrawn_is_loss: bool = True      # an issue withdrawn or refunded counts as 'did not list higher' with a 0% gain (conservative)


@dataclass(frozen=True)
class Tests:
    test_years: tuple[int, ...] = (2024, 2025, 2026)   # each year is predicted by a model trained only on issues that listed before 1 January of that year
    min_train_rows: int = 120
    min_test_rows: int = 20
    min_auc: float = 0.70                # in EVERY test year
    must_beat_rule: bool = True          # AUC above the simple rule's AUC in every test year


@dataclass(frozen=True)
class Rule:
    """The simple rule to beat: big institutions bid at least 10 times their quota and the whole issue at least 5 times."""
    min_qib_times: float = 10.0
    min_total_times: float = 5.0


@dataclass(frozen=True)
class Decision:
    apply_p: float = 0.65               # Apply: chance of listing higher at least this, and expected value per application above zero
    small_p: float = 0.55               # Apply small: between small_p and apply_p, or apply_p reached with a red flag in the document
    stale_minutes: int = 90             # while bidding is open, a reading older than this holds the verdict back
    verdict_hour_ist: int = 15          # the read at 3 PM on the last bidding day is the verdict; earlier reads are marked early


@dataclass(frozen=True)
class Layers:
    """The verdict, built from layers that each add or take away points, so the trained model is one layer and never the only judge. Fixed in advance; see
    docs/ipo-analyser-methodology.md ("How the verdict is built")."""
    strong_qib: float = 10.0            # demand +2: big institutions at least 10x and the whole issue at least 5x (the simple rule)
    strong_total: float = 5.0
    fair_qib: float = 3.0               # demand +1
    fair_total: float = 2.0
    weak_times: float = 1.0             # final bids: QIB or total below 1x is weak demand (-2) and the verdict is Skip, whatever else says
    doc_good_points: int = 2            # document +1: no red flag and at least this many good points
    market_listings: int = 10           # market mood: average listing-day close of the last this many listings checked on NSE's prices
    market_window_days: int = 365       # only listings from this many days back count as the market's mood; older ones say nothing about now
    market_min_listings: int = 5
    market_good_pct: float = 15.0       # +1 at or above
    market_bad_pct: float = 0.0         # -1 below
    nifty_bad_pct: float = -5.0         # NIFTY 50 down this much or more over the 30 days before bidding: -1
    ofs_heavy_pct: float = 70.0         # issue: existing holders sell at least this share of the offer: -1
    ml_skip_p: float = 0.45             # model layer (only once it has passed its yearly tests): +1 at Decision.apply_p or above, -1 below this
    apply_points: int = 3               # total points: Apply at or above (and no red flag in the document; with one, Apply small)
    small_points: int = 1               # Apply small at or above; below, Skip


@dataclass(frozen=True)
class DayWise:
    """Bids by bidding day (bidphase.py). Before the closing window (the last bidding day from Decision.verdict_hour_ist) a reading is compared with past issues
    at the same number of bidding days left; it can add at most early_max_points and never takes points away."""
    min_history: int = 15               # past issues with a reading at the same number of days left, before any projection is made
    neighbours: int = 10                # the nearest this many past issues give the projected closing numbers (median, 20th to 80th percentile)
    min_neighbours: int = 5
    early_max_points: int = 1


@dataclass(frozen=True)
class Quality:
    """The business quality score, 0 to 100, from the offer document (quality.py). Fixed in advance; see docs/ipo-analyser-methodology.md."""
    min_known_points: int = 50          # parts worth at least this many points must be known (growth and profit among them), or no score
    strong: int = 70                    # strong at or above; fair from `fair`; weak below
    fair: int = 50
    hold: int = 60                      # an Apply with a score at or above this reads "Apply to hold"; below it (or unknown) "Apply for listing gain"
    doc_plus: int = 70                  # the offer-document layer of the verdict: +1 at or above, 0 from doc_zero, -1 from doc_minus, -2 below
    doc_zero: int = 45
    doc_minus: int = 30
    concentration_threshold_pct: float = 50.0    # the "yes" threshold reader.py's customer/supplier concentration questions ask about
    related_party_threshold_pct: float = 10.0    # the "yes" threshold reader.py's related-party question asks about
    severity_ratio_full: float = 1.5             # a quoted percentage at least this many times the threshold: the flat governance rate is lost in full
    severity_ratio_severe: float = 1.8           # at least this many times the threshold: two points more are lost (2.0 would need 100% concentration)


@dataclass(frozen=True)
class ModelSettings:
    l2: float = 3.0                      # ridge penalty of the logistic model, fixed in advance
    gain_l2: float = 10.0                # ridge penalty of the expected-gain model
    gain_clip: tuple[float, float] = (-50.0, 150.0)
    min_known_rows: int = 60             # a feature is used only when at least this many training issues have it known; otherwise it is left out
    max_z: float = 3.0                   # at prediction, an input is held within this many training standard deviations, so an issue unlike any trained on cannot push the chance to 0% or 100%


@dataclass(frozen=True)
class IpoConfig:
    label: Label = field(default_factory=Label)
    tests: Tests = field(default_factory=Tests)
    rule: Rule = field(default_factory=Rule)
    decision: Decision = field(default_factory=Decision)
    layers: Layers = field(default_factory=Layers)
    daywise: DayWise = field(default_factory=DayWise)
    quality: Quality = field(default_factory=Quality)
    model: ModelSettings = field(default_factory=ModelSettings)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


DEFAULT = IpoConfig()
