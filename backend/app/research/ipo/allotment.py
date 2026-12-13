"""Category-wise subscription from a Basis of Allotment notice (the advertisement the registrar publishes after allotment). These notices give, per bidder category,
applications, shares bid, shares reserved and times subscribed, first before and then after technical rejections; the first (gross) table is used, as the exchanges' own
closing numbers are gross too.

A row is accepted only when its own numbers agree with each other (times subscribed = shares bid / shares reserved, within 2%), so a misread line is dropped rather than
stored. Nothing is estimated."""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from app.research.ipo import parse as P

_NUM = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?(?![\w])")


def _row_values(nums: list[Decimal]) -> dict[str, Any] | None:
    """Finds (reserved, bid, times) among a row's numbers such that bid / reserved = times within 2%. Applications is the number before them when there is one."""
    n = len(nums)
    for ti in range(n - 1, -1, -1):
        t = nums[ti]
        if t <= 0 or t > 5000:
            continue
        for i in range(n):
            for j in range(n):
                if i == j or ti in (i, j) or nums[i] <= 0 or nums[j] < 0:
                    continue
                if nums[i] < 100:          # a share count is never this small
                    continue
                ratio = nums[j] / nums[i]
                if ratio > 0 and abs(ratio - t) / t <= Decimal("0.02"):
                    apps = None
                    k = min(i, j) - 1
                    if k >= 0 and k != ti and nums[k] == nums[k].to_integral_value():
                        apps = int(nums[k])
                    return {"times": float(t), "offered": int(nums[i]), "bid": int(nums[j]), "applications": apps}
    return None


def parse_notice(page_texts: list[str]) -> dict[str, Any]:
    """{'categories': {...}, 'anchor_shares': int|None, 'anchor_price': str|None, 'pages': [..]}. Raises FormatUnrecognised when no category row checks out."""
    cats: dict[str, dict[str, Any]] = {}
    pages_used: set[int] = set()
    for pno, text in enumerate(page_texts, start=1):
        for line in text.splitlines():
            label = re.sub(r"[\d,.()₹%-]+", " ", line)
            cat = P.canon_category(label)
            if cat is None or cat in cats or cat == "anchor":
                continue
            nums = [d for d in (P.parse_decimal(x) for x in _NUM.findall(line)) if d is not None]
            if len(nums) < 3:
                continue
            vals = _row_values(nums)
            if vals is not None:
                cats[cat] = {**vals, "page": pno}
                pages_used.add(pno)
    if not cats:
        raise P.FormatUnrecognised("no category row whose numbers agree with each other")
    whole = "\n".join(page_texts)
    anchor_shares = anchor_price = None
    m = re.search(r"anchor investors?[^.]{0,300}?(\d[\d,]{3,})\s+equity\s+shares[^.]{0,200}?(?:₹|rs\.?|inr)\s*(\d[\d,]*(?:\.\d+)?)\s*per\s+equity\s+share", whole, flags=re.I | re.S)
    if m:
        anchor_shares, price = P.parse_int(m.group(1)), P.parse_decimal(m.group(2))
        anchor_price = format(price, "f") if price is not None else None
    return {"categories": cats, "anchor_shares": anchor_shares, "anchor_price": anchor_price, "pages": sorted(pages_used)}
