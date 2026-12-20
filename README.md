# Lynch-Screener

Lädt Kennzahlen für die Aktien in `tickers.csv` (Yahoo Finance via `yfinance`), prüft sie nach den Regeln des Deep-Dive-Tools (Modus „Peter Lynch“) und zeigt das Ergebnis als Matrix (Kategorie × Bewertung).

```
tickers.csv          Universum + optionale manuelle Kategorie (category_override)
src/fetch_data.py    Rohdaten  -> data/raw.json
src/lynch.py         Tests     -> data/lynch.csv, docs/lynch.json
docs/index.html      Dashboard (liest docs/lynch.json), per GitHub Pages
.github/workflows/lynch.yml   werktags automatisch, committet die Ergebnisse
tests/               pytest für die Testlogik
```

## Einrichtung
1. Actions → „Lynch Screener“ → *Run workflow* (erster Lauf).
2. Settings → Pages → Branch `main`, Ordner `/docs`. Das Dashboard liegt dann unter `https://<user>.github.io/lynch-screener/`.
3. Lokal: `pip install -r requirements.txt && python src/fetch_data.py && python src/lynch.py && python -m http.server -d docs`.
   `python src/fetch_data.py NVDA AMD` lädt nur einzelne Ticker.

## Was geprüft wird (Logik wie im Tool)
| Test | Regel |
|---|---|
| Lynch-Verhältnis (Wachstum + Dividendenrendite) ÷ KGV | Wachstumskategorien: ≥ 1,5 erfüllt, ≥ 1 neutral, sonst verfehlt |
| PEG (Trailing-KGV ÷ Wachstum) | ≤ 1 erfüllt, ≤ 2 neutral, > 2 verfehlt |
| Wachstum passt zur Kategorie | Fast Grower 18–25 % erfüllt, 25–50 % neutral, > 50 % verfehlt; Stalwart 8–15 %; Slow ≤ 6 % |
| KGV vs. eigener Mehrjahresschnitt | darunter erfüllt (Zykliker neutral) |
| Schulden ÷ Eigenkapital | ≤ 25 % erfüllt, ≤ 80 % neutral |
| Nettocash je Aktie | positiv erfüllt; bei Turnaround/Asset Play negativ verfehlt |
| Lagerbestand vs. Umsatz | Lager ≤ Umsatzwachstum + 5 Pkt. |
| Institutioneller Anteil | < 50 % erfüllt, ≤ 65 % neutral |
| Aktienanzahl ggü. Vorjahr | Rückkauf erfüllt, Verwässerung > 2 % verfehlt |
| Ausschüttungsquote (Slow/Stalwart) | ≤ 60 % erfüllt |

Außerhalb der Wachstumskategorien sind Lynch-Verhältnis und PEG immer neutral. Fehlende Werte zählen nicht und werden nicht geschätzt.

**Matrixzeile** ist keine Tool-Regel (das Tool hat ein LLM-Urteil): PEG ≤ 0,5 sehr günstig, ≤ 0,9 günstig, ≤ 1,2 fair, ≤ 2 teuer, darüber sehr teuer. Zykliker mit KGV < 12 werden auf „fair“ gedeckelt. Turnaround: EV/FCF, Asset Play: KGV ex Nettocash (Ersatzmaße).

## Bekannte Abweichungen zum Tool
- **Wachstum:** Das Tool nimmt den langfristigen Analystenkonsens. `yfinance` liefert `+5y` nur teilweise. Fehlt er, nutzt das Skript den Konsens fürs nächste Geschäftsjahr, danach den historischen EPS-CAGR (höchstens 4 Jahre). Die Basis steht pro Aktie in `growth_basis`; der 1-Jahres-Ersatz ist als „PEG grob“ markiert.
- **Kategorie:** automatisch nach Wachstum (< 8 % / 8–18 % / ≥ 18 %), manuell nur über `category_override`. Das Tool entscheidet pro Aktie per Recherche.
- **Nicht abgedeckt:** KGV vs. Branche, Kundenkonzentration, Erhöhungsjahre der Dividende, 13 Merkmale der perfekten Aktie, Meide-Flags, Two-Minute-Drill. Dafür bleibt das Deep-Dive-Tool.
- **Mehrjahres-KGV:** Näherung aus Jahres-EPS (meist 4 Jahre) und Kurs am Geschäftsjahresende, nicht 5 Jahre.
- **Fremdwährung:** Weicht die Bilanzwährung von der Kurswährung ab (z. B. TSM), entfällt der Nettocash-Test.
- **Datenqualität:** `yfinance` ist inoffiziell. Felder können fehlen oder sich ändern; Yahoo drosselt zuweilen GitHub-Runner. Fehlgeschlagene Ticker stehen in `data/raw.json` unter `errors` und im Dashboard.

## Wachstum für Titel ohne FMP-Abdeckung (monatlich, manuell recherchiert)
Der FMP-Free-Plan liefert für etwa die Hälfte der Titel HTTP 402 (feste Symbolliste). Für diese gilt `overrides.csv`:
Spalten `ticker, g_3y_eps_pct, as_of, note`; `as_of` ist das Recherchedatum. Quelle ist der EPS-Wachstumswert p.a. von Simply Wall St (Analystenkonsens, rund 3 Jahre, Basis enthält das laufende Geschäftsjahr). Eine geplante Aufgabe in Claude frischt die Datei am 3. jedes Monats auf, rechnet neu und pusht. Rangfolge im Screener: FMP > overrides.csv > Yahoo.
