# Baustein 1: Messvalidität, Datenmodell, Provenienz

Dieses Dokument beschreibt die mit Baustein 1 eingeführte Datenhaltung von
F-R-O-G (Version `1.1.0.dev1`): Architektur, Datenwörterbuch,
Operationalisierungen, Pseudonymisierung beim Export, Migration von v1.0 und die
Arbeitsschritte auf GitHub.

---

## 1. Architektur

```
frog/
├── collection/              # Erhebung – ohne Flask/pywebview, headless testbar
│   ├── timeutil.py          # UTC-Speicherformat, Legacy-Zeitstempel, Export-Umrechnung
│   ├── pseudonymize.py      # HMAC-Pseudonymisierung (nur für Exporte und Account-Labels)
│   ├── telegram_links.py    # URL → Domain, t.me-/tg://-Links (Schneeball-Basis)
│   ├── normalize.py         # Telethon-/Legacy-Dict → NormalizedMessage + Fingerprints
│   ├── profiles.py          # Profile von Nutzern, Gruppen, Kanälen aus mitgelieferten Entities
│   └── collector.py         # Kanal erheben: neue Nachrichten, Re-Checks, Löschungen
├── storage/                 # Persistenz
│   ├── schema.py            # versioniertes SQL-Schema (Migrationen 1–2, inkl. FTS5)
│   ├── database.py          # Verbindung pro Thread, WAL, Transaktionen, Migrationen
│   ├── channels.py          # Kanäle, Referenzen, Name-ID-Map, Watermark
│   ├── messages.py          # Ingest: Versionen, Snapshots, Events, Re-Check-Plan
│   ├── profiles.py          # Profil-Speicherung: aktueller Stand + Versionen
│   ├── runs.py              # Provenienz: Runs, Seeds, Kanal-Ergebnisse, Methodentext
│   ├── privacy.py           # Export-Option: Regeln, Schlüsselmodi, Erklärtext (UI + README)
│   ├── dataset_export.py    # Forschungsdatensatz: alle Tabellen als CSV + manifest + README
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
| `pseudonymization.key` | geheimer Projektschlüssel für die optionale Export-Pseudonymisierung und die Account-Labels (neu), **nie mit Daten weitergeben** |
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
* **Pseudonymisierung ist eine Export-Option.** Die Datenbank speichert die
  Original-IDs. In der Data View legt ein Schalter fest, ob Exporte
  pseudonymisiert werden; eine aufklappbare Erklärung beschreibt genau, was
  dabei passiert (Abschnitt 5).
* **Neuer Export „Research dataset“:** alle Tabellen als CSV in einem neuen
  Ordner, mit `manifest.json` und `README.md`.
* **Abgebrochene Läufe** hinterlassen keine Lücken mehr. Der nächste Lauf
  holt den fehlenden Bereich nach.
* **Start- und Enddatum** in der Scraper-Konfiguration werden als
  Kalendertage in UTC interpretiert (`date_bounds_timezone`, wird pro Run
  protokolliert).

---

## 3. Datenwörterbuch

Konventionen: Alle Zeitstempel sind TEXT in UTC im festen Format
`YYYY-MM-DDTHH:MM:SS.ffffffZ`. Lexikografische Sortierung entspricht damit der
zeitlichen. Kennungen werden so gespeichert, wie Telegram sie liefert:
`*_peer_type` (`user`, `chat`, `channel`) plus `*_peer_id`.

### Nachrichten

| Tabelle | Zweck | Wichtige Spalten |
|---|---|---|
| `messages` | aktueller Stand jeder Nachricht | `date_utc`, `text`, `media_type`, `sender_*`, `reply_to_*`, `replies_channel_id` (verknüpfte Diskussionsgruppe), `current_version`, `content_hash`, `moderation_json`, `first_seen_at`, `last_seen_at`, `deleted_detected_at` |
| `message_versions` | jede inhaltliche Fassung | `version`, `observed_at`, `edit_date_utc`, `text`, `raw_json` (Original von Telegram), `raw_format` (`telethon_to_dict` / `frog_v1_tinydb`) |
| `engagement_snapshots` | Engagement als Zeitreihe | `scraped_at`, `age_seconds`, `views`, `forwards`, `replies`, `reactions_total`, `reactions_json`, `source`, `timing_quality` |
| `message_events` | Ereignisprotokoll | `event_type` ∈ {`edited`, `deleted`, `reappeared`, `moderation_changed`}, `observed_at`, `previous_seen_at`, `detail_json` |
| `messages_fts` | Volltextindex (FTS5, `unicode61`, diakritik-insensitiv) | folgt automatisch dem aktuellen `text` |

### Netzwerkstrukturen (aktuelle Fassung)

| Tabelle | Inhalt |
|---|---|
| `message_forwards` | Herkunft weitergeleiteter Posts: `from_peer_type`/`from_peer_id` (Kanal, Gruppe oder Nutzer), `from_name` (Name verdeckter Absender), `orig_post_id`, `orig_date_utc` → Kaskaden & Time-to-Forward |
| `message_urls` | alle Links mit `source` ∈ {`text`, `text_link`, `webpage`, `button`}, `domain` (Host ohne `www.`), `tg_username`/`tg_post_id`/`tg_channel_id`/`tg_invite` für Telegram-Links |
| `message_mentions` | `@username`-Mentions (`kind = 'username'`, Spalte `username`) und Mentions ohne Username (`kind = 'user'`, Spalte `user_id`) |
| `message_hashtags` | `#hashtags` und `$cashtags` (casefold) |

Views für die direkte Analyse: `v_engagement_latest` (letzter Snapshot je
Nachricht) und `v_forward_edges` (Kanal-zu-Kanal-Forward-Kanten).

### Profile von Nutzern, Gruppen und Kanälen

| Tabelle | Inhalt |
|---|---|
| `peer_profiles` | aktueller Stand je `peer_type` + `peer_id`. Nutzer: `username`, `usernames_json`, `first_name`, `last_name`, `phone` (nur wenn sichtbar), `is_bot`, `is_premium`, `is_verified`, `is_scam`, `is_fake`, `is_deleted`, `is_restricted` (+ `restriction_json`), `is_support`, `has_photo`/`photo_id`, `lang_code`, `bot_active_users` (monatliche Bot-Nutzer), `status_kind` (`online`, `offline`, `recently`, `last_week`, `last_month`, `long_ago`) und `last_online_utc`. Kanäle und Gruppen: `title`, `username`, `is_broadcast`, `is_megagroup`, `is_gigagroup`, `is_forum`, `has_signatures`, `has_linked_chat`, `has_geo`, `noforwards`, `join_to_send`, `join_request`, `participants_count`, `boost_level`, `date_utc`, `is_forbidden`, `is_deactivated`. Außerdem `is_min`, `first_seen_at`, `last_seen_at` |
| `peer_profile_versions` | eine Zeile pro beschreibender Änderung (z. B. neuer Username, Scam-Label, Verifizierung) inkl. Roh-JSON |

### Kanäle und Provenienz

| Tabelle | Inhalt |
|---|---|
| `channels` | `username`, `title`, `accessible`, `last_msg_id` (Watermark), `first_seen_at`, `last_scraped_at` |
| `channel_refs`, `name_id_map` | eingegebene Referenzen → Kanal-ID |
| `scrape_runs` | ein Datensatz pro Scraper-Job: Typ, Status, Start/Ende, FROG-Version, Git-Commit, Python/Telethon/SQLite-Version, Plattform, Konfiguration (JSON), sammelnde Accounts als `a_…`-Labels (nie Telefonnummern) |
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

**Profile.** Telegram liefert mit jedem Nachrichten-Batch die beteiligten
Nutzer, Gruppen und Kanäle mit: Absender, Forward-Herkunft, Inline-Bot,
verknüpfte Diskussionsgruppe, Nutzer in Service-Nachrichten und den Kanal
selbst. FROG speichert diese Profile **ohne zusätzliche API-Abfragen**, also
ohne zusätzliches Flood-Wait-Risiko. Abschaltbar ist das mit
`collect_profiles`.

* Eine neue Version entsteht nur, wenn sich beschreibende Merkmale ändern:
  Namen, Usernames, Flags, Sperren, Profilbild.
* Online-Status, Mitgliederzahl, Bot-Nutzerzahl und Boost-Level sind
  „letzter bekannter Wert“ mit Beobachtungszeit, keine Versionen.
* Telegram schickt manchmal unvollständige *min*-Profile. Diese
  überschreiben nie ein vollständiges Profil.
* Grenzen: Nutzer, die nur per Text-Mention ohne Username vorkommen, liefert
  Telegram nicht mit. `date_utc` von Kanälen ist laut Telegram das
  Beitrittsdatum des sammelnden Accounts oder, ohne Mitgliedschaft, das
  Erstellungsdatum. `participants_count` fehlt bei vielen Kanälen in diesen
  Antworten; eine echte Abonnenten-Zeitreihe folgt mit Baustein 2.
* **Account-Alter:** Ein Registrierungsdatum liefert Telegram nicht. Nutzer-IDs
  steigen grob mit der Registrierungszeit (beobachtet, nicht dokumentiert).
  Exporte enthalten deshalb `id_bucket` = ID ÷ 10⁸ (abgerundet) als grobe
  Ordnung. FROG rechnet das bewusst nicht in Jahreszahlen um, weil es keine
  validierte Kalibrierung gibt. Wer eine eigene hat, kann sie auf die
  Rohdaten anwenden.

**Legacy-Daten.** v1.0 hat nicht gespeichert, wann eine Nachricht abgerufen
wurde, sondern nur das `last_access` des Kanals. Importierte Snapshots tragen
deshalb `timing_quality = 'legacy_upper_bound'`: Der wahre Abrufzeitpunkt
liegt am oder vor `scraped_at`. Für altersabhängige Analysen sollten diese
Snapshots ausgeschlossen werden.

---

## 5. Pseudonymisierung beim Export (für den DMP)

**Grundsatz:** Die Entscheidung liegt bei den Forschenden. FROG speichert
lokal die Original-Kennungen. Pseudonymisiert wird optional beim Export, denn
erst dort verlassen Daten das Projekt oder werden veröffentlicht. Die Option
gilt für alle Exporte der Data View: Einzelkanal (CSV/JSON), alle Kanäle,
Metadaten und den Forschungsdatensatz.

**Was ersetzt wird, wenn die Option an ist:**

* jede Telegram-Nutzer-ID → `u_` + 20 Hex-Zeichen. Das betrifft Absender in
  Gruppen und Kommentaren, Nutzer als Forward-Herkunft, Mentions ohne
  Username, Antworten auf Nutzer in anderen Chats sowie alle Nutzer-IDs im
  Roh-JSON (inkl. Reaktions- und Replier-Listen und Service-Nachrichten)
* Namen verdeckter Forward-Absender → `n_…`
* geteilte Kontaktkarten: Telefonnummer, Vor- und Nachname, vCard werden entfernt
* Konsistenz: Dieselbe Person bekommt im ganzen Export dasselbe Pseudonym.
  Zählungen, Netzwerke und Längsschnitte funktionieren also weiter.
* Verfahren: HMAC-SHA256, auf 80 Bit gekürzt. Ein einfacher Hash wäre
  unzureichend, weil Telegram-IDs aufzählbare Zahlen sind.

**Was nicht verändert wird** (und in der Oberfläche ausdrücklich genannt ist):

* Nachrichtentexte, einschließlich darin geschriebener @usernames, Namen und
  Telefonnummern
* @usernames in `message_mentions` und Telegram-Links in `message_urls`
* Kanal- und Gruppen-IDs, -Usernames und -Titel
* `post_author` (Signaturen von Kanalposts; können Klarnamen sein)
* Bot-IDs, Medien-IDs, URLs, Engagement-Werte, Zeitstempel

**Zwei Schlüssel-Varianten:**

| | Projektschlüssel | Einmalschlüssel |
|---|---|---|
| Schlüssel | `AppData/storage/pseudonymization.key` | zufällig, nach dem Export verworfen |
| Gleiche Pseudonyme in mehreren Exporten | ja, Exporte sind verknüpfbar | nein |
| Rückprüfung einer bekannten ID | mit Schlüsseldatei möglich | unmöglich, auch für euch |
| `key_fingerprint` im Manifest | ja | nein |

„Export all channels“ zählt als ein Export. Alle Kanäle teilen sich dann
denselben Einmalschlüssel.

**Kennzeichnung:** Pseudonymisierte Dateien erhalten den Suffix
`_pseudonymized` (z. B. `1001_pseudonymized.csv`, Datensatz-Ordner
`frog_dataset_…_pseudonymized`). Daneben liegt `PSEUDONYMIZATION_NOTICE.md`
bzw. im Datensatz-Ordner `README.md` und `manifest.json` mit Schlüsselmodus,
Fingerprint und den Listen der ersetzten und nicht ersetzten Felder. Die
Erklärtexte stammen aus einer einzigen Quelle (`frog/storage/privacy.py`).
Oberfläche, README und Code können deshalb nicht auseinanderlaufen.

**Profile im pseudonymisierten Export:** Die Nutzer-ID wird zum selben
`u_…`-Pseudonym wie in allen anderen Tabellen. Profilvariablen lassen sich so
weiter mit Nachrichten verknüpfen. Entfernt werden Username(s), Vor- und
Nachname, Telefonnummer, Profilbild-ID und das Roh-JSON. Erhalten bleiben
die Flags (Bot, Premium, Verified, Scam, Fake, gelöscht, eingeschränkt,
Support), Sprache, Online-Status und `id_bucket`. Bots behalten Username und
Namen, weil sie Dienste sind und keine Personen. Kanal- und Gruppenprofile
bleiben unverändert.

**Immer angewendet:** Die eigenen Telefonnummern der sammelnden Accounts
landen nie in der Forschungsdatenbank, das Provenienz-Log enthält nur
`a_…`-Labels.

**Rechtlicher Rahmen:** Pseudonymisierte Daten bleiben personenbezogen
(Art. 4 Nr. 5 DSGVO). Texte können Personen identifizieren, und mit dem
Projektschlüssel ist eine Re-Identifikation möglich. Pseudonymisierung ist
eine Garantie im Sinne von Art. 89 DSGVO, keine Anonymisierung. Die lokale
Datenbank enthält Klar-IDs und sollte entsprechend geschützt werden
(Zugriffsrechte, verschlüsselter Datenträger). Der Datenzugang nach Art. 40
DSA gilt nur für sehr große Plattformen (VLOPs/VLOSEs); für Telegram bleibt
die eigene, dokumentierte Erhebung der Regelfall.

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
   Zeitstempel in UTC. Beides wird nach UTC normalisiert. Nutzer-IDs bleiben
   unverändert.

Falls ihr den ersten Entwurf von Baustein 1 (Patch 0001 ohne 0002) schon
gestartet habt: Er hat beim Speichern pseudonymisiert. FROG erkennt solche
Datenbanken und startet mit einem Hinweis nicht. Dann einfach
`AppData/storage/frog.sqlite3` löschen. Beim nächsten Start werden die
v1.0-Daten aus der unveränderten `f-r-o-g_data.db` neu importiert, jetzt mit
Original-IDs.

Manuell (z. B. auf einem Server):

```bash
python -m frog.storage.legacy_tinydb AppData/storage/f-r-o-g_data.db \
    AppData/storage/frog.sqlite3
```

Nach erfolgreicher Prüfung (Data View, Stichproben-Export) kann die alte
Datei gemäß eurem Löschkonzept archiviert oder gelöscht werden.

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

## 7b. Baustein 1b: Ephemeralität

Telegram-Nachrichten werden häufig, früh und nicht zufällig gelöscht. Das
verzerrt Inhalts- und Netzwerkanalysen (Buehling 2023, *Communication Methods
and Measures*, doi:10.1080/19312458.2023.2183188). Baustein 1b ergänzt dafür
sechs Werkzeuge.

### 1. Monitoring und Nachprüfungen in Stunden

* **Nachprüfungen** standardmäßig nach 1, 6, 24, 168 (7 Tage) und 720 Stunden
  (30 Tage). Einstellbar in der Oberfläche unter *Scraper → Measurement
  settings*. Jede Nachprüfung speichert Engagement und erkennt Edits und
  Löschungen.
* **Monitoring in der Oberfläche** (*Scraper → Monitoring*): Der Job für die
  Kanalliste läuft alle N Minuten, solange FROG geöffnet ist. Jede Runde ist
  ein eigener Provenienz-Run mit `mode = "monitor"`.
* **Monitoring ohne Oberfläche** (Server, über Tage oder Wochen):

  ```bash
  export FROG_API_ID=12345 FROG_API_HASH=abc...
  python -m frog monitor --db data/frog.sqlite3 --session data/frog \
      --channels channels.txt --interval 30
  ```

  Beim ersten Start fragt Telethon im Terminal nach Telefonnummer,
  Login-Code und, falls gesetzt, dem 2FA-Passwort. Danach wird die
  Session-Datei wiederverwendet. Weitere Befehle: `python -m frog export`,
  `quality`, `methods` und `import-legacy` (Hilfe mit `--help`).

### 2. Vollständigkeit über ID-Lücken

Nachrichten-IDs von Kanälen und Supergruppen sind fortlaufend. Die View
`v_id_gaps` und der Export `id_gaps.csv` zeigen ID-Bereiche, die FROG nie
gesehen hat. Diese Nachrichten wurden vor der Erhebung gelöscht oder noch
nicht erhoben.

`quality_channels.csv` enthält pro Kanal:
* ID-Abdeckung und Zahl der nie gesehenen IDs
* Löschungen und Abläufe nach der Beobachtung, getrennt nach Text, Medien
  und Forwards
* Erhebungsverzögerung (Median und 90. Perzentil der Stunden zwischen
  Veröffentlichung und erstem Abruf)
* rekonstruierbare Nachrichten

Der automatisch erzeugte Methodentext enthält diese Kennzahlen ebenfalls.

### 3. Rekonstruktion („digital zombies“)

Weitergeleitete Kopien behalten Ursprungskanal und Original-ID und
überleben die Löschung des Originals. `v_reconstructable_messages` findet
in den erhobenen Kanälen Kopien von Nachrichten, die nie gesehen oder später
gelöscht wurden. Exportiert werden sie **nur auf Wunsch** als eigene Datei
`reconstructed_messages.csv`, getrennt von den beobachteten Nachrichten.

Ethische Abwägung: Die Autor:innen haben diese Nachrichten gelöscht.
Art. 17 Abs. 3 lit. d DSGVO erlaubt Ausnahmen vom Recht auf Löschung für
die Forschung nur, soweit die Löschung das Forschungsziel ernsthaft
beeinträchtigen würde. Die Entscheidung bitte pro Projekt dokumentieren.

Die Gegen-Option **„Redact content of messages deleted or expired after
collection“** entfernt Text, Roh-JSON und Dateinamen verschwundener
Nachrichten. Die Tatsache der Löschung bleibt dabei analysierbar. Beide
Optionen schließen sich aus.

### 4. Selbstlöschende Nachrichten

Nachrichten mit Ablauf-Timer (`ttl_period`) werden nach Ablauf als
`expired` erfasst (`disappearance_cause = 'ttl_expired'`), nicht als
`deleted`. So wird absichtliches Löschen nicht überschätzt.

### 5. Kanal-Ereignisse

`channel_events` protokolliert, wann ein Kanal unzugänglich wurde (Grund
`private` oder `not_found`) und wann er wieder erreichbar war.

### 6. Medien

* **Immer** (ohne Download): In `message_media` stehen Typ, MIME-Typ,
  Größe, Dauer, Abmessungen, Dateiname und Telegrams Datei-ID. Die Datei-ID
  bleibt bei Weiterleitungen gleich, sodass sich dieselbe Datei über Kanäle
  hinweg verfolgen lässt.
* **Optional**: Download nach Typ und Maximalgröße, jede Datei nur einmal,
  abgelegt als `AppData/media/<sha256>`. Die Oberfläche fragt vor dem
  Einschalten ausdrücklich nach.
* **Rechtlicher Hinweis:** In extremistischen Kanälen können strafbare
  Inhalte vorkommen. Speicherung und Rechtsgrundlage vorher mit der
  Institution klären und möglichst enge Filter setzen.

### Neue Tabellen und Spalten (Migration 4)

`messages.ttl_period`, `messages.disappearance_cause`,
`message_events.event_type = 'expired'`, `channel_events`, `message_media`,
die Views `v_id_gaps` und `v_reconstructable_messages` sowie die Zähler
`expired_messages` und `media_downloaded` in `scrape_run_channels`.
Bestehende Datenbanken werden beim Start automatisch und ohne Datenverlust
aktualisiert (getestet).

---

## 8. Umsetzung auf GitHub

### Variante A: Patch übernehmen (empfohlen)

```bash
git clone https://github.com/Froschi1860/F-R-O-G-Telegram-scraping-tool.git
cd F-R-O-G-Telegram-scraping-tool
git checkout -b feature/baustein-1-storage
git am /pfad/zu/0001-baustein-1-storage.patch      # Datenmodell, UTC, Provenienz …
git am /pfad/zu/0002-export-pseudonymisation.patch # Rohdaten speichern, Export-Option
git am /pfad/zu/0003-peer-profiles.patch            # Account-/Kanal-Variablen
git am /pfad/zu/0004-build-tzdata-provenance.patch # .exe-Build: tzdata, Commit, .gitignore
git am /pfad/zu/0005-ephemerality.patch            # Baustein 1b: Ephemeralität
git rebase --exec "git commit --amend --reset-author --no-edit" main   # eigener Name als Autor:in
```

Wer 0001–0004 bereits übernommen hat, wendet nur noch 0005 an.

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
        frog/backend/core/data_view/views.py frog/backend/core/io_util/export.py \
        frog/frontend/templates/data-view.html frog/frontend/static/exportPrivacy.js \
        frog/frontend/static/dataView.js frog/frontend/static/channelMsgs.js \
        tests docs .github requirements.txt requirements-test.txt \
        pytest.ini mypy.ini README.md
git rm --cached -q frog/storage/settings.py 2>/dev/null; rm -f frog/storage/settings.py
git commit -m "Baustein 1: SQLite storage, UTC, provenance, export pseudonymisation"
```

Hinweis: `frog/storage/settings.py` aus dem ersten Entwurf entfällt. Falls die
Datei aus einem früheren ZIP noch im Repo liegt, bitte löschen.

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

### Eigene ausführbare Datei bauen

```bash
pip install -r requirements.txt
python build.py            # Ergebnis: dist/F-R-O-G(.exe)
```

* Gebaut wird immer für das System, auf dem der Befehl läuft (Windows → .exe).
* `build.py` bricht ab, wenn `tzdata` fehlt. Ohne dieses Paket könnte die
  .exe unter Windows keine Zeitzonen umrechnen, und der Export nach
  `Europe/Berlin` würde scheitern.
* Der Git-Commit wird in die Datei eingebaut (`-dirty` bei uncommitteten
  Änderungen). Jeder Lauf protokolliert damit auch aus der .exe heraus,
  welcher Code-Stand verwendet wurde, ebenso die Telethon-Version.
* `.gitignore` schließt jetzt `AppData/`, Datenbanken (`*.sqlite3`),
  Schlüssel (`*.key`) und Exportordner aus, damit Forschungsdaten nie
  versehentlich auf GitHub landen.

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
  2FA-Login, Projektschlüssel ebenfalls im Schlüsselbund.
* Gezielte Profilabfrage (`GetFullUser`/`GetFullChannel`) für Bio, Abonnentenzahl
  und verknüpfte Gruppe als Zeitreihe; optional mit Rate-Limit.
* Docker-Image für den Monitoring-Befehl; Kommentar-Scraping aus Diskussionsgruppen.
* Paginierte Data View; Exporte nach Parquet/JSONL inkl. Snapshot- und
  Event-Tabellen; konfigurierbare Export-Zeitzone in der Oberfläche.
* Löschfristen, DMP-Vorlage.
