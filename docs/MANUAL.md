# F-R-O-G user manual

Version 1.1. This manual describes every page of the program in the order of a
typical project: set up an account, collect, check and explore the data,
analyse it, export it, and manage it over the project's lifetime. Technical
background (data model, operationalisations, design decisions) is in
[baustein-1.md](baustein-1.md), [baustein-2.md](baustein-2.md) and
[baustein-3.md](baustein-3.md) (in German).

## Contents

1. [Installation and folders](#1-installation-and-folders)
2. [Telegram accounts and login](#2-telegram-accounts-and-login)
3. [Collecting data](#3-collecting-data)
4. [What F-R-O-G stores](#4-what-f-r-o-g-stores)
5. [Data View: browse, search, export](#5-data-view-browse-search-export)
6. [Networks and snowball sampling](#6-networks-and-snowball-sampling)
7. [Diffusion: how posts spread](#7-diffusion-how-posts-spread)
8. [Explore and text analysis](#8-explore-and-text-analysis)
9. [Data management](#9-data-management)
10. [Name-ID Mapper and Error Log](#10-name-id-mapper-and-error-log)
11. [Command line](#11-command-line)
12. [Measurement notes and limits](#12-measurement-notes-and-limits)
13. [Troubleshooting](#13-troubleshooting)

---

## 1. Installation and folders

F-R-O-G is a single executable (`F-R-O-G.exe`) and needs no installation. Put
it in a new, empty folder and start it. On the first start it creates two
folders next to the executable:

| Folder | Content |
|---|---|
| `AppData/storage/frog.sqlite3` | the research database (all collected data) |
| `AppData/auth` | Telegram login sessions (`.session` files) |
| `AppData/media` | downloaded media files (only if media download is switched on) |
| `AppData/storage/pseudonymization.key` | project key for pseudonymised exports (created when first used) |
| `AppData/background.log`, `background_job.json` | background monitoring schedule and log |
| `output` | everything you export |

**Keep the executable where it is.** Background monitoring and the data
location depend on it. To move F-R-O-G, move the whole folder and save the
background schedule again (section 3.5).

**Protect the folder.** The database contains original Telegram identifiers,
and the `.session` files give full access to the Telegram accounts. Use an
encrypted disk, do not put the folder in a cloud-synced or shared directory,
and make regular back-ups of `AppData/storage` (with F-R-O-G closed).

**Updating from version 1.0.** Put the new executable in the old folder and
start it. Data collected with 1.0 is imported into the new database
automatically on the first start; warnings appear in the Error Log.

---

## 2. Telegram accounts and login

### What you need

* A Telegram account (phone number) registered in the Telegram app.
* An API ID and API hash for that account from
  [my.telegram.org](https://core.telegram.org/api/obtaining_api_id).

Several accounts can be registered. All logged-in accounts collect in
parallel, which speeds up large jobs and spreads Telegram's rate limits.

### Credentials page

1. **Add new credentials:** phone number in international format (e.g.
   `+4917…`), a username of your choice (only used internally), API ID and API
   hash.
2. **Authorize** starts the login. The page tells you where Telegram sent the
   code: usually to the chat "Telegram" in the Telegram app on your other
   devices, otherwise by SMS. Enter the newest code only; **Send a new code**
   makes earlier codes invalid.
3. If the account uses **two-step verification**, a password field follows
   (with your password hint). Enter your Telegram cloud password. It is sent
   only to Telegram and not stored.
4. The account is now logged in. F-R-O-G checks all accounts on every start,
   so you normally log in only once per account.

**Edit** changes username, API ID or hash. **Delete** removes the credentials,
ends the session at Telegram (it disappears from *Settings → Devices* in the
Telegram app) and deletes the local session file.

The API hash is kept in the system credential store (Windows Credential
Manager, macOS Keychain). The list only shows its last four characters.

### Wait times (flood waits)

If an account sends too many requests, Telegram makes it wait. The
credentials list shows until when. F-R-O-G pauses that account and uses it
again automatically when the wait is over. Other accounts keep working.

---

## 3. Collecting data

Everything about collection is on the **Scraper** page.

### 3.1 Scraper configuration

| Setting | Meaning |
|---|---|
| Start date (including) / end date (excluding) | calendar days in UTC |
| Maximum number of messages | the newest N messages per channel (multiple of 100; 0 = whole channel) |
| Force scraping of full channel | collect the whole channel again, ignoring all other settings |

F-R-O-G remembers the newest collected message of each channel and later
fetches only newer messages. If you first collected only a time window or the
newest N messages, older messages are not fetched later; use *Force scraping
of full channel* once to fill that gap. Interrupted runs (abort, connection
loss) never leave gaps: the next run continues where it stopped.

**Update** saves the configuration; **Reset to default** restores it (the
measurement settings stay as they are). The configuration cannot be changed
while a job is running.

### 3.2 Measurement settings

These settings decide what is measured. They are saved and stay in force after
a restart. Click **Save measurement settings** after changing them.

* **Re-check messages after (hours):** default `1, 6, 24, 168, 720` (1 hour to
  30 days). Each re-check fetches the message again, stores its engagement
  (views, forwards, replies, reactions) as a new snapshot and detects edits and
  deletions. Re-checks happen during the next run after a message has reached
  that age, so frequent runs (monitoring) give more precise timings.
* **Re-check every stored message on each run:** a complete deletion audit.
  Thorough but slow for large channels.
* **Store profiles of users, groups and channels:** profiles Telegram sends
  with every batch of messages (no extra requests).
* **Store channel details on every run:** subscribers, online count, linked
  discussion group, allowed reactions, slow mode, description. One request per
  channel; builds a time series per channel.
* **Comments:** collect comments from a channel's linked discussion group,
  including the commenters' profiles. You can limit the number of threads per
  channel and run (newest posts first) and the number of comments per thread
  (0 = all), and re-check stored comments for edits and deletions. Comments need
  extra requests; with many active comment sections Telegram may make the
  account wait. Unfinished threads continue in the next run.
* **Media:** metadata (type, size, duration, file name, Telegram file ID) is
  always stored. Tick *Download media files* to save the files themselves, with
  a maximum file size. Please read the legal note in the page before switching
  it on: extremist channels can contain illegal content.

### 3.3 Starting a job

1. Under **Scrape Telegram channels**, enter channel references one by one
   (`@name`, `name` or a `t.me/…` link) and click **Add**, or upload `.txt` or
   `.csv` files with one reference per line.
2. Click **Start new scraper job**. While a job runs, you can add more channels
   with **Add to running scraper**.

A banner at the top of every page shows the progress (messages, comments,
channels, errors, elapsed time) and has an **Abort scraper** button that stops
the whole job. **Show number of remaining jobs** and **Delete remaining jobs**
manage the queue. **Scrape one channel** collects a single channel or shows its
metadata. **Active scrapers** lists the accounts currently collecting.

If the network drops briefly, F-R-O-G reconnects automatically.

### 3.4 Monitoring while F-R-O-G is open

**Monitoring** repeats the job for the channels in the list every N minutes
while the window stays open. Each round is a separate, logged run. New
messages are captured soon after publication, and the re-checks find later
edits and deletions.

### 3.5 Background monitoring (F-R-O-G closed, Windows)

For monitoring over days or weeks, use **Background monitoring (FROG
closed)**:

1. Enter the channels (one per line) or click **Use the channels from the list
   above**.
2. Choose the interval (at least 15 minutes; with many channels, 60 minutes or
   more is a sensible start), optionally a last day, and whether Windows should
   **wake the computer from sleep** for each start.
3. Click **Start background monitoring**. You can now close F-R-O-G.

Windows' Task Scheduler then starts F-R-O-G without a window at every
interval. Each start collects all channels once with the measurement settings
that were saved together with the schedule, and ends. The page shows the next
and last start, the latest runs and a log. **Run once now (test)** starts one
run immediately; **Stop background monitoring** removes the schedule.

Requirements: the computer is on and you are logged in to Windows (a locked
screen is fine); at least one account is logged in under Credentials. Starts
missed while the computer was off are made up once. If the window is
collecting when a background start is due, that start is skipped, and the
other way round. After changing the measurement settings, save the schedule
again. On macOS and Linux, run `python -m frog background-run` with cron or
launchd instead (section 11).

---

## 4. What F-R-O-G stores

All data goes into one SQLite database. Times are stored in UTC.

* **Messages and versions.** Every message with its full content. An edit
  creates a new version; earlier versions are kept.
* **Engagement snapshots.** Views, forwards, replies and reactions are stored
  with the time of measurement and the message's age at that moment, so they
  can be compared at a fixed age (e.g. views after 24 hours).
* **Events.** `deleted` (a stored message no longer returned while the channel
  is reachable), `expired` (self-destruct timer ran out, kept apart from
  deliberate deletions), `reappeared`, and moderation changes by Telegram
  (restrictions, fact checks).
* **References between chats.** Forward origins, links, `t.me` links,
  @mentions, hashtags and replies, per message.
* **Profiles.** Users, groups and channels as Telegram sends them with the
  messages (bot, premium, verified, scam/fake, deleted, restricted, language,
  online status, member counts …), versioned when they change.
* **Channel time series.** One row per run with subscribers, online count,
  linked discussion group, reactions, slow mode, description.
* **Comments.** Stored as messages of the discussion group and linked to the
  channel post (direct reply or reply to another comment).
* **Channel events.** When a channel became private or disappeared, and when
  it came back.
* **Provenance.** Every run with its configuration, software versions,
  channels, outcome per channel and the accounts used (as `a_…` labels; the
  accounts' phone numbers are never written to the research database).
* **Snowball waves** (section 6) with rules, candidates and decisions.

---

## 5. Data View: browse, search, export

### Browse and search messages

Choose a channel or group (discussion groups are marked "(comments)"), a date
range (UTC days), what to show (all, deleted or expired, edited, with media,
forwarded, comments only), sorting (newest, oldest, most views, forwards or
reactions, best match) and page size.

Search syntax: several words = all must occur; `"a phrase"` in quotes; `impf*`
for word beginnings; `OR` and `NOT` in capitals. Case and accents are
ignored. Click a message for its details: full text, engagement over time,
all versions, events, forward origin, links, media, and its comment thread or
the post a comment belongs to.

### Pseudonymisation of exports

The database always keeps the original identifiers. For every export on this
page you decide whether **user identifiers are pseudonymised**:

* **Project key:** the same person gets the same pseudonym in every export
  (exports can be joined; anyone with the key file can check a known ID).
* **One-time key:** new pseudonyms for this export only; irreversible.

Pseudonymisation replaces user IDs everywhere (`u_…`), removes names, phone
numbers and contact cards from user profiles, and hides names of hidden
forward senders. It does **not** change message texts (which can contain
names and @usernames), channel and group identifiers, or post signatures.
Pseudonymised data is still personal data under the GDPR. The fold-out text
*What exactly happens?* lists every replaced and unchanged field. Pseudonymised
files and folders get the suffix `_pseudonymized`.

### Research dataset (recommended export)

**Export research dataset** writes all tables as CSV into a new folder
`output/frog_dataset_<time>`, with `manifest.json` and a `README.md`
describing every file. Main files:

| File | Content |
|---|---|
| `messages.csv`, `message_versions.csv` | messages and all versions |
| `engagement_snapshots.csv` | engagement over time |
| `message_events.csv` | deletions, expiries, reappearances, moderation |
| `message_forwards.csv`, `message_urls.csv`, `message_mentions.csv`, `message_hashtags.csv` | references |
| `message_media.csv` | media metadata |
| `comments.csv`, `comment_threads.csv` | comments with their post |
| `channels.csv`, `channel_snapshots.csv`, `channel_events.csv` | channels over time |
| `peer_profiles.csv`, `peer_profile_versions.csv` | profiles |
| `id_gaps.csv`, `quality_channels.csv` | completeness and data quality per channel |
| `scrape_runs.csv`, `scrape_run_seeds.csv`, `scrape_run_channels.csv` | provenance |
| `snowball_waves.csv`, `snowball_candidates.csv` | snowball sampling |
| `load_frog.R`, `load_frog.py` | load all tables with one command |
| `recipes/` | ready-made text analyses (section 8) |

Options:

* **Include reconstructed messages:** forwarded copies of messages that were
  deleted or never seen, as a separate file `reconstructed_messages.csv`.
* **Redact content of messages deleted or expired after collection:** removes
  text and raw data of messages that later disappeared; the fact of deletion
  stays analysable. (The two options exclude each other. Read *Deleted
  messages: what do these options do?* and document your decision.)
* **Also write Parquet files:** typed, compressed copies of all tables, fast
  in R and Python.

Load the export:

```r
setwd("path/to/frog_dataset_…")
source("load_frog.R")
nrow(frog$messages)
```

```python
from load_frog import load_frog
frog = load_frog("path/to/frog_dataset_…")
frog["messages"].head()
```

### Exports in the version 1.0 format

Further down: export one channel or all channels as CSV or JSON (with or
without metadata), metadata of a channel as JSON, and Name-ID mappings as CSV.
These exports keep the 1.0 format (times in Europe/Berlin, "NA" for empty
fields) and **overwrite existing files** of the same name. Channels can also
be deleted here.

---

## 6. Networks and snowball sampling

Page **Networks**.

### Channel network

Nodes are channels and groups. An edge points from the chat that refers to
another chat to the chat it refers to: it **forwards** its posts, **links** to
it (`t.me/…`) or **mentions** it (`@name`). The weight is the number of
messages (each message counted once per target and type). Only collected
chats can be the source of an edge; chats you have not collected appear as
grey nodes.

Filters: edge types, date range, minimum messages per edge, *only between
collected chats*, *include unknown @names* (mentions that could not be matched
to a known chat). **Show network** draws the graph (the 150 most central
chats) and the table *Most central chats* with in- and out-degree, PageRank
and betweenness.

**Export for Gephi / R** writes `nodes.csv`, `edges.csv`, `network.gexf`
(Gephi), `network.graphml` (igraph, networkx, yEd), `manifest.json` and a
README into `output/frog_network_<time>`. The export always contains the
whole network.

Interpretation: a forward is a strong signal (the content is taken over);
links and mentions also include criticism. Out-degree describes the behaviour
of collected chats; in-degree of uncollected chats only counts references from
your sample.

### Snowball sampling

Section **Snowball sampling: find new channels** on the same page.

1. **Set the rule:** referred to by at least … collected chats and at least …
   messages, which references count (forwards, links, mentions), date range,
   maximum number of candidates, optionally *include unknown @names* and
   *propose earlier rejections again*.
2. **Find candidates** lists channels and groups your collected chats refer to
   but you have not collected yet.
3. Untick candidates you do not want, add an optional note and click **Save
   wave (accept checked, reject others)**. The rule, all candidates and every
   decision are stored.
4. Collect the accepted channels with **Scrape accepted channels now** or **Add
   to background monitoring**. No export or import is needed.
5. After collecting, find candidates again for the next wave.

*Saved waves and methods text* lists all waves and generates a methods
paragraph. Waves are included in the research dataset. A stricter rule (e.g.
at least 2 chats) keeps the sample focused; a rule of 1 chat grows it
quickly.

---

## 7. Diffusion: how posts spread

Page **Diffusion**. A **cascade** is one original post together with all
forwarded copies of it in your collected chats.

* **Largest cascades:** number of copies, number of chats, time to the first
  copy, to 50 % and 90 % of the copies, Telegram's own forward count of the
  original (all chats, where the original was collected), the first spreader
  and the text. Click a cascade for its timeline of copies.
* **Early spreaders:** chats that forward early, with the number of cascades in
  which they were the first of your chats, and their median lag.

Filters: publication period of the original, minimum number of copies, and
whether copies in the original channel itself count. **Export (CSV)** writes
`cascades.csv`, `cascade_copies.csv`, `adopters.csv`, `manifest.json` and a
README.

Limit: Telegram names the original channel in every forward, not the chat a
copy was taken from. F-R-O-G therefore shows *who* picked up a post and
*when*, but not the path along which it spread. Only copies in collected chats
are counted.

---

## 8. Explore and text analysis

### Explore page

Page **Explore**: a first look at the data before an analysis.

* Totals: posts, chats, period, shares with text, forwarded, with links, with
  media, edited and deleted.
* Activity per day, week (starting Monday) or month, with forwarded and later
  deleted posts and the median views (latest snapshot).
* Posting times by hour of day and weekday, **in UTC**.
* Most frequent link domains (Telegram links left out; they are in the
  network), hashtags and cashtags, forward sources, @mentions and media types.

Select chats and dates to narrow it down. Comments are left out unless you
tick *include comments* or select a discussion group. **Export (CSV)** writes
all tables into `output/frog_explore_<time>`.

### Text-analysis recipes

Every research dataset export contains a folder `recipes` with ready-to-run
scripts in R (quanteda) and Python (scikit-learn). No large language models
are used. Results are written to `recipes/results`.

| Script | Method |
|---|---|
| `01_word_frequencies` | most frequent words, overall and per channel |
| `02_keywords` | keyness (chi²): words typical of a channel compared with all others |
| `03_topics` | LDA topic model with top words, topic shares per post and per month |
| `04_dictionary` | dictionary analysis with `dictionary_example.csv` (edit it; `*` = any ending) |
| `05_term_trends` | share of posts per week that contain selected terms |

* **R** (R ≥ 4.1; packages readr, dplyr, quanteda, quanteda.textstats,
  stopwords, topicmodels): open a script in RStudio, choose *Session → Set
  Working Directory → To Source File Location*, run it.
* **Python** (`pip install pandas scikit-learn`): in `recipes/python`, run e.g.
  `python 01_word_frequencies.py`.

The shared preparation (`R/00_prepare.R`, `python/frog_corpus.py`) states the
corpus decisions: only posts with text; forwards and comments left out by
default; links and @mentions removed; identical texts kept once; texts shorter
than 20 characters dropped; German and English stop words
(`stopwords_de_en.txt`, extendable). Change them there and report them in your
methods section. Topic models and dictionaries need validation: read the
posts behind topics and dictionary hits, and compare several K and seeds.

---

## 9. Data management

Page **Data management**, for data management plans (DMP), GDPR documentation
and retention.

* **What is stored:** size of database and media folder, number of channels,
  groups, messages, comments, user profiles, and deleted messages whose content
  is still stored.
* **Data management report:** **Preview report** or **Save report to output
  folder** generates a Markdown report from the database (sources, volumes,
  periods, personal data categories, security measures, retention actions,
  sharing). Decisions F-R-O-G cannot know (purpose, legal basis, retention
  period, responsibilities) are marked *To be completed by the research team*.
  The report is not legal advice.
* **Retention and erasure:** nothing is deleted automatically. Choose an action,
  look at the preview (counts only), then type `DELETE` to apply it. Every
  applied action is logged. Afterwards the database file is rewritten so that
  erased content cannot be recovered from it. **Make a back-up first** if the
  data might still be needed.

| Action | Removes | Keeps |
|---|---|---|
| Erase content of deleted messages (N days after deletion) | text of all versions, raw data, links, mentions, hashtags, media files | existence, times, engagement, deletion event |
| Remove raw Telegram JSON | complete API responses | all structured columns |
| Minimise user profiles | names, usernames, phone numbers, profile photo IDs of users | IDs and account variables; bots keep their public names |
| Delete downloaded media files | files in the media folder | metadata and checksum |
| Erase one user (data subject request) | the user's messages' content, profile, mentions, references, media | only a pseudonym of the ID in the log |

---

## 10. Name-ID Mapper and Error Log

**Name-ID Mapper:** find a channel's ID from a reference (name or link), or
the name from a known ID (only for channels F-R-O-G has seen before). Needs a
logged-in account and no running job.

**Error Log:** errors during collection and in the program, with export as
CSV and a delete button. Look here first when something did not work.

---

## 11. Command line

The same functions are available without the window, e.g. for servers. Run
from the source code with `python -m frog <command> --help` for all options.

| Command | Purpose |
|---|---|
| `monitor` | collect channels repeatedly (login in the terminal on first start) |
| `background-run` | one background monitoring cycle (for cron, launchd, Task Scheduler) |
| `export` | research dataset (`--parquet`, pseudonymisation options) |
| `quality` | data-quality indicators per channel |
| `methods` | methods paragraph for a run |
| `dmp` | data management report |
| `retention` | preview or apply a retention or erasure action |
| `network` | network export for Gephi and R |
| `snowball` | propose candidates, save waves (`--accept`), methods text (`--report`) |
| `diffusion` | cascade export |
| `explore` | exploration tables |
| `recipes` | copy the text-analysis recipes into a folder |
| `import-legacy` | import F-R-O-G 1.0 data |

Example (headless monitoring every 30 minutes):

```bash
export FROG_API_ID=12345 FROG_API_HASH=abc...
python -m frog monitor --db data/frog.sqlite3 --session data/frog \
    --channels channels.txt --interval 30 --comments
```

---

## 12. Measurement notes and limits

* **Times are UTC** in the database, all new exports and the analysis pages.
  Only the version 1.0 exports convert to Europe/Berlin.
* **Engagement depends on when it was measured.** Compare posts at the same
  age (column `age_seconds` in `engagement_snapshots`), not at an arbitrary
  collection time.
* **Deleted means "no longer retrievable for this account"** while the channel
  is reachable. The deletion happened between the last time the message was
  seen and the time it was missing. Messages deleted before F-R-O-G first saw
  them leave gaps in the message IDs (`id_gaps.csv`); forwarded copies can
  sometimes reconstruct them.
* **Collection lag matters.** Messages deleted within minutes are only captured
  with frequent runs. `quality_channels.csv` reports the lag between
  publication and first collection.
* **Comments** are fetched when Telegram reports new ones for a fetched or
  re-checked post, so the re-check hours also decide how quickly late comments
  are found.
* **Account age:** Telegram does not provide registration dates. Exports
  contain `id_bucket` (user ID ÷ 10⁸) as a rough ordering only.
* **Networks and cascades** only see your sample: references from chats you
  did not collect are missing, and spreading paths are not observable.
* **Generated methods texts** (provenance, snowball, data management) describe
  what F-R-O-G did; check and complete them before publishing.

---

## 13. Troubleshooting

| Problem | What to do |
|---|---|
| Login code is rejected | Request a new code and enter only the newest one; check for two-step verification (password step) |
| Account shows a wait time | Telegram's rate limit. Wait, or add another account; collect fewer channels per run or use longer intervals |
| A channel fails with a connection error | F-R-O-G retries automatically; the next run fills the gap. Check the Error Log |
| Comments are empty | The channel has no linked discussion group, comments are switched off in *Measurement settings*, or the channel failed in that run |
| Background monitoring does not run | Check that you are logged in to Windows, an account is logged in, and the executable has not moved (save the schedule again) |
| Parquet option is greyed out | The build lacks the `pyarrow` package; CSV export works without it |
| An export overwrote old files | Only the version 1.0 exports overwrite; the research dataset and analysis exports always create a new, time-stamped folder |
