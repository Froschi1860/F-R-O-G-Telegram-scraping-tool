# Changelog

All notable changes to F-R-O-G. The user manual is in [docs/MANUAL.md](docs/MANUAL.md).

## [1.1.0] – 2026

F-R-O-G 1.1 turns the scraper into a measurement tool for computational social
science. The interface and the 1.0 exports stay as they were; data collected
with 1.0 is imported automatically on the first start.

### Data and measurement
- SQLite research database (WAL, full-text search) replaces TinyDB for channel data; all times stored in UTC
- Engagement (views, forwards, replies, reactions) as time-stamped snapshots with scheduled re-checks (default 1, 6, 24, 168 and 720 hours after publication)
- Edit history; deletions, self-destruct expiries and platform moderation recorded as separate events
- Completeness per channel: message ID gaps, collection lag, deletions by content type
- Reconstruction of deleted messages from forwarded copies (opt-in, separate export)
- Comments from linked discussion groups, with re-checks for edits and deletions
- Channel time series (subscribers, online count, linked group, reactions, slow mode, description)
- Profiles of users, groups and channels, versioned over time, without extra requests
- References per message: forward origins, links, mentions, hashtags, replies
- Media metadata always; optional media download with size limit
- Provenance log for every run and generated methods paragraphs

### Collection and login
- Monitoring while F-R-O-G is open; background monitoring via the Windows Task Scheduler while it is closed
- Live progress banner with an abort button for the whole job; automatic reconnect after short network drops
- Interrupted runs leave no gaps; measurement settings are saved
- Login step by step with two-step verification (cloud password) and code resend
- API hashes in the system credential store; deleting credentials also ends the Telegram session

### Exploring, analysing and exporting
- Data View: paginated message browser with full-text search, filters, sorting by engagement and a details view
- Research dataset export (CSV, optional Parquet) with manifest, README and loaders for R and Python
- Optional pseudonymisation of user identifiers at export (project key or one-time key)
- Networks page: forwards, links and mentions between chats, centrality measures, export for Gephi and R
- Snowball sampling with stored rules, waves and decisions
- Diffusion page: forward cascades and early spreaders
- Explore page: activity over time, posting times, top domains, hashtags, sources and mentions
- Text-analysis recipes in R and Python shipped with every export (no LLMs)
- Data management page: DMP/GDPR report and logged retention and erasure actions
- Command line interface for servers (`python -m frog --help`)

### Documentation and development
- User manual, rewritten README with publications using and citing F-R-O-G, `CITATION.cff`
- Typed code, automated tests and GitHub Actions on Windows and Ubuntu (Python 3.10–3.13)
- New dependencies: `pyarrow`, `keyring`, `tzdata`

## [1.0.0] – 2023

First public release: collect public channels and groups (complete or for a
time window) with several accounts in parallel, Name-ID Mapper, Data View with
CSV and JSON exports, error log.
