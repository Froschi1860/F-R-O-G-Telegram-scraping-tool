# Baustein 2: Kommentare, Kanal-Zeitreihen und Bedienung

Dieses Dokument wird mit jedem Teil von Baustein 2 ergänzt. Teil 1 (Patch 0009)
umfasst Kommentare aus verknüpften Diskussionsgruppen und Kanal-Snapshots.

## 1. Kommentare aus Diskussionsgruppen

### Was gesammelt wird

Telegram-Kanäle können eine Diskussionsgruppe verknüpfen. Jeder Kanalpost
erscheint dort automatisch als Kopie (Thread-Start), die Kommentare sind
Antworten auf diese Kopie. FROG speichert Kommentare deshalb als **normale
Nachrichten der Diskussionsgruppe** (`messages.channel_id` = ID der Gruppe).
Dadurch gilt für Kommentare alles, was für Posts gilt: Versionen, Bearbeitungen,
Löschungen, Medien, Links, Erwähnungen, Hashtags und Profile der Kommentierenden.

Die Tabelle `comment_threads` verbindet jeden Kanalpost mit seinem Thread:

| Spalte | Bedeutung |
|---|---|
| `channel_id`, `message_id` | Kanalpost |
| `discussion_channel_id` | verknüpfte Diskussionsgruppe |
| `discussion_top_id` | ID der Post-Kopie in der Gruppe (Thread-Start) |
| `max_seen_id` | höchste gespeicherte Kommentar-ID (Wasserzeichen) |
| `replies_reported` | von Telegram gemeldete Kommentarzahl beim letzten Abruf |
| `comments_stored` | gespeicherte Kommentare (Vergleich mit `replies_reported`) |
| `status` | `complete`, `limited` (Obergrenze pro Thread), `partial` (Abbruch, Flood Wait), `unavailable` |

Die Sicht `v_comments` bzw. die Exportdatei `comments.csv` enthält eine Zeile pro
Kommentar mit dem zugehörigen Post (`post_channel_id`, `post_message_id`).
`direct_reply = 1` heißt: Antwort direkt auf den Post; `0` heißt: Antwort auf
einen anderen Kommentar (`reply_to_msg_id` zeigt auf diesen Kommentar). Daraus
lassen sich Antwortbäume und Interaktionsnetzwerke zwischen Kommentierenden
bilden.

### Wann Kommentare abgerufen werden

Kommentare werden nicht für jeden Post bei jedem Lauf abgerufen, sondern nur,
wenn Telegram für einen gerade abgerufenen oder nachgeprüften Post Kommentare
meldet, die noch nicht gespeichert sind (`replies.max_id` größer als das
Wasserzeichen des Threads). Folgen für das Messdesign:

* Spät eintreffende Kommentare werden beim nächsten **Nachprüfen** des Posts
  gefunden. Die Nachprüfzeiten (Standard 1, 6, 24, 168, 720 Stunden) bestimmen
  also auch, wie zeitnah Kommentare erfasst werden.
* Pro Kanal und Lauf werden höchstens `comments_max_posts` Threads abgerufen
  (Standard 100, neueste Posts zuerst). Weitere Threads folgen in späteren Läufen.
* `comments_max_per_thread` begrenzt die Zahl der Kommentare pro Thread
  (0 = alle). Mit Grenze werden die neuesten Kommentare gespeichert und der Thread
  bekommt den Status `limited`. Wie bei `max_messages` für Posts rückt das
  Wasserzeichen dabei vor: ältere Kommentare werden später nicht nachgeholt.
* Ein Abbruch oder Flood Wait lässt das Wasserzeichen unverändert (`partial`).
  Solche Threads werden im nächsten Lauf fortgesetzt, auch wenn der Post dann
  nicht nachgeprüft wird.
* Threads, die Telegram nicht ausliefert (z. B. Kommentare nachträglich
  abgeschaltet), erhalten `unavailable` und werden erst wieder versucht, wenn
  sich die gemeldete Kommentarzahl ändert.

### Löschungen von Kommentaren

Mit „Re-check stored comments“ (Standard: an) werden gespeicherte Kommentare
nach demselben Zeitplan wie Posts per ID nachgeprüft. Gelöschte Kommentare
erscheinen in `message_events` (unter der ID der Diskussionsgruppe) und in
`comments.csv` mit `disappearance_cause`. Gerade für Studien zu Moderation und
Löschpraxis in Kommentarspalten ist das die zentrale Variable.

### Aufwand und Flood Waits

Jeder Thread kostet mindestens eine Anfrage, lange Threads eine pro 100
Kommentare. Bei vielen Kanälen mit aktiven Kommentarspalten kann Telegram das
Konto warten lassen. FROG überspringt dann die restlichen Kommentare des Kanals,
schließt den Kanal normal ab und vermerkt das in
`scrape_run_channels.skipped_steps_json`.

## 2. Kanal-Snapshots (Zeitreihe)

Bei jedem Lauf fragt FROG pro Kanal einmal `channels.getFullChannel` ab
(abschaltbar) und speichert eine Zeile in `channel_snapshots`:

| Spalte | Bedeutung |
|---|---|
| `participants_count` | Abonnent:innen bzw. Mitglieder |
| `online_count` | gerade online (bei Gruppen) |
| `admins_count`, `kicked_count`, `banned_count` | nur sichtbar, wenn das Konto Rechte hat, sonst leer |
| `linked_chat_id` | verknüpfte Diskussionsgruppe |
| `pinned_msg_id` | angeheftete Nachricht |
| `slowmode_seconds`, `ttl_period` | Slow Mode, Selbstlöschung für alle Nachrichten |
| `boosts_applied` | Boosts |
| `reactions_mode`, `available_reactions_json` | erlaubte Reaktionen (`all`, `some` mit Liste, `none`) |
| `about` | Kanalbeschreibung |
| `raw_json` | vollständige Antwort von Telegram |

Damit lassen sich Wachstum, Schrumpfen und Änderungen von Beschreibung oder
Moderationseinstellungen über die Zeit analysieren. Die Auflösung entspricht
der Laufhäufigkeit (im Monitoring-Modus also dem Intervall). Ein Flood Wait bei
dieser Anfrage überspringt nur den Snapshot, die Nachrichten werden trotzdem
gesammelt.

## 3. Pseudonymisierung

Beim pseudonymisierten Export werden die IDs der Kommentierenden
(`comments.sender_peer_id`) wie alle anderen Nutzer-IDs ersetzt, ebenso
Nutzer-IDs im `raw_json` der Snapshots. Kommentartexte und Kanalbeschreibungen
bleiben unverändert und können Namen enthalten.

## 4. Einstellungen

GUI: *Scraper → Measurement settings* (Kanal-Details, Abschnitt *Comments*).

CLI (`python -m frog monitor`):

```
--comments                    Kommentare sammeln
--comments-max-posts 100      Threads pro Kanal und Lauf
--comments-max-per-thread 0   Kommentare pro Thread (0 = alle)
--no-comment-rechecks         Kommentare nicht nachprüfen
--no-channel-stats            keine Kanal-Snapshots
```

Der generierte Methodenabsatz (`python -m frog methods`) beschreibt beide
Funktionen samt Grenzen, wenn sie im Lauf aktiv waren.

## 5. Neue Tabellen und Spalten (Migration 5)

* `comment_threads`, `channel_snapshots`, Sicht `v_comments`
* `scrape_run_channels`: `comments_new`, `comment_threads`, `comments_rechecked`,
  `comments_deleted`, `channel_snapshot`, `skipped_steps_json`
* Export: `comments.csv`, `comment_threads.csv`, `channel_snapshots.csv`

## 6. Data View: Nachrichten durchsuchen (Patch 0010)

Die Data View hat oben einen neuen Bereich **Browse and search messages**. Er
ersetzt die alte Liste „Show messages“, die bei großen Kanälen alle Nachrichten
auf einmal geladen hat.

* **Filter:** Kanal oder Gruppe (Diskussionsgruppen sind mit „(comments)“
  markiert), Zeitraum (UTC-Tage), Zustand (gelöscht/abgelaufen, bearbeitet, mit
  Medien, weitergeleitet, nur Kommentare).
* **Volltextsuche** über den FTS5-Index: mehrere Wörter = alle müssen vorkommen;
  `"phrase in anführungszeichen"`; `impf*` für Präfixe; `OR` und `NOT` in
  Großbuchstaben. Groß-/Kleinschreibung und Akzente werden ignoriert. Treffer
  werden im Text markiert. Satzzeichen erzeugen keine Syntaxfehler.
* **Sortierung:** neueste/älteste, meiste Views, Weiterleitungen oder Reaktionen
  (jeweils letzter gespeicherter Snapshot), beste Übereinstimmung.
* **Seitenweise:** 25 bis 200 Zeilen pro Seite; die Datenbank liefert nur die
  aktuelle Seite, auch bei Millionen Nachrichten.
* **Details** pro Nachricht: Volltext, Engagement-Verlauf als kleine Grafik
  (Views nach Stunden seit Veröffentlichung) und Tabelle, alle Versionen,
  Ereignisse, Weiterleitungsursprung, Links, Medien, Kommentar-Thread bzw. der
  Post, zu dem ein Kommentar gehört.
* Über der Tabelle stehen Kennzahlen des gewählten Kanals (Nachrichten,
  gelöschte, Abonnent:innen laut letztem Snapshot, Zeitraum, letzter Abruf).

## 7. Export als Parquet und Ladeskripte für R und Python

Beim Forschungsdatensatz-Export gibt es die Option **Also write Parquet
files**. Dann liegt jede Tabelle zusätzlich als `.parquet` vor: komprimiert und
mit festen Spaltentypen (ganze Zahlen, Dezimalzahlen, Zeitstempel in UTC).
Die Typen werden aus den tatsächlich gespeicherten Werten der ganzen Tabelle
bestimmt, nicht geraten. In pseudonymisierten Exporten sind Nutzer-ID-Spalten
Text (Pseudonyme; Kanal-IDs stehen dort als Zahl in Textform).

Jeder Export enthält außerdem `load_frog.R` und `load_frog.py`:

```r
setwd("Pfad/zum/frog_dataset_…")
source("load_frog.R")        # liest Parquet (Paket arrow) oder CSV (readr)
nrow(frog$messages)
```

```python
from load_frog import load_frog
frog = load_frog("Pfad/zum/frog_dataset_…")
frog["messages"].head()
```

Parquet braucht das Python-Paket `pyarrow` (in `requirements.txt` enthalten;
die .exe wird dadurch etwa 80 MB größer). Fehlt es, ist die Option in der GUI
ausgegraut; CSV funktioniert immer. CLI: `python -m frog export … --parquet`.

## 8. Datenmanagement: Löschfristen, Betroffenenrechte, DMP (Patch 0011)

Neue Seite **Data management** in der Navigation.

### Was gespeichert ist

Übersicht mit Größe von Datenbank und Medienordner, Zahl der Kanäle, Gruppen,
Nachrichten, Kommentare, Nutzerprofile (davon mit Namen), gelöschter Nachrichten
mit noch vorhandenem Inhalt und gelöschter Inhalte.

### Bericht für DMP und DSGVO-Dokumentation

„Preview report“ bzw. „Save report to output folder“ (CLI:
`python -m frog dmp --db … [--out ordner]`) erzeugt einen Markdown-Bericht aus
der Datenbank:

1. Datenbeschreibung (Quellen, Umfang, Zeitraum, Läufe, Konten, Einstellungen)
2. Dokumentation und Datenqualität (Provenienz, UTC, Vollständigkeit)
3. Speicherung und Sicherheit (Pfade, Größen, was FROG technisch tut)
4. Personenbezogene Daten (Zahl der Absender:innen, Kommentierenden, erwähnten
   Nutzer:innen, Profile mit Namen/Telefonnummer; Hinweis auf Art. 9 DSGVO;
   gelöschte Nachrichten, deren Inhalt noch gespeichert ist)
5. Aufbewahrung und Löschung (alle durchgeführten Aktionen aus dem Protokoll)
6. Weitergabe und Veröffentlichung (was die Pseudonymisierung abdeckt und was nicht)
7. Verantwortlichkeiten
8. Anhang: Tabelle aller Kanäle und Gruppen

Was FROG nicht wissen kann (Zweck, Rechtsgrundlage, Löschfrist, Ethikvotum,
Verantwortliche), ist als **To be completed by the research team** markiert. Die
Gliederung folgt gängigen DMP-Vorlagen, sodass Text in Förder- oder
Ethikformulare übernommen werden kann. Der Bericht ist keine Rechtsberatung.

### Aufbewahrung und Löschung

Nichts wird automatisch gelöscht. Jede Aktion hat eine Vorschau (nur Zahlen),
wird erst nach Eingabe von `DELETE` ausgeführt und im Protokoll
`data_management_log` festgehalten (Rechenschaftspflicht, Art. 5 Abs. 2 DSGVO).
Danach wird die Datenbankdatei neu geschrieben (`VACUUM` mit `secure_delete`,
WAL geleert), sodass gelöschte Inhalte auch in freien Seiten der Datei nicht
mehr vorhanden sind. **Vorher eine Sicherung anlegen**, wenn die Daten noch
gebraucht werden könnten.

| Aktion | Wirkung | bleibt erhalten |
|---|---|---|
| Erase content of deleted messages (N Tage nach Löschung) | Text aller Versionen, Roh-JSON, Links, Erwähnungen, Hashtags, Mediendateien gelöschter Posts und Kommentare | Existenz, Zeitstempel, Engagement, Lösch-Ereignis; `content_erased_at` markiert die Löschung |
| Remove raw Telegram JSON (älter als N Tage) | vollständige API-Antworten in Versionen, Profilen, Kanal-Snapshots | alle strukturierten Spalten; der v1.0-Export enthält dann nur ID und Text |
| Minimise user profiles (zuletzt gesehen vor N Tagen) | Nutzernamen, Vor-/Nachnamen, Telefonnummern, Profilfoto-IDs von Nutzer:innen | IDs und Konto-Variablen; Bots behalten ihre öffentlichen Namen |
| Delete downloaded media files (älter als N Tage) | Dateien im Medienordner | Metadaten und SHA-256 |
| Erase one user (Betroffenenanfrage) | Texte, Absender-ID, Profil samt Versionen, Erwähnungen, Weiterleitungs- und Antwortbezüge, Medien, Roh-JSON mit der ID | im Protokoll nur ein Pseudonym der ID |

Bei „Erase one user“ wird die ID im Roh-JSON nur als ganzer JSON-Wert gesucht
(`"user_id":501`, `[501,…]`), nicht als Ziffernfolge in anderen Zahlen.
Mediendateien werden nur gelöscht, wenn keine andere Nachricht dieselbe Datei
nutzt. Weitergeleitete Kopien gelöschter Nachrichten in anderen Kanälen sind
eigene Nachrichten und bleiben bestehen.

CLI:

```
python -m frog retention --db frog.sqlite3 --action erase_deleted_content --days 30
python -m frog retention --db frog.sqlite3 --action erase_user --user @name --apply --confirm DELETE
```

Ohne `--apply` wird nur die Vorschau ausgegeben.

### Neue Tabellen und Spalten (Migration 6)

* `messages.content_erased_at`
* `message_media.download_status` kann `erased` sein
* `data_management_log` (Aktion, Parameter ohne Klar-IDs, Zeitpunkt, betroffene Zeilen, Version, Notiz)

## 9. Anmeldung mit Zwei-Schritt-Bestätigung, sichere Zugangsdaten (Patch 0012)

### Anmeldung

Die Anmeldung läuft jetzt Schritt für Schritt und pro Konto getrennt:

1. **Authorize** auf der Credentials-Seite fordert einen Code an. Die Seite
   zeigt, **wo** Telegram ihn hingeschickt hat (meist in der Telegram-App im Chat
   „Telegram“, sonst per SMS) und wie „Send a new code“ ihn als Nächstes schickt.
2. Code eingeben. Führende Nullen bleiben erhalten. Bei einem falschen Code
   bleibt die Seite im Code-Schritt und sagt das; ein abgelaufener Code wird als
   solcher gemeldet.
3. Hat das Konto die **Zwei-Schritt-Bestätigung** (Cloud-Passwort), folgt ein
   Passwortfeld mit dem in Telegram hinterlegten Hinweis. Das Passwort geht nur
   an Telegram und wird nicht gespeichert. (In v1.0 blieb die Anmeldung solcher
   Konten hängen, weil Telethon das Passwort auf einer nicht vorhandenen Konsole
   abfragte.)
4. Danach ist das Konto für den Scraper freigegeben.

Neu angeforderte Codes ersetzen ältere Versuche, statt parallel weiterzulaufen.
Damit kann eine alte Anfrage keine Fehlermeldung „falscher Code“ mehr erzeugen,
während die Anmeldung längst geklappt hat. Fehler werden in Worten erklärt
(Telefonnummer im falschen Format, API-ID/Hash ungültig, Wartezeit von Telegram
mit Dauer, Zeitüberschreitung). Wartezeiten werden auch für den Scraper
vermerkt. Unbenutzte Anmeldeversuche verfallen nach 15 Minuten.

### API-Hash im Anmeldeinformationsspeicher des Systems

Der API-Hash liegt jetzt in der **Windows-Anmeldeinformationsverwaltung**
(macOS: Schlüsselbund; Linux: Secret Service) und ist dort durch die
Windows-Anmeldung geschützt. v1.0 hat ihn in einer Datei gespeichert, deren
Schlüssel im Quellcode steht. Vorhandene Zugangsdaten werden beim Start
automatisch umgezogen. Die Liste der Zugangsdaten zeigt nur noch die letzten vier
Zeichen und wo der Hash liegt. Gibt es keinen solchen Speicher (z. B. Linux-Server
ohne Desktop), bleibt der Hash wie bisher in der Datei; die Seite weist darauf hin.

### Löschen von Zugangsdaten

„Delete“ beendet die Sitzung jetzt auch bei Telegram (sie verschwindet unter
*Einstellungen → Geräte*) und löscht die lokale `.session`-Datei sowie den Hash im
Anmeldeinformationsspeicher.

**Wichtig:** Die `.session`-Dateien in `AppData/auth` geben vollen Zugriff auf das
Telegram-Konto. Sie bleiben Dateien, weil Telethon darin die Zuordnung von
Kanal-IDs speichert. Den Ordner wie ein Passwort schützen (Festplattenverschlüsselung,
nicht in Cloud-Ordner oder geteilte Laufwerke legen).

Neue Abhängigkeit: `keyring` (in `requirements.txt`). Nach dem Einspielen einmal
`pip install -r requirements.txt` ausführen.

## 10. Monitoring im Hintergrund, auch wenn FROG geschlossen ist (Patch 0014)

Unter *Scraper → Background monitoring (FROG closed)*:

1. Kanäle eintragen (eine Zeile pro Kanal) oder „Use the channels from the list
   above“ klicken.
2. Intervall wählen (mindestens 15 Minuten; bei vielen Kanälen sind 60 Minuten
   oder mehr ein guter Start), optional ein Enddatum und „Wake the computer“.
3. **Start background monitoring**. FROG kann danach geschlossen werden.

Windows (Aufgabenplanung) startet FROG dann in jedem Intervall ohne Fenster.
Jeder Start erfasst alle Kanäle einmal (neue Nachrichten, Nachprüfungen,
Kommentare und Medien wie in den *Measurement settings* eingestellt) in dieselbe
Datenbank und beendet sich wieder. In der Provenienz steht er als eigener Lauf mit
`mode = "background"`; die Liste unter dem Formular zeigt die letzten Läufe, den
Zustand der Windows-Aufgabe (nächster und letzter Start) und ein Protokoll.
„Run once now (test)“ startet sofort einen Lauf zum Ausprobieren.

**Voraussetzungen und Grenzen**

* Der Computer ist eingeschaltet und Sie sind bei Windows angemeldet (gesperrter
  Bildschirm genügt). So braucht die Aufgabe kein Windows-Passwort und darf den
  API-Hash aus der Anmeldeinformationsverwaltung lesen. Verpasste Starts
  (Computer aus) werden einmal nachgeholt.
* Energiesparmodus: Mit „Wake the computer“ und erlaubten Zeitgebern zur
  Aktivierung (Energieoptionen) weckt Windows den Rechner; sonst pausiert die
  Erhebung im Ruhezustand. Für lückenloses Monitoring einen Rechner nutzen, der
  nicht schläft (z. B. Institutsrechner).
* Mindestens ein Konto muss unter *Credentials* angemeldet sein. Verwendet wird das
  erste angemeldete Konto ohne laufende Telegram-Wartezeit.
* Sammelt das FROG-Fenster gerade, wird ein Hintergrundstart übersprungen und
  protokolliert; umgekehrt meldet das Fenster, dass ein Hintergrundlauf läuft.
  Eine Sperrdatei sorgt dafür, dass nie zwei Erhebungen gleichzeitig auf dieselben
  Sitzungen und dieselbe Datenbank zugreifen.
* Kanalnamen werden nur beim ersten Mal aufgelöst; danach nutzt FROG die
  gespeicherte Zuordnung. So entstehen keine wiederholten Namensabfragen, die
  Telegram begrenzt.
* Die Messeinstellungen werden mit dem Zeitplan gespeichert. Nach Änderungen den
  Zeitplan erneut speichern.
* Mit Enddatum entfernt sich die Aufgabe danach selbst.
* Die .exe muss am selben Ort bleiben. Nach einem Verschieben den Zeitplan neu
  speichern.

Auf macOS und Linux gibt es keine Aufgabenplanung in FROG. Dort den Zeitplan
speichern und `python -m frog background-run` per cron bzw. launchd starten,
oder `python -m frog monitor` auf einem Server verwenden.

## 11. Korrekturen nach dem ersten Praxistest (Patch 0017)

* **Verbindungsabbrüche:** FROG verbindet sich nach kurzen Netzunterbrechungen
  automatisch neu (bis zu 5 Versuche). Bisher (Einstellung aus v1.0) brach ein
  Kanal bei einem einzigen Abbruch mit „Cannot send requests while disconnected“
  ab, typischerweise während langer Mediendownloads; Kommentare und Nachprüfungen
  dieses Kanals fehlten dann.
* **Messeinstellungen bleiben gespeichert** (`AppData/measurement_settings.json`)
  und gelten nach einem Neustart weiter, z. B. „Collect comments“. Das Zurücksetzen
  der Scraper-Konfiguration lässt sie unverändert.
* **Rekonstruktion genauer:** `original_status` unterscheidet jetzt
  `deleted`/`expired` (beobachtet, später verschwunden), `missing_in_range`
  (ID-Lücke innerhalb des erhobenen Bereichs, wahrscheinlich vor der Erhebung
  gelöscht) und `outside_collected_range` (älter oder neuer als der erhobene
  Bereich: nicht erhoben, kein Hinweis auf Löschung). Qualitätsbericht und
  DMP-Bericht zählen nur noch die ersten drei.
