# IPO analyser: methodology

Decision support, not investment advice. Mainboard issues on NSE only; SME issues are not analysed.

## Data
- **Issue lists and category bids:** NSE's public IPO pages (current, upcoming, past issues, category-wise bids, issue detail), read only when `IPO_NSE_ENABLED=true`, paced at one call every 2.2 s and stopped after five errors in a row. Every answer is cached raw under `IPO_RAW_DIR` so a format change can be fixed and re-read without calling NSE again.
- **Historical closing bids:** the issue's detail page where it still lists category bids, else the Basis of Allotment notice in the prospectus filings. A notice row is used only when bids divided by shares reserved agrees with the stated times subscribed within 2%.
- **Offer documents:** DRHP, RHP and prospectus PDFs linked from NSE (only exchange or SEBI hosts are fetched). Text is read with pdfplumber.
- **Listing prices:** Dhan daily candles find the listing date and the 22nd trading day (Dhan has no IPO endpoints). Dhan's daily history is adjusted for later splits and bonuses, so the listing-day open and close and the day-30 close are taken from NSE's own daily file (bhavcopy) for those dates, as traded (source `dhan_nse`). The day-30 close is kept only if the adjustment between Dhan and NSE is the same on both days (within 2%); a split in between leaves it blank. Issues NSE's file does not hold (`dhan_unmatched`) or that could not be checked (`dhan`) keep the older guard: a first candle opening below 40% or above 400% of the issue price is not shown and not used for training. Stored outcomes are re-checked 30 a night by the watch, or all at once with `build-ipo-history.sh --listings`.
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
- Test: walk-forward for 2024, 2025 and 2026, each trained only on earlier years (at least 120 training and 20 test issues). Passes only when AUC is at least 0.70 and above the simple rule (QIB at least 10x and total at least 5x) in every test year. Until then it is in learning mode and every verdict says it is for reading only.

## Verdict
- Retail allotment chance = min(1, 1 / retail times subscribed); expected value = allotment chance × expected gain × lot value.
- Apply: chance at least 65%, no red flags and expected value above zero. Apply small: chance at least 65% with red flags or an expected value that is not above zero or unknown, or chance 55–65%. Skip: otherwise.
- Held with a reason when bids are missing, or when bidding is running and the latest reading is more than 90 minutes old. A reading before 3 PM IST on the last day is marked early.

## Similar past issues

Listed issues closest in bids (QIB, retail, total) and issue size, by code. A listed company's sector is its data provider's classification (Dhan Company Info first). An issue that has not listed takes the sector most of its listed peers share, where the peers are the companies named in the offer document's comparison with listed industry peers (only a checked answer counts). With a known sector, same-sector issues come first; when fewer than three exist, the table is filled with the closest by bids and those rows say "other sector". With no known sector, the table says it matches on bids and size only.
