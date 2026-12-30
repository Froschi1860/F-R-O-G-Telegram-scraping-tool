import { apiGet, apiPost } from "./api.js"

const WORD = window.FROG_CONFIRMATION_WORD || "DELETE"
const $ = id => document.getElementById(id)
const esc = value => String(value ?? "")
  .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
  .replaceAll('"', "&quot;").replaceAll("'", "&#39;")
const fmt = n => Number(n || 0).toLocaleString()
const mb = bytes => `${(Number(bytes || 0) / 1e6).toLocaleString(undefined, { maximumFractionDigits: 1 })} MB`

const ACTIONS = [
  {
    kind: "erase_deleted_content",
    title: "Erase content of deleted messages",
    days: { label: "Deleted on Telegram at least … days ago (0 = all)", value: 30 },
    text: "For messages and comments that disappeared from Telegram: removes the text of all versions, the raw JSON, links, mentions, hashtags and downloaded media files. Kept: that the message existed, its timestamps, engagement figures and the deletion event, so deletion analyses stay possible. Use this if your retention plan says deleted content must not be kept.",
  },
  {
    kind: "strip_raw_json",
    title: "Remove raw Telegram JSON",
    days: { label: "Observed at least … days ago (0 = all)", value: 0 },
    text: "Replaces the complete Telegram API answers (message versions, profile versions, channel snapshots) by an erasure marker. All structured columns stay; the v1.0-style per-channel export then contains only text and ID for these messages. Data minimisation once you are sure you do not need fields FROG does not extract.",
  },
  {
    kind: "minimise_user_profiles",
    title: "Minimise user profiles",
    days: { label: "Profile last seen at least … days ago (0 = all)", value: 0 },
    text: "Removes usernames, first and last names, phone numbers and profile photo IDs of users (bots keep their public names). User IDs and account variables (premium, verified, scam, …) stay. Applies to stored data; profiles observed later are stored as usual.",
  },
  {
    kind: "delete_media_files",
    title: "Delete downloaded media files",
    days: { label: "Downloaded at least … days ago (0 = all)", value: 0 },
    text: "Deletes media files from the media folder. Media metadata (type, size, duration, SHA-256 hash) stays.",
  },
  {
    kind: "erase_user",
    title: "Erase one user (data subject request)",
    user: true,
    text: "Erases everything stored about one Telegram user: text of their messages and comments, their ID as sender, their profile and all profile versions, mentions of them, forward and reply references, their media files and the raw JSON of every message containing their ID. The log records only a pseudonym of the ID. Enter the numeric user ID or a @username seen in stored profiles.",
  },
]

const COUNT_LABELS = {
  messages: "messages", message_versions: "message versions", message_urls: "links",
  message_mentions: "mentions", message_hashtags: "hashtags", media_file_names: "media file names",
  media_files: "media files on disk", peer_profiles: "profiles", peer_profile_versions: "profile versions",
  channel_snapshots: "channel snapshots", messages_of_user: "messages of the user",
  message_versions_of_user: "versions of the user's messages", raw_json_mentioning_user: "raw JSON containing the ID",
  derived_rows_of_user_messages: "links/mentions/hashtags in the user's messages", mentions_of_user: "mentions of the user",
  forwards_from_user: "forwards from the user", replies_to_user: "replies to the user",
}

const loadOverview = async () => {
  const res = await apiGet("/data-management/overview")
  if (res.status !== 200) return
  const f = res.facts
  const items = [
    ["Database", mb(f.database_bytes)],
    ["Media files", `${fmt(f.media_downloaded)} (${mb(f.media_bytes)})`],
    ["Channels", fmt(f.channels)],
    ["Discussion groups", fmt(f.discussion_groups)],
    ["Messages", fmt(f.messages)],
    ["Comments", fmt(f.comments)],
    ["User profiles", `${fmt(f.users_profiles)} (${fmt(f.users_with_names)} with names)`],
    ["Deleted on Telegram, content held", fmt(f.disappeared_with_content)],
    ["Content erased", fmt(f.content_erased)],
    ["Collection runs", fmt(f.runs)],
  ]
  $("dm-facts").innerHTML = `<dl>${items.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>`
  $("dm-log").innerHTML = res.log.length === 0 ? "<p>No actions carried out yet.</p>" : `
    <table class="detail-table"><thead><tr><th>Date (UTC)</th><th>Action</th><th>Parameters</th><th>Affected</th><th>Note</th></tr></thead><tbody>
    ${res.log.map(e => `<tr><td>${esc(e.performed_at.slice(0, 16).replace("T", " "))}</td><td>${esc(e.action)}</td><td>${esc(e.parameters_json)}</td>
      <td>${esc(Object.entries(JSON.parse(e.affected_json)).filter(([, v]) => v).map(([k, v]) => `${COUNT_LABELS[k] || k}: ${v}`).join(", ") || "nothing")}</td><td>${esc(e.note || "")}</td></tr>`).join("")}
    </tbody></table>`
}

const renderActions = () => {
  $("dm-actions").innerHTML = ACTIONS.map(a => `
    <fieldset class="dm-action" data-kind="${a.kind}">
      <legend>${esc(a.title)}</legend>
      <p>${esc(a.text)}</p>
      ${a.days ? `<label>${esc(a.days.label)} <input type="number" min="0" step="1" class="dm-days" value="${a.days.value}"></label>` : ""}
      ${a.user ? `<label>User ID or @username <input type="text" class="dm-user"></label>` : ""}
      <label>Note for the log (optional) <input type="text" class="dm-note" maxlength="500" placeholder="e.g. DMP §5, retention 12 months"></label>
      <div><button class="dm-preview">Preview</button></div>
      <div class="dm-result"></div>
      <div class="dm-apply" hidden>
        <label>Type ${esc(WORD)} to confirm <input type="text" class="dm-confirm" autocomplete="off"></label>
        <button class="dm-apply-btn" disabled>Apply</button>
      </div>
    </fieldset>`).join("")
}

const body = (box, apply) => {
  const out = { action: box.dataset.kind, apply }
  const days = box.querySelector(".dm-days")
  if (days) out.older_than_days = Number(days.value)
  const user = box.querySelector(".dm-user")
  if (user) out.user = user.value
  const note = box.querySelector(".dm-note").value.trim()
  if (note) out.note = note
  if (apply) out.confirmation = box.querySelector(".dm-confirm").value
  return out
}

const countsHtml = counts => {
  const rows = Object.entries(counts)
  const total = rows.reduce((s, [, v]) => s + v, 0)
  if (total === 0) return "<p>Nothing to do: no stored data match.</p>"
  return `<ul>${rows.filter(([, v]) => v).map(([k, v]) => `<li>${esc(COUNT_LABELS[k] || k)}: <strong>${fmt(v)}</strong></li>`).join("")}</ul>`
}

$("dm-actions").addEventListener("click", async e => {
  const box = e.target.closest(".dm-action")
  if (!box) return
  const result = box.querySelector(".dm-result")
  if (e.target.classList.contains("dm-preview")) {
    result.textContent = "Counting…"
    const res = await apiPost("/data-management/retention", body(box, false))
    if (res.status !== 200) {
      box.querySelector(".dm-apply").hidden = true
      return result.textContent = res.message || "Error."
    }
    result.innerHTML = `<p>Preview (nothing changed yet):</p>${countsHtml(res.counts)}`
    const any = Object.values(res.counts).some(v => v > 0)
    box.querySelector(".dm-apply").hidden = !any
    box.querySelector(".dm-confirm").value = ""
    box.querySelector(".dm-apply-btn").disabled = true
  }
  if (e.target.classList.contains("dm-apply-btn")) {
    e.target.disabled = true
    result.textContent = "Applying… (the database file is rewritten; this can take a while)"
    const res = await apiPost("/data-management/retention", body(box, true))
    if (res.status !== 200) return result.textContent = res.message || "Error."
    result.innerHTML = `<p>Done (log entry ${esc(res.log_id)}).</p>${countsHtml(res.counts)}${res.files_deleted ? `<p>${fmt(res.files_deleted)} files deleted (${mb(res.bytes_freed)}).</p>` : ""}`
    box.querySelector(".dm-apply").hidden = true
    loadOverview()
  }
})

$("dm-actions").addEventListener("input", e => {
  const box = e.target.closest(".dm-action")
  if (!box) return
  if (e.target.classList.contains("dm-confirm")) {
    box.querySelector(".dm-apply-btn").disabled = e.target.value !== WORD
  } else if (!e.target.classList.contains("dm-note")) {
    // Parameters changed: the preview no longer matches.
    box.querySelector(".dm-apply").hidden = true
    box.querySelector(".dm-result").textContent = ""
  }
})

$("dm-report-preview").addEventListener("click", async () => {
  const res = await apiGet("/data-management/report")
  if (res.status !== 200) return $("dm-report-info").textContent = res.message || "Error."
  $("dm-report-text").textContent = res.markdown
  $("dm-report-text").hidden = false
})

$("dm-report-save").addEventListener("click", async () => {
  const res = await apiPost("/data-management/report", {})
  $("dm-report-info").textContent = res.status === 201 ? `Saved: ${res.path}` : (res.message || "Error.")
})

renderActions()
loadOverview()
