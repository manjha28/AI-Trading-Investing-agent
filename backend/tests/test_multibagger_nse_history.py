"""Turning NSE's public files into the multibagger history folder: bhavcopy parsing in both formats, split adjustment from the restated previous close, renames joined by ISIN,
delistings, year-end statements and the benchmark. Hand-written files; no network."""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.research.multibagger_ml import nse_history as H
from app.research.multibagger_ml.history import load_csv

LEGACY = """SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,
ABC,EQ,1,1,1,100.5,1,99,10,1005,02-JAN-2023,3,INE001A01011,
ABC,BE,1,1,1,101,1,99,10,1010,02-JAN-2023,3,INE001A01011,
NIFTYBEES,EQ,1,1,1,200,1,199,10,2000,02-JAN-2023,3,INF204KB14I2,
SMEX,SM,1,1,1,50,1,49,10,500,02-JAN-2023,3,INE009Z01011,
"""
UDIFF = """TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4
2025-01-02,2025-01-02,CM,NSE,STK,1,INE001A01011,ABC,EQ,,,,,ABC LTD,1,1,1,120.25,1,118,,,,,10,1202.5,3,F1,1,,,,,
2025-01-02,2025-01-02,CM,NSE,STK,2,INE002A01012,XYZ,BZ,,,,,XYZ LTD,1,1,1,8,1,8.1,,,,,10,80,3,F1,1,,,,,
"""


def test_bhavcopy_keeps_company_shares_in_both_formats_and_prefers_the_eq_series():
    rows = H.parse_bhavcopy(LEGACY)
    assert {r[0] for r in rows} == {"ABC"}                         # the ETF (INF ISIN) and the SME series are left out
    day = H.day_frame(date(2023, 1, 2), rows)
    assert len(day) == 1 and day.loc[0, "series"] == "EQ" and day.loc[0, "close"] == 100.5 and day.loc[0, "traded_value"] == 1005
    u = H.parse_bhavcopy(UDIFF)
    assert [(r[0], r[1], r[3], r[4]) for r in u] == [("ABC", "EQ", 120.25, 118.0), ("XYZ", "BZ", 8.0, 8.1)]


def _day(d, *rows):
    return H.day_frame(d, [(s, "EQ", isin, c, p, c * 100) for s, isin, c, p in rows])


def _trading_days(start, n):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def test_a_split_is_found_from_the_restated_previous_close_and_earlier_prices_are_adjusted():
    d = _trading_days(date(2024, 1, 1), 4)
    days = [_day(d[0], ("ABC", "INE1", 100, None)), _day(d[1], ("ABC", "INE1", 110, 100)),
            _day(d[2], ("ABC", "INE1", 56, 55)),                   # 1:2 split: yesterday's 110 restated as 55
            _day(d[3], ("ABC", "INE1", 57, 56))]
    b = H.build_prices(days)
    px = b["prices"].set_index("date")["close"]
    assert list(px) == [50, 55, 56, 57]
    assert b["splits"] == [("ABC", d[2], 2.0)]
    assert b["delistings"] == []


def test_small_restatements_are_noise_and_a_rename_is_joined_under_the_new_symbol():
    d = _trading_days(date(2024, 1, 1), 60)
    days = []
    for i, day in enumerate(d):
        rows = [("KEEP", "INE9", 100 + i, 100 + i - 1 + (0.5 if i == 5 else 0))]           # a 0.5% restatement on one day is ignored
        rows.append(("OLDNAME", "INE5", 10 + i, None) if i < 30 else ("NEWNAME", "INE5", 10 + i, 10 + i - 1))
        if i < 10:
            rows.append(("GONE", "INE7", 5, 5))
        days.append(_day(day, *rows))
    b = H.build_prices(days)
    assert b["splits"] == []
    assert b["renames"] == {"OLDNAME": "NEWNAME"}
    syms = set(b["prices"]["symbol"])
    assert syms == {"KEEP", "NEWNAME", "GONE"} and (b["prices"]["symbol"] == "NEWNAME").sum() == 60
    assert b["delistings"] == [("GONE", d[9], "unknown", 5.0)]


XBRL = """<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" xmlns:i="x">
<xbrli:context id="OneD"><xbrli:entity/><xbrli:period><xbrli:startDate>2023-04-01</xbrli:startDate><xbrli:endDate>2024-03-31</xbrli:endDate></xbrli:period></xbrli:context>
<xbrli:context id="OneI"><xbrli:entity/><xbrli:period><xbrli:instant>2024-03-31</xbrli:instant></xbrli:period></xbrli:context>
<i:PaidUpValueOfEquityShareCapital contextRef="OneD">50000000</i:PaidUpValueOfEquityShareCapital><i:FaceValueOfEquityShareCapital contextRef="OneD">10</i:FaceValueOfEquityShareCapital>
<i:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities contextRef="OneD">-300</i:PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities>
</xbrli:xbrl>""".encode()


def test_shares_are_paid_up_capital_over_face_value_and_capex_is_a_positive_amount():
    x = H.parse_shares_capex(XBRL, date(2024, 3, 31))
    assert x == {"shares": Decimal(5000000), "capex": Decimal(300)}
    assert H.parse_shares_capex(XBRL, date(2023, 3, 31)) == {}


def test_an_annual_row_leaves_what_the_filing_lacks_empty_and_falls_back_to_profit_over_eps_for_shares():
    res = {"annual": {"revenue": Decimal(1000), "net_income": Decimal(120), "pbt": Decimal(160), "interest": Decimal(10), "eps": Decimal("2.4")}}
    bal = {"equity": Decimal(900), "assets": Decimal(2000), "cfo": Decimal(150)}
    r = H.annual_row("ABC", date(2024, 3, 31), date(2024, 5, 10), res, bal, {"capex": Decimal(40)})
    assert r["ebit"] == "170" and r["fcf"] == "110" and r["shares"] == "50" and r["debt"] == "" and r["cash"] == "" and r["filed_on"] == "2024-05-10"
    assert H.annual_row("ABC", date(2024, 3, 31), None, None, None, None) is None
    assert H.annual_row("ABC", date(2024, 3, 31), None, {"annual": {"revenue": Decimal(5)}}, None, None)["fcf"] == ""


def test_year_end_filings_prefer_the_annual_filing_then_the_march_quarter():
    f = [{"period_end": date(2024, 3, 31), "kind": "quarterly", "consolidated": True, "xbrl": "q"},
         {"period_end": date(2024, 3, 31), "kind": "annual", "consolidated": False, "xbrl": "a"},
         {"period_end": date(2023, 12, 31), "kind": "quarterly", "consolidated": True, "xbrl": "dec"},
         {"period_end": date(2023, 3, 31), "kind": "quarterly", "consolidated": False, "xbrl": "q23"}]
    assert [x["xbrl"] for x in H.year_end_filings(f)] == ["q23", "a"]


@pytest.mark.parametrize("row", [{"EOD_TIMESTAMP": "02-JAN-2024", "EOD_CLOSE_INDEX_VAL": "18000.5"}, {"date": "2024-01-02", "close": 18000.5},
                                 {"HistoricalDate": "02 Jan 2024", "CLOSE": "18,000.5"}])
def test_index_history_is_read_whatever_the_key_spelling(row):
    assert H.parse_index_history([row]) == [(date(2024, 1, 2), 18000.5)]


def test_the_built_folder_loads_as_a_history(tmp_path):
    import csv
    d = _trading_days(date(2024, 1, 1), 3)
    b = H.build_prices([_day(x, ("ABC", "INE1", 100 + i, 100 + i - 1 if i else None)) for i, x in enumerate(d)])
    b["prices"].to_csv(tmp_path / "prices.csv", index=False)
    with (tmp_path / "fundamentals.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["symbol", "period_end", "filed_on", "revenue", "pat", "ebit", "cfo", "fcf", "capex", "total_assets", "equity", "debt", "cash", "shares"])
        w.writeheader()
        w.writerow(H.annual_row("ABC", date(2023, 3, 31), date(2023, 5, 1), {"annual": {"revenue": Decimal(10)}}, None, None))
    h = load_csv(tmp_path)
    assert h.symbols() == ["ABC"] and len(h.prices["ABC"]) == 3 and h.fundamentals.loc[0, "revenue"] == 10 and h.fundamentals["pat"].isna().all()


def test_a_model_trained_on_the_server_is_read_before_the_one_in_the_repo(tmp_path, monkeypatch):
    from app.research.multibagger_ml import scanner
    server, repo = tmp_path / "server.json", tmp_path / "repo.json"
    repo.write_text('{"state": "not_trained"}')
    monkeypatch.setattr(scanner, "SERVER_MODEL_PATH", server)
    monkeypatch.setattr(scanner, "MODEL_PATH", repo)
    assert scanner.load()["state"] == "not_trained"
    server.write_text('{"state": "learning"}')
    assert scanner.load()["state"] == "learning"
