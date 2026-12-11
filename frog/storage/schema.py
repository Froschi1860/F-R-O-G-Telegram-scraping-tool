"""Versioned SQL schema of the FROG research database.

Conventions
-----------
* All timestamps are TEXT in UTC, fixed-width ``YYYY-MM-DDTHH:MM:SS.ffffffZ``
  (see :mod:`frog.collection.timeutil`); lexicographic order = time order.
* Identifiers are stored exactly as delivered by Telegram (``*_peer_type`` +
  ``*_peer_id`` for users, chats and channels alike). Pseudonymisation is an
  export option, see :mod:`frog.storage.privacy`.
* Derived network tables (forwards, URLs, mentions, hashtags) always reflect
  the *current* version of a message; earlier versions stay available in
  ``message_versions.raw_json``.

Never edit a released migration: add a new one instead.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_NAME_RE = re.compile(r"^[a-z0-9_]+$")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    def __post_init__(self) -> None:
        if not _NAME_RE.match(self.name):
            raise ValueError(f"invalid migration name {self.name!r}")


_BASELINE = """
CREATE TABLE settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Provenance -------------------------------------------------------------

CREATE TABLE scrape_runs (
    run_id                       TEXT PRIMARY KEY,
    run_type                     TEXT NOT NULL
        CHECK (run_type IN ('scrape', 'recheck', 'legacy_import')),
    status                       TEXT NOT NULL
        CHECK (status IN ('running', 'completed', 'completed_with_errors',
                          'aborted', 'failed')),
    started_at                   TEXT NOT NULL,
    finished_at                  TEXT,
    tool_version                 TEXT NOT NULL,
    git_commit                   TEXT,
    python_version               TEXT NOT NULL,
    telethon_version             TEXT,
    sqlite_version               TEXT NOT NULL,
    platform                     TEXT NOT NULL,
    storage_timezone             TEXT NOT NULL DEFAULT 'UTC',
    config_json                  TEXT NOT NULL,
    accounts_json                TEXT NOT NULL DEFAULT '[]',
    notes                        TEXT
);

CREATE TABLE scrape_run_seeds (
    run_id      TEXT NOT NULL REFERENCES scrape_runs (run_id) ON DELETE CASCADE,
    position    INTEGER NOT NULL,
    channel_ref TEXT NOT NULL,
    added_at    TEXT NOT NULL,
    PRIMARY KEY (run_id, position)
);

CREATE TABLE scrape_run_channels (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id              TEXT NOT NULL REFERENCES scrape_runs (run_id) ON DELETE CASCADE,
    channel_id          INTEGER NOT NULL,
    account_key         TEXT,
    started_at          TEXT NOT NULL,
    finished_at         TEXT,
    status              TEXT NOT NULL
        CHECK (status IN ('running', 'completed', 'aborted', 'private',
                          'flood_wait', 'failed')),
    stop_reason         TEXT,
    watermark_before    INTEGER,
    watermark_after     INTEGER,
    new_messages        INTEGER NOT NULL DEFAULT 0,
    refetched_messages  INTEGER NOT NULL DEFAULT 0,
    rechecked_messages  INTEGER NOT NULL DEFAULT 0,
    edited_messages     INTEGER NOT NULL DEFAULT 0,
    deleted_messages    INTEGER NOT NULL DEFAULT 0,
    reappeared_messages INTEGER NOT NULL DEFAULT 0,
    moderation_changes  INTEGER NOT NULL DEFAULT 0,
    error_type          TEXT,
    error_message       TEXT
);
CREATE INDEX idx_run_channels_run ON scrape_run_channels (run_id);
CREATE INDEX idx_run_channels_channel ON scrape_run_channels (channel_id, started_at);

CREATE TABLE legacy_imports (
    source_sha256    TEXT PRIMARY KEY,
    source_path      TEXT NOT NULL,
    source_size      INTEGER NOT NULL,
    source_mtime_ns  INTEGER NOT NULL,
    imported_at      TEXT NOT NULL,
    run_id           TEXT REFERENCES scrape_runs (run_id) ON DELETE SET NULL,
    channels         INTEGER NOT NULL,
    messages         INTEGER NOT NULL,
    skipped_messages INTEGER NOT NULL,
    name_id_mappings INTEGER NOT NULL
);

-- Channels ---------------------------------------------------------------

CREATE TABLE channels (
    channel_id         INTEGER PRIMARY KEY,
    username           TEXT,
    title              TEXT,
    accessible         INTEGER NOT NULL DEFAULT 1 CHECK (accessible IN (0, 1)),
    first_seen_at      TEXT NOT NULL,
    last_access_at     TEXT,
    last_scraped_at    TEXT,
    last_msg_id        INTEGER NOT NULL DEFAULT 0,
    legacy_last_access TEXT
);

CREATE TABLE channel_refs (
    channel_id    INTEGER NOT NULL REFERENCES channels (channel_id) ON DELETE CASCADE,
    channel_ref   TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    PRIMARY KEY (channel_id, channel_ref)
);

CREATE TABLE name_id_map (
    channel_ref TEXT PRIMARY KEY,
    channel_id  INTEGER NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE INDEX idx_name_id_map_channel ON name_id_map (channel_id);

-- Messages ---------------------------------------------------------------

CREATE TABLE messages (
    row_id              INTEGER PRIMARY KEY,
    channel_id          INTEGER NOT NULL REFERENCES channels (channel_id) ON DELETE CASCADE,
    message_id          INTEGER NOT NULL,
    message_kind        TEXT NOT NULL CHECK (message_kind IN ('message', 'service')),
    date_utc            TEXT NOT NULL,
    first_seen_at       TEXT NOT NULL,
    first_seen_run_id   TEXT REFERENCES scrape_runs (run_id) ON DELETE SET NULL,
    last_seen_at        TEXT NOT NULL,
    current_version     INTEGER NOT NULL,
    content_hash        TEXT NOT NULL,
    edit_date_utc       TEXT,
    text                TEXT,
    media_type          TEXT,
    grouped_id          INTEGER,
    post_author         TEXT,
    sender_type         TEXT,
    sender_peer_id      INTEGER,
    via_bot_id          INTEGER,
    reply_to_msg_id     INTEGER,
    reply_to_top_id     INTEGER,
    reply_to_peer_type  TEXT,
    reply_to_peer_id    INTEGER,
    replies_channel_id  INTEGER,
    service_action      TEXT,
    moderation_json     TEXT,
    deleted_detected_at TEXT,
    deleted_run_id      TEXT REFERENCES scrape_runs (run_id) ON DELETE SET NULL,
    UNIQUE (channel_id, message_id)
);
CREATE INDEX idx_messages_date ON messages (channel_id, date_utc);
CREATE INDEX idx_messages_reply ON messages (channel_id, reply_to_msg_id);
CREATE INDEX idx_messages_sender ON messages (sender_type, sender_peer_id);

CREATE TABLE message_versions (
    channel_id    INTEGER NOT NULL,
    message_id    INTEGER NOT NULL,
    version       INTEGER NOT NULL,
    observed_at   TEXT NOT NULL,
    run_id        TEXT REFERENCES scrape_runs (run_id) ON DELETE SET NULL,
    edit_date_utc TEXT,
    content_hash  TEXT NOT NULL,
    text          TEXT,
    raw_format    TEXT NOT NULL,
    raw_json      TEXT NOT NULL,
    PRIMARY KEY (channel_id, message_id, version),
    FOREIGN KEY (channel_id, message_id)
        REFERENCES messages (channel_id, message_id) ON DELETE CASCADE
);

CREATE TABLE engagement_snapshots (
    snapshot_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id      INTEGER NOT NULL,
    message_id      INTEGER NOT NULL,
    run_id          TEXT REFERENCES scrape_runs (run_id) ON DELETE SET NULL,
    scraped_at      TEXT NOT NULL,
    age_seconds     INTEGER NOT NULL,
    timing_quality  TEXT NOT NULL CHECK (timing_quality IN ('exact', 'legacy_upper_bound')),
    source          TEXT NOT NULL
        CHECK (source IN ('initial', 'refetch', 'recheck', 'legacy_import')),
    views           INTEGER,
    forwards        INTEGER,
    replies         INTEGER,
    reactions_total INTEGER,
    reactions_json  TEXT,
    FOREIGN KEY (channel_id, message_id)
        REFERENCES messages (channel_id, message_id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX uq_snapshots_run ON engagement_snapshots (channel_id, message_id, run_id);
CREATE INDEX idx_snapshots_age ON engagement_snapshots (channel_id, message_id, age_seconds);

CREATE TABLE message_events (
    event_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id       INTEGER NOT NULL,
    message_id       INTEGER NOT NULL,
    event_type       TEXT NOT NULL
        CHECK (event_type IN ('edited', 'deleted', 'reappeared', 'moderation_changed')),
    observed_at      TEXT NOT NULL,
    previous_seen_at TEXT,
    run_id           TEXT REFERENCES scrape_runs (run_id) ON DELETE SET NULL,
    detail_json      TEXT,
    FOREIGN KEY (channel_id, message_id)
        REFERENCES messages (channel_id, message_id) ON DELETE CASCADE
);
CREATE INDEX idx_events_message ON message_events (channel_id, message_id, observed_at);
CREATE INDEX idx_events_type ON message_events (event_type, observed_at);

-- Network structures (current version) -------------------------------------

CREATE TABLE message_forwards (
    channel_id           INTEGER NOT NULL,
    message_id           INTEGER NOT NULL,
    from_peer_type       TEXT,
    from_peer_id         INTEGER,
    from_name            TEXT,
    orig_post_id         INTEGER,
    orig_date_utc        TEXT,
    post_author          TEXT,
    saved_from_peer_type TEXT,
    saved_from_peer_id   INTEGER,
    saved_from_msg_id    INTEGER,
    imported             INTEGER NOT NULL DEFAULT 0 CHECK (imported IN (0, 1)),
    psa_type             TEXT,
    PRIMARY KEY (channel_id, message_id),
    FOREIGN KEY (channel_id, message_id)
        REFERENCES messages (channel_id, message_id) ON DELETE CASCADE
);
CREATE INDEX idx_forwards_origin ON message_forwards (from_peer_type, from_peer_id, orig_post_id);

CREATE TABLE message_urls (
    channel_id    INTEGER NOT NULL,
    message_id    INTEGER NOT NULL,
    position      INTEGER NOT NULL,
    source        TEXT NOT NULL CHECK (source IN ('text', 'text_link', 'webpage', 'button')),
    url           TEXT NOT NULL,
    domain        TEXT,
    tg_username   TEXT,
    tg_post_id    INTEGER,
    tg_channel_id INTEGER,
    tg_invite     INTEGER NOT NULL DEFAULT 0 CHECK (tg_invite IN (0, 1)),
    PRIMARY KEY (channel_id, message_id, position),
    FOREIGN KEY (channel_id, message_id)
        REFERENCES messages (channel_id, message_id) ON DELETE CASCADE
);
CREATE INDEX idx_urls_domain ON message_urls (domain);
CREATE INDEX idx_urls_tg_username ON message_urls (tg_username);

CREATE TABLE message_mentions (
    channel_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    position   INTEGER NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN ('username', 'user')),
    username   TEXT,
    user_id    INTEGER,
    CHECK ((kind = 'username' AND username IS NOT NULL)
        OR (kind = 'user' AND user_id IS NOT NULL)),
    PRIMARY KEY (channel_id, message_id, position),
    FOREIGN KEY (channel_id, message_id)
        REFERENCES messages (channel_id, message_id) ON DELETE CASCADE
);
CREATE INDEX idx_mentions_username ON message_mentions (username);
CREATE INDEX idx_mentions_user ON message_mentions (user_id);

CREATE TABLE message_hashtags (
    channel_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    position   INTEGER NOT NULL,
    kind       TEXT NOT NULL CHECK (kind IN ('hashtag', 'cashtag')),
    tag        TEXT NOT NULL,
    PRIMARY KEY (channel_id, message_id, position),
    FOREIGN KEY (channel_id, message_id)
        REFERENCES messages (channel_id, message_id) ON DELETE CASCADE
);
CREATE INDEX idx_hashtags_tag ON message_hashtags (tag);

-- Convenience views for researchers working directly with SQL / R / pandas -----

CREATE VIEW v_engagement_latest AS
SELECT s.*
FROM engagement_snapshots AS s
WHERE s.snapshot_id = (
    SELECT s2.snapshot_id
    FROM engagement_snapshots AS s2
    WHERE s2.channel_id = s.channel_id AND s2.message_id = s.message_id
    ORDER BY s2.scraped_at DESC, s2.snapshot_id DESC
    LIMIT 1
);

CREATE VIEW v_forward_edges AS
SELECT f.from_peer_id AS source_channel_id,
       f.channel_id   AS target_channel_id,
       f.orig_post_id AS source_message_id,
       f.message_id   AS target_message_id,
       f.orig_date_utc,
       m.date_utc     AS forwarded_at_utc
FROM message_forwards AS f
JOIN messages AS m USING (channel_id, message_id)
WHERE f.from_peer_type = 'channel';
"""

_FULLTEXT = """
CREATE VIRTUAL TABLE messages_fts USING fts5 (
    text,
    content = 'messages',
    content_rowid = 'row_id',
    tokenize = 'unicode61 remove_diacritics 2'
);
INSERT INTO messages_fts (messages_fts) VALUES ('rebuild');

CREATE TRIGGER messages_fts_insert AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts (rowid, text) VALUES (new.row_id, new.text);
END;
CREATE TRIGGER messages_fts_delete AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts (messages_fts, rowid, text) VALUES ('delete', old.row_id, old.text);
END;
CREATE TRIGGER messages_fts_update AFTER UPDATE OF text ON messages BEGIN
    INSERT INTO messages_fts (messages_fts, rowid, text) VALUES ('delete', old.row_id, old.text);
    INSERT INTO messages_fts (rowid, text) VALUES (new.row_id, new.text);
END;
"""


_PROFILES = """
-- Profiles of users, groups and channels attached to collected messages.
-- Descriptive fields are versioned; volatile fields hold the latest value.

CREATE TABLE peer_profiles (
    peer_type          TEXT NOT NULL CHECK (peer_type IN ('user', 'chat', 'channel')),
    peer_id            INTEGER NOT NULL,
    first_seen_at      TEXT NOT NULL,
    first_seen_run_id  TEXT REFERENCES scrape_runs (run_id) ON DELETE SET NULL,
    last_seen_at       TEXT NOT NULL,
    current_version    INTEGER NOT NULL,
    profile_hash       TEXT NOT NULL,
    username           TEXT,
    usernames_json     TEXT,
    first_name         TEXT,
    last_name          TEXT,
    title              TEXT,
    phone              TEXT,
    is_bot             INTEGER,
    is_verified        INTEGER,
    is_premium         INTEGER,
    is_scam            INTEGER,
    is_fake            INTEGER,
    is_deleted         INTEGER,
    is_restricted      INTEGER,
    is_support         INTEGER,
    is_forbidden       INTEGER,
    restriction_json   TEXT,
    has_photo          INTEGER,
    photo_id           INTEGER,
    lang_code          TEXT,
    is_broadcast       INTEGER,
    is_megagroup       INTEGER,
    is_gigagroup       INTEGER,
    is_forum           INTEGER,
    has_signatures     INTEGER,
    has_linked_chat    INTEGER,
    has_geo            INTEGER,
    noforwards         INTEGER,
    join_to_send       INTEGER,
    join_request       INTEGER,
    is_deactivated     INTEGER,
    date_utc           TEXT,
    is_min             INTEGER NOT NULL,
    participants_count INTEGER,
    bot_active_users   INTEGER,
    boost_level        INTEGER,
    status_kind        TEXT,
    last_online_utc    TEXT,
    status_observed_at TEXT,
    PRIMARY KEY (peer_type, peer_id)
);
CREATE INDEX idx_profiles_username ON peer_profiles (username);

CREATE TABLE peer_profile_versions (
    peer_type          TEXT NOT NULL,
    peer_id            INTEGER NOT NULL,
    version            INTEGER NOT NULL,
    observed_at        TEXT NOT NULL,
    run_id             TEXT REFERENCES scrape_runs (run_id) ON DELETE SET NULL,
    profile_hash       TEXT NOT NULL,
    username           TEXT,
    usernames_json     TEXT,
    first_name         TEXT,
    last_name          TEXT,
    title              TEXT,
    phone              TEXT,
    is_bot             INTEGER,
    is_verified        INTEGER,
    is_premium         INTEGER,
    is_scam            INTEGER,
    is_fake            INTEGER,
    is_deleted         INTEGER,
    is_restricted      INTEGER,
    is_support         INTEGER,
    is_forbidden       INTEGER,
    restriction_json   TEXT,
    has_photo          INTEGER,
    photo_id           INTEGER,
    lang_code          TEXT,
    is_broadcast       INTEGER,
    is_megagroup       INTEGER,
    is_gigagroup       INTEGER,
    is_forum           INTEGER,
    has_signatures     INTEGER,
    has_linked_chat    INTEGER,
    has_geo            INTEGER,
    noforwards         INTEGER,
    join_to_send       INTEGER,
    join_request       INTEGER,
    is_deactivated     INTEGER,
    date_utc           TEXT,
    raw_json           TEXT NOT NULL,
    PRIMARY KEY (peer_type, peer_id, version),
    FOREIGN KEY (peer_type, peer_id)
        REFERENCES peer_profiles (peer_type, peer_id) ON DELETE CASCADE
);

ALTER TABLE scrape_run_channels ADD COLUMN profiles_new INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scrape_run_channels ADD COLUMN profiles_changed INTEGER NOT NULL DEFAULT 0;
"""


_EPHEMERALITY = """
-- Self-destructing messages: disappearance after ttl_period is 'expired'.
ALTER TABLE messages ADD COLUMN ttl_period INTEGER;
ALTER TABLE messages ADD COLUMN disappearance_cause TEXT
    CHECK (disappearance_cause IN ('deleted', 'ttl_expired'));

-- SQLite cannot alter CHECK constraints: rebuild message_events with 'expired'.
CREATE TABLE message_events_v4 (
    event_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id       INTEGER NOT NULL,
    message_id       INTEGER NOT NULL,
    event_type       TEXT NOT NULL
        CHECK (event_type IN ('edited', 'deleted', 'expired', 'reappeared',
                              'moderation_changed')),
    observed_at      TEXT NOT NULL,
    previous_seen_at TEXT,
    run_id           TEXT REFERENCES scrape_runs (run_id) ON DELETE SET NULL,
    detail_json      TEXT,
    FOREIGN KEY (channel_id, message_id)
        REFERENCES messages (channel_id, message_id) ON DELETE CASCADE
);
INSERT INTO message_events_v4
    SELECT event_id, channel_id, message_id, event_type, observed_at,
           previous_seen_at, run_id, detail_json
    FROM message_events;
DROP TABLE message_events;
ALTER TABLE message_events_v4 RENAME TO message_events;
CREATE INDEX idx_events_message ON message_events (channel_id, message_id, observed_at);
CREATE INDEX idx_events_type ON message_events (event_type, observed_at);
UPDATE messages SET disappearance_cause = 'deleted' WHERE deleted_detected_at IS NOT NULL;

ALTER TABLE scrape_run_channels ADD COLUMN expired_messages INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scrape_run_channels ADD COLUMN media_downloaded INTEGER NOT NULL DEFAULT 0;

-- Channel-level history: a channel vanishing is an event, not just a flag.
CREATE TABLE channel_events (
    event_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id  INTEGER NOT NULL REFERENCES channels (channel_id) ON DELETE CASCADE,
    event_type  TEXT NOT NULL CHECK (event_type IN ('inaccessible', 'accessible')),
    reason      TEXT,
    observed_at TEXT NOT NULL,
    run_id      TEXT REFERENCES scrape_runs (run_id) ON DELETE SET NULL,
    detail_json TEXT
);
CREATE INDEX idx_channel_events ON channel_events (channel_id, observed_at);

-- Media metadata (always) and optional local copies.
CREATE TABLE message_media (
    channel_id      INTEGER NOT NULL,
    message_id      INTEGER NOT NULL,
    category        TEXT NOT NULL,
    tg_file_kind    TEXT NOT NULL CHECK (tg_file_kind IN ('photo', 'document')),
    tg_file_id      INTEGER NOT NULL,
    mime_type       TEXT,
    size_bytes      INTEGER,
    duration_s      REAL,
    width           INTEGER,
    height          INTEGER,
    file_name       TEXT,
    download_status TEXT NOT NULL DEFAULT 'not_requested'
        CHECK (download_status IN ('not_requested', 'downloaded', 'skipped_type',
                                   'skipped_size', 'failed', 'unavailable')),
    sha256          TEXT,
    local_path      TEXT,
    downloaded_at   TEXT,
    error           TEXT,
    PRIMARY KEY (channel_id, message_id),
    FOREIGN KEY (channel_id, message_id)
        REFERENCES messages (channel_id, message_id) ON DELETE CASCADE
);
CREATE INDEX idx_media_file ON message_media (tg_file_kind, tg_file_id);
CREATE INDEX idx_media_sha ON message_media (sha256);

-- IDs never observed between two observed messages of a channel
-- (deleted before collection, or not collected yet).
CREATE VIEW v_id_gaps AS
SELECT channel_id,
       prev_id + 1           AS gap_start,
       message_id - 1        AS gap_end,
       message_id - prev_id - 1 AS missing_ids
FROM (
    SELECT channel_id, message_id,
           LAG(message_id) OVER (PARTITION BY channel_id ORDER BY message_id) AS prev_id
    FROM messages
)
WHERE prev_id IS NOT NULL AND message_id - prev_id > 1;

-- "Digital zombies": forwarded copies of messages of collected channels that
-- were never observed or have disappeared in the original channel.
CREATE VIEW v_reconstructable_messages AS
SELECT f.from_peer_id         AS channel_id,
       f.orig_post_id         AS message_id,
       f.orig_date_utc        AS date_utc,
       CASE WHEN o.message_id IS NULL THEN 'never_observed'
            WHEN o.disappearance_cause = 'ttl_expired' THEN 'expired'
            ELSE 'deleted' END AS original_status,
       f.channel_id           AS copy_channel_id,
       f.message_id           AS copy_message_id,
       c.first_seen_at        AS copy_first_seen_at,
       c.deleted_detected_at  AS copy_deleted_detected_at,
       c.text                 AS text,
       c.media_type           AS media_type
FROM message_forwards AS f
JOIN messages AS c ON c.channel_id = f.channel_id AND c.message_id = f.message_id
JOIN channels AS ch ON ch.channel_id = f.from_peer_id
LEFT JOIN messages AS o ON o.channel_id = f.from_peer_id AND o.message_id = f.orig_post_id
WHERE f.from_peer_type = 'channel'
  AND f.orig_post_id IS NOT NULL
  AND (o.message_id IS NULL OR o.deleted_detected_at IS NOT NULL);
"""

# Baustein 2: comments from linked discussion groups, channel-level snapshots.
_COMMENTS = """
-- Comments are stored as ordinary messages of the discussion group
-- (channel_id = discussion group); this table links each channel post to its
-- comment thread and keeps the incremental state per thread.
CREATE TABLE comment_threads (
    channel_id            INTEGER NOT NULL,
    message_id            INTEGER NOT NULL,
    discussion_channel_id INTEGER NOT NULL,
    discussion_top_id     INTEGER,
    max_seen_id           INTEGER NOT NULL DEFAULT 0,
    replies_reported      INTEGER,
    comments_stored       INTEGER NOT NULL DEFAULT 0,
    first_fetched_at      TEXT NOT NULL,
    last_fetched_at       TEXT NOT NULL,
    last_run_id           TEXT REFERENCES scrape_runs (run_id) ON DELETE SET NULL,
    status                TEXT NOT NULL
        CHECK (status IN ('complete', 'limited', 'partial', 'unavailable')),
    PRIMARY KEY (channel_id, message_id),
    FOREIGN KEY (channel_id, message_id)
        REFERENCES messages (channel_id, message_id) ON DELETE CASCADE
);
CREATE INDEX idx_threads_discussion
    ON comment_threads (discussion_channel_id, discussion_top_id);

-- Channel-level time series (one row per channel and run): subscribers etc.
CREATE TABLE channel_snapshots (
    snapshot_id              INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id               INTEGER NOT NULL
        REFERENCES channels (channel_id) ON DELETE CASCADE,
    observed_at              TEXT NOT NULL,
    run_id                   TEXT REFERENCES scrape_runs (run_id) ON DELETE SET NULL,
    participants_count       INTEGER,
    online_count             INTEGER,
    admins_count             INTEGER,
    kicked_count             INTEGER,
    banned_count             INTEGER,
    linked_chat_id           INTEGER,
    pinned_msg_id            INTEGER,
    slowmode_seconds         INTEGER,
    ttl_period               INTEGER,
    boosts_applied           INTEGER,
    reactions_mode           TEXT,
    available_reactions_json TEXT,
    about                    TEXT,
    raw_json                 TEXT NOT NULL
);
CREATE INDEX idx_channel_snapshots ON channel_snapshots (channel_id, observed_at);

ALTER TABLE scrape_run_channels ADD COLUMN comments_new INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scrape_run_channels ADD COLUMN comment_threads INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scrape_run_channels ADD COLUMN comments_rechecked INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scrape_run_channels ADD COLUMN comments_deleted INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scrape_run_channels ADD COLUMN channel_snapshot INTEGER NOT NULL DEFAULT 0;
-- Optional steps that were skipped (JSON object step -> reason, e.g. flood wait).
ALTER TABLE scrape_run_channels ADD COLUMN skipped_steps_json TEXT;

-- One row per comment with the channel post it belongs to. Direct replies
-- to the thread start carry its ID in reply_to_msg_id, nested replies in
-- reply_to_top_id.
CREATE VIEW v_comments AS
SELECT t.channel_id                 AS post_channel_id,
       t.message_id                 AS post_message_id,
       m.channel_id                 AS discussion_channel_id,
       m.message_id                 AS comment_id,
       m.date_utc,
       m.first_seen_at,
       m.text,
       m.media_type,
       m.sender_type,
       m.sender_peer_id,
       m.reply_to_msg_id,
       m.reply_to_top_id,
       CASE WHEN m.reply_to_top_id IS NULL THEN 1 ELSE 0 END AS direct_reply,
       m.edit_date_utc,
       m.current_version,
       m.deleted_detected_at,
       m.disappearance_cause
FROM comment_threads AS t
JOIN messages AS m
  ON m.channel_id = t.discussion_channel_id
 AND COALESCE(m.reply_to_top_id, m.reply_to_msg_id) = t.discussion_top_id;
"""

# Baustein 2: retention / erasure (GDPR storage limitation, data subject
# requests) and an accountability log of every such action.
_DATA_MANAGEMENT = """
ALTER TABLE messages ADD COLUMN content_erased_at TEXT;

-- SQLite cannot alter CHECK constraints: rebuild message_media with 'erased'.
CREATE TABLE message_media_v6 (
    channel_id      INTEGER NOT NULL,
    message_id      INTEGER NOT NULL,
    category        TEXT NOT NULL,
    tg_file_kind    TEXT NOT NULL CHECK (tg_file_kind IN ('photo', 'document')),
    tg_file_id      INTEGER NOT NULL,
    mime_type       TEXT,
    size_bytes      INTEGER,
    duration_s      REAL,
    width           INTEGER,
    height          INTEGER,
    file_name       TEXT,
    download_status TEXT NOT NULL DEFAULT 'not_requested'
        CHECK (download_status IN ('not_requested', 'downloaded', 'skipped_type',
                                   'skipped_size', 'failed', 'unavailable',
                                   'erased')),
    sha256          TEXT,
    local_path      TEXT,
    downloaded_at   TEXT,
    error           TEXT,
    PRIMARY KEY (channel_id, message_id),
    FOREIGN KEY (channel_id, message_id)
        REFERENCES messages (channel_id, message_id) ON DELETE CASCADE
);
INSERT INTO message_media_v6 SELECT * FROM message_media;
DROP TABLE message_media;
ALTER TABLE message_media_v6 RENAME TO message_media;
CREATE INDEX idx_media_file ON message_media (tg_file_kind, tg_file_id);
CREATE INDEX idx_media_sha ON message_media (sha256);

-- Accountability (Art. 5(2) GDPR): what was deleted or minimised, when, how
-- much. Parameters never contain user IDs in clear text (pseudonym instead).
CREATE TABLE data_management_log (
    action_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    action        TEXT NOT NULL,
    parameters_json TEXT NOT NULL,
    performed_at  TEXT NOT NULL,
    affected_json TEXT NOT NULL,
    tool_version  TEXT NOT NULL,
    note          TEXT
);
"""

# Reconstruction: a never-observed original is only a deletion candidate if
# its ID lies inside the range of IDs collected from that channel. Originals
# older (or newer) than the collected range were simply not collected.
_RECONSTRUCTION_RANGE = """
DROP VIEW v_reconstructable_messages;
CREATE VIEW v_reconstructable_messages AS
SELECT f.from_peer_id         AS channel_id,
       f.orig_post_id         AS message_id,
       f.orig_date_utc        AS date_utc,
       CASE WHEN o.message_id IS NOT NULL AND o.disappearance_cause = 'ttl_expired'
                THEN 'expired'
            WHEN o.message_id IS NOT NULL THEN 'deleted'
            WHEN f.orig_post_id BETWEEN r.min_id AND r.max_id THEN 'missing_in_range'
            ELSE 'outside_collected_range' END AS original_status,
       f.channel_id           AS copy_channel_id,
       f.message_id           AS copy_message_id,
       c.first_seen_at        AS copy_first_seen_at,
       c.deleted_detected_at  AS copy_deleted_detected_at,
       c.text                 AS text,
       c.media_type           AS media_type
FROM message_forwards AS f
JOIN messages AS c ON c.channel_id = f.channel_id AND c.message_id = f.message_id
JOIN channels AS ch ON ch.channel_id = f.from_peer_id
LEFT JOIN (
    SELECT channel_id, MIN(message_id) AS min_id, MAX(message_id) AS max_id
    FROM messages GROUP BY channel_id
) AS r ON r.channel_id = f.from_peer_id
LEFT JOIN messages AS o ON o.channel_id = f.from_peer_id AND o.message_id = f.orig_post_id
WHERE f.from_peer_type = 'channel'
  AND f.orig_post_id IS NOT NULL
  AND (o.message_id IS NULL OR o.deleted_detected_at IS NOT NULL);
"""

# Snowball sampling: every wave with its rules, candidates and decisions, so
# the sample can be documented and reproduced.
_SNOWBALL = """
CREATE TABLE snowball_waves (
    wave_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at       TEXT NOT NULL,
    rules_json       TEXT NOT NULL,
    collected_chats  INTEGER NOT NULL,
    candidates       INTEGER NOT NULL,
    accepted         INTEGER NOT NULL,
    tool_version     TEXT NOT NULL,
    note             TEXT
);

CREATE TABLE snowball_candidates (
    wave_id          INTEGER NOT NULL REFERENCES snowball_waves (wave_id) ON DELETE CASCADE,
    node             TEXT NOT NULL,
    channel_id       INTEGER,
    username         TEXT,
    title            TEXT,
    referring_chats  INTEGER NOT NULL,
    messages         INTEGER NOT NULL,
    forward_messages INTEGER NOT NULL,
    link_messages    INTEGER NOT NULL,
    mention_messages INTEGER NOT NULL,
    first_utc        TEXT,
    last_utc         TEXT,
    meets_rules      INTEGER NOT NULL CHECK (meets_rules IN (0, 1)),
    decision         TEXT NOT NULL CHECK (decision IN ('accepted', 'rejected')),
    reference        TEXT,
    PRIMARY KEY (wave_id, node)
);
CREATE INDEX idx_snowball_node ON snowball_candidates (node);
"""

MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, "baseline", _BASELINE),
    Migration(2, "fulltext_fts5", _FULLTEXT),
    Migration(3, "peer_profiles", _PROFILES),
    Migration(4, "ephemerality", _EPHEMERALITY),
    Migration(5, "comments_channel_snapshots", _COMMENTS),
    Migration(6, "data_management", _DATA_MANAGEMENT),
    Migration(7, "reconstruction_range", _RECONSTRUCTION_RANGE),
    Migration(8, "snowball_sampling", _SNOWBALL),
)
