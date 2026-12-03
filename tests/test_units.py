import datetime as dt
from engine import util, matcher


def test_money_parsing():
    assert util.parse_money("$1,234.50") == 1234.50
    assert util.parse_money("1.234,50") == 1234.50          # European format
    assert util.parse_money("abc") is None


def test_dates():
    f = util.find_dates("Date: 2026-11-12")
    assert f and f[0].value == dt.date(2026, 11, 12) and not f[0].ambiguous
    amb = util.find_dates("Date: 03/04/2026")                # March 4 or April 3: must be flagged
    assert amb and amb[0].ambiguous
    clear = util.find_dates("Date: 25/04/2026")              # day 25 can only be a day
    assert clear and clear[0].value == dt.date(2026, 4, 25) and not clear[0].ambiguous


def test_invoice_number_normalising():
    assert util.norm_invoice_no("INV-20877") == util.norm_invoice_no("inv 20877")


def test_tolerance_is_smaller_of_pct_and_abs():
    assert matcher.tolerance_limit(1000.0) == 20.0           # 2 % wins
    assert matcher.tolerance_limit(100000.0) == 250.0        # absolute cap wins
