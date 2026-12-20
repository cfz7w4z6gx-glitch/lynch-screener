# Lynch-Screener

Eigenständiger Screener nach Peter Lynchs Kriterien für die Aktien in `tickers.csv`. Er ist **unabhängig vom Deep-Dive-Tool** und wird für sich weiterentwickelt (die Tests starteten als Kopie der Tool-Logik, die Bewertungslogik weicht inzwischen bewusst ab, siehe unten).

```
tickers.csv          Universum + optionale manuelle Kategorie (category_override)
overrides.csv        manuell recherchierter EPS-Konsens (Spanne, Quellen, Analysten, Datum, not_rated, customer_conc_pct)
src/fetch_data.py    Rohdaten (Yahoo, FMP, Insider)      -> data/raw.json, data/fmp_status.csv
src/lynch.py         Tests und Urteil                    -> data/lynch.csv, docs/lynch.json, data/history.csv
src/track.py         Out-of-sample-Auswertung            -> data/track.csv
docs/index.html      Dashboard (liest docs/lynch.json), per GitHub Pages
.github/workflows/lynch.yml   werktags automatisch, committet die Ergebnisse
tests/               pytest (34 Tests)
```

## Einrichtung
1. Actions → „Lynch Screener“ → *Run workflow* (erster Lauf). Optional Secret `FMP_API_KEY` (Settings → Secrets → Actions); den Key nie in Dateien oder Chats ablegen.
2. Settings → Pages → Branch `main`, Ordner `/docs`.
3. Lokal: `pip install -r requirements.txt && python src/fetch_data.py && python src/lynch.py && python -m http.server -d docs`.

## Methodik

**Wachstum (einheitlich).** EPS-CAGR ab dem nächsten vollen Geschäftsjahr, also FY+1 → FY+3 (2 Jahre). Das laufende GJ ist nicht Basis, weil dort Einmaleffekte stecken (Beispiele: MRK, LLY).
- Quellen: FMP (`analyst-estimates`, FY+1 → FY+3) und `overrides.csv` (manuell recherchiert, mit Spanne `g_low` bis `g_high`, optional `g_point`).
- Punktwert = Mittel der frischen Quellen (Datei ≤ 45 Tage). Spanne = Minimum bis Maximum. Eine veraltete Datei zählt nur, wenn nichts Frisches da ist (Flag + Warnung).
- **Annahme:** Eine Einzelquelle ohne eigene Spanne erhält ±20 % (`MIN_REL_UNCERT`), sonst würde ein Einzelwert „stabil“ aussehen. Der Wert ist geschätzt, nicht gemessen.
- Fallback ohne beides: Yahoo +5y > Yahoo nächstes GJ > Historie, Datenqualität dann C.

**PEG und Urteil.** PEG = Forward-KGV ÷ Wachstum (trailing nur zur Anzeige, `peg_ttm`). Zeilen: ≤ 0,5 sehr günstig, ≤ 0,9 günstig, ≤ 1,2 fair, ≤ 2 teuer, darüber sehr teuer. Die Zeile gilt als **stabil**, wenn die gesamte Wachstumsspanne in derselben Zeile landet, sonst **unsicher** (gestrichelter Chip, Anzeige „Günstig bis Teuer“).
Offen: Yahoos `forwardPE` bezieht sich laut Doku auf das nächste Geschäftsjahr. Das ließ sich ohne Live-Zugriff nicht verifizieren; `eps_fwd` in `raw.json` erlaubt die Gegenprobe.

**Zykliker** (`category_override`): kein PEG als Urteil, sondern KGV auf normalisierten Gewinn (Mittel aus bis zu 5 Jahres-EPS plus Forward-EPS). ≤ 10 sehr günstig, ≤ 14 günstig, ≤ 20 fair, ≤ 28 teuer. Ist der letzte Jahresgewinn > 1,5 × Schnitt, wird auf „fair“ gedeckelt (Peak-Risiko). Die PEG-Sicht steht daneben; weichen beide ab, ist das Urteil unsicher. Schwäche: Bei strukturell steigendem Gewinn (Halbleiterausrüster) überzeichnet der Mehrjahresschnitt die Bewertung. Deshalb die Spanne statt eines Punktes. Bei abweichender Kurs-/Bilanzwährung (ASML, RY) nur Näherung über KGV × Letztjahres-EPS/Schnitt.

**Nicht per PEG bewertbar** (`not_rated=1` in `overrides.csv`, z. B. BRK.B): Zeile „Nicht bewertbar“, Anzeige P/B.

**Datenqualität A/B/C.** Je ein Punkt für: FMP vorhanden · manuelle Datei frisch · ≥ 10 Analysten · Spanne ≤ 5 PP (nur bei mehreren Quellen). A ≥ 3, B = 2, sonst C. Ohne Mehrjahreskonsens immer C.

## Tests je Titel
| Test | Regel |
|---|---|
| Lynch-Verhältnis (Wachstum + Div.) ÷ Forward-KGV | Wachstumskategorien: ≥ 1,5 erfüllt, ≥ 1 neutral |
| PEG (Forward) | ≤ 1 erfüllt, ≤ 2 neutral, > 2 verfehlt |
| Wachstum passt zur Kategorie | Fast 18–25 % erfüllt, > 50 % verfehlt; Stalwart 8–15 %; Slow ≤ 6 % |
| KGV auf normalisierten Gewinn (nur Zykliker) | ≤ 14 erfüllt, ≤ 20 neutral |
| KGV vs. eigener Mehrjahresschnitt | darunter erfüllt (Zykliker neutral). Näherung aus Jahres-EPS (meist 4 Jahre), Anzahl steht im Wert |
| Forward-KGV vs. Sektor-Median im Universum | ≤ 90 % erfüllt, ≤ 110 % neutral; nur bei ≥ 4 Titeln je Sektor. Das Universum sind nur die Top 50, kein Branchenmedian |
| Schulden ÷ Eigenkapital | ≤ 25 % erfüllt, ≤ 80 % neutral |
| Nettocash je Aktie | positiv erfüllt; bei Turnaround/Asset Play negativ verfehlt; nicht bei Währungsabweichung |
| Lagerbestand vs. Umsatz | Lager ≤ Umsatzwachstum + 5 Pkt. |
| Institutioneller Anteil | < 50 % erfüllt, ≤ 65 % neutral |
| Aktienanzahl ggü. Vorjahr | Rückkauf erfüllt, Verwässerung > 2 % verfehlt |
| Ausschüttungsquote (Slow/Stalwart) | ≤ 60 % erfüllt |
| Insider-Transaktionen (6 Monate) | Käufe erfüllt; kein Fehlschlag bei Verkäufen. Yahoo-Spalten ungetestet live, fehlt die Struktur, entfällt der Test |
| Größter Kunde (`customer_conc_pct`, manuell) | < 10 % erfüllt, ≥ 25 % verfehlt; nur wenn eingetragen |

Fehlende Werte zählen nicht und werden nicht geschätzt.

## Manuelle Konsens-Datei (monatlich)
`overrides.csv`: `ticker, g_low, g_high, g_point, horizon, sources, analysts, as_of, not_rated, customer_conc_pct, note`.
- Wachstum möglichst als 2J-CAGR FY+1 → FY+3, sonst die vorhandene Rate mit `horizon` kennzeichnen (z. B. „1J“, „3J“). Mehrere Quellen: kleinster und größter Wert als `g_low`/`g_high`.
- Verzerrte Basisjahre (Einmalaufwand, GAAP-Gewinne) nicht übernehmen, sondern bereinigte Werte nehmen und in `note` begründen.
- Zykliker: `g_point` auf die 1J-Rate setzen, wenn die Mehrjahressicht negativ ist; sie dient nur der Anzeige.
- `as_of` = Recherchedatum. Älter als 45 Tage = veraltet.
Eine geplante Aufgabe in Claude frischt die Datei am 3. jedes Monats für Titel ohne FMP-Abdeckung auf (FMP-Free-Plan: HTTP 402 für etwa die Hälfte).

## Out-of-sample-Tracking
`lynch.py` hängt täglich einen Schnappschuss an `data/history.csv` (Datum, Ticker, Kategorie, Urteil, stabil, PEG, Wachstum, Qualität, Kurs). `src/track.py` vergleicht nach ≥ 90 Tagen den Kurs mit dem Schnappschuss und fasst je Urteil, Kategorie und Qualität zusammen (`data/track.csv`: Mittel, Median, Trefferquote, Überrendite ggü. Universum). Das ist **kein Backtest**: Historische Konsensschätzungen stehen nicht zur Verfügung, sonst gäbe es Look-ahead-Bias. Bei 48 Titeln und kurzer Laufzeit ist die Aussagekraft gering; Gruppen mit n < 5 sind markiert.

## Bekannte Grenzen
- **Kategorie:** automatisch nach Wachstum (< 8 % / 8–18 % / ≥ 18 %), bei Spannen über Grenzen hinweg mit Flag „Kategorie unsicher“; Zykliker, Turnaround und Asset Play nur über `category_override`.
- **Mehrjahres-KGV:** Yahoo liefert nur etwa 4 Jahresabschlüsse und keine 5 Jahre Quartals-EPS. Genauer ginge es nur mit einer bezahlten Historien-Quelle.
- **Fremdwährung:** Weicht die Bilanzwährung ab (z. B. TSM, ASML, RY), entfällt der Nettocash-Test.
- **Datenqualität Yahoo:** `yfinance` ist inoffiziell; Felder können fehlen. Fehlgeschlagene Ticker stehen in `data/raw.json` unter `errors` und im Dashboard.
- **Nicht abgedeckt:** Erhöhungsjahre der Dividende, 13 Merkmale der perfekten Aktie, Meide-Flags.
