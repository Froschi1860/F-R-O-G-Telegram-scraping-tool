import { apiGet } from "./api.js"
import { openModal } from "./util.js"

// Paginated, searchable message browser (Data View). All filtering, search
// and sorting happens in the database; the browser only receives one page.

const MARK_START = "⁣[["
const MARK_END = "]]⁣"

let state = { page: 1, pages: 1 }
let channels = new Map()

const $ = id => document.getElementById(id)

const esc = value => String(value ?? "")
  .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
  .replaceAll('"', "&quot;").replaceAll("'", "&#39;")

const fmt = n => n === null || n === undefined ? "" : Number(n).toLocaleString()

const shortDate = iso => iso ? iso.slice(0, 16).replace("T", " ") : ""

const highlight = text => esc(text)
  .replaceAll(esc(MARK_START), "<mark>")
  .replaceAll(esc(MARK_END), "</mark>")

const truncate = (text, n = 280) => !text ? "" : text.length > n ? text.slice(0, n) + " …" : text

const channelName = row => row.channel_title || (row.channel_username ? "@" + row.channel_username : row.channel_id)

const loadChannels = async () => {
  const res = await apiGet("/data/channels-overview")
  if (res.status !== 200) return
  const select = $("browse-channel")
  res.channels.forEach(c => {
    channels.set(String(c.channel_id), c)
    const label = `${c.title || (c.username ? "@" + c.username : c.channel_id)}${c.is_discussion_group ? " (comments)" : ""} · ${fmt(c.messages)}`
    select.insertAdjacentHTML("beforeend", `<option value="${esc(c.channel_id)}">${esc(label)}</option>`)
  })
}

const showChannelInfo = () => {
  const c = channels.get($("browse-channel").value)
  if (!c) return $("browse-channel-info").textContent = ""
  const parts = [
    `ID ${c.channel_id}`,
    c.username ? "@" + c.username : null,
    `${fmt(c.messages)} messages`,
    c.deleted ? `${fmt(c.deleted)} deleted` : null,
    c.subscribers !== null ? `${fmt(c.subscribers)} subscribers (latest)` : null,
    c.first_message_utc ? `${c.first_message_utc.slice(0, 10)} – ${c.last_message_utc.slice(0, 10)}` : null,
    c.last_scraped_at ? `last scraped ${shortDate(c.last_scraped_at)}` : null,
    c.accessible === 0 ? "currently inaccessible" : null,
  ]
  $("browse-channel-info").textContent = parts.filter(Boolean).join(" · ")
}

const query = () => {
  const params = new URLSearchParams()
  const channel = $("browse-channel").value
  if (channel) params.append("channel_id", channel)
  const q = $("browse-q").value.trim()
  if (q) params.set("q", q)
  if ($("browse-from").value) params.set("from", $("browse-from").value)
  if ($("browse-to").value) params.set("to", $("browse-to").value)
  params.set("state", $("browse-state").value)
  params.set("sort", $("browse-sort").value)
  params.set("page", state.page)
  params.set("page_size", $("browse-page-size").value)
  return params
}

const badges = row => {
  const out = []
  if (row.disappearance_cause) out.push(`<span class="badge badge-deleted">${row.disappearance_cause === "ttl_expired" ? "expired" : "deleted"}</span>`)
  if (row.current_version > 1) out.push(`<span class="badge">edited v${row.current_version}</span>`)
  if (row.media_type) out.push(`<span class="badge">${esc(row.media_type)}</span>`)
  if (row.message_kind === "service") out.push(`<span class="badge">service</span>`)
  return out.join(" ")
}

const render = res => {
  state.pages = res.pages
  $("browse-info").textContent = res.total === 0 ? "No messages found." : `${fmt(res.total)} messages`
  $("browse-page-label").textContent = `Page ${fmt(res.page)} of ${fmt(res.pages)}`
  $("browse-prev").disabled = res.page <= 1
  $("browse-next").disabled = res.page >= res.pages
  $("browse-body").innerHTML = res.rows.map(row => `
    <tr>
      <td class="nowrap">${esc(shortDate(row.date_utc))}</td>
      <td>${esc(channelName(row))}</td>
      <td>${esc(row.message_id)}</td>
      <td class="browse-text">${row.snippet ? highlight(row.snippet) : esc(truncate(row.text))}</td>
      <td class="num">${fmt(row.views)}</td>
      <td class="num">${fmt(row.forwards)}</td>
      <td class="num">${fmt(row.reactions_total)}</td>
      <td>${badges(row)}</td>
      <td><button class="browse-details" data-channel="${esc(row.channel_id)}" data-message="${esc(row.message_id)}">Details</button></td>
    </tr>`).join("")
}

const search = async (page = 1) => {
  state.page = page
  $("browse-submit").disabled = true
  $("browse-info").textContent = "Searching…"
  const res = await apiGet(`/data/browse?${query()}`)
  $("browse-submit").disabled = false
  if (res.status !== 200) {
    $("browse-body").innerHTML = ""
    return $("browse-info").textContent = res.message || "Search failed."
  }
  render(res)
}

// Small line chart of views over message age (hours) for the details dialog.
const engagementChart = rows => {
  const points = rows.filter(r => r.views !== null && r.age_seconds !== null)
  if (points.length < 2) return ""
  const w = 420, h = 120, pad = 30
  const xs = points.map(p => p.age_seconds / 3600), ys = points.map(p => p.views)
  const xMax = Math.max(...xs) || 1, yMax = Math.max(...ys) || 1
  const x = v => pad + (w - 2 * pad) * v / xMax
  const y = v => h - pad + 10 - (h - 2 * pad) * v / yMax
  const line = points.map((p, i) => `${i ? "L" : "M"}${x(xs[i]).toFixed(1)},${y(ys[i]).toFixed(1)}`).join(" ")
  return `<svg class="engagement-chart" viewBox="0 0 ${w} ${h}" role="img" aria-label="Views over message age">
    <line x1="${pad}" y1="${h - pad + 10}" x2="${w - pad}" y2="${h - pad + 10}" stroke="#999"/>
    <line x1="${pad}" y1="10" x2="${pad}" y2="${h - pad + 10}" stroke="#999"/>
    <path d="${line}" fill="none" stroke="#4f9e3d" stroke-width="2"/>
    ${points.map((p, i) => `<circle cx="${x(xs[i]).toFixed(1)}" cy="${y(ys[i]).toFixed(1)}" r="3" fill="#4f9e3d"><title>${fmt(ys[i])} views after ${xs[i].toFixed(1)} h</title></circle>`).join("")}
    <text x="${pad}" y="${h - 2}" font-size="10">0 h</text>
    <text x="${w - pad}" y="${h - 2}" font-size="10" text-anchor="end">${xMax.toFixed(0)} h after publication</text>
    <text x="${pad + 4}" y="18" font-size="10">${fmt(yMax)} views</text>
  </svg>`
}

const table = (rows, columns) => rows.length === 0 ? "<p>None.</p>" : `
  <table class="detail-table"><thead><tr>${columns.map(c => `<th>${esc(c)}</th>`).join("")}</tr></thead>
  <tbody>${rows.map(r => `<tr>${columns.map(c => `<td>${esc(r[c])}</td>`).join("")}</tr>`).join("")}</tbody></table>`

const showDetails = async (channelId, messageId) => {
  const res = await apiGet(`/data/message?channel_id=${channelId}&message_id=${messageId}`)
  if (res.status !== 200) return openModal("Message", esc(res.message || "Not found."))
  const m = res.message
  const sections = [
    `<p><strong>${esc(shortDate(m.date_utc))} UTC</strong> · channel ${esc(m.channel_id)} · message ${esc(m.message_id)}${m.sender_peer_id ? ` · sender ${esc(m.sender_type)} ${esc(m.sender_peer_id)}` : ""}${m.post_author ? ` · signed ${esc(m.post_author)}` : ""}</p>`,
    `<div class="detail-text">${esc(m.text || "(no text)")}</div>`,
  ]
  if (m.disappearance_cause) sections.push(`<p class="badge-deleted">Disappeared (${esc(m.disappearance_cause)}), detected ${esc(shortDate(m.deleted_detected_at))} UTC.</p>`)
  if (res.comment_of.length) sections.push(`<p>Comment on post ${esc(res.comment_of[0].post_message_id)} of channel ${esc(res.comment_of[0].post_channel_id)}.</p>`)
  if (res.comment_thread.length) {
    const t = res.comment_thread[0]
    sections.push(`<p>Comments: ${fmt(t.comments_stored)} stored of ${fmt(t.replies_reported)} reported (${esc(t.status)}), in group ${esc(t.discussion_channel_id)}. Choose the group in the channel filter to read them.</p>`)
  }
  sections.push("<h4>Engagement over time</h4>", engagementChart(res.engagement),
    table(res.engagement, ["scraped_at", "age_seconds", "views", "forwards", "replies", "reactions_total", "timing_quality"]))
  if (res.versions.length > 1) sections.push("<h4>Versions (edits)</h4>", table(res.versions, ["version", "observed_at", "edit_date_utc", "text"]))
  if (res.events.length) sections.push("<h4>Events</h4>", table(res.events, ["event_type", "observed_at", "previous_seen_at"]))
  if (res.forward.length) sections.push("<h4>Forwarded from</h4>", table(res.forward, ["from_peer_type", "from_peer_id", "from_name", "orig_post_id", "orig_date_utc"]))
  if (res.urls.length) sections.push("<h4>Links</h4>", table(res.urls, ["domain", "url"]))
  if (res.media.length) sections.push("<h4>Media</h4>", table(res.media, ["category", "mime_type", "size_bytes", "duration_s", "download_status", "local_path"]))
  openModal(`Message ${esc(m.message_id)}`, sections.join(""))
}

$("browse-form").addEventListener("submit", e => { e.preventDefault(); search(1) })
$("browse-prev").addEventListener("click", () => search(Math.max(1, state.page - 1)))
$("browse-next").addEventListener("click", () => search(Math.min(state.pages, state.page + 1)))
$("browse-channel").addEventListener("change", () => { showChannelInfo(); search(1) })
$("browse-body").addEventListener("click", e => {
  const btn = e.target.closest(".browse-details")
  if (btn) showDetails(btn.dataset.channel, btn.dataset.message)
})

await loadChannels()
search(1)
