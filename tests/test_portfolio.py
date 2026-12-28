import sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import portfolio as P

CFG = dict(P.PARAMS)
FREE = dict(CFG, category_cap_pct={}, category_soft_cap_pct={})      # ohne Kategorielimits (Tests zu Sizing/Sektor)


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
    res = P.propose(FREE, S, [])
    buys = [p for p in res["proposals"] if p["action"] == "BUY"]
    assert len(buys) == 5 and abs(res["target_weight_pct"] - 100 / 12) < 1e-9
    assert sum(p["value"] for p in buys) < 0.5 * CFG["start_cash"]          # mehr als die Hälfte Cash


def test_sizing_shrinks_below_8pct_with_many_candidates_and_caps_at_max_positions():
    S = stocks(*[st(f"S{i}", sector=f"Sec{i}") for i in range(30)])
    res = P.propose(FREE, S, [])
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
    (dict(row=4, row_label="Sehr teuer", row_lo=4, row_hi=4), "S1"),
    (dict(category="cyclical", category_label="Cyclical", row=3, row_label="Teuer", row_lo=3, row_hi=4), "S1"),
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


# ---- Playbook-Regeln v2
def story(status, ticker="AAA", date="2026-12-15", note="x"):
    return [{"date": date, "ticker": ticker, "status": status, "note": note}]


def props(S, held=None, stories=None, cfg=CFG, as_of="2026-12-20"):
    return P.propose(cfg, S, held or [], stories, as_of)["proposals"]


def acts(pr):
    return [(p["action"], p["rule"]) for p in pr]


def test_slow_grower_and_asset_play_not_buyable_by_default():
    for cat, lab in (("slow_grower", "Slow Grower"), ("asset_play", "Asset Play")):
        good, why = P.eligible(CFG, st(category=cat, category_label=lab))
        assert not good and "nicht kaufbar" in why


def test_fast_grower_hard_cap_40pct_and_cash_stays():
    S = stocks(*[st(f"S{i}", sector=f"Sec{i}") for i in range(8)])
    buys = [p for p in props(S) if p["action"] == "BUY"]
    assert len(buys) == 4                                   # 4 × 8,33 % = 33,3 %, der fünfte wären 41,7 % > 40 %


def test_cash_target_second_round_fills_with_soft_caps_for_stalwarts_only():
    fast = [st(f"F{i}", sector=f"SecF{i}") for i in range(4)]
    stal = [st(f"T{i}", sector=f"SecT{i}", category="stalwart", category_label="Stalwart") for i in range(6)]
    buys = [p for p in props(stocks(*fast, *stal)) if p["action"] == "BUY"]
    n_stal = sum(p["category"] == "stalwart" for p in buys)
    assert n_stal == 3                                       # weiche Grenze 30 % = 3 × 8,33 % (hart wären 2)
    assert sum(p["category"] == "fast_grower" for p in buys) == 4
    only_hard = [p for p in props(stocks(*fast, *stal), cfg=dict(CFG, cash_target_pct=100.0)) if p["action"] == "BUY"]
    assert sum(p["category"] == "stalwart" for p in only_hard) == 2


@pytest.mark.parametrize("kw,rule", [
    (dict(peg=1.1), "S7"),
    (dict(pe_hist_ratio=1.4, pe_peer_ratio=None), "S7"),
])
def test_stalwart_sells_when_pe_above_growth_or_normal(kw, rule):
    held = [trade("2026-12-01", "AAA", "BUY", 10, 100.0, category="stalwart")]
    S = stocks(st("AAA", category="stalwart", category_label="Stalwart", row=1, **kw))
    assert acts([p for p in props(S, held) if p["action"] == "SELL"]) == [("SELL", rule)]


def test_stalwart_hold_when_pe_high_but_cheaper_than_peers():
    held = [trade("2026-12-01", "AAA", "BUY", 10, 100.0, category="stalwart")]
    S = stocks(st("AAA", category="stalwart", category_label="Stalwart", pe_hist_ratio=1.4, pe_peer_ratio=0.9))
    assert not [p for p in props(S, held) if p["action"] == "SELL"]


def test_stalwart_gain_rule_at_50pct_but_not_for_fast_growers():
    held = [trade("2026-12-01", "AAA", "BUY", 10, 100.0, category="stalwart")]
    S = stocks(st("AAA", category="stalwart", category_label="Stalwart", price=151.0))
    assert acts([p for p in props(S, held) if p["action"] == "SELL"]) == [("SELL", "S8")]
    S2 = stocks(st("AAA", category="stalwart", category_label="Stalwart", price=140.0))
    assert not [p for p in props(S2, held) if p["action"] == "SELL"]
    held_f = [trade("2026-12-01", "AAA", "BUY", 10, 100.0)]
    assert not [p for p in props(stocks(st("AAA", price=300.0)), held_f) if p["action"] == "SELL"]       # Fast Grower: Gewinner laufen lassen


def test_fast_grower_sells_only_at_peg_over_2_not_at_expensive():
    held = [trade("2026-12-01", "AAA", "BUY", 10, 100.0)]
    assert not [p for p in props(stocks(st("AAA", row=3, row_label="Teuer", row_lo=3, row_hi=3)), held) if p["action"] == "SELL"]
    assert acts([p for p in props(stocks(st("AAA", row=4, row_label="Sehr teuer", row_lo=4, row_hi=4)), held) if p["action"] == "SELL"]) == [("SELL", "S1")]


def test_story_broken_sells_dubious_sells_after_plus_50_else_review():
    held = [trade("2026-12-01", "AAA", "BUY", 10, 100.0)]
    S = stocks(st("AAA"))
    assert acts([p for p in props(S, held, story("gebrochen")) if p["action"] == "SELL"]) == [("SELL", "S5")]
    S50 = stocks(st("AAA", price=160.0))
    assert acts([p for p in props(S50, held, story("dubios")) if p["action"] == "SELL"]) == [("SELL", "S6")]
    pr = props(S, held, story("dubios"))
    assert acts(pr) == [("REVIEW", "R4")]
    assert props(S, held, story("intakt")) == []


def test_old_story_counts_as_open():
    assert P.story_of(story("gebrochen", date="2026-01-01"), "AAA", "2026-12-20", 60)["status"] == "gebrochen"
    assert P.story_of(story("intakt", date="2026-01-01"), "AAA", "2026-12-20", 60)["status"] == "offen"
    assert P.story_of([], "AAA", "2026-12-20", 60) is None


def test_gross_margin_decline_gives_review_not_sale():
    held = [trade("2026-12-01", "AAA", "BUY", 10, 100.0)]
    assert acts(props(stocks(st("AAA", gm_change_pp=-4.0)), held)) == [("REVIEW", "R5")]


def test_cyclical_and_turnaround_sell_triggers():
    held = [trade("2026-12-01", "AAA", "BUY", 10, 100.0, category="cyclical")]
    cyc = st("AAA", category="cyclical", category_label="Cyclical", row=1, eps_outlook_pct=-12.0, inventory_red=True)
    assert acts([p for p in props(stocks(cyc), held) if p["action"] == "SELL"]) == [("SELL", "S9")]
    assert not [p for p in props(stocks(dict(cyc, inventory_red=False)), held) if p["action"] == "SELL"]
    heldt = [trade("2026-12-01", "AAA", "BUY", 10, 100.0, category="turnaround")]
    tn = st("AAA", category="turnaround", category_label="Turnaround", row=1)
    assert acts([p for p in props(stocks(dict(tn, inventory_red=True)), heldt) if p["action"] == "SELL"]) == [("SELL", "S10")]
    assert acts([p for p in props(stocks(dict(tn, debt_relapse=True)), heldt) if p["action"] == "SELL"]) == [("SELL", "S11")]
    assert acts(props(stocks(dict(tn, price=210.0)), heldt)) == [("REVIEW", "R6")]


def test_turnaround_needs_story_before_buy_and_is_sized_small():
    tn = st("TTT", category="turnaround", category_label="Turnaround", row=1, row_hi=1)
    pr = props(stocks(tn))
    assert acts(pr) == [("STORY", "B2")]
    pr = props(stocks(tn), stories=story("intakt", "TTT"))
    buy = [p for p in pr if p["action"] == "BUY"]
    assert len(buy) == 1 and buy[0]["value"] <= 0.05 * 30000 + 1e-6
    assert not [p for p in props(stocks(tn), stories=story("dubios", "TTT")) if p["action"] == "BUY"]


@pytest.mark.parametrize("kw", [dict(row=3, row_label="Teuer", row_hi=3), dict(row=5, row_label="Nicht bewertbar"), dict(quality="C"),
                                dict(inventory_red=True), dict(debt_relapse=True), dict(tests=[tst("debt_equity", "fail")]),
                                dict(currency="EUR")])
def test_turnaround_gates(kw):
    tn = st("TTT", **{**dict(category="turnaround", category_label="Turnaround", row=1, row_hi=1), **kw})
    assert not P.eligible_turnaround(CFG, tn)[0]
    assert P.eligible_turnaround(CFG, st("TTT", category="turnaround", category_label="Turnaround", row=1, row_hi=1))[0]


def test_add_after_drop_requires_intact_story_and_still_meeting_buy_criteria():
    held = [trade("2026-12-01", "AAA", "BUY", 10, 100.0)]
    S = stocks(st("AAA", price=80.0))                     # −20 %
    assert acts(props(S, held)) == [("STORY", "A0")]
    pr = props(S, held, story("intakt"))
    adds = [p for p in pr if p["action"] == "ADD"]
    assert len(adds) == 1 and adds[0]["shares"] == math_floor(0.10 * (30000 - 1000 + 800) - 800, 80.0)
    # nicht bei kleinem Rückgang, nicht wenn Kaufkriterien verfehlt (z. B. nur noch „Fair“)
    assert props(stocks(st("AAA", price=95.0)), held, story("intakt")) == []
    assert not [p for p in props(stocks(st("AAA", price=80.0, row=2, row_label="Fair", row_hi=2)), held, story("intakt")) if p["action"] == "ADD"]


def math_floor(target_value, price):
    import math
    return math.floor(target_value / price)


def test_apply_add_inherits_story_and_marks_note(tmp_path):
    held = [trade("2026-12-01", "AAA", "BUY", 10, 100.0)]
    held[0]["story_check"] = "intakt: Backlog"
    S = stocks(st("AAA", price=80.0))
    pr = P.propose(CFG, S, held, story("intakt"), "2026-12-20")["proposals"]
    new = P.apply_trades(CFG, S, held, pr, ["AAA"], "2026-12-20")
    assert new[-1]["action"] == "BUY" and new[-1]["story_check"] == "intakt: Backlog" and new[-1]["note"] == "Nachkauf"
    assert P.positions_from(new)["AAA"]["shares"] > 10


def test_rank_prefers_growth_below_25_at_equal_row():
    a, b = st("A", g_warn=True), st("B", g_warn=False)
    assert P.rank_key(b) < P.rank_key(a)
    assert P.rank_key(st("C", row=0, row_lo=0, row_hi=0, g_warn=True)) < P.rank_key(b)


def test_stories_roundtrip_and_validation(tmp_path):
    rows = P.add_story([], "AAA", "intakt", "ok", "2026-12-20")
    P.write_stories(rows, tmp_path)
    assert P.read_stories(tmp_path)[0]["status"] == "intakt"
    with pytest.raises(ValueError):
        P.add_story([], "AAA", "super", "x", "2026-12-20")


def test_repo_config_has_all_current_params():
    import json
    cfg = json.loads((Path(P.PDIR) / "config.json").read_text(encoding="utf-8"))
    assert set(P.PARAMS) <= set(cfg) and cfg["buy_categories"] == P.PARAMS["buy_categories"]


def test_only_broken_story_blocks_buys_dubious_is_review_only():
    S = stocks(st("AAA"))
    buys = lambda **kw: [p["ticker"] for p in props(S, **kw) if p["action"] == "BUY"]
    assert buys(stories=story("intakt")) == ["AAA"]
    assert buys(stories=story("dubios")) == ["AAA"]                                    # dubios sperrt nicht
    assert buys(stories=story("gebrochen")) == []
    assert buys(stories=story("gebrochen", date="2026-01-01")) == []                   # „gebrochen“ bleibt bestehen
    assert P.skipped_candidates(CFG, S, [], story("dubios"), "2026-12-20") == []                 # wird gekauft, also nicht „übersprungen“
    assert P.skipped_candidates(CFG, S, [], story("gebrochen"), "2026-12-20") == []


# ---- Orders: Ausführung zum Eröffnungskurs nach den Daten
D = __import__("datetime").date


def test_session_open_winter_and_summer():
    assert P.session_open_utc(D(2026, 12, 21)).isoformat() == "2026-12-21T14:30:00+00:00"
    assert P.session_open_utc(D(2026, 7, 1)).isoformat() == "2026-07-01T13:30:00+00:00"


@pytest.mark.parametrize("ts,expected", [
    ("2026-12-21T13:07:13+00:00", D(2026, 12, 21)),      # Daten vor der Eröffnung: Open desselben Tages
    ("2026-12-21T14:31:00+00:00", D(2026, 12, 22)),      # Daten nach der Eröffnung: Open des nächsten Handelstags
    ("2026-12-19T10:00:00+00:00", D(2026, 12, 21)),      # Samstag: nächster Handelstag Montag (nur Tage mit Kursbalken)
])
def test_fill_day(ts, expected):
    assert P.fill_day(ts, [D(2026, 12, 21), D(2026, 12, 22)]) == expected


def mk_order(ticker="AAA", shares=10, price=100.0, ts="2026-12-21T13:07:13+00:00", action="BUY"):
    return {"order_date": "2026-12-21", "data_ts": ts, "ticker": ticker, "action": action, "shares": shares, "decision_price": price, "reason": "r", "rule": "B1",
            "category": "fast_grower", "row_label": "Günstig", "peg": "", "growth": "", "story_check": "intakt: x", "note": "", "status": "pending", "fill_date": "", "fill_price": ""}


def test_fill_books_at_open_not_at_decision_price():
    t, o, m = P.fill_orders(CFG, [], [mk_order()], lambda k: {D(2026, 12, 21): 103.456})
    assert o[0]["status"] == "filled" and o[0]["fill_price"] == 103.46
    assert t[0]["price"] == 103.46 and t[0]["date"] == "2026-12-21" and "Eröffnungskurs" in t[0]["note"] and "+3.5" in t[0]["note"]


def test_fill_waits_when_session_has_no_bar_yet():
    t, o, m = P.fill_orders(CFG, [], [mk_order()], lambda k: {D(2026, 12, 18): 99.0})     # nur Vortag vorhanden: Open vor den Daten zählt nicht
    assert t == [] and o[0]["status"] == "pending"


def test_fill_cuts_shares_to_available_cash():
    t, o, m = P.fill_orders(dict(CFG, start_cash=1000.0), [], [mk_order(shares=10, price=95.0)], lambda k: {D(2026, 12, 21): 110.0})
    assert t[0]["shares"] == 9 and "gekürzt" in t[0]["note"]


def test_fill_sell_limited_to_holding_and_sells_before_buys_get_cash():
    held = [trade("2026-12-01", "BBB", "BUY", 5, 50.0)]
    cfg = dict(CFG, start_cash=300.0)                          # Cash 50: Kauf nur mit dem Verkaufserlös möglich
    orders = [mk_order("AAA", 3, 100.0), mk_order("BBB", 5, 50.0, action="SELL")]
    t, o, m = P.fill_orders(cfg, held, orders, lambda k: {D(2026, 12, 21): 100.0 if k == "AAA" else 60.0})
    assert [x["ticker"] for x in t[1:]] == ["BBB", "AAA"] and t[-1]["shares"] == 3


def test_create_orders_reserves_cash_so_nothing_is_ordered_twice():
    S = stocks(st("AAA"), st("BBB"))
    cfg = dict(FREE, start_cash=2000.0)
    res = P.propose(cfg, S, [], None, "2026-12-21")
    first = P.create_orders(cfg, S, [], [], res["proposals"], ["AAA"], "2026-12-21", "2026-12-21T13:07:13+00:00")
    assert first[0]["status"] == "pending" and first[0]["decision_price"] == 100.0
    eff = P.pending_as_trades(first)
    again = P.propose(cfg, S, eff, None, "2026-12-21")
    assert "AAA" not in [p["ticker"] for p in again["proposals"] if p["action"] == "BUY"]
    assert P.cash_from(cfg, eff) == 2000.0 - first[0]["shares"] * 100.0


# ---- Neu erkannte Zykliker: Prüfung statt Verkauf
def cyc_new(**kw):
    base = dict(category="cyclical", category_label="Cyclical", category_source="Gewinnhistorie", row=4, row_label="Sehr teuer", row_lo=1, row_hi=4,
                metric="norm. KGV 103.9", peg=0.66, flags=["Letzter Jahresgewinn 2.1× über Mehrjahresschnitt: Peak-Risiko"])
    return st("AAA", **dict(base, **kw))


def test_newly_cyclical_holding_is_reviewed_not_sold():
    for cat in ("fast_grower", "stalwart"):
        held = [trade("2026-12-01", "AAA", "BUY", 10, 100.0, category=cat)]
        assert acts(props(stocks(cyc_new()), held)) == [("REVIEW", "R7")]
        assert acts(props(stocks(cyc_new(row=5, row_label="Nicht bewertbar", row_lo=5, row_hi=5, metric="norm. KGV n.m.")), held)) == [("REVIEW", "R7")]
    assert acts(props(stocks(cyc_new(peg=None)), held)) == [("REVIEW", "R7")]


def test_newly_cyclical_keeps_other_sell_rules():
    held = [trade("2026-12-01", "AAA", "BUY", 10, 100.0)]
    sells = lambda s, **kw: [p["rule"] for p in props(stocks(s), held, **kw) if p["action"] == "SELL"]
    assert sells(cyc_new(peg=2.4)) == ["S1"]                                   # auch nach PEG zu teuer
    assert sells(cyc_new(fail=5)) == ["S2"]
    assert sells(cyc_new(), stories=story("gebrochen")) == ["S5"]
    assert sells(cyc_new(eps_outlook_pct=-12.0, inventory_red=True)) == ["S9"]


def test_manual_or_bought_cyclical_still_sells():
    held = [trade("2026-12-01", "AAA", "BUY", 10, 100.0)]
    assert [p["action"] for p in props(stocks(cyc_new(category_source="manuell")), held)][0] == "SELL"
    heldc = [trade("2026-12-01", "AAA", "BUY", 10, 100.0, category="cyclical")]
    assert [p["action"] for p in props(stocks(cyc_new()), heldc)][0] == "SELL"
