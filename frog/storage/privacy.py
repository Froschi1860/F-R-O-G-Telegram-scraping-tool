"""Export-time pseudonymisation: options, rules and the user-facing explanation.

FROG stores data exactly as delivered by Telegram. Whether identifiers are
pseudonymised is decided by the researcher **per export**, because exports
are what may leave the research team or get published.

The explanation shown in the Data View and written into every pseudonymised
export is generated from :data:`EXPLANATION`, so interface, export README and
code cannot drift apart.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from frog.collection.pseudonymize import KEY_BYTES, METHOD_DESCRIPTION, Pseudonymizer

KEY_MODE_PROJECT = "project"
KEY_MODE_ONE_TIME = "one_time"
KEY_MODES = frozenset({KEY_MODE_PROJECT, KEY_MODE_ONE_TIME})

PSEUDONYMIZED_FIELDS: tuple[str, ...] = (
    "messages.sender_peer_id (if sender_type = 'user')",
    "messages.reply_to_peer_id (if reply_to_peer_type = 'user')",
    "comments.sender_peer_id (commenters, if sender_type = 'user')",
    "channel_snapshots.raw_json: user IDs (e.g. recent join requesters)",
    "message_forwards.from_peer_id / saved_from_peer_id (if the peer is a user)",
    "message_forwards.from_name (hidden forward senders)",
    "message_mentions.user_id",
    "message_versions.raw_json: every user_id, inviter_id and users list, hidden "
    "forward names, contact cards (phone, names, vCard removed)",
    "channel metadata: channel_users",
    "peer_profiles / peer_profile_versions for users: peer_id pseudonymised; username, "
    "usernames, first and last name, phone, profile photo ID and raw JSON removed "
    "(bots keep username and name, because bots are services, not persons)",
)

NOT_PSEUDONYMIZED: tuple[str, ...] = (
    "Message texts, including any @usernames, names or phone numbers written in them",
    "Usernames in message_mentions and Telegram links (t.me/...) in message_urls",
    "Channel and group IDs, usernames and titles",
    "Signatures of channel posts (post_author), which may be names of real persons",
    "Bot IDs (via_bot_id), media identifiers and file names, URLs, engagement figures, "
    "timestamps",
    "Profiles of channels and groups (titles, usernames, flags, member counts)",
    "Comment texts and channel descriptions (about), which may contain names",
    "Account variables of users: bot, premium, verified, scam, fake, deleted, "
    "restricted and support flags, language, online status and the coarse ID bucket",
)


@dataclass(frozen=True)
class ExplanationSection:
    title: str
    items: tuple[str, ...]


EXPLANATION: tuple[ExplanationSection, ...] = (
    ExplanationSection(
        "Your database is never changed",
        (
            "FROG always stores the original Telegram identifiers locally. This "
            "option only changes the files that are written by an export.",
            "Without this option, exports contain the original Telegram user IDs.",
        ),
    ),
    ExplanationSection(
        "What is replaced when pseudonymisation is on",
        (
            "Every Telegram user ID becomes a pseudonym of the form u_ followed by "
            "20 hexadecimal characters: senders in groups and comment threads, users "
            "as forward origin, mentions of users without a username, replies to "
            "users in other chats, and all user IDs inside the raw message JSON "
            "(including reaction and replier lists and service messages such as "
            "'user joined').",
            "Names of hidden forward senders (people who do not allow their account "
            "to be linked in forwards) become n_ pseudonyms.",
            "Contact cards shared as media lose phone number, first and last name "
            "and vCard.",
            "The same user always receives the same pseudonym within an export, so "
            "user counts, networks and longitudinal analyses keep working.",
            "Method: HMAC-SHA256 keyed hash, truncated to 80 bits. A plain hash "
            "would not be sufficient because Telegram IDs are enumerable numbers.",
        ),
    ),
    ExplanationSection(
        "User profiles",
        (
            "FROG stores the profiles Telegram sends together with the messages "
            "(no extra requests): flags such as bot, premium, verified, scam, fake, "
            "deleted and restricted, language, online status, names and usernames. "
            "Changes are kept as versions.",
            "In pseudonymised exports the user ID becomes the same u_ pseudonym as in "
            "all other tables, so profile variables can be joined to messages. Names, "
            "usernames, phone numbers, profile photo IDs and the raw profile JSON are "
            "removed. Bots keep username and name.",
            "id_bucket is the user ID divided by 100 million (rounded down). User IDs "
            "grow roughly with registration time (observed, not documented by "
            "Telegram), so the bucket keeps a coarse account-age ordering without "
            "revealing the ID. FROG does not convert it into dates because no "
            "validated calibration exists; it is exported in both modes.",
        ),
    ),
    ExplanationSection(
        "What is NOT changed",
        tuple(f"{item}." for item in NOT_PSEUDONYMIZED),
    ),
    ExplanationSection(
        "Key option: project key",
        (
            "Pseudonyms are computed with the secret key in "
            "AppData/storage/pseudonymization.key.",
            "Every export with the project key uses identical pseudonyms, so "
            "datasets exported at different times can be joined.",
            "Whoever holds the key file can check whether a known Telegram ID "
            "belongs to a pseudonym. Never publish or pass on the key together "
            "with the data.",
        ),
    ),
    ExplanationSection(
        "Key option: one-time key",
        (
            "A random key is created for this export and discarded immediately "
            "afterwards.",
            "Pseudonyms cannot be traced back and cannot be linked to any other "
            "export, not even by you. 'Export all channels' counts as one export.",
        ),
    ),
    ExplanationSection(
        "Legal status",
        (
            "Pseudonymised data remain personal data under the GDPR (Art. 4(5)): "
            "message texts can identify people, and with the project key "
            "re-identification is possible. Pseudonymisation is a safeguard in the "
            "sense of Art. 89 GDPR, not anonymisation.",
            "Clarify publication with your data protection officer or ethics board.",
        ),
    ),
    ExplanationSection(
        "Always applied",
        (
            "Your own collecting accounts (phone numbers) are never stored in the "
            "research database; provenance logs only contain a_ labels.",
        ),
    ),
)


DELETION_EXPLANATION: tuple[ExplanationSection, ...] = (
    ExplanationSection(
        "Why this matters",
        (
            "Telegram messages are ephemeral: authors, admins and bots delete "
            "messages, groups use self-destruct timers. Deletions are frequent, "
            "happen early and are not random, which biases content and network "
            "analyses (Buehling 2023, Communication Methods and Measures).",
            "FROG keeps messages it has observed and marks later disappearances "
            "(deleted or expired). Messages deleted before FROG saw them appear as "
            "gaps in the message IDs (file id_gaps.csv, quality_channels.csv).",
        ),
    ),
    ExplanationSection(
        "Option: include reconstructed messages (digital zombies)",
        (
            "Forwarded copies keep the original channel and message ID and survive "
            "the deletion of the original. FROG finds such copies of missing "
            "messages in your collected channels and exports them in "
            "reconstructed_messages.csv, clearly separated from observed messages.",
            "Read the column original_status: 'deleted' and 'expired' were observed "
            "and disappeared later; 'missing_in_range' lies in an ID gap of the "
            "collected range (probably deleted before collection); "
            "'outside_collected_range' is older or newer than what you collected "
            "from that channel and says nothing about deletion.",
            "Ethics: authors deleted these messages. Their restoration touches the "
            "right to erasure (Art. 17 GDPR); Art. 17(3)(d) allows exceptions for "
            "scientific research only insofar as erasure would seriously impair "
            "the research objectives. Decide and document this per project.",
        ),
    ),
    ExplanationSection(
        "Option: redact content of disappeared messages",
        (
            "Removes text, raw JSON and media file names of messages that were "
            "deleted or expired after FROG observed them. IDs, timestamps, type, "
            "engagement and the fact of deletion stay, so analyses of deletion "
            "remain possible without re-publishing deleted content.",
            "Cannot be combined with reconstructed messages.",
        ),
    ),
)

MEDIA_EXPLANATION: tuple[ExplanationSection, ...] = (
    ExplanationSection(
        "Always stored (no download)",
        (
            "Type, MIME type, size, duration, dimensions, file name and Telegram's "
            "file ID of every photo and document. The file ID stays the same when "
            "a file is forwarded or re-posted, so identical media can be traced "
            "across channels without downloading anything.",
        ),
    ),
    ExplanationSection(
        "Optional: download files",
        (
            "Only the selected types up to the maximum size are downloaded, each "
            "file once (stored by SHA-256 in AppData/media). Deleted messages lose "
            "their media on Telegram; local copies preserve them.",
            "Caution: channels studied for extremism may contain illegal content "
            "(e.g. terrorist propaganda, depictions of abuse). Possessing such "
            "files can be a criminal offence. Clarify secure storage and legal "
            "grounds with your institution before switching this on; prefer "
            "narrow type and size limits.",
        ),
    ),
)


def sections_markdown(title: str, sections: tuple[ExplanationSection, ...]) -> str:
    lines = [f"# {title}", ""]
    for section in sections:
        lines += [f"## {section.title}", ""]
        lines += [f"- {item}" for item in section.items]
        lines.append("")
    return "\n".join(lines)


def explanation_markdown() -> str:
    lines = ["# Pseudonymisation of this export", ""]
    for section in EXPLANATION:
        lines += [f"## {section.title}", ""]
        lines += [f"- {item}" for item in section.items]
        lines.append("")
    return "\n".join(lines)


class ExportPrivacyError(ValueError):
    """Invalid pseudonymisation options for an export."""


@dataclass(frozen=True)
class ExportPrivacy:
    """Pseudonymisation settings of one export action."""

    pseudonymizer: Pseudonymizer | None = None
    key_mode: str | None = None

    @classmethod
    def disabled(cls) -> ExportPrivacy:
        return cls()

    @classmethod
    def from_options(
        cls, *, pseudonymize: bool, key_mode: str | None, project_key_path: str | Path
    ) -> ExportPrivacy:
        if not pseudonymize:
            return cls.disabled()
        mode = key_mode or KEY_MODE_PROJECT
        if mode not in KEY_MODES:
            raise ExportPrivacyError(f"unknown key mode {mode!r}")
        if mode == KEY_MODE_PROJECT:
            return cls(Pseudonymizer.load_or_create(project_key_path), mode)
        return cls(Pseudonymizer(secrets.token_bytes(KEY_BYTES)), mode)

    @property
    def enabled(self) -> bool:
        return self.pseudonymizer is not None

    @property
    def file_suffix(self) -> str:
        return "_pseudonymized" if self.enabled else ""

    def manifest(self) -> dict[str, Any]:
        if self.pseudonymizer is None:
            return {
                "pseudonymized": False,
                "note": "Original Telegram identifiers (no pseudonymisation).",
            }
        return {
            "pseudonymized": True,
            "key_mode": self.key_mode,
            # A fingerprint of a discarded one-time key would only invite confusion.
            "key_fingerprint": (
                self.pseudonymizer.fingerprint
                if self.key_mode == KEY_MODE_PROJECT
                else None
            ),
            "method": METHOD_DESCRIPTION,
            "pseudonymized_fields": list(PSEUDONYMIZED_FIELDS),
            "not_pseudonymized": list(NOT_PSEUDONYMIZED),
        }

    # Value transformations -----------------------------------------------------

    def user(self, user_id: Any) -> Any:
        if self.pseudonymizer is None or user_id is None:
            return user_id
        return self.pseudonymizer.user(int(user_id))

    def peer(self, peer_type: Any, peer_id: Any) -> Any:
        if peer_type == "user":
            return self.user(peer_id)
        return peer_id

    def hidden_name(self, name: Any) -> Any:
        if self.pseudonymizer is None or not isinstance(name, str) or not name:
            return name
        return self.pseudonymizer.name(name)

    def raw(self, data: Mapping[str, Any]) -> Any:
        if self.pseudonymizer is None:
            return dict(data)
        return self.pseudonymizer.scrub(data)

    def raw_json(self, text: str) -> str:
        if self.pseudonymizer is None:
            return text
        return json.dumps(
            self.pseudonymizer.scrub(json.loads(text)),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
