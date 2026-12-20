import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import lynch


def rec(**kw):
    base = dict(price=100, mcap=1e11, currency="USD", fin_currency="USD", pe_ttm=20, pe_fwd=18, g_lt=20, div_yield=0.0,
                cash=1e10, total_debt=0, shares=1e9, de=10, inst_pct=40, share_change=-1, sales_growth=15, inventory_growth=10)
    base.update(kw)
    return base


def ev(r, override=None):
    return lynch.evaluate("X", {"name": "X", "category_override": override}, r)


def status(res, tid):
    return next(t["status"] for t in res["tests"] if t["id"] == tid)


def test_peg_and_ratio_fast_grower():
    s = ev(rec(pe_ttm=20, g_lt=20))           # PEG 1.0, Ratio 1.0
    assert s["category"] == "fast_grower"
    assert status(s, "peg") == "pass"
    assert status(s, "lynch_ratio") == "neutral"
    assert s["row_label"] == "Fair"  # PEG 1.0 -> fair (<=1.2)


def test_peg_over_two_fails_for_growth_cat():
    s = ev(rec(pe_ttm=45, g_lt=20))
    assert status(s, "peg") == "fail" and s["row_label"] == "Sehr teuer"


def test_fast_grower_above_50_fails_growth_fit():
    s = ev(rec(pe_ttm=20, g_lt=64))
    assert status(s, "growth_fit") == "fail" and any("50" in f for f in s["flags"])


def test_cyclical_tests_neutral_and_pe_cap():
    s = ev(rec(pe_ttm=8, g_lt=25), "cyclical")
    assert status(s, "peg") == "neutral" and status(s, "lynch_ratio") == "neutral"
    assert s["row_label"] == "Fair"            # sonst Sehr günstig, auf fair gedeckelt


def test_turnaround_net_debt_fails():
    s = ev(rec(cash=0, total_debt=5e10), "turnaround")
    assert status(s, "net_cash") == "fail"


def test_growth_fallback_chain():
    s = ev(rec(g_lt=None, g_1y=12, g_hist=30))
    assert s["growth"] == 12 and "Ersatz" in s["growth_basis"]
    s = ev(rec(g_lt=None, g_1y=None, g_hist=30))
    assert s["growth"] == 30 and s["growth_basis"].startswith("historisch")


def test_missing_data_is_unknown_not_invented():
    s = ev(rec(pe_ttm=None, g_lt=None, g_1y=None, g_hist=None))
    assert status(s, "peg") == "unknown" and s["row_label"] == "Nicht bewertbar"


def test_currency_mismatch_skips_net_cash():
    s = ev(rec(fin_currency="TWD"))
    assert all(t["id"] != "net_cash" for t in s["tests"])


def test_negative_pe_no_peg():
    s = ev(rec(pe_ttm=-5))
    assert status(s, "peg") == "unknown"
