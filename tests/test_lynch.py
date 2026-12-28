import csv, datetime as dt, io, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import lynch, track
import fetch_data as fd

REF = dt.date(2026, 12, 20)


def rec(**kw):
    base = dict(price=100, mcap=1e11, currency="USD", fin_currency="USD", pe_ttm=20, pe_fwd=20, g_lt=20, div_yield=0.0,
                cash=1e10, total_debt=0, shares=1e9, de=10, inst_pct=40, share_change=-1, sales_growth=15, inventory_growth=10)
    base.update(kw)
    return base


def ev(r, override=None):
    return lynch.evaluate("X", {"name": "X", "category_override": override}, r, REF)


def status(res, tid):
    return next(t["status"] for t in res["tests"] if t["id"] == tid)


def ovr(lo, hi, asof="2026-12-20", point=None, **kw):
    return dict(ov_low=lo, ov_high=hi, ov_point=point, ov_asof=asof, ov_horizon="2J", **kw)


# ---- Grundlogik (Forward-KGV)
def test_peg_uses_forward_pe_and_fair_row():
    s = ev(rec(pe_ttm=40, pe_fwd=20, g_lt=20))     # Forward-PEG 1.0, Trailing-PEG 2.0
    assert s["category"] == "fast_grower" and s["pe_basis"] == "Forward"
    assert status(s, "peg") == "pass" and status(s, "lynch_ratio") == "neutral"
    assert s["row_label"] == "Fair" and abs(s["peg"] - 1.0) < 1e-9 and abs(s["peg_ttm"] - 2.0) < 1e-9


def test_trailing_pe_fallback_is_flagged():
    s = ev(rec(pe_fwd=None, pe_ttm=20, g_lt=20))
    assert s["pe_basis"].startswith("Trailing") and any("Trailing-KGV" in f for f in s["flags"])


def test_peg_over_two_fails_for_growth_cat():
    s = ev(rec(pe_fwd=45, g_lt=20))
    assert status(s, "peg") == "fail" and s["row_label"] == "Sehr teuer"


def test_fast_grower_above_50_fails_growth_fit():
    s = ev(rec(g_lt=64))
    assert status(s, "growth_fit") == "fail" and any("50" in f for f in s["flags"])


def test_turnaround_net_debt_fails():
    assert status(ev(rec(cash=0, total_debt=5e10), "turnaround"), "net_cash") == "fail"


def test_missing_data_is_unknown_not_invented():
    s = ev(rec(pe_ttm=None, pe_fwd=None, g_lt=None, g_1y=None, g_hist=None))
    assert status(s, "peg") == "unknown" and s["row_label"] == "Nicht bewertbar" and s["quality"] == "C"


def test_currency_mismatch_skips_net_cash():
    assert all(t["id"] != "net_cash" for t in ev(rec(fin_currency="TWD"))["tests"])


def test_negative_pe_no_peg():
    s = ev(rec(pe_ttm=-5, pe_fwd=-3))
    assert status(s, "peg") == "unknown"


def test_one_off_flag_when_ttm_pe_far_above_forward():
    assert any("Einmaleffekt" in f for f in ev(rec(pe_ttm=136, pe_fwd=15))["flags"])


# ---- Wachstumsquellen, Spanne, Frische
def test_growth_fallback_chain():
    s = ev(rec(g_lt=None, g_1y=12, g_hist=None))
    assert s["growth"] == 12 and "Ersatz" in s["growth_basis"] and s["quality"] == "C"
    s = ev(rec(g_lt=None, g_1y=None, g_hist=30))
    assert s["growth"] == 30 and s["growth_basis"].startswith("historisch")


def test_history_plus_next_year_for_small_caps():
    s = ev(rec(g_lt=None, g_1y=12, g_hist=30))
    assert s["growth"] == 21 and s["growth_low"] == 12 and s["growth_high"] == 30 and "Historie" in s["growth_basis"]
    assert any("Kein Mehrjahres-Analystenkonsens" in f for f in s["flags"])
    assert s["quality"] in ("B", "C")


def test_fmp_and_fresh_file_are_averaged_range_covers_both():
    s = ev(rec(g_lt=None, g_fmp=20, **ovr(30, 40)))
    assert abs(s["growth"] - (20 + 35) / 2) < 1e-9
    assert s["growth_low"] == 20 and s["growth_high"] == 40


def test_stale_file_ignored_when_fmp_present_and_single_source_gets_assumed_range():
    s = ev(rec(g_lt=None, g_fmp=20, **ovr(5, 5, asof="2026-07-31")))
    assert s["growth"] == 20 and "ignoriert" in s["growth_basis"]
    assert abs(s["growth_low"] - 16) < 1e-9 and abs(s["growth_high"] - 24) < 1e-9
    assert any("Einzelquelle" in f for f in s["flags"])


def test_stale_file_alone_is_used_with_flag():
    s = ev(rec(g_lt=None, **ovr(12, 12, asof="2026-07-31")))
    assert s["growth"] == 12 and any("veraltet" in f for f in s["flags"])


def test_single_source_is_never_marked_stable_by_accident():
    s = ev(rec(g_lt=None, pe_fwd=20, g_fmp=20, **ovr(5, 5, asof="2026-07-31")))   # PEG 1,0 ±20 %: 0,83 bis 1,25
    assert s["row_lo"] < s["row_hi"] and s["stable"] is False


def test_explicit_point_wins_over_midpoint():
    s = ev(rec(g_lt=None, **ovr(-19.9, 19.0, point=15.3)))
    assert s["growth"] == 15.3


def test_verdict_stable_vs_unsure():
    stable = ev(rec(g_lt=None, pe_fwd=10, **ovr(19, 21)))            # PEG 0,48-0,53 -> Sehr günstig/Günstig?
    wide = ev(rec(g_lt=None, pe_fwd=20, **ovr(10, 30)))               # PEG 0,67 bis 2,0
    assert wide["stable"] is False and wide["row_lo"] < wide["row_hi"] and "bis" in wide["range_label"]
    assert stable["row_hi"] - stable["row_lo"] <= 1


def test_category_unsure_flag_when_range_spans_categories():
    s = ev(rec(g_lt=None, **ovr(0.7, 8.3)))
    assert any("Kategorie unsicher" in f for f in s["flags"])


def test_quality_grades():
    a = ev(rec(g_lt=None, g_fmp=20, analysts=30, **ovr(19, 22)))
    assert a["quality"] == "A"
    c = ev(rec(g_lt=None, g_fmp=None, analysts=None, **ovr(5, 25, asof="2026-01-01")))
    assert c["quality"] in ("B", "C") and c["quality"] != "A"


# ---- Zykliker, Holding
def hist(*eps):
    return [{"fy_end": f"20{20 + i}-12-31", "eps": e} for i, e in enumerate(reversed(eps))][::-1]


def test_cyclical_uses_normalized_pe_not_peg():
    r = rec(pe_ttm=8, pe_fwd=8, price=100, eps_history=hist(12, 8, 5, 4, 3), eps_fwd=10, g_lt=25)
    s = ev(r, "cyclical")
    assert status(s, "peg") == "neutral" and "norm. KGV" in s["metric"]
    assert status(s, "pe_norm") in ("pass", "neutral", "fail")


def test_cyclical_peak_risk_caps_row():
    r = rec(pe_ttm=30, pe_fwd=30, price=100, eps_history=hist(20, 5, 5, 5, 5), eps_fwd=20)   # norm. KGV ~ 100/11 ≈ 9 -> sehr günstig, aber Peak
    s = ev(r, "cyclical")
    assert s["row"] >= 2 and any("Peak" in f for f in s["flags"])


def test_cyclical_shows_range_between_normalized_and_peg_view():
    r = rec(pe_ttm=40, pe_fwd=20, price=100, eps_history=hist(2.5, 2.2, 2.0, 1.8, 1.5), eps_fwd=5, g_lt=20)   # norm. KGV hoch, PEG 1,0 = fair
    s = ev(r, "cyclical")
    assert s["row_lo"] < s["row_hi"] and not s["stable"] and any("PEG-Sicht" in f for f in s["flags"])


def test_cyclical_currency_mismatch_uses_ratio_approximation():
    r = rec(currency="USD", fin_currency="EUR", pe_ttm=20, eps_history=hist(10, 8, 6, 5, 4))
    s = ev(r, "cyclical")
    assert "norm. KGV" in s["metric"] and any("Näherung" in f for f in s["flags"])


def test_not_rated_holding_shows_pb():
    s = ev(rec(not_rated=True, pb=1.6), "asset_play")
    assert s["row_label"] == "Nicht bewertbar" and "P/B 1.60" in s["metric"]


# ---- Neue Tests: Peers, Insider, Kunden
def test_peer_test_needs_four_and_compares_median():
    s = ev(rec(pe_fwd=15, peer_pe=20, peer_n=6))
    assert status(s, "pe_peer") == "pass"
    assert all(t["id"] != "pe_peer" for t in ev(rec(peer_pe=20, peer_n=3))["tests"])
    assert status(ev(rec(pe_fwd=30, peer_pe=20, peer_n=6)), "pe_peer") == "fail"


def test_insiders_never_fail():
    assert status(ev(rec(insider_buys=0, insider_sells=9)), "insiders") == "neutral"
    assert status(ev(rec(insider_buys=2, insider_sells=1)), "insiders") == "pass"
    assert all(t["id"] != "insiders" for t in ev(rec())["tests"])


def test_customer_concentration():
    assert status(ev(rec(customer_conc=30)), "customers") == "fail"
    assert status(ev(rec(customer_conc=5)), "customers") == "pass"


def test_insider_counts_parses_yfinance_frame():
    import pandas as pd
    df = pd.DataFrame({"Start Date": ["2026-12-01", "2026-11-01", "2026-01-01"], "Transaction": ["Purchase at price", "Sale at price", "Purchase at price"]})
    assert fd.insider_counts(df, today="2026-12-20") == (1, 1)
    assert fd.insider_counts(pd.DataFrame({"x": [1]})) == (None, None)
    # Text steht nur in „Text“, „Transaction“ leer (so lieferte yfinance es live nicht erkennbar)
    df2 = pd.DataFrame({"Start Date": ["2026-12-01", "2026-12-02"], "Transaction": ["", ""], "Text": ["Sale at price 100", "Stock Gift at price 0"]})
    assert fd.insider_counts(df2, today="2026-12-20") == (0, 1)
    # keine erkennbare Transaktion im Zeitraum -> unbekannt statt 0 / 0
    assert fd.insider_counts(df, today="2027-12-20") == (None, None)


# ---- Gesamtlauf: Merge, Warnungen, Historie, Tracking
def raw_one(**kw):
    return {"as_of": "2026-12-20", "stocks": {"X": rec(sector="Tech", **kw)}, "errors": {}}


def test_build_merges_override_and_warns_on_conflict():
    ov = {"X": {"ticker": "X", "g_low": "10", "g_high": "12", "as_of": "2026-12-15", "horizon": "2J", "analysts": "20", "not_rated": "", "customer_conc_pct": "", "note": "n"}}
    res = lynch.build(raw_one(g_fmp=40, g_lt=None), [{"ticker": "X", "name": "X", "category_override": ""}], ov, REF)
    assert res["stocks"][0]["growth_low"] == 10 and any("widersprechen" in w for w in res["warnings"])


def test_build_warns_on_stale_without_fmp():
    ov = {"X": {"ticker": "X", "g_low": "10", "g_high": "10", "as_of": "2026-07-31", "horizon": "3J"}}
    res = lynch.build(raw_one(g_lt=None), [{"ticker": "X", "name": "X", "category_override": ""}], ov, REF)
    assert any("veraltet" in w for w in res["warnings"])


def test_no_warning_noise_for_stale_file_when_fmp_ok():
    ov = {"X": {"ticker": "X", "g_low": "10", "g_high": "10", "as_of": "2026-07-31", "horizon": "3J"}}
    sec = {"X": {"years": [{"end": f"{y}-12-31", "ni": 1, "ni_chg": 5.0, "rev_chg": 5.0} for y in range(2020, 2026)]}}
    res = lynch.build(raw_one(g_fmp=11, g_lt=None), [{"ticker": "X", "name": "X", "category_override": ""}], ov, REF, sec)
    assert res["warnings"] == []


def test_sector_median_needs_four_members():
    stocks = {t: rec(sector="Tech", pe_fwd=v) for t, v in zip("ABCD", (10, 20, 30, 40))}
    stocks["E"] = rec(sector="Rare", pe_fwd=5)
    med = lynch.sector_medians(stocks, [{"ticker": t} for t in stocks])
    assert med == {"Tech": (25, 4)}


def test_history_replaces_same_day_and_track_computes_returns(tmp_path):
    p = tmp_path / "h.csv"
    def snap(date, price):
        return {"as_of": date, "stocks": [{"ticker": "A", "category": "stalwart", "row_label": "Günstig", "stable": True, "peg": 0.8, "growth": 10.0, "quality": "A", "price": price}]}
    lynch.write_history(snap("2026-12-20", 100.0), p)
    lynch.write_history(snap("2026-12-20", 101.0), p)
    lynch.write_history(snap("2027-04-01", 120.0), p)
    rows = list(csv.DictReader(open(p, encoding="utf-8")))
    assert len(rows) == 2 and rows[0]["price"] == "101.0"
    res = track.evaluate(rows, min_days=90)
    g = next(r for r in res if r["gruppe"] == "Bewertung")
    assert g["wert"] == "Günstig (stabil)" and abs(g["mittel_pct"] - (120 / 101 - 1) * 100) < 0.01 and g["n_klein"] is True


# ---- FMP
class R(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


def test_fmp_growth_is_two_year_forward_cagr(monkeypatch):
    y = dt.date.today().year
    body = [{"date": f"{y + i}-12-31", "epsAvg": 10 * 1.2 ** i} for i in range(-1, 5)] + [{"date": "2019-12-31", "epsAvg": 1}]
    monkeypatch.setattr(fd.urllib.request, "urlopen", lambda *a, **k: R(json.dumps(body).encode()))
    g, st = fd.fmp_growth("X", "SECRETKEY")
    assert abs(g - 20.0) < 0.01 and st.startswith("ok") and "2J" in st and "SECRETKEY" not in st


def test_fmp_error_never_leaks_key(monkeypatch):
    body = {"Error Message": "Invalid apikey=SECRETKEY restricted"}
    monkeypatch.setattr(fd.urllib.request, "urlopen", lambda *a, **k: R(json.dumps(body).encode()))
    g, st = fd.fmp_growth("X", "SECRETKEY")
    assert g is None and "SECRETKEY" not in st


# ---- EPS-Konsistenz, Historie stützt Prognose, Abdeckung, Qualität der Erweiterung
def eh(*eps_old_to_new):
    return [{"fy_end": f"20{22 + i}-12-31", "eps": e} for i, e in reversed(list(enumerate(eps_old_to_new)))]


def test_eps_track_statuses():
    assert lynch.eps_track({"eps_history": eh(1, 1.2, 1.5, 2)})["status"] == "pass"
    assert lynch.eps_track({"eps_history": eh(1, 1.2, 1.1, 2)})["status"] == "neutral"
    assert lynch.eps_track({"eps_history": eh(1, 1.2, 1.1, 1.0)})["status"] == "fail"
    assert lynch.eps_track({"eps_history": eh(-0.5, 1.0, 1.5, 2)})["status"] == "fail"
    assert lynch.eps_track({"eps_history": eh(1, 2)}) is None
    assert lynch.eps_track({"eps_history": eh(1.00, 0.98, 1.2, 1.5)})["status"] == "pass"      # -2 % liegt unter der Toleranz


def test_consistency_and_history_support_tests():
    s = ev(rec(eps_history=eh(1, 1.2, 1.1, 1.0), g_hist=2.0, g_lt=30))
    assert status(s, "eps_consistency") == "fail" and status(s, "hist_support") == "fail"
    s = ev(rec(eps_history=eh(1, 1.2, 1.5, 2.0), g_hist=26.0, g_lt=30))
    assert status(s, "eps_consistency") == "pass" and status(s, "hist_support") == "pass"
    s = ev(rec(eps_history=eh(1, 1.2, 1.1, 1.0), g_hist=2.0, g_lt=30), "cyclical")
    assert status(s, "eps_consistency") == "neutral" and status(s, "hist_support") == "neutral"      # nur Wachstumskategorien zählen
    assert all(t["id"] not in ("eps_consistency", "hist_support") for t in ev(rec(g_hist=None))["tests"] if t["id"] == "hist_support")


def test_coverage_thresholds_and_neglected_flag():
    assert status(ev(rec(analysts=6)), "coverage") == "pass"
    assert status(ev(rec(analysts=15)), "coverage") == "neutral"
    assert status(ev(rec(analysts=45)), "coverage") == "fail"
    assert ev(rec(analysts=6, inst_pct=40))["neglected"] is True
    assert ev(rec(analysts=6, inst_pct=80))["neglected"] is False
    assert ev(rec(analysts=None, inst_pct=40))["neglected"] is False


def test_small_cap_quality_is_capped_at_b_and_needs_substance():
    good = ev(rec(g_lt=None, g_1y=14, g_hist=18, analysts=5, eps_history=eh(1, 1.2, 1.5, 2.0)))
    assert good["quality"] == "B"
    thin = ev(rec(g_lt=None, g_1y=-5, g_hist=30, analysts=1, eps_history=eh(1, 2, 1.0, 3.0)))
    assert thin["quality"] == "C"


def test_tier_is_passed_through():
    s = lynch.evaluate("X", {"name": "X", "category_override": "", "tier": "ext"}, rec(), REF)
    assert s["tier"] == "ext" and ev(rec())["tier"] == "core"


# ---- Playbook-Erweiterung: Bruttomarge, Lager, Schulden, Wachstumswarnung, Kennzahlen
def test_gm_change_and_gross_margin_test():
    assert lynch.gm_change({"gm_hist": [60.0, 62.0, 61.0]}) == -2.0
    assert lynch.gm_change({"gm_hist": [60.0]}) is None and lynch.gm_change({"gm_hist": [None, 5.0]}) is None
    assert status(ev(rec(g_lt=25, gm_hist=[70.0, 70.5])), "gross_margin") == "pass"
    assert status(ev(rec(g_lt=25, gm_hist=[66.0, 70.0])), "gross_margin") == "fail"
    assert status(ev(rec(g_lt=25, gm_hist=[68.0, 70.0])), "gross_margin") == "neutral"
    assert not any(t["id"] == "gross_margin" for t in ev(rec(g_lt=10, gm_hist=[60.0, 70.0]))["tests"])   # nur Fast Grower


def test_inventory_red_and_debt_relapse():
    assert lynch.inventory_red({"inventory_growth": 30, "sales_growth": 10}) is True
    assert lynch.inventory_red({"inventory_growth": 12, "sales_growth": 10}) is False
    assert lynch.inventory_red({"inventory_growth": 12, "sales_growth": -5}) is True
    assert lynch.inventory_red({"inventory_growth": None, "sales_growth": 5}) is None
    assert lynch.debt_relapse({"debt_q": [110, 100, 105, 120]}) is True      # neu > Vorquartal, davor zwei Rückgänge (älter -> neu)
    assert lynch.debt_relapse({"debt_q": [100, 100, 105, 120]}) is False
    assert lynch.debt_relapse({"debt_q": [100, 105]}) is None


def test_growth_warning_above_25_only_for_fast_growers():
    r = ev(rec(g_lt=30))
    assert r["g_warn"] and any("25 %" in f for f in r["flags"])
    assert not ev(rec(g_lt=22))["g_warn"] and not ev(rec(g_lt=12))["g_warn"]


def test_cyclical_flags_expected_earnings_decline_and_outputs_metrics():
    r = ev(rec(g_lt=10, eps_ttm=10.0, eps_fwd=8.0, pe_ttm=20, pe_5y_avg=15, peer_pe=18, peer_n=5, pe_fwd=19), override="cyclical")
    assert abs(r["eps_outlook_pct"] + 20) < 1e-9 and any("Gewinnrückgang" in f for f in r["flags"])
    assert abs(r["pe_hist_ratio"] - 20 / 15) < 1e-9 and abs(r["pe_peer_ratio"] - 19 / 18) < 1e-9


def test_ws_saturation_and_perf_fields_pass_through():
    r = ev(rec(analysts=30, inst_pct=70, perf_3m=5.0, perf_3y=80.0, insider_buys=2))
    assert r["ws_saturated"] and r["perf_3m"] == 5.0 and r["insider_buys"] == 2
    assert not ev(rec(analysts=5, inst_pct=40))["ws_saturated"]


def test_fetch_helpers_gross_margin_debt_and_perf():
    import pandas as pd
    inc = pd.DataFrame({"2025": [60.0, 100.0], "2024": [50.0, 100.0]}, index=["Gross Profit", "Total Revenue"])
    assert fd.gross_margins(inc) == [60.0, 50.0]
    assert fd.gross_margins(None) == []
    qb = pd.DataFrame({"q1": [10.0], "q2": [12.0], "q3": [None]}, index=["Total Debt"])
    assert fd.quarterly_debt(qb) == [10.0, 12.0]
    assert abs(fd.price_perf([100.0, 105.0, 110.0, 120.0], 3) - 20.0) < 1e-9
    assert fd.price_perf([100.0, 105.0], 3) is None


# ---- Lynch-Chart (Kurs gegen 15 × EPS)
def test_monthly_closes_keeps_order_and_drops_gaps():
    import pandas as pd
    hp = pd.Series([10.0, float("nan"), 12.345, 0.0], index=pd.to_datetime(["2024-01-01", "2024-02-01", "2024-03-01", "2024-04-01"]))
    assert fd.monthly_closes(hp) == [{"m": "2024-01", "c": 10.0}, {"m": "2024-03", "c": 12.35}]


def test_chart_data_sorts_eps_ascending_and_passes_prices():
    r = rec(eps_history=[{"fy_end": "2025-09-30", "eps": 3.0}, {"fy_end": "2023-09-30", "eps": 1.0}, {"fy_end": "2024-09-30", "eps": None}],
            price_history=[{"m": "2024-01", "c": 50.0}, {"m": "2024-02", "c": 52.5}])
    c = ev(r)["chart"]
    assert c["eps"] == [{"m": "2023-09", "eps": 1.0}, {"m": "2025-09", "eps": 3.0}]
    assert c["px"] == [{"m": "2024-01", "c": 50.0}, {"m": "2024-02", "c": 52.5}]
    assert c["eps_ccy_mismatch"] is None


def test_chart_data_drops_earnings_line_on_currency_mismatch():
    r = rec(currency="USD", fin_currency="EUR", eps_history=[{"fy_end": "2025-12-31", "eps": 20.0}], price_history=[{"m": "2025-12", "c": 700.0}])
    c = ev(r)["chart"]
    assert c["eps"] == [] and c["eps_ccy_mismatch"] == "EUR" and len(c["px"]) == 1


def test_chart_data_without_history_is_empty_not_invented():
    c = ev(rec())["chart"]
    assert c == {"px": [], "eps": [], "eps_ccy_mismatch": None}
