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

## Document reader (`ipo-reader-0.4.0`)
- Code splits the document into chapters (table-of-contents pages skipped) and reads the restated summary financials. A row is mapped to periods only when its count of numbers equals the count of period headers; otherwise it is left unread. Ratios (revenue growth, margin, return on net worth, debt to net worth, issue P/E at the upper band) are computed by code.
- With AI enabled, Gemini answers 26 fixed questions section by section. Each answer must quote the document and name its page; an answer is used only when the quote is found on that page. The model never computes a number.
- Chapter titles are matched on their letters only, so "SECTION II: RISK FACTORS", small capitals and letters printed twice for bold all count; a title that opens a page wins over one lower down. A contents page is one whose lines start with four or more chapter titles.
- Restated rows: footnote marks after a label are dropped, a header split over two lines ("As at March 31," over "2025 2024 2023") is read, any period end other than 31 March is a stub period, and when the summary chapter is not found every page holding revenue from operations with net worth or borrowings is tried.
- Reader 0.3: a table header split over several lines with part-year columns first ("Six months Six months Fiscal 2026 ..." over "period ended" over "September 30," over "2026 2025") is read as a whole; part-year columns are labelled stub, stub_2 (newest first) and full years FY. A page that does not restate its unit takes the unit of the summary page before it. A page outside the summary chapters counts only when it holds at least three summary rows, so a figure quoted in a risk factor or for a subsidiary is never taken as the company's results; numbers followed by % are never read as amounts; revenue above total income or below half of it (or profit above total income) is dropped.
- Reader 0.3: questions are asked three at a time, and a failed or cut-off call is tried once more. An answer in words is checked by letters and digits in order (punctuation, dashes and line breaks aside), allows a quote shortened with "...", a quote over a page break and a page number off by one (corrected to the page the quote is on), and every figure in the quote must be on the page exactly as written. Rows read into numbers keep the exact check.
- Reader 0.3: the peer-comparison pages of the Basis for Offer Price chapter are kept as text, and listed peers are matched there by name in code, so the sector and the peers' P/E no longer depend on the reader's answer alone. The page shows how the questions came out (checked, not stated, left out, chapter not found, call failed).
- Reader 0.3: the PDF is read in a separate, lower-priority process (stopped after 20 minutes), so a long document neither slows the app nor takes it down; an open issue's failed read is tried again after 2 hours (12 hours otherwise), and a read left unfinished is released after 1 hour.
- Reader 0.4: Gemini copies the restated results table (revenue, total income, EBITDA, profit, net worth, borrowings, diluted EPS, cash from operations) and the listed-peers table out of the document, and code keeps a figure only when the exact number is printed on the page Gemini names, the row's label is on that page, and the unit line it quotes is on its page; code then converts the units, checks the rows agree (revenue against total income) and does every calculation (growth, margin, return on net worth, debt, issue P/E, peers' median P/E). Gemini computes nothing. Rows the code reader found and Gemini did not stay; a Gemini figure that fails a check is dropped, never guessed.
- Reader 0.4: each card shows what the document says in brief: what the company does, the latest full year's figures with the page each was checked on, growth, margin, the issue's P/E against its peers' median, the use of the money and the risks put first, and how many figures were checked. The page text the reader saw is kept and can be read back (`GET /ipos/{id}/document-text?kind=rhp&start=&end=&find=`) so any figure can be checked against the document. Reads cut off by a restart go back in the queue at start-up.
- When a chapter's heading is not found, the reader is given the pages that mention that chapter's phrases most (marked "found by keywords").
- Rows the code still cannot read are asked of the reader as two quotes (the period header and the row). Both must be on the page named, and the numbers are read from the quotes by the same code rules.
- Live issues' documents read by an older reader version are read again from the kept file. `build-ipo-history.sh --reread SYMBOL` does this for one issue and prints the chapters, rows and checked answers found.
- Flags (red, amber, good) come from code facts and verified answers only.
- Reader 0.4: borrowings still missing from the summary is read once more from the Financial Indebtedness chapter itself, the one place SEBI requires a
  combined figure (a lender's balance sheet often splits current and non-current borrowings with no total row). A page captioned for a different entity
  ("certain key financial indicators of ESPL are set forth below") is skipped, so a subsidiary's or peer's own figures are never read as the issuer's.
- Reader 0.4: operating cash flow is read alongside the summary rows; profit in the latest year that is not backed by it (cash flow negative, or under 30%
  of the profit shown) is flagged red and costs the profit part of the business quality score. Customer concentration, supplier concentration and large
  related-party dealings each have a sibling question asking to quote the actual percentage; when the reader's quote is verified and code reads a figure
  from it, the governance deduction is graded by how far past the yes/no threshold it sits, rather than a flat rate. The aggregate litigation amount the
  document itself states is compared in code to net worth: amber from 10%, red from 25%.

## Model (`ipo-model-0.1.0`)
- Label: listing-day close above the issue price. Withdrawn issues count as not listing higher (gain 0).
- Inputs: log times subscribed for QIB, NII, retail and total at the close of bidding; issue size; NIFTY 50 change over 30 days before opening; rule-era switches (NII split from 4 Apr 2022, T+3 listing from 1 Dec 2023, anchor 40% from 30 Nov 2025); document flag counts, revenue growth, latest-year loss and issue P/E; plus missing-value indicators.
- Method: L2 logistic regression for the chance of listing higher, ridge regression for the expected gain (clipped to -50%..+150%).
- Test: walk-forward for 2024, 2025 and 2026, each trained only on earlier years (at least 120 training and 20 test issues). Passes only when AUC is at least 0.70 and above the simple rule (QIB at least 10x and total at least 5x) in every test year. Until then it is in learning mode: its chance is shown on the verdict and not counted.

## Verdict (layers)
The verdict adds up points from separate layers, all computed by code (settings in `config.py`, `Layers`):
- **Demand (category bids):** on the closing numbers (from 3 PM IST on the last bidding day, or the final reading): +2 when QIB is at least 10x and total at least 5x; +1 when QIB at least 3x and total at least 2x; 0 otherwise; -2 with a skip when QIB or the total is below 1x. Earlier readings are weighted by bidding day (below) and never count against an issue.
- **Offer document:** from the business quality score (below) when it can be scored: +1 from 70, 0 from 45, -1 from 30, -2 below. Otherwise from the flags: -2 for two or more red flags, -1 for one, +1 for no red flag and at least two good ones, 0 otherwise. Not counted when no document has been read. A red flag still caps the verdict at Apply small.
- **The issue:** -1 when at least 70% of the issue is shares sold by existing holders.
- **Market mood:** +1 when the last 10 mainboard listings checked on NSE's prices closed at least +15% on average (with at least 5 of them), -1 when they averaged below 0% or NIFTY 50 fell 5% or more in the 30 days before opening.
- **Trained model:** one more layer. In learning mode its chance is shown and not counted; once it passes its yearly tests it adds +1 at 65% or more and -1 below 45%.
- Total range is -7 to +5. Apply: +3 or more with no red flag. Apply small: +3 or more with a red flag, or +1 to +2. Skip: below +1. No verdict without bids.
- **How it is shown:** each layer comes with the points it can give (`min`/`max`; `full_min`/`full_max` for its whole range, narrower for an early demand reading: 0 to +1 with a projection, 0 without). The page draws every layer on the same -2 to +2 line, shaded for what it can give and solid for what it gives now (hatched when shown but not counted), then the total on the -7 to +5 scale with the Apply small and Apply points marked (`thresholds`).
- Retail allotment chance = min(1, 1 / retail times subscribed). Expected value (allotment chance × expected gain × lot value) is shown only once the model has passed.
- Held with a reason when bids are missing, or when bidding is running and the latest reading is more than 90 minutes old. A reading before 3 PM IST on the last day is marked early.

- **Aim:** for Apply and Apply small, "to hold" when business quality is 60 or more, otherwise "for listing gain".

## Bids by bidding day (`bidphase.py`, settings `DayWise`)
- A bidding day is a weekday from the opening date to the closing date (exchange holidays are not known, so a holiday counts as a day). The label reads "Day k of n"; from 3 PM IST on the last day, or on a final reading, it reads "Closing numbers".
- History: for each closed or listed mainboard issue with stored closing numbers, the latest reading of each bidding day before 5 PM IST (outside the closing window) is kept, from NSE readings and from Chittorgarh articles that passed the check below.
- Projection: for an early reading, the 10 past issues closest at the same number of bidding days left (distance on log(1 + times) over QIB, NII, retail and total) give the median and 20th to 80th percentile of their closing numbers. It needs at least 15 past issues at that point and 5 neighbours, otherwise it says how many there are.
- Points: the projected median is judged like closing numbers, but an early reading can add at most +1 and never goes below 0.

## Business quality score (`quality.py`, settings `Quality`)
Seven parts from the offer document, out of 100: growth 20 (revenue growth a year, a fall in the last year costs points), profit 20 (losses, margin, and
a deduction when the latest year's profit is not backed by operating cash flow), debt 15 (debt to net worth), returns 15 (return on equity), price 15
(issue P/E against the median P/E of listed peers the document names, from stored valuations), money use 5 (share sold by existing holders, loan
repayment), governance 10 (deductions for verified red answers: criminal cases, auditor remarks, negative operating cash flow, pledged promoter shares,
large related-party dealings, customer concentration, supplier concentration, shares issued well below the offer price, pending approvals). Customer
concentration, supplier concentration and related-party dealings are graded by the reader's quoted percentage when there is one (1.5x the yes/no
threshold loses the flat rate in full, 1.8x loses two points more), else the flat rate. A part that could not be read shows "—" and is left out; the score
is points earned over the points of the parts read. It needs at least 50 known points and both growth and profit. Bands: strong from 70, fair from 50, weak below.

## Chittorgarh articles (training history only)
`build-ipo-history.sh --chittorgarh 2023-2026` reads Chittorgarh's free subscription news articles for past mainboard issues (3 s between pages, pages cached). Figures are taken from the article body only. An issue's articles are kept only when its final-day article agrees with NSE's stored closing numbers on QIB and total (within 5%, or 0.05x), and each kept article must add up (total within its QIB, NII and retail). Kept articles are stored as non-final readings with source `chittorgarh_news`; live bids always come from NSE. Run `--chittorgarh-probe YEAR` first to see how many issues it finds. Chittorgarh's day-wise category table needs an IPOMatrix login and is not used.

## Track record and last 10 listings
Only listings checked against NSE's daily file (`dhan_nse`) or withdrawn issues count in the track record, the market-mood layer and training. Others show "—" with a note until `build-ipo-history.sh --listings` checks them.

## Similar past issues

Listed issues closest in bids (QIB, retail, total) and issue size, by code. A listed company's sector is its data provider's classification (Dhan Company Info first). An issue that has not listed takes the sector most of its listed peers share, where the peers are the companies named in the offer document's comparison with listed industry peers (only a checked answer counts). With a known sector, same-sector issues come first; when fewer than three exist, the table is filled with the closest by bids and those rows say "other sector". With no known sector, the table says it matches on bids and size only.
