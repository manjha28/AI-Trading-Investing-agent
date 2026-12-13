"""Frozen settings of the IPO apply-or-skip model. The label, the tests and the pass mark are fixed BEFORE any training run; changing them after seeing a result needs a
written reason in docs/ipo-analyser-methodology.md."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

VERSION = "ipo-model-0.1.0"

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
class ModelSettings:
    l2: float = 3.0                      # ridge penalty of the logistic model, fixed in advance
    gain_l2: float = 10.0                # ridge penalty of the expected-gain model
    gain_clip: tuple[float, float] = (-50.0, 150.0)


@dataclass(frozen=True)
class IpoConfig:
    label: Label = field(default_factory=Label)
    tests: Tests = field(default_factory=Tests)
    rule: Rule = field(default_factory=Rule)
    decision: Decision = field(default_factory=Decision)
    model: ModelSettings = field(default_factory=ModelSettings)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


DEFAULT = IpoConfig()
