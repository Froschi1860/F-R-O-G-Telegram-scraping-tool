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
