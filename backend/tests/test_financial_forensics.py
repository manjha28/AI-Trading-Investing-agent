from app.services.financial_forensics import analyze_cash_flow_quality


def period(end: str, pat: str | None, cfo: str | None, *, basis: str | None = "consolidated", currency: str = "INR"):
    return {
        "period_type": "annual", "period_end": end, "currency": currency, "statement_basis": basis,
        "values": {
            "net_income": {"value": pat, "field_path": f"net_income:{end}", "source": "filing", "source_url": f"https://nsearchives.nseindia.com/{end}.html"},
            "operating_cash_flow": {"value": cfo, "field_path": f"operating_cash_flow:{end}", "source": "filing", "source_url": f"https://nsearchives.nseindia.com/{end}.html"},
        },
    }


def test_cumulative_conversion_uses_decimal_and_reports_sources_without_finding():
    result = analyze_cash_flow_quality([
        period("2023-03-31", "100", "105"),
        period("2024-03-31", "110", "115"),
        period("2025-03-31", "120", "130"),
    ])

    assert result["status"] == "available"
    assert result["cash_conversion"]["value"] == "1.060606060606060606060606061"
    assert "formula" not in result["cash_conversion"] and "threshold" not in result["cash_conversion"]
    assert result["findings"] == []
    assert result["cash_conversion"]["evidence"][0]["source"] == "filing"
    assert result["cash_conversion"]["evidence"][0]["source_url"] == "https://nsearchives.nseindia.com/2023-03-31.html"


def test_low_conversion_and_positive_pat_negative_cashflow_are_review_indicators():
    result = analyze_cash_flow_quality([
        period("2024-03-31", "100", "-10"),
        period("2025-03-31", "120", "50"),
    ])

    assert result["cash_conversion"]["value"] == "0.1818181818181818181818181818"
    assert {finding["code"] for finding in result["findings"]} == {
        "positive_pat_negative_operating_cash_flow", "low_cumulative_cash_conversion",
    }
    assert all(finding["state"] == "indicator" for finding in result["findings"])


def test_mixed_basis_currency_and_missing_inputs_fail_closed():
    mixed_basis = analyze_cash_flow_quality([
        period("2024-03-31", "100", "90", basis="standalone"),
        period("2025-03-31", "110", "100", basis="consolidated"),
    ])
    mixed_currency = analyze_cash_flow_quality([
        period("2024-03-31", "100", "90", currency="INR"),
        period("2025-03-31", "110", "100", currency="USD"),
    ])
    missing = analyze_cash_flow_quality([
        period("2024-03-31", "100", None),
        period("2025-03-31", "110", None),
    ])

    assert mixed_basis["cash_conversion"] is None
    assert "basis" in mixed_basis["reason"]
    assert mixed_currency["cash_conversion"] is None
    assert "currencies" in mixed_currency["reason"]
    assert missing["cash_conversion"] is None
    assert missing["status"] == "insufficient_data"


def test_nonpositive_cumulative_earnings_do_not_produce_a_conversion_ratio():
    result = analyze_cash_flow_quality([
        period("2024-03-31", "-20", "10"),
        period("2025-03-31", "10", "15"),
    ])
    assert result["cash_conversion"] is None
    assert result["status"] == "insufficient_data"


def test_quarterly_rows_are_not_mixed_into_annual_review():
    quarterly = period("2025-06-30", "30", "20")
    quarterly["period_type"] = "quarterly"
    result = analyze_cash_flow_quality([
        period("2024-03-31", "100", "90"),
        period("2025-03-31", "110", "100"),
        quarterly,
    ])
    assert result["periods_reviewed"] == ["2024-03-31", "2025-03-31"]


def test_missing_latest_cashflow_period_does_not_fall_back_to_older_years():
    result = analyze_cash_flow_quality([
        period("2023-03-31", "100", "95"),
        period("2024-03-31", "110", "105"),
        period("2025-03-31", "120", None),
    ])
    assert result["cash_conversion"] is None
    assert result["status"] == "insufficient_data"


def test_no_cut_off_or_formula_reaches_the_app():
    result = analyze_cash_flow_quality([period("2024-03-31", "100", "-10"), period("2025-03-31", "120", "50")])
    text = repr(result)
    assert "0.75" not in text and "threshold" not in text and "formula" not in text


def test_lenders_are_not_checked():
    result = analyze_cash_flow_quality([period("2024-03-31", "100", "-500"), period("2025-03-31", "120", "-900")], lender=True)
    assert result["status"] == "not_applicable"
    assert result["findings"] == [] and result["cash_conversion"] is None
