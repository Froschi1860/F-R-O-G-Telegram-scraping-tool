# Baustein 1: Messvalidität, Datenmodell, Provenienz

Dieses Dokument beschreibt die mit Baustein 1 eingeführte Datenhaltung von
F-R-O-G (Version `1.1.0.dev1`): Architektur, Datenwörterbuch,
Operationalisierungen, Pseudonymisierung, Migration von v1.0 und die
Arbeitsschritte auf GitHub.

---

## 1. Architektur

```
frog/
├── collection/              # Erhebung – ohne Flask/pywebview, headless testbar
│   ├── timeutil.py          # UTC-Speicherformat, Legacy-Zeitstempel, Export-Umrechnung
│   ├── pseudonymize.py      # HMAC-Pseudonymisierung (Schlüssel außerhalb der DB)
│   ├── telegram_links.py    # URL → Domain, t.me-/tg://-Links (Schneeball-Basis)
│   ├── normalize.py         # Telethon-/Legacy-Dict → NormalizedMessage + Fingerprints
│   └── collector.py         # Kanal erheben: neue Nachrichten, Re-Checks, Löschungen
├── storage/                 # Persistenz
│   ├── schema.py            # versioniertes SQL-Schema (Migrationen 1–2, inkl. FTS5)
│   ├── database.py          # Verbindung pro Thread, WAL, Transaktionen, Migrationen
│   ├── channels.py          # Kanäle, Referenzen, Name-ID-Map, Watermark
│   ├── messages.py          # Ingest: Versionen, Snapshots, Events, Re-Check-Plan
│   ├── runs.py              # Provenienz: Runs, Seeds, Kanal-Ergebnisse, Methodentext
│   ├── settings.py          # Projekt-Einstellungen (Schlüssel-Fingerprint)
│   ├── legacy_tinydb.py     # einmalige Migration der v1.0-Daten (+ CLI)
│   └── compat.py            # v1.0-API (ChannelMeta, query_msgs …) auf SQLite
└── backend/                 # Flask/pywebview-GUI (nur Adapter geändert)
```

**Trennungsprinzip.** `collection` und `storage` importieren nie die GUI.
`frog/backend` greift nur über dünne Adapter darauf zu
(`interface_classes/Channel.py`, `NameIdMap.py`, `db/__init__.py`,
`scraper/util.py`, `scraper/views.py`). Views, Templates, JavaScript und der
CSV/JSON-Export sind unverändert.

**Dateien im Ordner `AppData/storage/`:**

| Datei | Inhalt |
|---|---|
| `frog.sqlite3` (+ `-wal`, `-shm`) | Forschungsdaten (neu) |
| `pseudonymization.key` | geheimer Pseudonymisierungsschlüssel (neu), **nie mit den Daten teilen** |
| `f-r-o-g_data.db` | v1.0-Daten; werden beim ersten Start importiert und danach nicht mehr verwendet oder verändert |
| `f-r-o-g_cred.db`, `f-r-o-g_error.json` | Zugangsdaten und Fehlerlog (bleiben bis Baustein 2 in TinyDB) |

---

## 2. Was sich für Nutzer:innen ändert

* **Nichts an der Bedienung.** Beim ersten Start werden die v1.0-Daten
  automatisch übernommen. Warnungen (z. B. übersprungene Nachrichten)
  erscheinen im Error Log.
* **Engagement wird nachgemessen.** Bei jedem erneuten Scrapen eines Kanals
  werden Nachrichten, die seit dem letzten Abruf 1, 7 oder 30 Tage alt
  geworden sind, gezielt per ID neu abgefragt. Dabei werden Views, Forwards,
  Replies und Reactions als neuer Snapshot gespeichert, Edits erkannt und
  Löschungen protokolliert.
* **Exporte** enthalten zusätzliche Spalten `frog_first_seen_at`,
  `frog_last_seen_at`, `frog_deleted_detected_at` und `frog_version`.
  `date` wird wie bisher nach `Europe/Berlin` umgerechnet, jetzt erst beim
  Export (`compat.EXPORT_TIMEZONE`).
* **`channel_users`** in den Metadaten enthält Pseudonyme (`u_…`) statt
  Telegram-IDs.
* **Abgebrochene Läufe** hinterlassen keine Lücken mehr. Der nächste Lauf
  holt den fehlenden Bereich nach.
* **Start- und Enddatum** in der Scraper-Konfiguration werden als
  Kalendertage in UTC interpretiert (`date_bounds_timezone`, wird pro Run
  protokolliert).

---

## 3. Datenwörterbuch

Konventionen: Alle Zeitstempel sind TEXT in UTC im festen Format
`YYYY-MM-DDTHH:MM:SS.ffffffZ`. Lexikografische Sortierung entspricht damit der
zeitlichen. Personen-IDs erscheinen ausschließlich als Pseudonym.

### Nachrichten

| Tabelle | Zweck | Wichtige Spalten |
|---|---|---|
| `messages` | aktueller Stand jeder Nachricht | `date_utc`, `text`, `media_type`, `sender_*`, `reply_to_*`, `replies_channel_id` (verknüpfte Diskussionsgruppe), `current_version`, `content_hash`, `moderation_json`, `first_seen_at`, `last_seen_at`, `deleted_detected_at` |
| `message_versions` | jede inhaltliche Fassung | `version`, `observed_at`, `edit_date_utc`, `text`, `raw_json` (pseudonymisiert), `raw_format` (`telethon_to_dict` / `frog_v1_tinydb`) |
| `engagement_snapshots` | Engagement als Zeitreihe | `scraped_at`, `age_seconds`, `views`, `forwards`, `replies`, `reactions_total`, `reactions_json`, `source`, `timing_quality` |
| `message_events` | Ereignisprotokoll | `event_type` ∈ {`edited`, `deleted`, `reappeared`, `moderation_changed`}, `observed_at`, `previous_seen_at`, `detail_json` |
| `messages_fts` | Volltextindex (FTS5, `unicode61`, diakritik-insensitiv) | folgt automatisch dem aktuellen `text` |

### Netzwerkstrukturen (aktuelle Fassung)

| Tabelle | Inhalt |
|---|---|
| `message_forwards` | Herkunft weitergeleiteter Posts: `from_peer_type`/`from_peer_id` (Kanal/Gruppe), `from_user_key`/`from_name_key` (pseudonymisiert), `orig_post_id`, `orig_date_utc` → Kaskaden & Time-to-Forward |
| `message_urls` | alle Links mit `source` ∈ {`text`, `text_link`, `webpage`, `button`}, `domain` (Host ohne `www.`), `tg_username`/`tg_post_id`/`tg_channel_id`/`tg_invite` für Telegram-Links |
| `message_mentions` | `@username`-Mentions (`kind = 'username'`) und Mentions ohne Username (`kind = 'user'`, pseudonymisiert) |
| `message_hashtags` | `#hashtags` und `$cashtags` (casefold) |

Views für die direkte Analyse: `v_engagement_latest` (letzter Snapshot je
Nachricht) und `v_forward_edges` (Kanal-zu-Kanal-Forward-Kanten).

### Kanäle und Provenienz

| Tabelle | Inhalt |
|---|---|
| `channels` | `username`, `title`, `accessible`, `last_msg_id` (Watermark), `first_seen_at`, `last_scraped_at` |
| `channel_refs`, `name_id_map` | eingegebene Referenzen → Kanal-ID |
| `scrape_runs` | ein Datensatz pro Scraper-Job: Typ, Status, Start/Ende, FROG-Version, Git-Commit, Python/Telethon/SQLite-Version, Plattform, Konfiguration (JSON), pseudonymisierte Accounts, Schlüssel-Fingerprint |
| `scrape_run_seeds` | Seed-Liste in Eingabereihenfolge (auch nachträglich hinzugefügte) |
| `scrape_run_channels` | Ergebnis pro Kanal: Status, `stop_reason`, Watermark vorher/nachher, Zähler (neu, re-fetched, re-checked, edits, Löschungen, Moderation), Fehler |
| `legacy_imports` | importierte v1.0-Dateien (SHA-256) |

---

## 4. Operationalisierungen

**Engagement-Snapshot.** Jeder Abruf einer Nachricht erzeugt einen Snapshot
mit `scraped_at` und dem Alter der Nachricht (`age_seconds`). Analysen zum
Engagement sollten auf ein festes Alter normieren, z. B. „Views 7 Tage nach
Veröffentlichung“, statt auf einen beliebigen Abrufzeitpunkt.
`source` gibt an, wie der Wert entstand:

* `initial`: erster Abruf
* `refetch`: erneuter Abruf beim Seitenblättern
* `recheck`: gezielter Abruf per ID nach Plan
* `legacy_import`: aus v1.0 übernommen

**Re-Check-Plan.** Eine Nachricht ist für die Schwelle *d* ∈ `recheck_days`
(Standard 1, 7, 30) fällig, wenn sie mindestens *d* Tage alt ist und noch kein
Snapshot mit `age_seconds ≥ d·86400` existiert. Re-Checks laufen beim
nächsten Scrapen des Kanals. Das tatsächliche Alter steht immer in
`age_seconds`; die Schwellen sind Mindestalter, keine exakten Zeitpunkte.
Pro Kanal und Lauf sind es höchstens `max_rechecks_per_channel` (Standard
5000), die neuesten zuerst.

**Edit.** Eine neue Version entsteht, wenn sich der Inhalts-Fingerprint
ändert oder Telegram ein neues `edit_date` meldet. Der Fingerprint umfasst
Text, Entities, Medien-Identität (Foto- oder Dokument-ID, Link-Preview-URL),
Buttons und die Service-Aktion. Nicht enthalten sind Engagement-Zähler,
rotierende `file_reference`-Bytes und Link-Preview-Metadaten. Der Fingerprint
ist formatunabhängig: Ein erneuter Abruf nach der Migration zählt nicht als
Edit (getestet).

**Löschung.** Eine gespeicherte Nachricht, die bei einer Abfrage per ID nicht
mehr zurückkommt, während der Kanal selbst erreichbar ist, wird als
`deleted` markiert. Der Löschzeitpunkt liegt im Intervall
`(previous_seen_at, observed_at]`. Operationalisiert ist damit „für dieses
Konto nicht mehr abrufbar“. Taucht die Nachricht wieder auf, entsteht ein
`reappeared`-Event. Für einen vollständigen Lösch-Audit über alle Nachrichten
gibt es `full_recheck`.

**Moderation.** `restriction_reason` (z. B. Länder- oder Plattform-Sperren),
`factcheck` und `noforwards` werden getrennt von Edits als
`moderation_changed` protokolliert, da es sich um Plattform-Eingriffe handelt
und nicht um Autor:innen-Handeln.

**Watermark.** Inkrementelle Läufe holen nur Nachrichten oberhalb von
`last_msg_id`. Ein abgebrochener Lauf setzt die Watermark nie weiter.
Gewollte Grenzen (Startdatum, Höchstzahl) setzen sie weiter, wie in v1.0
dokumentiert. Ältere Bereiche holt man mit `force_full` nach. `stop_reason`
dokumentiert den Grund pro Kanal und Lauf.

**Legacy-Daten.** v1.0 hat nicht gespeichert, wann eine Nachricht abgerufen
wurde, sondern nur das `last_access` des Kanals. Importierte Snapshots tragen
deshalb `timing_quality = 'legacy_upper_bound'`: Der wahre Abrufzeitpunkt
liegt am oder vor `scraped_at`. Für altersabhängige Analysen sollten diese
Snapshots ausgeschlossen werden.

---

## 5. Pseudonymisierung und Schlüsselkonzept (für den DMP)

* **Verfahren:** HMAC-SHA256 mit einem geheimen 256-Bit-Projektschlüssel.
  Pseudonyme werden auf 80 Bit gekürzt (`u_` + 20 Hex-Zeichen). Ein
  einfacher Hash mit bekanntem Salt wäre unzureichend: Telegram-IDs sind
  aufzählbare Ganzzahlen und ließen sich per Brute Force zurückrechnen.
* **Erfasst werden:** alle Werte unter `user_id` und `inviter_id`, Listen
  unter `users` (also `PeerUser`, Mentions, Service-Aktionen, Reaktions- und
  Replier-Listen), Namen verdeckter Absender in Forward-Headern sowie
  geteilte Kontaktkarten (Telefonnummer und Name werden entfernt).
* **Nicht pseudonymisiert:** Kanal- und Gruppen-IDs, Bots (`via_bot_id`),
  Autor:innen-Signaturen von Kanalposts (`post_author`, öffentlich) und der
  Nachrichtentext selbst, einschließlich darin genannter `@usernames`.
* **Schlüssel:** `AppData/storage/pseudonymization.key` (Hex, Dateirechte
  0600), getrennt von der Datenbank. Die Datenbank speichert nur einen
  Fingerprint. Mit einem fremden Schlüssel verweigert FROG den Start, damit
  sich Pseudonyme nie vermischen.
* **Weitergabe:** `frog.sqlite3` ohne Schlüssel weitergeben. Wird der
  Schlüssel nach Projektende vernichtet, ist eine Re-Identifikation über FROG
  ausgeschlossen. Die Pseudonyme bleiben dabei innerhalb des Datensatzes
  konsistent, Netzwerkanalysen funktionieren also weiter.
* **Rechtlicher Rahmen:** Pseudonymisierte Daten bleiben personenbezogen
  (Art. 4 Nr. 5 DSGVO). Politische Meinungen in Texten können besondere
  Kategorien nach Art. 9 DSGVO sein. Löschfristen und ein DMP-Kapitel folgen
  in Baustein 2.
* **Scraping vs. DSA:** Der Datenzugang nach Art. 40 DSA gilt nur für sehr
  große Plattformen (VLOPs/VLOSEs). Für Telegram bleibt die eigene,
  dokumentierte Erhebung der Regelfall. Die Provenienztabellen dienen genau
  dieser Dokumentation.

---

## 6. Migration von v1.0

Automatisch beim ersten Start, wenn `AppData/storage/f-r-o-g_data.db`
existiert:

1. Die Datei wird nur gelesen, nie verändert. Ein Import ist über ihren
   SHA-256 eindeutig und wird nicht wiederholt, auch nicht für Kopien.
2. Alles läuft in **einer** Transaktion. Bricht der Import ab, bleibt nichts
   halb importiert zurück, und er wird beim nächsten Start erneut versucht
   (Fehler im Error Log).
3. Die oberste `date`-Angabe lag in v1.0 in Berliner Zeit vor, verschachtelte
   Zeitstempel in UTC. Beides wird nach UTC normalisiert, Nutzer-IDs werden
   pseudonymisiert.

Manuell (z. B. auf einem Server):

```bash
python -m frog.storage.legacy_tinydb AppData/storage/f-r-o-g_data.db \
    AppData/storage/frog.sqlite3 AppData/storage/pseudonymization.key
```

Nach erfolgreicher Prüfung (Data View, Stichproben-Export) kann die alte
Datei archiviert werden. **Achtung:** Sie enthält noch Klar-IDs. Sie sollte
gemäß Löschkonzept sicher gelöscht oder verschlüsselt archiviert werden.

---

## 7. Beispielabfragen

```sql
-- Views 7 Tage nach Veröffentlichung (erster Snapshot ab Tag 7, nur exakte Zeiten)
SELECT m.channel_id, m.message_id, s.views, s.age_seconds / 86400.0 AS age_days
FROM messages m
JOIN engagement_snapshots s USING (channel_id, message_id)
WHERE s.timing_quality = 'exact'
  AND s.snapshot_id = (
      SELECT s2.snapshot_id FROM engagement_snapshots s2
      WHERE s2.channel_id = m.channel_id AND s2.message_id = m.message_id
        AND s2.age_seconds >= 7 * 86400 AND s2.timing_quality = 'exact'
      ORDER BY s2.age_seconds LIMIT 1);

-- Löschquote pro Kanal
SELECT channel_id,
       AVG(deleted_detected_at IS NOT NULL) AS deletion_rate,
       COUNT(*) AS n
FROM messages GROUP BY channel_id;

-- Kanal-zu-Kanal-Forward-Netzwerk (gewichtete Kanten)
SELECT source_channel_id, target_channel_id, COUNT(*) AS weight
FROM v_forward_edges GROUP BY 1, 2;

-- Meistverlinkte Domains
SELECT domain, COUNT(*) AS links FROM message_urls
WHERE domain IS NOT NULL AND tg_username IS NULL
GROUP BY domain ORDER BY links DESC LIMIT 25;

-- Volltextsuche (FTS5)
SELECT m.channel_id, m.message_id, snippet(messages_fts, 0, '[', ']', '…', 12)
FROM messages_fts JOIN messages m ON m.row_id = messages_fts.rowid
WHERE messages_fts MATCH 'impfung OR impfpflicht';
```

In R: `DBI::dbConnect(RSQLite::SQLite(), "frog.sqlite3")`. In Python:
`sqlite3.connect(...)` oder `duckdb.sql("ATTACH 'frog.sqlite3' (TYPE sqlite)")`.

---

## 8. Umsetzung auf GitHub

### Variante A: Patch übernehmen (empfohlen)

```bash
git clone https://github.com/Froschi1860/F-R-O-G-Telegram-scraping-tool.git
cd F-R-O-G-Telegram-scraping-tool
git checkout -b feature/baustein-1-storage
git am /pfad/zu/0001-baustein-1-storage.patch      # übernimmt Commit inkl. Nachricht
git commit --amend --reset-author --no-edit       # eigenen Namen als Autor:in setzen
```

### Variante B: Dateien kopieren

Inhalt des ZIP-Archivs ins Repo-Wurzelverzeichnis entpacken. Die Ordner
stimmen mit dem Repo überein. Danach:

```bash
git checkout -b feature/baustein-1-storage
git add frog/__init__.py frog/collection frog/storage \
        frog/backend/core/db/__init__.py \
        frog/backend/core/interface_classes/Channel.py \
        frog/backend/core/interface_classes/NameIdMap.py \
        frog/backend/core/interface_classes/ScrapeHandler.py \
        frog/backend/core/scraper_util/__init__.py \
        frog/backend/core/scraper/util.py frog/backend/core/scraper/views.py \
        tests docs .github requirements.txt requirements-test.txt \
        pytest.ini mypy.ini README.md
git commit -m "Baustein 1: SQLite storage, UTC, provenance, engagement snapshots, edits/deletions"
```

### Testen

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements-test.txt
python -m pytest            # Kern-Tests (GUI-Smoke-Test wird ohne Flask übersprungen)
python -m mypy              # strikte Typprüfung für frog/collection und frog/storage
pip install -r requirements.txt && python -m pytest   # inkl. Flask-Smoke-Test
```

Danach die App wie gewohnt starten (`python dev.py`) und mit einer **Kopie**
des alten `AppData`-Ordners testen.

### Pull Request

```bash
git push -u origin feature/baustein-1-storage
```

Auf GitHub einen Pull Request gegen `main` öffnen. Die Action
`.github/workflows/tests.yml` testet Linux und Windows mit Python 3.10, 3.12
und 3.13 sowie den Flask-Smoke-Test. Erst mergen, wenn alles grün ist.

---

## 9. Grenzen und nächste Schritte (Baustein 2)

* Kanal-Metadaten-Zeitreihe (Abonnentenzahl, Beschreibung, verknüpfte
  Gruppe via `GetFullChannel`) und **Kommentar-Scraping** aus verknüpften
  Diskussionsgruppen. `replies_channel_id` ist bereits gespeichert.
* Credentials im OS-Schlüsselbund statt TinyDB mit festem Schlüssel,
  2FA-Login, Pseudonymisierungsschlüssel ebenfalls im Schlüsselbund.
* CLI und Docker für Monitoring-Läufe (zeitgesteuerte Re-Checks ohne GUI).
* Paginierte Data View; Exporte nach Parquet/JSONL inkl. Snapshot- und
  Event-Tabellen; konfigurierbare Export-Zeitzone in der Oberfläche.
* Löschfristen, DMP-Vorlage.
