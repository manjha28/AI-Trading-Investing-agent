# ML multibagger scanner: methodology

Status: learning mode (shadow). It never feeds the trading engine or any order path.
Code: `backend/app/research/multibagger_ml/`. API: `GET /api/v1/research/multibagger-ml`.
Training script: `backend/scripts/train_multibagger_ml.py`.

## Question it answers

On 1 July each year, using only what was public that day, which listed Indian
companies are most likely to be worth 3x or more three years later?

## Data it needs

- Annual statements going back 10+ years, with the date each one became public.
- Daily prices (and traded value) for the same span, including companies that were
  later delisted.
- Splits and bonuses, so per-share figures line up with prices.
- Delisting records with an outcome (acquired, failed, unknown).

The app stores 3 to 4 years of statements today, so the scanner reports
"not trained" until a deeper source is loaded. The script reads either the app
database (`--db`) or a folder of CSV files (`--csv DIR`): `fundamentals.csv`,
`prices.csv`, and optional `splits.csv`, `delistings.csv`, `benchmark.csv`.

## Rules that keep the test honest

1. **Point in time.** A statement counts only from its filing date, or from period end
   plus 75 days when no filing date is known. Formation date is 1 July, after the
   60-day SEBI deadline for annual results.
2. **Survivors and failures.** Delisted companies stay in. An acquired company exits at
   its last price; a failed or unknown delisting counts as a total loss.
3. **Universe floors** at each formation date: market cap at least Rs 100 cr, price at
   least Rs 10, median daily traded value at least Rs 10 lakh over 60 sessions, at
   least 3 annual statements, newest statement no older than 550 days.
4. **Label.** Price multiple from formation date to three years later, adjusted for
   splits and bonuses. 3x or more is a multibagger. 0.3x or less is a wipeout.
   Configurable to 5x in 5 years once data is deep enough.
5. **Walk-forward with embargo.** Each test year is scored by a model trained only on
   earlier years whose three-year outcome had already finished by that date.

## Features (20, ranked within each year)

Size, earnings yield, FCF yield, book to market, sales to price, ROCE, ROE, operating
margin, cash conversion, 3-year revenue and profit growth, growth consistency,
asset growth minus profit growth, debt to equity, 3-year dilution, 12-month momentum,
distance from 52-week high and low, traded value, years of history, plus the share of
missing fields. Each feature is turned into a percentile rank within that year's
universe, with missing values set to the middle.

## Model

Ridge-penalised logistic regression (plain NumPy, no extra packages). It is simple on
purpose: few positives per year, and the weights are easy to read.

## Pass criteria (fixed before any real data)

- At least 5 test years.
- Mean AUC of at least 0.58.
- Mean top-decile lift of at least 1.5x the base rate, and at least 1.2x in 70% of years.
- Beats the "small and cheap" baseline (low size rank plus high FCF yield) on mean lift.
- Top-decile wipeout rate no higher than the whole year's wipeout rate.

Passing moves the state from "learning" to "passed". It still stays in shadow until
the owner decides otherwise.

## What the page shows

On Research > Multibagger, a card under the rules checklist shows the state, the
walk-forward results per test year, the pass checks, and (once trained) today's top
scores with the three features that pushed each score up most.
