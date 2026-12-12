"""Settings of the ML multibagger scanner. The label, the floors and the pass criteria are fixed BEFORE any training run (changing them after seeing a result is not allowed without
writing down why in docs/multibagger-ml-methodology.md)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

VERSION = "multibagger-ml-0.1.0"


@dataclass(frozen=True)
class LabelConfig:
    horizon_years: int = 3                 # how long after the formation date the outcome is measured
    multiple: float = 3.0                  # a multibagger: price at the end >= this many times the price at the formation date (3x in 3 years is about 44% a year)
    unknown_exit_is_loss: bool = True      # a stock that stops trading before the end for an unknown reason counts as a total loss (conservative); 'acquired' exits use the exit price
    wipeout_multiple: float = 0.3          # ended below 30% of the starting price (or delisted as a failure)
    stop_gap_days: int = 45                # a stock whose last price is this many days before the end date stopped trading within the window


@dataclass(frozen=True)
class UniverseConfig:
    min_mcap_cr: float = 100.0             # market cap floor at the formation date, in Rs crore (nominal)
    min_price: float = 10.0                # avoids penny stocks
    min_median_traded_value_cr: float = 0.1   # median daily traded value over the prior 60 sessions, Rs crore (Rs 10 lakh); skipped when the source has no volume
    min_annual_rows: int = 3               # at least three annual statements known at the formation date
    max_statement_age_days: int = 550      # the newest known annual statement must be at most ~18 months old


@dataclass(frozen=True)
class TimingConfig:
    formation_months: tuple[int, ...] = (7,)      # 1 July each year: the March-year audited results are due by 30 May (SEBI LODR, 60 days), so they are public by then
    annual_known_lag_days: int = 75               # when a statement has no filing date, it is treated as known this many days after the period end
    first_year: int = 2005
    min_train_cohorts: int = 3                    # a test cohort needs at least this many earlier, fully labelled cohorts to train on


@dataclass(frozen=True)
class PassCriteria:
    """Frozen before training. The model is 'validated' only if ALL hold over the out-of-sample cohorts."""
    min_test_cohorts: int = 5
    min_mean_auc: float = 0.58
    min_mean_top_decile_lift: float = 1.5         # hit rate of the top 10% divided by the cohort's base rate, averaged over cohorts
    min_share_cohorts_lift_1_2: float = 0.7       # in at least 70% of cohorts the top decile's lift is >= 1.2
    must_beat_baseline: bool = True               # mean top-decile lift above the simple 'small and cheap' baseline's
    max_wipeout_ratio: float = 1.0                # top decile's wipeout rate <= the cohort's wipeout rate (mean over cohorts)


@dataclass(frozen=True)
class ModelConfig:
    l2: float = 5.0                               # ridge penalty, fixed in advance (not tuned on the test cohorts)
    top_fraction: float = 0.10


@dataclass(frozen=True)
class MLConfig:
    label: LabelConfig = field(default_factory=LabelConfig)
    universe: UniverseConfig = field(default_factory=UniverseConfig)
    timing: TimingConfig = field(default_factory=TimingConfig)
    passing: PassCriteria = field(default_factory=PassCriteria)
    model: ModelConfig = field(default_factory=ModelConfig)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


DEFAULT = MLConfig()
