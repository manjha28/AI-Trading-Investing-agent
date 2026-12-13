# IPO analyser: methodology

Decision support, not investment advice. Mainboard issues on NSE only; SME issues are not analysed.

## Data
- **Issue lists and category bids:** NSE's public IPO pages (current, upcoming, past issues, category-wise bids, issue detail), read only when `IPO_NSE_ENABLED=true`, paced at one call every 2.2 s and stopped after five errors in a row. Every answer is cached raw under `IPO_RAW_DIR` so a format change can be fixed and re-read without calling NSE again.
- **Historical closing bids:** the issue's detail page where it still lists category bids, else the Basis of Allotment notice in the prospectus filings. A notice row is used only when bids divided by shares reserved agrees with the stated times subscribed within 2%.
- **Offer documents:** DRHP, RHP and prospectus files linked from NSE (only exchange or SEBI hosts are fetched), PDF or zip. NSE's offer-document list gives each kind in its own column (draft, red herring, final prospectus, advertisement); each link is filed under its own kind, matched to an issue by ISIN, then by name. A company that already has a final prospectus is not added as a draft. Text is read with pdfplumber.
- **Reading order:** at every 3-hour check, offer documents of open issues are read first, then issues closed in the last 7 days, then upcoming issues opening within 10 days (the red herring prospectus before a draft), up to 6 a check; only then drafts. A zip from NSE is kept whole and the largest PDF inside is read. A read that fails records its reason on the document and on the issue's card, and a live issue's document is tried again after 12 hours; a read still running after 2 hours is marked as not finished.
- **Draft reading:** drafts waiting to be read are taken newest filing first, 2 every 3-hour check and 4 each evening, and the draft list is refreshed once a day. `build-ipo-history.sh --read-drafts 100` reads a backlog in one run.
- **Listing prices:** Dhan daily candles find the listing date and the 22nd trading day (Dhan has no IPO endpoints). Dhan's daily history is adjusted for later splits and bonuses, so the listing-day open and close and the day-30 close are taken from NSE's own daily file (bhavcopy) for those dates, as traded (source `dhan_nse`). The day-30 close is kept only if the adjustment between Dhan and NSE is the same on both days (within 2%); a split in between leaves it blank. Issues NSE's file does not hold (`dhan_unmatched`) or that could not be checked (`dhan`) keep the older guard: a first candle opening below 40% or above 400% of the issue price is not shown and not used for training. Stored outcomes are re-checked 30 a night by the watch, or all at once with `build-ipo-history.sh --listings`.
- **Upcoming window:** the Upcoming tab lists issues on NSE's upcoming list opening in the next 10 days (or with no date yet); SME issues are listed and labelled, not analysed.
- **Open and upcoming issues:** NSE's issue page (api/ipo-detail) gives the bid lot, the issue size text (fresh issue amount, shares on sale, anchor portion in shares), the red herring prospectus (served as a zip) and the consolidated category bids with NSE's own update time. It is read every 3 hours on any day and soon after a restart, so open issues are filled on a weekend too. Issue size and anchor amount are worked out at the upper price ((shares offered + anchor shares) x upper price) and their source says so.
- **Grey market premium:** not used. Chittorgarh: cross-checking only, never training data.

## Document reader (`ipo-reader-0.1.0`)
- Code splits the document into chapters (table-of-contents pages skipped) and reads the restated summary financials. A row is mapped to periods only when its count of numbers equals the count of period headers; otherwise it is left unread. Ratios (revenue growth, margin, return on net worth, debt to net worth, issue P/E at the upper band) are computed by code.
- With AI enabled, Gemini answers 22 fixed questions section by section. Each answer must quote the document and name its page; an answer is used only when the quote is found on that page. The model never computes a number.
- Flags (red, amber, good) come from code facts and verified answers only.

## Model (`ipo-model-0.1.0`)
- Label: listing-day close above the issue price. Withdrawn issues count as not listing higher (gain 0).
- Inputs: log times subscribed for QIB, NII, retail and total at the close of bidding; issue size; NIFTY 50 change over 30 days before opening; rule-era switches (NII split from 4 Apr 2022, T+3 listing from 1 Dec 2023, anchor 40% from 30 Nov 2025); document flag counts, revenue growth, latest-year loss and issue P/E; plus missing-value indicators.
- Method: L2 logistic regression for the chance of listing higher, ridge regression for the expected gain (clipped to -50%..+150%).
- Test: walk-forward for 2024, 2025 and 2026, each trained only on earlier years (at least 120 training and 20 test issues). Passes only when AUC is at least 0.70 and above the simple rule (QIB at least 10x and total at least 5x) in every test year. Until then it is in learning mode: its chance is shown on the verdict and not counted.

## Verdict (layers)
The verdict adds up points from separate layers, all computed by code (settings in `config.py`, `Layers`):
- **Demand (category bids):** +2 when QIB is at least 10x and total at least 5x; +1 when QIB at least 3x and total at least 2x; 0 otherwise; when QIB or the total is below 1x, -1 before the final reading and -2 with a skip on the final one.
- **Offer document:** -2 for two or more red flags, -1 for one, +1 for no red flag and at least two good ones, 0 otherwise. Not counted when no document has been read.
- **The issue:** -1 when at least 70% of the issue is shares sold by existing holders.
- **Market mood:** +1 when the last 10 mainboard listings checked on NSE's prices closed at least +15% on average (with at least 5 of them), -1 when they averaged below 0% or NIFTY 50 fell 5% or more in the 30 days before opening.
- **Trained model:** one more layer. In learning mode its chance is shown and not counted; once it passes its yearly tests it adds +1 at 65% or more and -1 below 45%.
- Total range is -7 to +5. Apply: +3 or more with no red flag. Apply small: +3 or more with a red flag, or +1 to +2. Skip: below +1. No verdict without bids.
- Retail allotment chance = min(1, 1 / retail times subscribed). Expected value (allotment chance × expected gain × lot value) is shown only once the model has passed.
- Held with a reason when bids are missing, or when bidding is running and the latest reading is more than 90 minutes old. A reading before 3 PM IST on the last day is marked early.

## Track record and last 10 listings
Only listings checked against NSE's daily file (`dhan_nse`) or withdrawn issues count in the track record, the market-mood layer and training. Others show "—" with a note until `build-ipo-history.sh --listings` checks them.

## Similar past issues

Listed issues closest in bids (QIB, retail, total) and issue size, by code. A listed company's sector is its data provider's classification (Dhan Company Info first). An issue that has not listed takes the sector most of its listed peers share, where the peers are the companies named in the offer document's comparison with listed industry peers (only a checked answer counts). With a known sector, same-sector issues come first; when fewer than three exist, the table is filled with the closest by bids and those rows say "other sector". With no known sector, the table says it matches on bids and size only.
