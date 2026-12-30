import { apiGet, apiPost } from "./api.js"

const $ = id => document.getElementById(id)
const esc = value => String(value ?? "")
  .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;")
const fmt = (n, d = 0) => n === null || n === undefined ? "–" : Number(n).toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: d })
const hours = h => h === null || h === undefined ? "–" : h < 1 ? `${fmt(h * 60)} min` : h < 48 ? `${fmt(h, 1)} h` : `${fmt(h / 24, 1)} d`
const chat = (title, id) => esc(title || id)

const params = () => {
  const p = new URLSearchParams()
  if ($("df-from").value) p.set("from", $("df-from").value)
  if ($("df-to").value) p.set("to", $("df-to").value)
  p.set("min_size", $("df-min").value || "2")
  p.set("include_self", $("df-self").checked)
  return p
}

// Step chart: cumulative copies over hours since the original.
const curve = points => {
  if (points.length === 0) return ""
  const w = 640, h = 220, pad = 40
  const maxX = Math.max(points[points.length - 1][0], 0.01), maxY = points[points.length - 1][1]
  const x = v => pad + (w - 2 * pad) * v / maxX
  const y = v => h - pad - (h - 2 * pad) * v / maxY
  let path = `M${x(0)},${y(0)}`
  for (const [hx, n] of points) path += ` L${x(hx).toFixed(1)},${y(n - 1).toFixed(1)} L${x(hx).toFixed(1)},${y(n).toFixed(1)}`
  return `<svg class="engagement-chart" viewBox="0 0 ${w} ${h}" role="img" aria-label="Copies over time">
    <line x1="${pad}" y1="${h - pad}" x2="${w - pad}" y2="${h - pad}" stroke="#999"/>
    <line x1="${pad}" y1="${pad}" x2="${pad}" y2="${h - pad}" stroke="#999"/>
    <path d="${path}" fill="none" stroke="#4f9e3d" stroke-width="2"/>
    <text x="${pad}" y="${h - pad + 16}" font-size="11">0 h</text>
    <text x="${w - pad}" y="${h - pad + 16}" font-size="11" text-anchor="end">${esc(hours(maxX))} after publication</text>
    <text x="${pad + 4}" y="${pad - 6}" font-size="11">${maxY} copies</text>
  </svg>`
}

const showDetail = async key => {
  const p = params()
  p.set("key", key)
  const res = await apiGet(`/analysis/cascade?${p}`)
  if (res.status !== 200) return $("df-detail").textContent = res.message || "Error."
  $("df-detail").innerHTML = `<h4>${chat(res.source_title, res.source_channel_id)}, post ${res.source_post_id}</h4>
    <div class="detail-text">${esc(res.text || "(no text)")}</div>
    ${curve(res.curve)}
    <table class="detail-table"><thead><tr><th>#</th><th>Chat</th><th>Forwarded (UTC)</th><th>after</th><th class="num">Views</th></tr></thead><tbody>
    ${res.copies.map(c => `<tr><td>${c.rank}</td><td>${chat(c.title, c.channel_id)}</td><td>${esc(c.date_utc.slice(0, 16).replace("T", " "))}</td><td>${hours(c.lag_seconds / 3600)}</td><td class="num">${fmt(c.views)}</td></tr>`).join("")}
    </tbody></table>`
  $("df-detail").scrollIntoView({ behavior: "smooth", block: "start" })
}

const render = res => {
  const s = res.summary
  $("df-summary").innerHTML = `<dl>
    <dt>Cascades</dt><dd>${fmt(s.cascades)} from ${fmt(s.sources)} source channel(s)</dd>
    <dt>Copies</dt><dd>${fmt(s.copies)} in ${fmt(s.adopting_chats)} chat(s)</dd>
    <dt>Copies per cascade</dt><dd>median ${fmt(s.size_median, 1)}, max ${fmt(s.size_max)}</dd>
    <dt>Time to first copy</dt><dd>median ${hours(s.lag_first_median_h)}</dd></dl>`
  $("df-table").innerHTML = res.cascades.map(c => `<tr data-key="${esc(c.cascade)}">
    <td>${chat(c.source_title, c.source_channel_id)} <span class="badge">#${c.source_post_id}</span></td>
    <td class="nowrap">${esc(c.original_date_utc.slice(0, 16).replace("T", " "))}</td>
    <td class="num">${fmt(c.size)}</td><td class="num">${fmt(c.reach)}</td>
    <td class="num">${hours(c.lag_first_h)}</td><td class="num">${hours(c.lag_50pct_h)}</td><td class="num">${hours(c.lag_90pct_h)}</td>
    <td class="num">${fmt(c.original_forwards_reported)}</td>
    <td>${chat(c.first_spreader_title, c.first_spreader)}</td>
    <td class="browse-text">${esc((c.text || "").slice(0, 120))}</td></tr>`).join("") || `<tr><td colspan="10">No cascades with these settings.</td></tr>`
  $("df-adopters").innerHTML = res.adopters.map(a => `<tr>
    <td>${chat(a.title, a.channel_id)}</td><td class="num">${fmt(a.copies)}</td><td class="num">${fmt(a.cascades)}</td>
    <td class="num">${fmt(a.first_spreader)}</td><td class="num">${fmt(100 * a.first_share, 1)} %</td><td class="num">${hours(a.lag_median_h)}</td></tr>`).join("")
  $("df-detail").innerHTML = ""
}

$("df-form").addEventListener("submit", async e => {
  e.preventDefault()
  $("df-info").textContent = "Computing…"
  const res = await apiGet(`/analysis/cascades?${params()}`)
  if (res.status !== 200) return $("df-info").textContent = res.message || "Error."
  $("df-info").textContent = res.cascades.length >= 200 ? "Showing the 200 largest cascades; the export contains all." : ""
  render(res)
})

$("df-table").addEventListener("click", e => {
  const row = e.target.closest("tr[data-key]")
  if (row) showDetail(row.dataset.key)
})

$("df-export").addEventListener("click", async () => {
  const res = await apiPost(`/analysis/cascades/export?${params()}`, {})
  $("df-info").textContent = res.status === 201 ? `Exported (cascades.csv, cascade_copies.csv, adopters.csv): ${res.path}` : (res.message || "Error.")
})

$("df-form").requestSubmit()
