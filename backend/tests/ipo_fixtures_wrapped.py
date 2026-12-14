"""TEST FIXTURES: page text copied from a real red herring prospectus whose layout wraps table headers and litigation names over lines (a fresh-issue-only
offer). Used to check the reader on layouts other than the ones it was first written for; nothing here is read by the app."""

COVER = """RED HERRING PROSPECTUS
DETAILS OF THE ISSUE
Type Size of Fresh Offer for Sale size Total Issue Eligibility and share reservation among Eligible
Iss ue size Employees, QIBs, NIBs and RIBs
Fresh [●] Equity Not Applicable [●] Equity The Issue is being made pursuant to Regulation 6(2) of the
Issue Shares of Shares of face Securities and Exchange Board of India (Issue of Capital and
face value ₹1 value ₹1 each Disclosure Requirements) Regulations, 2018, as amended
each aggregating (the “SEBI ICDR Regulations”) as our Company did not
aggregating up to ₹ fulfil the requirement under Regulation 6(1)(a) and 6(1)(b) of
up to ₹ 33,500.00 the SEBI ICDR Regulations.
33,500.00 mill ion
mill ion
"""

COVER_2 = """INITIAL PUBLIC OFFERING OF UP TO [●] EQUITY SHARES OF FACE VALUE OF ₹1 EACH (THE “EQUITY SHARES”) OF EXAMPLE STAYS LIMITED (OUR “COMPANY” OR
THE “COMPANY” OR THE “ISSUER”) FOR CASH AT A PRICE OF ₹[●] PER EQUITY SHARE (INCLUDING A PREMIUM OF ₹[●] PER EQUITY SHARE) (THE “ISSUE PRICE”) BY
WAY OF A FRESH ISSUE AGGREGATING UP TO ₹ 33,500.00 MILLION (THE “ISSUE”).
THE ISSUE INCLUDES A RESERVATION OF UP TO [●] EQUITY SHARES OF FACE VALUE OF ₹1 EACH, AGGREGATING UP TO ₹10.00 MILLION
"""

PLEDGE = """9. Pursuant to certain external financing arrangements availed for a tenure of three years by one of
our Promoter Group entities, being Preferred Holdings (Cayman) (“PHH”), the shares
of one of our Promoters, RA Co, constituting 100.00% of its total issued and paid-up share capital
on a fully diluted basis, are pledged to a lender. Any perceived risk of invocation of such pledge may
create uncertainty in relation to the ownership and governance of entities in our Promoter Group.
Pursuant to the terms of an external financing facility availed for a tenure of three years with effect from
October 30, 2025 by PHH, 100% of the share capital
of one of our Promoters, namely RA Co, held by PHH, has been pledged to an Example Trust Limited, the security agent, as
security for such financing arrangement availed. It may be noted that the Equity Shares of our Company
held by our Individual Promoter and RA Co have not been pledged or securitized in connection with any
financing arrangement.
For instance, an enquiry is being conducted by Economic Offences Wing, Government of Madhya
Pradesh against OHHPL and our Company with respect to non-payment of requisite stamp duty on
certain agreements.
6. Any adverse outcome in legal proceedings involving Zostel may materially and adversely affect our business, including potential
issuance or transfer of up to 7% of our shareholding.
"""

LITIGATION = """A summary of outstanding litigation proceedings involving our Company, our Subsidiaries, our
Directors, Promoters, Key Managerial Personnel and Senior Management as disclosed in “Outstanding
Litigation and Material Developments” beginning on page 1070, in terms of the SEBI ICDR
Regulations as of the date of this Red Herring Prospectus is set out below:
Name of the Material Criminal Action taken Disciplinary Tax Aggregate
entity civil Proceedings by statutory actions imposed proceedings amount
litigations or regulatory by SEBI or involved*^
authorities Stock (₹ million)
Exchanges
against our
Promoters in
the last five
financial years
Company
By our Nil 1,070 N.A. N.A. N.A. 100.22
Company
Against our 1 5 2 N.A. 32 4,581.96
Company
Subsidiaries
By our 4 101 N.A. N.A. N.A. 257.10
Subsidiaries
Against our 17 7 11 N.A. 89 38,770.13
Subsidiaries
Directors
By our Nil Nil N.A. N.A. N.A. Nil
Directors
Against our Nil 2 1 N.A. Nil 63.13
Directors
Promoters
By our Nil Nil N.A. N.A. N.A. Nil
Promoters
Against our Nil 3 Nil Nil 1 16,895.46
Promoters
Key Managerial Personnels (KMPs)
By our N.A. Nil N.A. N.A. N.A. Nil
KMPs
Against our N.A. Nil Nil N.A. N.A. Nil
KMPs
Senior Management (SMPs)
By our SMPs N.A. Nil N.A. N.A. N.A. Nil
Against our N.A. Nil Nil N.A. N.A. Nil
SMPs
* To the extent ascertainable.
"""

KPI = """Set forth below are lists of our KPIs that have been used historically by our Company to understand and
analyse the business performance:
KPIs Units As of, and for the period ended
June 30, 2026 June 30, 2025 March 31, 2026 March 31, 2025 March 31,
2024
Sale of accommodation ₹ million 15,842.85 11,240.15 50,478.27 38,248.20 34,414.89
services(1)
Revenue from operations(10) ₹ million 28,138.88 20,784.63 93,579.84 62,528.31 53,887.89
EBITDA(15) ₹ million 7,604.54 6,109.39 28,850.70 9,534.26 12,799.84
Profit/(loss) before exceptional ₹ million 1,121.49 519.95 3,634.32 (3,336.53) (1,841.97)
items, share of (loss)/profit in
joint venture and tax(22)
Profit/(loss) for the ₹ million 3,530.18 3,011.09 9,941.84 2,448.22 2,295.79
period/year(23)
Net Leverage Ratio (times)(24) x 2.28 2.50 2.64 5.69 3.08
"""

BALANCE_SHEET = """SUMMARY OF CONSOLIDATED ASSETS AND LIABILITIES
(All amounts are in INR millions)
Particulars As at June As at June As at As at As at
30, 2026 30, 2025 March 31, March 31, March 31,
2026 2025 2024
Assets
Non-current assets
Property, plant and equipment 1,364.04 865.79 1,274.25 702.50 522.95
Goodwill 66,326.25 58,534.59 66,021.58 56,246.94 27,704.83
Other intangible assets 54,631.01 50,526.25 55,095.06 49,273.74 14,376.31
Intangible assets under development - 1.09 - 1.09 1.37
Deferred Tax assets (net) 13,157.50 9,147.88 12,388.35 6,633.85 342.57
Total assets 207,440.20 177,174.78 200,199.00 166,953.23 64,434.73
Equity and liabilities
Equity
Equity share capital 10,371.19 6,782.73 9,053.33 6,787.35 1,349.87
Other equity 62,065.89 47,679.73 59,716.56 40,894.30 17,258.26
Equity attributable to equity shareholders of 72,437.08 54,462.46 68,769.89 47,681.65 18,608.13
the parent
Non-controlling interests (10,874.98) (9,815.75) (10,858.23) (9,815.43) (9,600.82)
Total equity 61,562.10 44,646.71 57,911.66 37,866.22 9,007.31
Liabilities
Non-current liabilities
Financial liabilities
(i) Borrowings 76,293.12 70,339.31 76,410.48 69,887.84 35,567.90
(ii) Lease liabilities 22,111.22 22,308.84 20,603.24 21,290.94 1,625.58
109,913.21 104,851.23 110,261.67 103,216.91 40,245.84
Current liabilities
Financial liabilities
(i) Borrowings 1,714.14 1,051.65 1,685.08 1,552.67 461.82
(ii) Lease liabilities 7,362.11 5,966.25 6,521.54 5,715.84 785.97
"""

PROFIT_LOSS = """SUMMARY OF CONSOLIDATED PROFIT AND LOSS
(All amounts are in ₹ million, unless otherwise stated)
For the For the For the For the For the
three three year year year
months months ended ended ended
period period March March 31, March 31,
ended June ended June 31, 2026 2025 2024
30, 2026* 30, 2025*
Income
Revenue from operations 28,138.88 20,784.63 93,579.84 62,528.31 53,887.89
Other income 704.53 174.28 3,399.43 730.58 1,527.96
Total income (I) 28,843.41 20,958.91 96,979.27 63,258.89 55,415.85
Expenses
Finance costs 3,652.85 3,307.70 14,142.47 9,591.55 8,438.18
Total expenses (II) 27,721.92 20,438.96 93,344.95 66,595.42 57,257.82
Restated profit/(loss) before exceptional 1,121.49 519.95 3,634.32 (3,336.53) (1,841.97)
items, share of (loss)/profit in joint venture
and tax(I-II)
Restated share of (loss)/profit of joint venture 4.45 (37.56) 355.01 113.52 101.40
(net of tax)
Restated profit/(loss) before exceptional 1,125.94 482.39 3,989.33 (3,223.01) (1,740.57)
items and tax
Exceptional items - - - 1,670.15 (4,098.77)
Restated profit/(loss) before tax 1,125.94 482.39 3,989.33 (4,893.16) 2,358.20
Tax expense:
Current tax 35.22 80.53 823.93 334.20 575.00
Deferred tax (2,439.46) (2,609.23) (6,776.44) (7,675.58) (512.59)
Income tax expense/(credit) (2,404.24) (2,528.70) (5,952.51) (7,341.38) 62.41
Restated profit/(loss) for the period/year 3,530.18 3,011.09 9,941.84 2,448.22 2,295.79
"""

EPS = """(All amounts are in ₹ million, unless otherwise stated)
For the For the For the For the For the
three three year year year
months months ended ended ended
period period March March 31, March 31,
ended June ended June 31, 2026 2025 2024
30, 2026* 30, 2025*
Restated earning/(loss) per equity and
preference share (Face value per share INR
1)
- Basic earning/(loss) per share (INR)* 0.24 0.21 0.68 0.18 0.17
- Diluted earning/(loss) per share (INR)* 0.22 0.19 0.63 0.17 0.16
* not annualised for the period ended June 30, 2026 and June 30, 2025.
"""


# A part year whose label starts the header ("For the three") but whose date is printed on the last header line (taken from a filed red herring prospectus).
PART_YEAR_LABEL_FIRST = """SUMMARY OF RESTATED CONSOLIDATED STATEMENT OF PROFIT AND LOSS
(₹ in million, unless otherwise stated)
For the three
For the year For the year For the year
months
Particulars ended March ended March ended March 31,
period ended
31, 2026 31, 2025 2024
June 30, 2026
Income
I. Revenue from Operations 867.92 3,291.45 2,561.18 1,950.30
II. Other Income 7.37 11.29 14.04 5.49
III. Total Income (I + II) 875.29 3,302.74 2,575.22 1,955.79
IV. Expenses
Cost of Material Consumed 593.20 2,116.91 1,563.02 1,361.02
XI. Restated Profit/(Loss) for
43.16 119.78 185.29 66.14
the year (IX-X)
"""


# A long statement: diluted EPS sits some fifty lines below its header (taken from a filed red herring prospectus).
LONG_STATEMENT = """SUMMARY OF RESTATED CONSOLIDATED INFORMATION OF PROFIT AND LOSS
(all amounts are in ₹ million, unless otherwise stated)
For the For the For the For the
period year ended year ended year ended
Particulars
ended June March 31, March 31, March 31,
30, 2026 2026 2025 2024
Income
Revenue from Operations 2,855.66 8,169.85 6,076.50 5,111.51
Other Income 22.56 171.10 64.60 43.05
Total Income 2,878.23 8,340.95 6,141.10 5,154.56
Expenses
Cost of material consumed 2,629.25 7,478.55 5,816.47 4,840.02
Purchase of Stock-in-Trade - - - -
Changes in Inventories (27.66) (91.20) (246.96) (60.77)
Employee Benefits Expense 8.01 29.89 26.59 29.51
Finance Costs 4.00 15.85 11.39 5.70
Depreciation and Amortisation Expense 13.51 50.98 44.82 33.60
Other Expenses 46.73 199.62 196.61 149.36
Total Expenses 2,673.84 7,683.69 5,848.91 4,997.42
Profit before share of profit/(loss) of Associate 204.39 657.26 292.19 157.14
Share of profit/(loss) of Associate - (0.04) - -
Profit before tax 204.39 657.22 292.19 157.14
Tax Expense:
Current Tax 50.64 157.13 86.40 54.12
Tax Expense relating to earlier Years - 4.68 - -
Deferred Tax 1.52 (3.82) 2.04 9.97
Total Tax Expense 52.16 157.99 88.44 64.09
Profit / (Loss) for the year 152.23 499.23 203.75 93.05
Other Comprehensive Income (OCI)
(A) Items that will be reclassified to profit or loss
Exchange differences on translation of financial
- (3.32) 0.97 0.05
statements of foreign operations
Income tax effect on above
(B) Items that will not be reclassified to profit or loss
Re-measurement gains/(losses) on defined benefit plans (0.46) 0.48 0.32 0.33
Income tax effect on above 0.12 (0.12) 0.02 (0.12)
Net other comprehensive income that will not be
(0.35) (2.96) 1.31 0.27
reclassified to profit or loss
Total comprehensive income for the year 151.88 496.27 205.06 93.32
Net profit attributable to:
(a) Owners of the company 152.23 498.31 225.93 101.15
(b) Non controlling interest - 0.92 (22.18) (8.10)
Other comprehensive income attributable to:
(a) Owners of the company (0.35) (1.63) 0.92 0.25
(b) Non controlling interest - (1.33) 0.39 0.02
Total comprehensive income attributable to:
(a) Owners of the company 151.88 496.68 226.85 101.40
(b) Non controlling interest - (0.41) (21.79) (8.08)
Earnings per Share (Face Value of ₹ 10/ each):
Basic and Diluted Earnings per equity share (in ₹) 2.26 7.39 3.35 1.50
82
"""


# A KPI table whose year-end dates wrap over lines out of order (taken from a filed red herring prospectus).
JUMBLED_YEARS = """A list of our KPIs for the three-month period ended June 30, 2026 and Fiscals 2026, 2025, and 2024, is
set out below:
(₹ in million except for %)
Particulars For the three- For the period For the period For the
months period ended March 31, ended March period
ended June 30, 2026 31, 2025 ended
2026 March 31,
2024
GAAP measures
Revenue from operations (₹ in 2,855.66 8,169.85 6,076.50 5,111.51
Million)(1)
Operating Cash Flows(10) 49.79 (328.08) 185.03 193.62
PAT (₹ in million) (3) 152.23 499.23 203.75 93.05
Non-GAAP measures
EBITDA (₹ in million) (2) 199.33 552.95 283.79 153.39
EBITDA margin (%)(4) 6.98 6.77 4.67 3.00
Net worth (₹ in million) (6) 1,489.53 1,342.54 870.09 643.24
"""


# An associate's own figures, shown on its own page (taken from a filed red herring prospectus).
ASSOCIATE_PAGE = """Buntingwa Resources Limited ("BRL Zambia")
Corporate Information
BRL Zambia was incorporated on December 07, 2022, as a private company limited by shares. The registered office of BRL Zambia
is situated at Paklands, Kitwe, Copperbelt Province, Zambia.
The shareholding pattern of BRL Zambia is as follows:
Financial Information
(₹ in million except shares figures.)
Particulars Three-month period Financial year ended
ended
June 30, 2026 March 31, 2026 March 31, 2025 March 31, 2024
Share Capital 0.08 0.08 0.07 0.07
Revenue from operations 30.42 3.97 1037.02 Nil
Earnings per share – diluted 893.59 (337.58) 14379.79 (315.43)
Borrowings 938.95 887.47 437.89 392.47
Net worth 22.04 20.25 20.87 (0.61)
"""
