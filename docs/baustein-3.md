# Baustein 3: Netzwerke, Schneeballstichproben, Diffusion, Exploration

## 1. Kanalnetzwerke (Patch 0018)

Neue Seite **Networks** in der Navigation, CLI `python -m frog network`.

### Was ist ein Knoten, was eine Kante?

* **Knoten** sind Kanäle und Gruppen, nie einzelne Nutzer:innen.
* **Kanten** entstehen aus den gespeicherten Nachrichten der erhobenen Chats:
  * `forward`: Eine Nachricht in A ist eine Weiterleitung eines Posts aus B.
  * `link`: Eine Nachricht in A enthält einen Telegram-Link auf B
    (`t.me/B`, `t.me/B/123`, `t.me/c/<ID>/…`). Einladungslinks (`t.me/+…`) lassen
    sich keinem Chat zuordnen und werden ignoriert.
  * `mention`: Eine Nachricht in A erwähnt `@B`. Benutzernamen, die FROG als
    Personen kennt, werden verworfen; unbekannte Namen erscheinen als Knoten
    `@name` mit `kind = unresolved` (abschaltbar).
* **Richtung:** Jede Kante zeigt **vom verweisenden Chat (A) auf den Chat, auf den
  verwiesen wird (B)**: wer wen verstärkt, zitiert oder empfiehlt. Für
  Diffusionsanalysen („Inhalte fließen von B nach A“) die Kanten umdrehen.
* **Gewicht** = Zahl der Nachrichten. Eine Nachricht zählt pro Ziel und Typ einmal,
  auch wenn sie `@B` und `t.me/B` enthält. `first_utc`/`last_utc` geben die erste
  und letzte solche Nachricht an.
* Selbstverweise (ein Kanal leitet eigene Posts weiter) sind standardmäßig
  ausgeschlossen.

### Interpretation

Nur erhobene Chats können Ausgangspunkt von Kanten sein. Graue Knoten wurden
referenziert, aber nicht erhoben: ihre eigenen Verweise sind unbekannt, ihre
Out-Degree ist deshalb immer 0. Das ist bei Zentralitätsmaßen zu berücksichtigen
(ggf. „only between collected chats“ wählen).

| Maß | Bedeutung |
|---|---|
| `in_degree` | Zahl der erhobenen Chats, die auf den Chat verweisen |
| `in_strength` | Zahl der Nachrichten, die auf den Chat verweisen |
| `out_degree`, `out_strength` | entsprechend ausgehend |
| `pagerank` | Aufmerksamkeit unter Berücksichtigung, wer verweist (gewichtet, Dämpfung 0,85) |
| `betweenness` | Brückenposition (gerichtet, ungewichtet, normiert) |
| `component` | schwach zusammenhängende Komponente (1 = größte) |

Netzwerkebene: Dichte, Reziprozität (Anteil der Kantenpaare in beide Richtungen),
Zahl der Komponenten. PageRank und Betweenness sind gegen networkx getestet.

### Filter

Kantentypen, Zeitraum (Datum der verweisenden Nachricht), Mindestgewicht, nur
Kanten zwischen erhobenen Chats, unbekannte @Namen ein/aus.

### Export

„Export for Gephi / R“ bzw. `python -m frog network --db … --out …` schreibt einen
Ordner `frog_network_<Zeit>` mit `nodes.csv`, `edges.csv`, `network.gexf` (Gephi),
`network.graphml` (igraph, networkx, yEd), `manifest.json` (Optionen, Kennzahlen)
und einer README. In R:

```r
library(igraph)
nodes <- read.csv("nodes.csv"); edges <- read.csv("edges.csv")
g <- graph_from_data_frame(edges, directed = TRUE, vertices = nodes)
```

Die Grafik in FROG zeigt die 150 zentralsten Chats (nach PageRank); Tabelle und
Export enthalten alle.

## 2. Schneeballstichprobe (Patch 0019)

Auf der Seite **Networks**, Abschnitt *Snowball sampling*, CLI
`python -m frog snowball`.

FROG schlägt Kanäle und Gruppen vor, auf die die erhobenen Chats verweisen, die
aber noch nicht erhoben sind. Die Auswahlregel ist ausdrücklich und wird mit jeder
Welle gespeichert:

* mindestens *k* verschiedene erhobene Chats verweisen auf den Kandidaten
  (Standard 2) und mindestens *m* Nachrichten (Standard 1);
* gezählt werden die gewählten Verweisarten (Standard: Weiterleitungen und Links;
  Erwähnungen optional) im gewählten Zeitraum;
* Rangfolge: Zahl verweisender Chats, dann Nachrichten, dann jüngster Verweis;
  höchstens *n* Kandidaten (Standard 50);
* bereits angenommene oder abgelehnte Chats werden nicht erneut vorgeschlagen
  (abgelehnte auf Wunsch doch).

Die Liste zeigt pro Kandidat die verweisenden Chats, Nachrichten je Art, den
letzten Verweis und Hinweise („ID only“: kein Benutzername bekannt, FROG verwendet
die Kanal-ID; „was not accessible“: früher privat oder nicht gefunden).

**Welle speichern:** Häkchen = annehmen, ohne Häkchen = ablehnen. Gespeichert
werden Regel, alle Kandidaten mit ihren Kennzahlen, die Entscheidungen, die Zahl
der damals erhobenen Chats und eine Notiz (Tabellen `snowball_waves`,
`snowball_candidates`; auch im Forschungsdatensatz-Export). Danach:
„Scrape accepted channels now“ oder „Add to background monitoring“.

**Methodentext:** „Saved waves and methods text“ bzw.
`python -m frog snowball --db … --report` erzeugt einen Absatz mit allen Wellen,
Regeln und Zahlen.

Methodische Hinweise: Schneeballstichproben bilden das Verweisnetz der Startkanäle
ab, keine Grundgesamtheit. Startkanäle, Regel und Zahl der Wellen bestimmen das
Ergebnis und gehören in den Methodenteil. Weiterleitungen sind ein stärkeres Signal
als Erwähnungen, die auch Kritik oder Abgrenzung sein können.

## 3. Diffusion und Kaskaden (Patch 0020)

Neue Seite **Diffusion**, CLI `python -m frog diffusion --db … --out …`.

Eine **Kaskade** ist ein Originalpost (Kanal + Post-ID) mit allen weitergeleiteten
Kopien in den erhobenen Chats. Gemessen werden:

| Kennzahl | Bedeutung |
|---|---|
| `size` | Zahl der Kopien in erhobenen Chats |
| `reach` | Zahl verschiedener Chats mit Kopie |
| `lag_first_h` | Stunden von der Veröffentlichung bis zur ersten Kopie |
| `lag_50pct_h`, `lag_90pct_h` | Stunden, bis 50 % bzw. 90 % der Kopien existierten (Nearest-Rank) |
| `duration_h` | Stunden bis zur letzten Kopie |
| `first_spreader` | erster erhobener Chat, der weiterleitete |
| `original_forwards_reported` | Telegrams eigene Weiterleitungszahl des Originals (alle Chats), falls FROG das Original erhoben hat |

Pro Chat (`adopters.csv`, Tabelle „Early spreaders“): Kopien, Kaskaden, wie oft
erster Verbreiter (absolut und Anteil), mediane Verzögerung.

**Wichtige Grenze:** Telegrams Weiterleitungs-Kopf nennt immer den
**ursprünglichen** Kanal, nicht den Chat, aus dem weitergeleitet wurde. Der
Verbreitungsweg (wer von wem) ist deshalb nicht beobachtbar; Kaskaden sind
Mengen von Übernehmenden mit Zeitpunkten („Stern“). Maße wie strukturelle
Viralität lassen sich daraus nicht berechnen. Gezählt werden nur Kopien in
erhobenen Chats; vor der Erhebung gelöschte Kopien fehlen. Der Vergleich mit
Telegrams eigener Weiterleitungszahl zeigt, welcher Anteil der Verbreitung in
der eigenen Stichprobe sichtbar ist.

Filter: Veröffentlichungszeitraum des Originals, Mindestzahl Kopien (Standard 2),
Kopien im Ursprungskanal selbst ein/aus. Export: `cascades.csv`,
`cascade_copies.csv` (jede Kopie mit Rang und Verzögerung), `adopters.csv`,
`manifest.json`, README.

## 4. Exploration und Textrezepte (Patch 0021)

### Explore-Seite

Ein erster Blick auf die Daten vor der eigentlichen Analyse, vollständig aus
SQL-Aggregationen (auch bei großen Datenbanken schnell):

- Kennzahlen: Beiträge, Chats, Zeitraum, Anteile mit Text, weitergeleitet,
  mit Links, mit Medien, bearbeitet/gelöscht.
- Aktivität pro Tag, Woche (Montag als Wochenbeginn) oder Monat, mit
  weitergeleiteten und später gelöschten Beiträgen und dem Median der Aufrufe
  (letzter gespeicherter Snapshot).
- Posting-Zeiten nach Stunde und Wochentag, **in UTC**. Für Aussagen über
  Tagesrhythmen ggf. in die Ortszeit des Feldes umrechnen.
- Häufigste Link-Domains (Telegram-Links ausgenommen, die stehen im Netzwerk),
  Hashtags/Cashtags, Weiterleitungsquellen, @Erwähnungen und Medientypen.
  „Posts“ zählt jeden Beitrag einmal, „Chats“ die Zahl der Chats.

Kommentare (Nachrichten verknüpfter Diskussionsgruppen) sind standardmäßig
ausgeschlossen, damit Kanal- und Kommentarkommunikation nicht vermischt
werden; einschließen per Häkchen oder durch Auswahl der Gruppe. Export:
`activity.csv`, `hours_utc.csv`, `weekdays.csv`, `domains.csv`,
`hashtags.csv`, `forward_sources.csv`, `mentions.csv`, `media.csv`,
`manifest.json`, README. Kommandozeile: `frog explore --db … --out …`.

### Textrezepte (R und Python)

Jeder Datensatz-Export enthält den Ordner `recipes` mit fertigen Skripten in
R (quanteda) und Python (scikit-learn), die direkt auf den exportierten
Dateien laufen; Ergebnisse landen in `recipes/results`. Ohne LLMs.

| Skript | Methode |
|---|---|
| `01_word_frequencies` | häufigste Wörter, gesamt und je Kanal |
| `02_keywords` | Keyness (χ², vorzeichenbehaftet) je Kanal gegen alle anderen |
| `03_topics` | LDA-Themenmodell (K = 10, fester Seed), Themenanteile je Beitrag und Monat |
| `04_dictionary` | Wörterbuchanalyse mit `dictionary_example.csv` (`*` = beliebige Endung) |
| `05_term_trends` | Anteil Beiträge pro Woche mit ausgewählten Begriffen |

Die gemeinsame Vorbereitung (`python/frog_corpus.py`, `R/00_prepare.R`) legt
die Korpusentscheidungen offen fest: nur Beiträge mit Text; Weiterleitungen
und Kommentare standardmäßig ausgeschlossen (keine Doppelzählung weit
weitergeleiteter Inhalte); Links und @Erwähnungen entfernt; identische Texte
nur einmal; sehr kurze Texte (< 20 Zeichen) verworfen; deutsche und englische
Stoppwörter (`stopwords_de_en.txt`, erweiterbar). Diese Entscheidungen sollten
im Methodenteil berichtet werden. Themenmodelle und Wörterbücher brauchen
Validierung: Beiträge hinter Themen und Treffern lesen, mehrere K und Seeds
vergleichen.

Die Python-Rezepte werden in den Tests auf einem echten Export ausgeführt.
`frog recipes ZIELORDNER` kopiert die Rezepte unabhängig von einem Export.
