import { apiGet, apiPost } from "./api.js"

const $ = id => document.getElementById(id)
const esc = value => String(value ?? "")
  .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;")
const fmt = (n, d = 0) => n === null || n === undefined ? "–" : Number(n).toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: d })
const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

const params = () => {
  const p = new URLSearchParams()
  for (const option of $("ex-chats").selectedOptions) p.append("chat", option.value)
  if ($("ex-from").value) p.set("from", $("ex-from").value)
  if ($("ex-to").value) p.set("to", $("ex-to").value)
  p.set("bucket", $("ex-bucket").value)
  p.set("top", $("ex-top").value || "20")
  p.set("include_comments", $("ex-comments").checked)
  return p
}

// Vertical bars; series = [{key, color, label}] stacked from the bottom.
const bars = (rows, labels, series, { w = 900, h = 240, every = 1 } = {}) => {
  if (rows.length === 0) return "<p>No posts with these settings.</p>"
  const pad = { l: 48, r: 10, t: 14, b: 34 }
  const max = Math.max(1, ...rows.map(r => r[series[0].key]))
  const step = (w - pad.l - pad.r) / rows.length
  const bw = Math.max(1, step * 0.8)
  const y = v => h - pad.b - (h - pad.t - pad.b) * v / max
  let out = `<svg class="explore-chart" viewBox="0 0 ${w} ${h}" role="img">`
  out += `<line x1="${pad.l}" y1="${h - pad.b}" x2="${w - pad.r}" y2="${h - pad.b}" stroke="#999"/>`
  out += `<text x="${pad.l - 6}" y="${pad.t + 4}" font-size="11" text-anchor="end">${fmt(max)}</text>`
  out += `<text x="${pad.l - 6}" y="${h - pad.b}" font-size="11" text-anchor="end">0</text>`
  rows.forEach((row, i) => {
    const x = pad.l + i * step + (step - bw) / 2
    const title = `${labels[i]}: ` + series.map(s => `${s.label} ${fmt(row[s.key])}`).join(", ")
    for (const s of series) {
      const v = row[s.key] || 0
      out += `<rect x="${x.toFixed(1)}" y="${y(v).toFixed(1)}" width="${bw.toFixed(1)}" height="${(h - pad.b - y(v)).toFixed(1)}" fill="${s.color}"><title>${esc(title)}</title></rect>`
    }
    if (i % every === 0) out += `<text x="${(x + bw / 2).toFixed(1)}" y="${h - pad.b + 14}" font-size="10" text-anchor="middle">${esc(labels[i])}</text>`
  })
  return out + "</svg>"
}

const legend = series => `<div class="explore-legend">${series.map(s => `<span><i style="background:${s.color}"></i>${esc(s.label)}</span>`).join("")}</div>`

const table = (rows, cells, columns) => rows.map(r => `<tr>${cells(r)}</tr>`).join("") || `<tr><td colspan="${columns}">–</td></tr>`

const render = res => {
  const t = res.totals
  const share = n => t.messages ? ` (${fmt(100 * n / t.messages, 1)} %)` : ""
  $("ex-totals").innerHTML = `<dl>
    <dt>Posts</dt><dd>${fmt(t.messages)} in ${fmt(t.chats)} chat(s)</dd>
    <dt>Period</dt><dd>${esc((t.first_utc || "–").slice(0, 10))} – ${esc((t.last_utc || "–").slice(0, 10))}</dd>
    <dt>With text</dt><dd>${fmt(t.with_text)}${share(t.with_text)}</dd>
    <dt>Forwarded</dt><dd>${fmt(t.forwarded)}${share(t.forwarded)}</dd>
    <dt>With links</dt><dd>${fmt(t.with_links)}${share(t.with_links)}</dd>
    <dt>With media</dt><dd>${fmt(t.with_media)}${share(t.with_media)}</dd>
    <dt>Edited / deleted</dt><dd>${fmt(t.edited)} / ${fmt(t.deleted)}</dd></dl>`
  const series = [
    { key: "messages", color: "#8fbf7f", label: "posts" },
    { key: "forwarded", color: "#3d7a2e", label: "of which forwarded" },
    { key: "deleted", color: "#c0504d", label: "deleted later" },
  ]
  const every = Math.ceil(res.activity.length / 14)
  $("ex-activity").innerHTML = legend(series) + bars(res.activity, res.activity.map(a => a.period), series, { every })
  const single = [{ key: "n", color: "#4f9e3d", label: "posts" }]
  $("ex-hours").innerHTML = bars(res.hours_utc.map(n => ({ n })), res.hours_utc.map((_, h) => String(h)), single, { w: 460, h: 200, every: 3 })
  $("ex-weekdays").innerHTML = bars(res.weekdays.map(n => ({ n })), WEEKDAYS, single, { w: 300, h: 200 })
  const counts = r => `<td class="num">${fmt(r.messages)}</td><td class="num">${fmt(r.chats)}</td>`
  $("ex-domains").innerHTML = table(res.domains, r => `<td>${esc(r.domain)}</td>${counts(r)}`, 3)
  $("ex-hashtags").innerHTML = table(res.hashtags, r => `<td>${r.kind === "cashtag" ? "$" : "#"}${esc(r.tag)}</td>${counts(r)}`, 3)
  $("ex-sources").innerHTML = table(res.forward_sources, r => `<td>${esc(r.title || r.channel_id)}</td>${counts(r)}`, 3)
  $("ex-mentions").innerHTML = table(res.mentions, r => `<td>@${esc(r.username)}</td>${counts(r)}`, 3)
  $("ex-media").innerHTML = table(res.media, r => `<td>${esc(r.media_type)}</td><td class="num">${fmt(r.messages)}</td>`, 2)
}

$("ex-form").addEventListener("submit", async e => {
  e.preventDefault()
  $("ex-info").textContent = "Computing…"
  const res = await apiGet(`/analysis/explore/overview?${params()}`)
  if (res.status !== 200) return $("ex-info").textContent = res.message || "Error."
  $("ex-info").textContent = ""
  render(res)
})

$("ex-export").addEventListener("click", async () => {
  $("ex-info").textContent = "Exporting…"
  const res = await apiPost(`/analysis/explore/export?${params()}`, {})
  $("ex-info").textContent = res.status === 201 ? `Exported: ${res.path}` : (res.message || "Error.")
})

const chats = await apiGet("/analysis/explore/chats")
$("ex-chats").innerHTML = (chats.chats || []).map(c =>
  `<option value="${c.channel_id}">${esc(c.title || c.channel_id)}${c.discussion_group ? " (comments)" : ""} – ${fmt(c.messages)}</option>`).join("")
$("ex-form").requestSubmit()
