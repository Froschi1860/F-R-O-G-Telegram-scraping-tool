import { apiDelete, apiGet, apiPost } from "./api.js"

const $ = id => document.getElementById(id)
const esc = value => String(value ?? "")
  .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;")
// Windows reports local times without zone ("2026-12-11T14:00:00").
const when = iso => iso ? new Date(iso).toLocaleString() : "–"

const RESULTS = { 0: "OK", 1: "finished with errors (see log)", 267009: "running", 267011: "has not run yet" }

const refsFromText = () => $("bg-refs").value.split(/[\s,]+/).map(r => r.trim()).filter(Boolean)

const render = res => {
  const job = res.job, task = res.task
  $("bg-interval").min = res.min_interval_minutes
  if (!res.supported) $("bg-message").textContent = res.message || ""
  $("bg-run-now").hidden = !(job && res.supported)
  $("bg-stop").hidden = !job
  $("bg-save").textContent = job ? "Save changes" : "Start background monitoring"
  if (job && !$("bg-refs").dataset.edited) {
    $("bg-refs").value = job.refs.join("\n")
    $("bg-interval").value = job.interval_minutes
    $("bg-until").value = job.until || ""
    $("bg-wake").checked = job.wake_to_run
  }
  const parts = []
  if (job) {
    parts.push(`<p><strong>Active:</strong> ${job.refs.length} channel(s) every ${job.interval_minutes} minutes${job.until ? ` until ${esc(job.until)}` : ""}.</p>`)
    if (task) {
      if (!task.exists) parts.push(`<p class="login-error">The Windows task is missing. Save again to recreate it.</p>`)
      else parts.push(`<p>Windows task: ${esc(task.state)} · next start ${esc(when(task.next_run))} · last start ${esc(when(task.last_run))}${task.last_result !== null && task.last_result !== undefined ? ` (${esc(RESULTS[task.last_result] || "code " + task.last_result)})` : ""}</p>`)
    }
  } else {
    parts.push("<p>Background monitoring is off.</p>")
  }
  if (res.runs.length) {
    parts.push(`<table class="detail-table"><thead><tr><th>Started (UTC)</th><th>Status</th><th>Channels</th><th>New messages</th><th>New comments</th></tr></thead><tbody>
      ${res.runs.map(r => `<tr><td>${esc(r.started_at.slice(0, 16).replace("T", " "))}</td><td>${esc(r.status)}</td><td>${r.channels}</td><td>${r.new_messages}</td><td>${r.new_comments}</td></tr>`).join("")}
    </tbody></table>`)
  }
  if (res.log.length) {
    parts.push(`<details><summary>Background log</summary><pre class="dm-report">${esc(res.log.join("\n"))}</pre></details>`)
  }
  $("bg-status").innerHTML = parts.join("")
}

const refresh = async () => {
  const res = await apiGet("/scraper/background")
  if (res.status === 200) render(res)
}

$("bg-refs").addEventListener("input", () => { $("bg-refs").dataset.edited = "1" })

$("bg-use-list").addEventListener("click", () => {
  const refs = window.frogScrapeRefs ? window.frogScrapeRefs() : []
  if (!refs.length) return $("bg-message").textContent = "The list above is empty."
  $("bg-refs").value = refs.join("\n")
  $("bg-refs").dataset.edited = "1"
})

$("bg-save").addEventListener("click", async () => {
  const refs = refsFromText()
  if (!refs.length) return $("bg-message").textContent = "Add at least one channel."
  $("bg-save").disabled = true
  const res = await apiPost("/scraper/background", {
    refs,
    interval_minutes: Number($("bg-interval").value),
    until: $("bg-until").value || null,
    wake_to_run: $("bg-wake").checked,
  })
  $("bg-save").disabled = false
  if (res.status !== 201) return $("bg-message").textContent = res.message || "Error."
  delete $("bg-refs").dataset.edited
  $("bg-message").textContent = res.supported
    ? "Saved. Windows will start FROG in the background at the next interval. You can close FROG now."
    : (res.message || "")
  render(res)
})

$("bg-run-now").addEventListener("click", async () => {
  const res = await apiPost("/scraper/background/run-now", {})
  $("bg-message").textContent = res.message || ""
  setTimeout(refresh, 60000)
})

$("bg-stop").addEventListener("click", async () => {
  if (!confirm("Stop background monitoring? Collected data stays in the database.")) return
  const res = await apiDelete("/scraper/background", {})
  $("bg-message").textContent = res.status === 200 ? "Background monitoring stopped." : (res.message || "Error.")
  delete $("bg-refs").dataset.edited
  if (res.status === 200) render(res)
})

refresh()
setInterval(refresh, 60000)
