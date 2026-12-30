import { apiGet, apiPost } from "./api.js"

const $ = id => document.getElementById(id)
const esc = value => String(value ?? "")
  .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;")
const fmt = n => Number(n ?? 0).toLocaleString()

let lastRules = null
let lastRefs = []

const rules = () => ({
  min_chats: Number($("sb-min-chats").value),
  min_messages: Number($("sb-min-messages").value),
  max_candidates: Number($("sb-max").value),
  types: [...document.querySelectorAll(".sb-type:checked")].map(b => b.value).join(","),
  from: $("sb-from").value || "",
  to: $("sb-to").value || "",
  include_unresolved: $("sb-unresolved").checked,
  include_rejected: $("sb-rejected").checked,
})

const name = c => c.title ? `${c.title}${c.username ? " (@" + c.username + ")" : ""}` : (c.username ? "@" + c.username : c.node)

const loadWaves = async () => {
  const res = await apiGet("/analysis/snowball/waves")
  if (res.status !== 200) return
  $("sb-waves").innerHTML = res.waves.length === 0 ? "<p>No waves saved yet.</p>" :
    `<table class="detail-table"><thead><tr><th>Wave</th><th>Date (UTC)</th><th>Collected chats</th><th>Candidates</th><th>Accepted</th><th>Note</th></tr></thead><tbody>
    ${res.waves.map(w => `<tr><td>${w.wave_id}</td><td>${esc(w.created_at.slice(0, 16).replace("T", " "))}</td><td>${w.collected_chats}</td><td>${w.candidates}</td><td>${w.accepted}</td><td>${esc(w.note || "")}</td></tr>`).join("")}
    </tbody></table>`
  $("sb-methods").textContent = res.methods || ""
}

$("sb-form").addEventListener("submit", async e => {
  e.preventDefault()
  const r = rules()
  const res = await apiGet(`/analysis/snowball/propose?${new URLSearchParams(r)}`)
  $("sb-after").hidden = true
  if (res.status !== 200) {
    $("sb-table").innerHTML = ""
    $("sb-save-box").hidden = true
    return $("sb-message").textContent = res.message || "Error."
  }
  lastRules = r
  $("sb-rule").textContent = `Rule: ${res.rule}.`
  $("sb-message").textContent = res.candidates.length ? "" : "No candidates meet this rule."
  $("sb-save-box").hidden = res.candidates.length === 0
  $("sb-all").checked = true
  $("sb-table").innerHTML = res.candidates.map(c => `<tr>
    <td><input type="checkbox" class="sb-accept" value="${esc(c.node)}" checked></td>
    <td>${esc(name(c))}</td><td class="num">${fmt(c.referring_chats)}</td><td class="num">${fmt(c.messages)}</td>
    <td class="num">${fmt(c.forward_messages)}</td><td class="num">${fmt(c.link_messages)}</td><td class="num">${fmt(c.mention_messages)}</td>
    <td class="nowrap">${esc((c.last_utc || "").slice(0, 16).replace("T", " "))}</td>
    <td>${[c.inaccessible ? "was not accessible" : "", c.previous_decision ? "rejected earlier" : "", !c.username && c.node.match(/^-?\d+$/) ? "ID only" : ""].filter(Boolean).map(t => `<span class="badge">${t}</span>`).join(" ")}</td>
  </tr>`).join("")
})

$("sb-all").addEventListener("change", e => {
  document.querySelectorAll(".sb-accept").forEach(box => { box.checked = e.target.checked })
})

$("sb-save").addEventListener("click", async () => {
  if (!lastRules) return
  const accepted = [...document.querySelectorAll(".sb-accept:checked")].map(b => b.value)
  const res = await apiPost("/analysis/snowball/waves", { ...lastRules, accepted, note: $("sb-note").value })
  if (res.status !== 201) return $("sb-message").textContent = res.message || "Error."
  lastRefs = res.references
  $("sb-message").textContent = `Wave ${res.wave_id} saved: ${res.accepted} accepted, ${res.candidates - res.accepted} rejected.`
  $("sb-refs").value = lastRefs.join("\n")
  $("sb-after").hidden = lastRefs.length === 0
  $("sb-save-box").hidden = true
  $("sb-table").innerHTML = ""
  loadWaves()
})

$("sb-scrape").addEventListener("click", async () => {
  const res = await apiPost("/scraper/scrape-channels", { refs: lastRefs })
  $("sb-message").textContent = res.status === 201
    ? `Scraper started for ${lastRefs.length} channel(s). Follow the progress in the banner at the top.`
    : (res.message || "The scraper could not start (is an account logged in?).")
  if (res.status === 201) window.frogRefreshJobBanner?.()
})

$("sb-background").addEventListener("click", async () => {
  const res = await apiPost("/analysis/snowball/add-to-background", { refs: lastRefs })
  $("sb-message").textContent = res.status === 200
    ? `${res.added} channel(s) added to background monitoring (now ${res.refs.length}).`
    : (res.message || "Error.")
})

loadWaves()
