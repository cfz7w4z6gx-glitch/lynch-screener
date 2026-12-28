# Lynch-Screener

Eigenständiger Screener nach Peter Lynchs Kriterien für die Aktien in `tickers.csv`. Er ist **unabhängig vom Deep-Dive-Tool** und wird für sich weiterentwickelt (die Tests starteten als Kopie der Tool-Logik, die Bewertungslogik weicht inzwischen bewusst ab, siehe unten).

```
tickers.csv          Kernuniversum (Top 50) + optionale manuelle Kategorie (category_override)
universe_ext.csv     Erweiterung (Mid/Small, vom Yahoo-Screener erzeugt, monatlich)
src/build_universe.py  baut universe_ext.csv (yfinance.screen); src/universe.py lädt beide
overrides.csv        manuell recherchierter EPS-Konsens (Spanne, Quellen, Analysten, Datum, not_rated, customer_conc_pct)
src/fetch_data.py    Rohdaten (Yahoo, FMP, Insider)      -> data/raw.json, data/fmp_status.csv
src/sec_history.py   Gewinn-/Umsatzhistorie bis 12 Jahre (SEC) -> data/sec_history.json
src/lynch.py         Tests und Urteil                    -> data/lynch.csv, docs/lynch.json, data/history.csv
src/track.py         Out-of-sample-Auswertung            -> data/track.csv
src/portfolio.py     Musterdepot (init, propose, order, fill, apply, mark) -> data/portfolio/*, docs/portfolio.json
docs/portfolio.html  Depot-Dashboard
docs/index.html      Dashboard (liest docs/lynch.json), per GitHub Pages
.github/workflows/lynch.yml   werktags automatisch, committet die Ergebnisse
tests/               pytest (144 Tests)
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

**Zykliker-Erkennung.** Ein Titel wird automatisch zum Zykliker, wenn in den letzten 10 Geschäftsjahren mindestens zweimal der Jahresüberschuss um ≥ 30 % fiel **und** der Umsatz im selben Jahr höchstens 2 % wuchs. Die Umsatzbedingung trennt Nachfragezyklen von Übernahme-, Steuer- und Einmaleffekten (Broadcom 2019 und 2024 zählt nicht). Genau ein Treffer ergibt nur den Hinweis „Zyklik prüfen“.
- **Eigene Annahmen:** Alle Schwellen (`CYC_*` in `src/lynch.py`) sind gesetzt, nicht von Lynch und nicht statistisch kalibriert.
- `category_override` hat Vorrang; Finanzwerte, defensive Sektoren (Gesundheit, Basiskonsum, Versorger) und `not_rated` sind ausgenommen, weil Einbrüche dort meist aus Abschreibungen, Steuern oder Übernahmen stammen (Merck 2017 und 2023). Ohne SEC-Daten gilt die alte Einteilung nach Wachstum.
- Voraussetzung: GitHub-Secret `SEC_CONTACT` (Name und E-Mail, Vorgabe der SEC für automatische Abrufe). Ohne Secret wird der Abruf übersprungen, das Dashboard nennt die ungeprüften Titel.
- Quelle: SEC-Pflichtmeldungen, Jahresüberschuss statt EPS (keine Split-Probleme). Jahre direkt nach einem Verlust sind nicht bewertbar.
- Der Test „Gewinnhistorie stetig“ und der normalisierte Gewinn nutzen weiterhin die etwa 4 Yahoo-Jahre.

**Zykliker-Bewertung** (manuell oder erkannt): kein PEG als Urteil, sondern KGV auf normalisierten Gewinn (Mittel aus bis zu 5 Jahres-EPS plus Forward-EPS). ≤ 10 sehr günstig, ≤ 14 günstig, ≤ 20 fair, ≤ 28 teuer. Ist der letzte Jahresgewinn > 1,5 × Schnitt, wird auf „fair“ gedeckelt (Peak-Risiko). Die PEG-Sicht steht daneben; weichen beide ab, ist das Urteil unsicher. Schwäche: Bei strukturell steigendem Gewinn (Halbleiterausrüster) überzeichnet der Mehrjahresschnitt die Bewertung. Deshalb die Spanne statt eines Punktes. Bei abweichender Kurs-/Bilanzwährung (ASML, RY) nur Näherung über KGV × Letztjahres-EPS/Schnitt.

**Nicht per PEG bewertbar** (`not_rated=1` in `overrides.csv`, z. B. BRK.B): Zeile „Nicht bewertbar“, Anzeige P/B.

**Datenqualität A/B/C.** Je ein Punkt für: FMP vorhanden · manuelle Datei frisch · ≥ 10 Analysten · Spanne ≤ 5 PP (nur bei mehreren Quellen). A ≥ 3, B = 2, sonst C. Ohne Mehrjahreskonsens immer C.

## Lynch-Chart im Dashboard
Ein Klick auf eine Zeile der Tabelle „Alle Werte“ (oder auf einen Chip in der Matrix) klappt den Lynch-Chart auf: Monatsschlusskurse der letzten 6 Jahre gegen die Gewinnlinie 15 × verwässertes EPS je Geschäftsjahr, gestrichelt bis heute verlängert, mit Abstand des aktuellen Kurses zur Linie.
- Daten: `fetch_data.py` speichert die ohnehin geladenen Monatskurse als `price_history`, `lynch.py` gibt sie mit der EPS-Historie als `chart` je Titel in `docs/lynch.json` aus. Kein zusätzlicher Abruf.
- Yahoo liefert meist nur 4 Geschäftsjahre EPS, die Gewinnlinie ist entsprechend kurz.
- Weicht die Bilanzwährung von der Kurswährung ab (z. B. TSM, ASML, RY), entfällt die Gewinnlinie, weil sie sonst im falschen Maßstab läge.
- Reine Ansicht: An Matrix, Tests und Urteil ändert der Chart nichts.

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

## Universum: Kern und Erweiterung
Lynchs Vorteil lag bei vernachlässigten Werten. Deshalb gibt es zwei Ebenen:
- **Kern:** die 48 größten US-Werte (`tickers.csv`, manuell). Hoch abgedeckt, meist hoher institutioneller Anteil. Wachstum aus FMP und `overrides.csv`.
- **Erweitert:** `build_universe.py` fragt den Yahoo-Screener (`yfinance.screen`) nach US-Aktien (NMS/NYQ) mit Marktkapitalisierung 0,5–10 Mrd. USD, Kurs > 5 USD, Volumen > 300.000 Stück, institutionellem Anteil < 65 %, positivem EPS-Wachstum (TTM > 5 %), KGV 4–40, höchstens 100 Titel (gleichmäßig über die Größenklassen gezogen). Die Datei wird höchstens alle 30 Tage neu gebaut, bei Fehlern bleibt die alte erhalten. Für diese Titel gibt es **keinen** FMP- und keinen manuellen Konsens. Wachstum = Mittel aus EPS-Historie (bis 3 Intervalle) und Konsens fürs nächste GJ, Spanne = beide Werte, Datenqualität höchstens B.
- Die Vorauswahl ist nur ein Grob-Filter. Ob ein Titel wirklich vernachlässigt ist, sagt der Test „Analystenabdeckung“ (≤ 10 erfüllt, > 20 verfehlt) und der Flag `neglected` (≤ 12 Analysten und < 60 % institutionell).
- **Offen/ungeprüft:** Der Screener-Abruf ist ohne Yahoo-Zugriff nur über Mocks getestet. Die Feldnamen sind gegen yfinance 1.9 validiert, ob Yahoo live sinnvolle Treffer liefert, zeigt erst der erste Lauf (`universe_ext.csv` im Repo).

## Neue Lynch-Tests (Erweiterung)
| Test | Regel |
|---|---|
| Gewinnhistorie stetig | Jahresabschlüsse (meist 4 Jahre = 3 Intervalle): keine Rückgänge > 3 % und kein Verlustjahr = erfüllt, ein Rückgang neutral, ≥ 2 oder Verlustjahr verfehlt. Nur Wachstumskategorien |
| Historie stützt Prognose | historischer EPS-CAGR ≥ 60 % der Prognose erfüllt, ≥ 30 % neutral, darunter verfehlt. Nur Wachstumskategorien |
| Analystenabdeckung | ≤ 10 erfüllt, ≤ 20 neutral, > 20 verfehlt |

Hinweis: Yahoo liefert nur etwa 4 Jahresabschlüsse, „5 Jahre Konsistenz“ ist damit nicht prüfbar.

## Musterdepot (Papierdepot, streng nach Lynch)
Neustart 21.12.2026, 30.000 USD, Benchmark SPY (S&P 500), nur Long, ganze Stücke, ohne Gebühren/Slippage. **Ausführung immer zum Eröffnungskurs der ersten US-Börsensitzung, die nach dem Zeitstempel der Entscheidungsdaten (`generated_utc` in `docs/lynch.json`) beginnt** (9:30 Uhr New York). Der Benchmark startet am SPY-Open des ersten Handelstags. Dashboard: `docs/portfolio.html`.

**Arbeitsteilung.** Die GitHub Action bewertet das Depot werktags (`portfolio.py mark`: NAV, Benchmark, Drawdown, Vorschläge) und **handelt nie**. Die monatliche Review (Claude, geplante Aufgabe) prüft die Story der Kandidaten und legt Trades mit `portfolio.py order` als offene Orders an (`data/portfolio/orders.csv`, Stückzahl und Entscheidungskurs fest, Cash reserviert). Der Workflow „Orders zum Eröffnungskurs“ (`fill.yml`, werktags 13:50/14:50/15:20 UTC, idempotent) bucht sie mit `portfolio.py fill` zum Open der Sitzung ins Ledger `data/portfolio/trades.csv`; reicht das Cash zum Open nicht, wird die Stückzahl gekürzt, Verkäufe laufen vor Käufen. `apply` bucht sofort zum Datenlauf-Kurs und ist nur für Tests und Notfälle gedacht. Archiv des ersten Starts: `data/portfolio/archive/`. Parameter stehen in `data/portfolio/config.json`.

**Regelwerk v2 (Playbook).** Grundlage sind das „Peter Lynch Playbook“ (Notizen zu „One Up on Wall Street“ und „Beating the Street“, Sekundärquelle) und Lynchs Memo „Ways to improve investment performance“. Schwellen, die dort nicht stehen, sind als *eigene Annahme* markiert.

**Kategorien und Gewichte.** Slow Grower und Asset Plays: 0 % (Playbook). Fast Grower höchstens 40 % (hart), Stalwarts 20 % und Zykliker 20 % in der ersten Kaufrunde, danach weich bis 30 % (eigene Annahme), Turnarounds höchstens 20 % und 5 % je Position (vorsichtiger als das Playbook mit 20–50 %).

**Kauf** (alle Bedingungen; zusätzlich für Wachstumskategorien: Gewinnhistorie nicht „verfehlt“ und Historie stützt die Prognose, schaltbar über `require_consistent_eps`): Kategorie Fast Grower / Stalwart / Cyclical · Urteil „Sehr günstig“ oder „Günstig“ · auch im schlechtesten Fall der Wachstumsspanne höchstens „Fair“ · Datenqualität A/B · ≤ 3 verfehlte Tests und mehr erfüllte als verfehlte · Fast Grower ≤ 50 % Wachstum · Zykliker ohne Peak-Risiko · Kurswährung USD. Rang bei gleicher Bewertung und Stabilität: Wachstum ≤ 25 % vor > 25 % (Playbook: 20–25 % nachhaltig), dann vernachlässigte Werte.
- **Turnaround-Pfad:** nur per `category_override`, Bewertung (EV/FCF) höchstens „Fair“, Bilanzfilter (Schulden/Eigenkapital, Lager nicht schneller als Umsatz, keine Schuldenrückkehr) und Story-Check „intakt“ **vor** dem Kauf (`STORY`-Vorschlag, dann `portfolio.py story TICKER "Text" --status intakt`).
- **Nachkauf (A1):** Kurs mindestens 15 % unter Einstand (eigene Annahme), Kaufkriterien weiter erfüllt, Story „intakt“ (60 Tage gültig), bis 10 % Gewicht. Ohne Story-Eintrag erscheint ein `STORY`-Vorschlag (A0).

**Gewicht und Cash.** 100 % ÷ max(12, Positionen), höchstens 10 % je Position, höchstens 20 Positionen, Sektorlimit 35 % (nur beim Kauf geprüft; kein Lynch-Kriterium). Lynch ging nie in Cash und lehnte Market Timing ab: Ziel ist höchstens 5 % Cash (`cash_target_pct`), aufgefüllt mit den nächstbesten zulässigen Kandidaten über die weichen Kategoriegrenzen. Gibt es zu wenige zulässige Kandidaten, bleibt Cash übrig; es wird nicht in unzulässige Titel investiert und nicht in SPY geparkt.

**Verkauf.**
- **Fast Grower:** S1 PEG über 2 („sehr negativ“) · S6 +50 % und Story „dubios“ · Gewinne allein sind kein Verkaufsgrund (Buffett/Lynch: Gewinner nicht zu früh verkaufen).
- **Stalwart:** S7 PEG über 1 („P > E“) oder KGV über 130 % des eigenen Mehrjahresschnitts bei gleichzeitig nicht niedrigerem Sektor-Median (Schwelle eigene Annahme) · S8 +50 % (Playbook: 30–50 % mitnehmen, in den nächsten Stalwart rotieren).
- **Zykliker:** S1 sehr teuer auf normalisiertem Gewinn · S4 Gewinn-Peak · S9 Konsens erwartet mehr als 5 % Gewinnrückgang und Lager wächst schneller als Umsatz.
- **Turnaround:** S10 Lager wächst mehr als doppelt so schnell wie Umsatz · S11 Schulden sanken und steigen wieder (yfinance liefert meist nur ~5 Quartale, geprüft werden 3 Rückgänge statt 5).
- **Alle:** S2 ≥ 5 verfehlte Tests · S3 Kategoriewechsel mit Bewertung ab „Fair“ (außer R7) · S5 Story-Status „gebrochen“ (Memo: bei geänderten Fundamentaldaten Fehler verkaufen).
- **Neu erkannte Zykliker (R7, eigene Annahme):** Stuft erst die Gewinnhistorie eine gehaltene Wachstumsaktie zum Zykliker um, lösen S1, S3 und S4 der Zykliker-Sicht keinen Verkauf aus. Der Jahresabschluss kommt spät im Zyklus, und der Mehrjahresschnitt überzeichnet die Bewertung bei dauerhaft gestiegenem Gewinn. Die Verkaufsregeln der Kaufkategorie (z. B. PEG über 2) sowie S2, S5 und S9 gelten weiter. R7 erscheint, bis verkauft ist oder die Einstufung wegfällt. Manuell gesetzte Zykliker sind nicht betroffen.
- **Prüfungen (`REVIEW`):** fehlende Daten (R1), nicht bewertbar (R2), Datenqualität C (R3), Story „dubios“ (R4), Fast Grower mit Bruttomarge −3 PP oder schlechter (R5), Turnaround über +100 % (R6), neu als Zykliker erkannt (R7). Kürzung auf 10 % bei Gewicht > 12 %. Kein Stoppkurs; Drawdown ab −20 % löst nur einen Alarm aus.

**Story-Status (feste Definitionen):** `intakt` = der Kaufgrund gilt unverändert, Risiken stehen nur als Notiz. `dubios` = eine konkrete, messbare Säule der These ist belegbar geschwächt (z. B. Prognosesenkung, fehlende Finanzierung); das löst nur einen Review-Punkt (R4) und bei Fast Growern ab +50 % den Verkauf (S6) aus, sperrt aber keinen Kauf. `gebrochen` = die These ist widerlegt; das löst Verkauf (S5) und Kaufsperre aus. Governance- oder Personalrisiken allein sind kein „dubios“.

**Story-Check je Kategorie** (Review, Websuche, Ergebnis in `data/portfolio/stories.csv` mit Status `intakt / dubios / gebrochen / offen` und Quelle):
- *Fast Grower:* Wachstumsspielraum (Marktsättigung, Marktanteil), Same-Store-Sales/Neuaufträge, Verwässerung durch Übernahmen, Abgang von Führungskräften, Marktstimmung (Analysten, Institutionelle, Presse).
- *Stalwart:* neue Produkte der letzten 2 Jahre, Division über 25 % des Umsatzes konjunkturabhängig, Gewinnwachstum nur durch Kostensenkung, Insiderkäufe im letzten Jahr.
- *Zykliker:* Lagerlage, Rohstoffpreise (Futures unter Spot), Preiskrieg/neue Anbieter, Kapazitätsausbau, Lohnforderungen, Position im Zyklus.
- *Turnaround:* Plan und Fortschritt, Überleben (Cash, Schulden, Fälligkeiten), Kundenkonzentration, Wende allgemein bekannt?

**Gemessene, aber ohne Regel:** Wall-Street-Sättigung (`ws_saturated`: > 20 Analysten und ≥ 60 % Institutionelle), 3-Monats- und 3-Jahres-Kursentwicklung (`perf_3m`, `perf_3y`, Memo 2h), Insiderkäufe. Das sind Kontextwerte, keine Auslöser. Das Playbook nennt sie als Merkmale des Endes einer Fast-Grower-Phase, die Kern-Werte erfüllen sie nahezu alle.

**Grenzen.**
- Die Quellen sind Sekundärnotizen; die Playbook-Kapitel nennen für Zykliker und Turnarounds qualitative Auslöser (Inflation, Preiskrieg, Marktanteil), die nur die Story-Prüfung abdeckt, nicht die Daten.
- Bestandsschutz: Ein Titel, der heute die Kaufkriterien nicht mehr erfüllt (z. B. AMZN: unstetige EPS-Historie), wird nicht verkauft, solange keine Verkaufsregel greift. Gekauft würde er nicht mehr.
- Sektorlimit und Kategoriegrenzen werden nur beim Kauf geprüft, nicht bei Kursdrift.
- Nicht umgesetzt: Rezessionsverhalten der EPS (Yahoo liefert nur ~4 Jahre), Marktanteil, Spin-offs, Kundenkonzentration (Spalte leer, nur mit Quelle füllen).
- Die Auswahl hängt direkt an den Screener-Daten. Ein einzelner Quellenfehler (z. B. Wachstum) kann einen Kauf auslösen; deshalb Datenqualitätsfilter und Review.
- Der Benchmark wird ab dem ersten Datenlauf mit SPY-Kurs verglichen (Basis = erster Lauf mit Benchmarkkurs).

## Bekannte Grenzen
- **Kategorie:** automatisch nach Wachstum (< 8 % / 8–18 % / ≥ 18 %), bei Spannen über Grenzen hinweg mit Flag „Kategorie unsicher“; Zykliker zusätzlich über die Gewinnhistorie, Turnaround und Asset Play nur über `category_override`.
- **Mehrjahres-KGV:** Yahoo liefert nur etwa 4 Jahresabschlüsse und keine 5 Jahre Quartals-EPS. Genauer ginge es nur mit einer bezahlten Historien-Quelle.
- **Fremdwährung:** Weicht die Bilanzwährung ab (z. B. TSM, ASML, RY), entfällt der Nettocash-Test.
- **Datenqualität Yahoo:** `yfinance` ist inoffiziell; Felder können fehlen. Fehlgeschlagene Ticker stehen in `data/raw.json` unter `errors` und im Dashboard.
- **Nicht abgedeckt:** Erhöhungsjahre der Dividende, 13 Merkmale der perfekten Aktie, Meide-Flags.
