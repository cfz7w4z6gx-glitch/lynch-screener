import datetime as dt, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import lynch, sec_history as sh

REF = dt.date(2026, 12, 20)


def facts(ni, rev, tax="us-gaap", ni_tag="NetIncomeLoss", rev_tag="Revenues", form="10-K", unit="USD"):
    def series(d):
        return {"units": {unit: [{"start": f"{y - 1}-02-01", "end": f"{y}-01-31", "val": v, "form": form, "filed": f"{y}-03-01"} for y, v in d.items()]}}
    return {"facts": {tax: {ni_tag: series(ni), rev_tag: series(rev)}}}


# Jahreswerte in Mio. USD laut Geschäftsberichten (über macrotrends abgeglichen)
NVDA = facts({2017: 1666, 2018: 3047, 2019: 4141, 2020: 2796, 2021: 4332, 2022: 9752, 2023: 4368, 2024: 29760, 2025: 72880},
             {2017: 6910, 2018: 9714, 2019: 11716, 2020: 10918, 2021: 16675, 2022: 26914, 2023: 26974, 2024: 60922, 2025: 130497})
AVGO = facts({2017: 1692, 2018: 12259, 2019: 2695, 2020: 2663, 2021: 6437, 2022: 11223, 2023: 14082, 2024: 5895},
             {2017: 17636, 2018: 20848, 2019: 22597, 2020: 23888, 2021: 27450, 2022: 33203, 2023: 35819, 2024: 51574})
AMD = facts({2018: 337, 2019: 341, 2020: 2490, 2021: 3162, 2022: 1320, 2023: 854, 2024: 1641},
            {2018: 6475, 2019: 6731, 2020: 9763, 2021: 16434, 2022: 23601, 2023: 22680, 2024: 25785})


def rec(f, **kw):
    r = dict(price=100, currency="USD", fin_currency="USD", sector="Technology", pe_ttm=20, pe_fwd=10, g_lt=30, sec_years=sh.parse_facts(f) if f else None)
    r.update(kw)
    return r


def ev(r, override=None):
    return lynch.evaluate("X", {"name": "X", "category_override": override}, r, REF)


def test_nvidia_two_slumps_is_cyclical():
    s = ev(rec(NVDA))
    assert s["category"] == "cyclical" and s["growth_category"] == "fast_grower" and s["category_source"] == "Gewinnhistorie"
    assert s["slumps"] == ["2020-01-31", "2023-01-31"]
    assert any("Als Zykliker erkannt" in f for f in s["flags"])


def test_broadcom_takeover_effects_do_not_count():
    s = ev(rec(AVGO))                                  # Gewinn -78 % (2019) und -58 % (2024), aber Umsatz +8 % und +44 %
    assert s["category"] == "fast_grower" and s["slumps"] == []


def test_amd_single_slump_only_warns():
    s = ev(rec(AMD))                                   # 2022: Umsatz +44 % (Xilinx) zählt nicht, 2023 zählt
    assert s["category"] == "fast_grower" and s["slumps"] == ["2023-01-31"]
    assert any("Zyklik prüfen" in f for f in s["flags"])


def test_manual_override_and_financials_stay():
    assert ev(rec(NVDA), "stalwart")["category"] == "stalwart"
    s = ev(rec(NVDA, sector="Financial Services"))
    assert s["category"] == "fast_grower" and s["slumps"] is None


def test_without_sec_data_nothing_changes():
    s = ev(rec(None))
    assert s["category"] == "fast_grower" and s["slumps"] is None and s["slump_years"] == 0


def test_only_last_ten_years_count():
    old = facts({2010: 100, 2011: 50, 2012: 100, 2013: 50, **{y: 100 + y - 2013 for y in range(2014, 2026)}}, {y: 1000 for y in range(2010, 2026)})
    assert ev(rec(old))["slumps"] == []


def test_parse_ignores_quarters_and_uses_latest_filing():
    f = facts({2023: 100, 2024: 120}, {2023: 500, 2024: 600})
    u = f["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"]
    u.append({"start": "2023-11-01", "end": "2024-01-31", "val": 30, "form": "10-K", "filed": "2025-03-01"})       # Quartal
    u.append({"start": "2023-02-01", "end": "2024-01-31", "val": 110, "form": "10-K/A", "filed": "2024-09-01"})   # Korrektur
    assert sh.parse_facts(f)[-1] == {"end": "2024-01-31", "ni": 110.0, "ni_chg": 10.0, "rev_chg": 20.0}


def test_parse_ifrs_and_loss_year():
    y = sh.parse_facts(facts({2022: 100, 2023: -20, 2024: 50}, {2022: 500, 2023: 400, 2024: 500}, "ifrs-full", "ProfitLoss", "Revenue", "20-F", "EUR"))
    assert [x["ni_chg"] for x in y] == [None, -120.0, None]
    assert sh.parse_facts({"facts": {}}) == []


def test_update_keeps_old_data_on_error():
    uni = [{"ticker": "A", "yahoo": "A"}, {"ticker": "B", "yahoo": "BRK-B"}, {"ticker": "C", "yahoo": "C.DE"}, {"ticker": "D", "yahoo": "D"}]
    cache = {"A": {"fetched": "2026-01-01", "years": [1]}, "D": {"fetched": "2026-12-19", "years": [2]}}
    calls = []

    def fetch(url):
        calls.append(url)
        if "company_tickers" in url:
            return {"0": {"ticker": "A", "cik_str": 1}, "1": {"ticker": "BRK-B", "cik_str": 2}, "2": {"ticker": "D", "cik_str": 3}}
        if "0000000001" in url:
            raise OSError("weg")
        return NVDA
    out, st = sh.update(uni, cache, fetch, REF, pause=0)
    assert out["A"]["years"] == [1] and st["A"].startswith("Fehler")
    assert len(out["B"]["years"]) == 9 and st["C"] == "nicht bei der SEC gelistet"
    assert "D" not in st and len(calls) == 3

    def down(url):
        raise OSError("weg")
    out, st = sh.update(uni, dict(cache), down, REF, pause=0)
    assert out["A"]["years"] == [1] and "*" in st


def test_dashboard_names_unchecked_titles():
    w = lynch.cycle_gap([dict(ev(rec(None)), ticker="AAA"), dict(ev(rec(NVDA)), ticker="BBB"), dict(ev(rec(None, sector="Financial Services")), ticker="CCC")])
    hit = [x for x in w if "Zyklik nicht geprüft" in x]
    assert len(hit) == 1 and "AAA" in hit[0] and "BBB" not in hit[0] and "CCC" not in hit[0]


def test_no_contact_skips_and_keeps_file(monkeypatch, capsys):
    monkeypatch.setattr(sh, "CONTACT", "")
    monkeypatch.setattr(sh, "get_json", lambda u: 1 / 0)
    sh.main()
    assert "nicht gesetzt" in capsys.readouterr().out


def test_defensive_sector_is_exempt_and_loss_is_named():
    assert ev(rec(NVDA, sector="Healthcare"))["category"] == "fast_grower"
    f = facts({2020: 100, 2021: -50, 2022: 100, 2023: 40, 2024: 60}, {2020: 500, 2021: 400, 2022: 500, 2023: 450, 2024: 460})
    s = ev(rec(f))
    assert s["category"] == "cyclical" and any("2021-01: Verlust, Umsatz -20 %" in x for x in s["flags"])
