import csv, sys
from pathlib import Path
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import build_universe as bu
import universe as U


def write_csv(path, rows, cols):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def test_load_universe_merges_core_and_ext_and_dedupes(tmp_path):
    write_csv(tmp_path / "tickers.csv", [{"ticker": "AAA", "yahoo": "AAA", "name": "A", "category_override": "cyclical"}], ["ticker", "yahoo", "name", "category_override"])
    write_csv(tmp_path / "universe_ext.csv", [{"ticker": "AAA", "yahoo": "AAA", "name": "dup", "category_override": "", "tier": "ext"},
                                              {"ticker": "BBB", "yahoo": "BBB", "name": "B", "category_override": "", "tier": "ext"}], U.COLS)
    u = U.load_universe(tmp_path)
    assert [(r["ticker"], r["tier"]) for r in u] == [("AAA", "core"), ("BBB", "ext")] and u[0]["category_override"] == "cyclical"
    assert U.load_universe(tmp_path / "leer") == []


def q(sym, cap, **kw):
    d = {"symbol": sym, "shortName": sym + " Inc", "marketCap": cap, "quoteType": "EQUITY"}
    d.update(kw)
    return d


def test_select_filters_core_duplicates_and_odd_symbols():
    quotes = [q("AAA", 5e9), q("AAA", 5e9), q("CORE", 4e9), q("BRK-B", 3e9), q("BAD.L", 3e9), q("^X", 1e9), q("ETFX", 2e9, quoteType="ETF"), q("", 1e9)]
    rows = bu.select(quotes, ["CORE"])
    assert [r["ticker"] for r in rows] == ["AAA", "BRK.B"] and rows[1]["yahoo"] == "BRK-B" and all(r["tier"] == "ext" for r in rows)


def test_select_spreads_over_size_classes_when_too_many():
    quotes = [q(f"T{i:03d}", 1e10 - i * 1e7) for i in range(400)]
    rows = bu.select(quotes, [], dict(bu.PARAMS, max_names=100))
    assert len(rows) == 100
    caps = [next(x for x in quotes if x["symbol"] == r["yahoo"])["marketCap"] for r in rows]
    assert max(caps) > 9.9e9 and min(caps) < 6.1e9          # nicht nur die größten


def test_fetch_quotes_paginates_until_short_page():
    calls = []
    def fake(query, offset, size, sortField, sortAsc):
        calls.append(offset)
        n = 250 if offset < 500 else 10
        return {"quotes": [q(f"S{offset + i}", 1e9) for i in range(n)]}
    res = bu.fetch_quotes(dict(bu.PARAMS), screen=fake, query="x", sleep=0)
    assert calls == [0, 250, 500] and len(res) == 510


def test_build_query_is_valid_for_installed_yfinance():
    d = bu.build_query().to_dict()
    assert d["operator"] == "AND" and len(d["operands"]) == 8


def test_main_keeps_existing_file_on_failure_or_too_few(tmp_path, monkeypatch):
    out = tmp_path / "universe_ext.csv"
    write_csv(out, [{"ticker": "OLD", "yahoo": "OLD", "name": "Old", "category_override": "", "tier": "ext"}], U.COLS)
    monkeypatch.setattr(bu, "OUT", out)
    monkeypatch.setattr(bu, "ROOT", tmp_path)
    write_csv(tmp_path / "tickers.csv", [], ["ticker", "yahoo", "name", "category_override"])
    def boom(*a, **k): raise RuntimeError("403")
    assert bu.main(force=True, screen=boom) == 1
    assert bu.main(force=True, screen=lambda *a, **k: {"quotes": [q("ONLY", 1e9)]}) == 1
    assert "OLD" in out.read_text(encoding="utf-8")
    quotes = [q(f"N{i}", 1e9 + i) for i in range(30)]
    monkeypatch.setattr(bu, "time", type("T", (), {"sleep": staticmethod(lambda s: None)}))
    assert bu.main(force=True, screen=lambda *a, **k: {"quotes": quotes}) == 0
    assert "N0" in out.read_text(encoding="utf-8") and "OLD" not in out.read_text(encoding="utf-8")


def test_fresh_file_is_skipped(tmp_path, monkeypatch):
    out = tmp_path / "u.csv"
    write_csv(out, [], U.COLS)
    assert bu.is_fresh(out, 30) and not bu.is_fresh(tmp_path / "none.csv", 30)
    monkeypatch.setattr(bu, "OUT", out)
    assert bu.main(screen=lambda *a, **k: pytest.fail("darf nicht abrufen")) == 0


def test_fetch_only_core_tier_calls_fmp(tmp_path, monkeypatch):
    import fetch_data as fd
    monkeypatch.setattr(fd, "ROOT", tmp_path)
    monkeypatch.setattr(fd, "load_universe", lambda: [{"ticker": "C", "yahoo": "C", "tier": "core"}, {"ticker": "E", "yahoo": "E", "tier": "ext"}])
    monkeypatch.setattr(fd, "fetch_one", lambda sym: {"yahoo": sym})
    monkeypatch.setattr(fd, "fetch_benchmark", lambda *a, **k: None)
    monkeypatch.setattr(fd.time, "sleep", lambda s: None)
    called = []
    monkeypatch.setattr(fd, "fmp_growth", lambda sym, key: (called.append(sym) or (10.0, "ok")))
    monkeypatch.setenv("FMP_API_KEY", "K")
    monkeypatch.setattr(sys, "argv", ["fetch_data.py"])
    fd.main()
    import json
    raw = json.loads((tmp_path / "data" / "raw.json").read_text(encoding="utf-8"))
    assert called == ["C"] and raw["stocks"]["E"]["tier"] == "ext" and raw["stocks"]["C"]["g_fmp"] == 10.0 and "g_fmp" not in raw["stocks"]["E"]
