"""Blanks that are expected (balance sheet in a quarterly result, debt and operating margin for a lender) are not listed as data gaps. Test data: plain arguments."""
from app.services.research_pipeline import expected_blank, is_lender


def test_quarterly_rows_carry_no_balance_sheet_or_cash_flow():
    assert expected_blank("quarterly", "total_assets", False)
    assert expected_blank("quarterly", "free_cash_flow", False)
    assert expected_blank("quarterly", "revenue", False) is None
    assert expected_blank("annual", "total_assets", False) is None


def test_lenders_have_no_operating_margin_debt_or_free_cash_flow():
    assert is_lender("financial services banks - regional")
    assert is_lender("Finance - NBFC")
    assert not is_lender("industrials specialty industrial machinery")
    assert expected_blank("annual", "operating_margin", True)
    assert expected_blank("annual", "total_debt", True)
    assert expected_blank("annual", "operating_margin", False) is None
