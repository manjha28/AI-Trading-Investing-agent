# AGENTS.md — FinByte Nexus

## Product
A private, portfolio-aware research analyst for one user. It reports daily, with checkable
evidence: what to put on radar, what to trim or book profit in, what to hold and why, and what
unintended risk is being carried. It also provides a signals and strategy workbench (scanning,
backtesting, forward monitoring) for Dhan (NSE/BSE) and Delta Exchange India. Live order
placement exists only as the owner-approved, tightly scoped Dhan exception in "Execution policy".

## Spec of record
The "Signals & Strategy Intelligence Workbench" blueprint is the governing product specification
for signals, strategies, backtesting and monitoring. Where this file and the blueprint conflict,
the blueprint wins and this file MUST be updated to match. Report the conflict; do not silently
pick one.

## Signals, levels and strategies (in scope)
- Signals carry an entry zone, invalidation, initial stop and a target ladder. Every level is
  computed deterministically in Python from market data and shows its derivation (inputs,
  rule, parameters). A model never emits a price or level.
- Backtests replay completed historical bars only. Forward monitoring evaluates completed
  candles only. Neither may look ahead.
- A backtest states its data window, bar count, source, and cost assumptions. Results are stored
  separately from real portfolio data, are labelled hypothetical, and MUST NEVER appear in the
  same figure, total or table as real portfolio P&L.
- Hypothetical results never represent a current position, an order, or money at risk.
- Indicator computation (moving averages, RSI, ATR, VWAP, volume profile) MAY use float and
  pandas internally; these are statistical transforms. Quantise a price-like indicator value to
  the instrument tick only when displaying it. Any price, stop, target, P&L or other displayed
  or stored monetary figure MUST be Decimal at that boundary. Decimal(float) is forbidden:
  convert via string. No float may be written to a money column or rendered as a currency figure.
- Indicator and strategy logic ported from del_trading_bot lives HERE. The del_trading_bot copy is
  frozen reference and must not be edited or re-synced. There is exactly one home for this code.
- Scanner and backtester consume the same compiled condition tree and indicator library.

## Execution policy
Current state: Dhan and Delta Exchange each have ONE owner-approved live-execution exception (below);
every other broker, segment and strategy stays read-only.

### Owner-approved exception: Dhan live execution (approved by the owner, 2026-11-21)
The owner runs this system on their own account and approved building live order execution for
Dhan only, within hard limits. Agents MAY build and maintain exactly this, and nothing wider:
- NSE equity, INTRADAY product only. No options, futures, currency or commodity orders, no CNC.
- Maximum order quantity 1 share. The cap is enforced in the intent, the guard-rails and the
  adapter, and cannot be raised by configuration; raising it needs a new owner approval here.
- Only strategies on a code-level allowlist (currently `five_ema_alert` and `mfi_dip_30m`).
- The Dhan access token already stored for read-only use is reused; no new credential storage.
  Execution scope is a separate, explicit owner arming step, never implied by the token.
- Off by default in three independent layers, all required: deployment flag
  (`DHAN_LIVE_EXECUTION_ENABLED`), per-user arming by the owner (verified email, 2FA-verified
  session, CSRF, a warning dialog the owner confirms with one click (the typed phrase was removed by the owner on 2026-11-24), auditable), and per-test `execute_live` on that forward test.
- Guard-rails fail closed: stale/missing price, outside market hours, no stop or target, daily
  loss cap, daily trade cap, open-position cap, notional cap, duplicate signal, kill switch.
- A kill switch disarms instantly and cancels this app's open orders.
- Tests, CI and development NEVER reach a Dhan order endpoint (the adapter refuses under pytest/CI
  and is exercised only against a mocked transport). Agents must not place a real order.
- Every intent, decision, order request, broker response and fill is written to the append-only
  audit trail with the real broker reply; tokens are never logged.

- Owner approval, 2026-12-01 (hands-free Dhan login; supersedes "no new credential storage" above for these two values only; the
  owner chose "Fully hands-free" after being told that anyone who breaks into the server could then log in to the account): the Dhan
  MPIN and TOTP secret may be stored, Fernet-encrypted inside the owner's Dhan broker credential, and used only to generate a new
  access token. Saved only from a 2FA-verified session with CSRF and only after a successful login; never logged or returned;
  deleted on disconnect or "Turn off"; automatic login stops after 2 refusals. Order limits and arming rules are unchanged.

### Owner-approved exception: Delta Exchange India live execution (approved by the owner, 2026-11-23)
The owner approved building live order execution for Delta Exchange India, within hard limits. Agents MAY
build and maintain exactly this, and nothing wider:
- USD-quoted perpetual futures only. No options, no spot, no non-USD contracts.
- Maximum order size 1 contract (one lot, whatever the lot size is). Enforced in the intent, the guard-rails
  and the client; configuration cannot raise it.
- Leverage is set to the LOWER of 25x and the maximum the contract's initial margin allows, and the order
  is refused if that leverage cannot be confirmed.
- Only strategies on a code-level allowlist (currently `five_ema_alert`, from the Delta paper forward test, and the `sweep_*` scanner strategies, 2026-11-30).
- The API key and secret are read from backend environment secrets only (`DELTA_API_KEY`, `DELTA_API_SECRET`),
  never stored in the database, never logged, never returned.
- Off by default in three independent layers, all required: deployment flag (`DELTA_LIVE_EXECUTION_ENABLED`),
  per-user arming by the owner (verified email, 2FA-verified session, CSRF, a warning dialog confirmed with one click (typed phrase removed by the owner on 2026-11-24), auditable),
  and per-test `execute_live` on that Delta forward test.
- Guard-rails fail closed (stale price, missing stop or target, daily loss cap, daily trade cap, open-position
  cap, notional cap, duplicate signal, one open order per contract, kill switch). The kill switch disarms
  instantly and cancels this app's unfilled orders.
- Owner decisions, 2026-11-25: effective leverage cap (order value / wallet) is 25x, configurable
  downward only; there is no pre-send balance gate (Delta rejects an order the wallet cannot cover, and
  Delta's rejection reason is shown in the ledger); signal freshness is one candle of the strategy's
  timeframe (5 minutes for 5m), and an unknown timeframe fails closed.
- Owner approval, 2026-11-25 (scanner live; the owner wrote "I approve the Delta scanner Live switch, multi-position rules
  and Close all as described"): a Delta scanner has its own `execute_live` switch (off by default; turning it on needs a
  2FA-verified session and is audited; turning it off never needs anything). It only works for a scanner whose strategy is
  on the code allowlist, run as the live test runs it (5 EMA, 5m or 15m; sweep_* on their own timeframe, see 2026-11-30); any other scanner stays inert and the UI says
  why. The allowlist is unchanged. Scanner orders go through the same gate (deployment flag, owner arming, 1 contract,
  bracket with stop and target, 25x cap, stop before liquidation, real daily-loss cap, Delta's open state).
  Several positions at once: only while total open risk at the stops stays within the scanner's cap (default 2% of the
  live wallet; 2% for the live test) and one position per coin; under cross margin every open position's stop must still
  sit within half of its liquidation distance with the new position added, else the order is refused; an open position
  this app did not open, or with no known stop, fails closed. Scanner kill switch: Live off first, then that scanner's
  unfilled orders are cancelled. "Close all": reduce-only market orders, only for positions on contracts that scanner
  traded, at most 1 contract each.
- Owner decision, 2026-11-30 03:41 IST (prachi asked "build the profitable 15min, 30min and 1hr strategy of sweep for live orders in all
  delta coins at max25x", then chose "Build live, switch off" on a decision card): the liquidity-sweep scanner strategies
  `sweep_vp_30m`, `sweep_ema_30m` (30m) and `sweep_vp_15m` (15m) are added to the Delta live allowlist, scanners only, each
  on its own timeframe. No 1h version passed the backtest, so none was added. Every scanner's Live switch starts OFF and only
  the owner turns it on; orders use the same gate as above (deployment flag, arming, 1 contract, min(25x, exchange max),
  stop + target, freshness one candle). Evidence is weak (passes only in one 60-day falling market on proxy data; see
  reports/2026-11-30-liquidity-sweep.md); the UI labels them Unproven.
- Owner approval, 2026-11-30 (after a 5 EMA short filled past its stop and Delta dropped the bracket; the owner wrote "yes, fix
  that order punching. That is why we need o latency in order punching"): (1) an order is refused unless Delta's last traded
  price at the moment of sending is still between the stop and the target; (2) if a filled position of this app is not holding
  both its stop and target on Delta, the app closes it with a reduce-only market order (at most 1 contract; only until the
  position has once been seen protected; an unreadable Delta never triggers a close); (3) Live tests and scanners are run by
  their own loop within seconds of the candle close.
- Owner approval, 2026-11-30 (resting stop entry; offered as the recommendation, the owner wrote "do as per your
  recommendation"): the Live forward test (not scanners) keeps at most ONE stop-entry order waiting on Delta at the newest alert
  level, with stop and target attached, same gate and 1-contract cap. It is replaced when the alert changes and cancelled when a
  position opens, a daily cap is reached, the test is switched off or live is disarmed. Guard-rails are judged when it is
  placed; Delta triggers it without asking the app.
- Owner brief, 30 Nov 2026 (supersedes "with stop and target attached" above): Delta silently drops bracket fields on a stop
  order, so the waiting entry is sent without them; on fill the app adds the stop and target to the position (Delta's
  `POST /v2/orders/bracket`), reads them back, and closes the position (reduce-only market) if they are not there within
  about 5 seconds. A trigger already passed at the moment of sending is skipped, never chased. Live was disarmed for this
  fix; only the owner re-arms, and one real 1-contract check needs the owner's yes at that time.
- Owner decision, 30 Nov 2026 (later the same day; supersedes both resting stop-entry items above): the waiting stop entry is
  withdrawn. The Live test enters at candle close with the stop and target attached, as before. If a filled position is not
  holding them, the existing auto-close stays and the owner is alerted by Telegram (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`).
- Owner approval, 30 Nov 2026 (one-click live; "she wants ONE click"): one Live orders toggle arms the account and switches that
  one forward test live, with no confirmation dialog or phrase (supersedes the dialog in the arming rule for Delta only). Still
  required: deployment flag, verified email, 2FA-verified session, CSRF, audit row. Everything is OFF after every start.
- Tests, CI and development NEVER reach a Delta order endpoint (the client refuses under pytest/CI and is
  exercised only against a mocked transport). Agents must not place a real order.
- Every intent, decision, order request, broker response and fill is written to the append-only audit trail
  with the real broker reply; credentials are never logged.

Agents MAY design and build the architecture that lets live execution be added later without
rework:
- a structured `OrderIntent` object (instrument, side, quantity, order type, limit, stop, TIF,
  validity, strategy/signal/version reference);
- an adapter seam between signal and fill, so a backtest fill model and a future broker adapter
  are interchangeable behind one interface;
- credential scoping that separates read-only from execution scope;
- a system-wide mode flag (research / monitor / live) that defaults to research;
- deterministic client order IDs;
- guard-rail limits (risk checks, size and exposure caps) that fail closed;
- an append-only audit trail recording intent, decision and fill identically for backtest and live.

Agents MUST NOT build (outside the Dhan and Delta exceptions above):
- any code path that transmits an order (place, modify or cancel) to a broker;
- any execution credential storage (read-only credentials only);
- any live adapter, or any adapter method that can reach a broker's order endpoints.

Requirements that apply to the permitted architecture, and bind any future activation:
- Live mode is off by default. It is never inferred from stored credentials, broker
  connectivity, a strategy signal, or application startup. Activation needs an explicit,
  auditable owner action. (The Dhan milestone is approved above; anything else is not.)
- Development, automated tests and CI must never reach a broker order endpoint; fail closed
  if any live path is reached in those environments.
- Every order intent and lifecycle transition is auditable, owner-scoped, and correlated with its
  strategy decision and risk checks. Never log credentials, tokens, PINs, OTPs or signing material.
- Risk checks fail closed on missing, stale, synthetic, unverifiable or currency-incompatible
  inputs. Never convert FX implicitly.
- A signal or advisory output never implies an order.
- Existing authentication, email verification, CSRF and broker security controls must not be
  weakened.

## Hard constraints (binding)
- No synthetic or mock market data, ever. Tests use fixtures clearly marked as test data and
  never flow into runtime paths.
- The LLM never computes numbers. All figures come from Python over the ledger, stored OHLCV,
  corporate actions and journal, serialized into a deterministic evidence pack. The model sees
  only that pack.
- Decimal for all money and quantity math, matching existing ledger rounding.
- No silent FX: never convert currencies implicitly.
- Missing data renders as unknown ("—" or an explicit unknown state), never as zero, "fresh", or
  any favourable default. Age and staleness are derived from a stored as-of timestamp, by one
  backend implementation.
- Stale, synthetic, unavailable, incomplete or currency-mismatched data suppresses or downgrades
  action-implying output (enter/exit/trim/book profit and signal levels) with a stated reason,
  rather than manufacturing a result.
- All user-facing output is labelled "decision support, not investment advice".
- Every route: authenticated + email-verified; CSRF on mutations; every query and mutation
  owner-scoped.
- Secrets are backend-only. Never log credentials, tokens, PINs or OTPs.
- Everything works with AI_ENABLED=false. AI adds narration, never capability.
- Migrations: additive only, single head, next sequential number. Never drop a populated column.
  Alembic revision IDs are <= 32 characters, format `NNNN_short_slug`.
- Every model module is imported in app/models/__init__.py so SQLAlchemy metadata is complete.
  After any migration, `alembic check` must report no pending changes.

## Efficiency rules (important)
- Implement exactly what the prompt asks. No refactors, renames, new abstractions or
  "while I was here" fixes.
- Touch only the files listed in the prompt. Ask before creating or moving a file not listed.
- If the prompt references earlier work that does not exist in the repo, STOP and report it.
  Do not silently write a substitute implementation.
- Never full-read a file over 50KB. In particular never full-read `backend/app/api/market_data.py`
  (384KB) or `backend/app/api/brokers.py` (184KB). Grep with line numbers and read narrow ranges.
- Do not read the whole repo. Follow imports only as far as needed.
- Before any database work, confirm Postgres is reachable. Report a connection failure as a
  connection failure, never as "no records found".
- This Codespace's Docker CLI may lack Compose v2. Check which of `docker compose` or
  `docker-compose` exists before using either (currently only `docker-compose` 1.29.2).
- Run only the test file named in the prompt. Do not run the full suite unless asked.
- Lint must pass before any task is reported complete; include lint output in the report.
- Run `npm run build` once, at the end of the milestone, not after each edit.
- Do not update README.md unless the prompt says so. Append one line to CHANGELOG.md instead.
- Do not paste full file contents or long diffs in your reply. Summarize in under 10 lines.
- Stop after the named milestone. Never start the next one.

## Stack facts
Backend: FastAPI + SQLAlchemy + Alembic + PostgreSQL, `backend/app/`, tests in `backend/tests/`.
Frontend: React + TypeScript + Vite, `frontend/src/`.
Migrations: current head is the highest-numbered file in `backend/migrations/versions/`
(0051_derivatives_platform at time of writing); the next migration is the following number.
Migration 0035 has a non-additive key change, approved as a documented exception; its downgrade
and pre-check are in place.

## Diagnostics artifacts
Milestone diagnostics live in `diagnostics/`, which is gitignored. Each milestone REPLACES its
artifact rather than adding a new numbered one. Do not commit diagnostics output.
Run the backend from `backend/` so `.env` loads. `/api/v1/ready` fails when migrations are pending.

## Definition of done
Named tests pass, frontend builds, `alembic check` clean, CHANGELOG line added, reply under
10 lines listing files changed, new env vars, and anything a human must verify manually.
