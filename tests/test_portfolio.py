import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import portfolio as P

CFG = dict(P.PARAMS)


def st(ticker="AAA", **kw):
    base = dict(ticker=ticker, name=ticker, category="fast_grower", category_label="Fast Grower", row=1, row_label="Günstig", row_lo=0, row_hi=1,
                range_label="Günstig", stable=True, metric="PEG 0.80", quality="B", **{"pass": 6}, fail=1, growth=25.0, growth_low=20.0, growth_high=30.0,
                peg=0.8, price=100.0, currency="USD", sector="Technology", flags=[])
    base.update(kw)
    return base


def stocks(*items):
    return {s["ticker"]: s for s in items}


def trade(date, ticker, action, shares, price, category="fast_grower"):
    return {"date": date, "ticker": ticker, "action": action, "shares": shares, "price": price, "reason": "", "rule": "", "category": category,
            "row_label": "", "peg": "", "growth": "", "story_check": "", "note": ""}


# ---- Kaufkriterien
@pytest.mark.parametrize("kw,fragment", [
    (dict(currency="EUR"), "Kurswährung"),
    (dict(price=None), "kein Kurs"),
    (dict(category="turnaround", category_label="Turnaround"), "nicht kaufbar"),
    (dict(row=2, row_label="Fair"), "Bewertung"),
    (dict(row_hi=3, range_label="Günstig bis Teuer"), "unsicher"),
    (dict(quality="C"), "Datenqualität"),
    (dict(fail=4), "Tests"),
    (dict(growth=60.0), "Wachstum"),
    (dict(category="cyclical", category_label="Cyclical", flags=["Letzter Jahresgewinn 2.1× über Mehrjahresschnitt: Peak-Risiko"]), "Peak"),
])
def test_eligibility_rejections(kw, fragment):
    good, why = P.eligible(CFG, st(**kw))
    assert not good and fragment in why


def test_eligible_baseline():
    assert P.eligible(CFG, st()) == (True, "")


# ---- Sizing, Sektorlimit, Cash
def test_sizing_is_100_over_12_and_leaves_cash_when_few_candidates():
    S = stocks(*[st(f"S{i}", sector=f"Sec{i}") for i in range(5)])
    res = P.propose(CFG, S, [])
    buys = [p for p in res["proposals"] if p["action"] == "BUY"]
    assert len(buys) == 5 and abs(res["target_weight_pct"] - 100 / 12) < 1e-9
    assert sum(p["value"] for p in buys) < 0.5 * CFG["start_cash"]          # mehr als die Hälfte Cash


def test_sizing_shrinks_below_8pct_with_many_candidates_and_caps_at_max_positions():
    S = stocks(*[st(f"S{i}", sector=f"Sec{i}") for i in range(30)])
    res = P.propose(CFG, S, [])
    assert len([p for p in res["proposals"] if p["action"] == "BUY"]) == CFG["max_positions"]
    assert abs(res["target_weight_pct"] - 5.0) < 1e-9


def test_sector_cap_blocks_fifth_tech_name():
    S = stocks(*[st(f"T{i}", sector="Technology", peg=0.5 + i / 100) for i in range(6)])
    res = P.propose(CFG, S, [])
    assert len([p for p in res["proposals"] if p["action"] == "BUY"]) == 4          # 4 × 8,33 % = 33,3 % ≤ 35 %
    assert len(P.skipped_candidates(CFG, S, [])) == 2


def test_rank_prefers_cheaper_stable_and_better_quality():
    a, b = st("A", row=1), st("B", row=0, row_lo=0, row_hi=0)
    assert P.rank_key(b) < P.rank_key(a)
    assert P.rank_key(st("C", stable=True)) < P.rank_key(st("D", stable=False))


def test_no_buy_without_whole_share():
    res = P.propose(CFG, stocks(st("BIG", price=5000.0)), [])
    assert not [p for p in res["proposals"] if p["action"] == "BUY"]


# ---- Verkaufsregeln
HELD = [trade("2026-12-01", "AAA", "BUY", 10, 100.0)]


@pytest.mark.parametrize("kw,rule", [
    (dict(row=4, row_label="Sehr teuer", row_lo=3, row_hi=4), "S1"),
    (dict(row=3, row_label="Teuer", row_lo=3, row_hi=4), "S1"),
    (dict(fail=5), "S2"),
    (dict(category="stalwart", category_label="Stalwart", row=2, row_label="Fair"), "S3"),
    (dict(category="cyclical", category_label="Cyclical", flags=["Peak-Risiko"]), "S4"),
])
def test_sell_rules(kw, rule):
    res = P.propose(CFG, stocks(st("AAA", **kw)), HELD)
    sells = [p for p in res["proposals"] if p["action"] == "SELL"]
    assert len(sells) == 1 and sells[0]["rule"] == rule and sells[0]["shares"] == 10


def test_hold_band_teuer_with_optimistic_growth_not_sold():
    res = P.propose(CFG, stocks(st("AAA", row=3, row_label="Teuer", row_lo=1, row_hi=4)), HELD)
    assert not [p for p in res["proposals"] if p["action"] == "SELL"]


def test_hold_when_fair_no_buy_of_held_name():
    res = P.propose(CFG, stocks(st("AAA", row=2, row_label="Fair", row_hi=2)), HELD)
    assert res["proposals"] == []


def test_missing_data_and_unrated_lead_to_review_not_sale():
    assert P.propose(CFG, {}, HELD)["proposals"][0]["action"] == "REVIEW"
    r = P.propose(CFG, stocks(st("AAA", row=5, row_label="Nicht bewertbar")), HELD)
    assert r["proposals"][0]["action"] == "REVIEW" and r["proposals"][0]["rule"] == "R2"


def test_quality_c_held_position_gets_review_flag():
    r = P.propose(CFG, stocks(st("AAA", quality="C")), HELD)
    assert [p["rule"] for p in r["proposals"]] == ["R3"]


def test_trim_back_to_max_position():
    t = [trade("2026-12-01", "AAA", "BUY", 100, 100.0)]           # 10.000 von 30.000 -> 100 %... mit Kurs 100 und NAV 30.000
    S = stocks(st("AAA", price=100.0, row=2, row_label="Fair", row_hi=2))
    # NAV = 20.000 Cash + 10.000 = 30.000 -> Gewicht 33 % > 12 %
    r = P.propose(CFG, S, t)
    trims = [p for p in r["proposals"] if p["action"] == "TRIM"]
    assert len(trims) == 1 and trims[0]["shares"] == 100 - 30        # 10 % von 30.000 = 3.000 = 30 Stück


# ---- Ledger
def test_positions_partial_sale_reduces_cost_proportionally():
    pos = P.positions_from([trade("d1", "A", "BUY", 10, 100.0), trade("d2", "A", "BUY", 10, 120.0), trade("d3", "A", "SELL", 10, 150.0)])
    assert pos["A"]["shares"] == 10 and abs(pos["A"]["avg_cost"] - 110.0) < 1e-9


def test_sell_without_holding_raises():
    with pytest.raises(ValueError):
        P.positions_from([trade("d1", "A", "SELL", 1, 100.0)])


def test_cash_and_apply_roundtrip(tmp_path):
    S = stocks(st("AAA"), st("BBB", sector="Health"))
    res = P.propose(CFG, S, [])
    new = P.apply_trades(CFG, S, [], res["proposals"], ["AAA"], "2026-12-20", note="Start", story="offen")
    assert len(new) == 1 and new[0]["action"] == "BUY" and new[0]["story_check"] == "offen"
    assert abs(P.cash_from(CFG, new) - (30000 - new[0]["shares"] * 100.0)) < 1e-9
    P.write_trades(new, tmp_path)
    assert P.read_trades(tmp_path)[0]["ticker"] == "AAA"
    with pytest.raises(ValueError):
        P.apply_trades(CFG, S, [], res["proposals"], ["ZZZ"], "2026-12-20")


def test_apply_refuses_without_cash():
    cfg = dict(CFG, start_cash=500.0)
    S = stocks(st("AAA"))
    prop = [{"action": "BUY", "ticker": "AAA", "shares": 10, "price": 100.0, "rule": "B1", "reason": "x"}]
    with pytest.raises(ValueError):
        P.apply_trades(cfg, S, [], prop, ["AAA"], "2026-12-20")


# ---- Marking
def test_mark_computes_nav_replaces_same_day_and_sets_benchmark_base():
    S = stocks(st("AAA", price=110.0))
    t = [trade("2026-12-01", "AAA", "BUY", 10, 100.0)]
    rows, r1 = P.mark(CFG, S, t, "2026-12-21", 600.0, [])
    assert abs(r1["nav"] - (30000 - 1000 + 1100)) < 1e-6 and r1["bench_idx"] == 100.0
    rows, r2 = P.mark(CFG, stocks(st("AAA", price=90.0)), t, "2026-12-22", 612.0, rows)
    assert r2["bench_idx"] == 102.0 and r2["drawdown_pct"] < 0
    rows, r3 = P.mark(CFG, stocks(st("AAA", price=120.0)), t, "2026-12-22", 612.0, rows)
    assert len(rows) == 2 and r3["drawdown_pct"] == 0.0


def test_mark_without_benchmark_leaves_index_empty():
    rows, r = P.mark(CFG, stocks(st("AAA")), [], "2026-12-20", None, [])
    assert r["bench_idx"] == "" and r["nav"] == 30000.0 and r["port_idx"] == 100.0


def test_build_output_summary_and_sectors():
    S = stocks(st("AAA", price=110.0), st("BBB", sector="Health"))
    t = [trade("2026-12-01", "AAA", "BUY", 10, 100.0)]
    rows, _ = P.mark(CFG, S, t, "2026-12-21", 600.0, [])
    out = P.build_output(CFG, S, t, rows, "2026-12-21")
    s = out["summary"]
    assert abs(s["return_pct"] - (30100 / 30000 - 1) * 100) < 1e-6 and s["n_positions"] == 1
    assert out["positions"][0]["pnl_pct"] > 9.9 and out["sectors"][0]["sector"] == "Technology"
    assert not s["drawdown_alarm"]


def test_set_story_updates_latest_buy_only():
    t = [trade("d1", "A", "BUY", 1, 10.0), trade("d2", "A", "BUY", 1, 11.0)]
    P.set_story(t, "A", "ok: Story")
    assert t[1]["story_check"] == "ok: Story" and t[0]["story_check"] == ""
    with pytest.raises(ValueError):
        P.set_story(t, "ZZZ", "x")


# ---- Erweiterung: Konsistenz und vernachlässigte Werte
def tst(tid, status):
    return {"id": tid, "status": status, "label": tid, "value": None, "rule": ""}


def test_eligibility_requires_consistent_eps_for_growth_categories():
    good, why = P.eligible(CFG, st(tests=[tst("eps_consistency", "fail")]))
    assert not good and "stetig" in why
    good, why = P.eligible(CFG, st(tests=[tst("hist_support", "fail")]))
    assert not good and "Historie" in why
    assert P.eligible(CFG, st(tests=[tst("eps_consistency", "neutral"), tst("hist_support", "pass")]))[0]
    # Zykliker sind ausgenommen, Schalter wirkt
    cyc = st(category="cyclical", category_label="Cyclical", tests=[tst("eps_consistency", "fail")])
    assert P.eligible(CFG, cyc)[0]
    assert P.eligible(dict(CFG, require_consistent_eps=False), st(tests=[tst("eps_consistency", "fail")]))[0]


def test_rank_prefers_neglected_at_equal_valuation():
    a, b = st("A", neglected=False), st("B", neglected=True)
    assert P.rank_key(b) < P.rank_key(a)
    cheaper = st("C", row=0, row_hi=0, neglected=False)
    assert P.rank_key(cheaper) < P.rank_key(b)           # Bewertung geht vor


def test_held_position_that_fails_new_buy_test_is_kept_not_sold():
    held = [trade("2026-12-01", "AAA", "BUY", 10, 100.0)]
    res = P.propose(CFG, stocks(st("AAA", tests=[tst("eps_consistency", "fail")])), held)
    assert res["proposals"] == []
