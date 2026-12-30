import { apiGet } from "./api.js"

// Live progress banner shown on every page while a scraper job runs, and a
// summary once it has finished (until dismissed).

const POLL_RUNNING_MS = 2000
const POLL_IDLE_MS = 10000
const BASE_TITLE = "F-R-O-G"

let dismissedRun = null
try { dismissedRun = sessionStorage.getItem("frog-dismissed-run") } catch (e) { /* no storage */ }

const fmt = n => Number(n || 0).toLocaleString()

// "2026-12-11T10:44:55.949250Z" -> Date (JS only parses up to milliseconds reliably)
const parseUtc = s => s ? new Date(s.replace(/\.(\d{3})\d*Z$/, ".$1Z")) : null

const duration = ms => {
  let s = Math.max(0, Math.round(ms / 1000))
  let h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60)
  s = s % 60
  return h > 0 ? `${h} h ${m} min` : m > 0 ? `${m} min ${s} s` : `${s} s`
}

const STATUS_TEXT = {
  completed: "Finished",
  completed_with_errors: "Finished with errors",
  aborted: "Aborted",
  failed: "Could not start",
}

const countsLine = (job, errors) => {
  let t = job.totals
  let parts = [
    `<strong>${fmt(t.new)}</strong> new messages`,
    `${fmt(t.rechecked)} re-checked`,
  ]
  if (t.edited) parts.push(`${fmt(t.edited)} edited`)
  if (t.deleted) parts.push(`${fmt(t.deleted)} deleted`)
  if (t.expired) parts.push(`${fmt(t.expired)} expired`)
  if (t.media_downloaded) parts.push(`${fmt(t.media_downloaded)} media files`)
  if (t.comments_new) parts.push(`${fmt(t.comments_new)} new comments`)
  if (job.channels_not_found) parts.push(`${fmt(job.channels_not_found)} channels not found`)
  if (job.channels_failed) parts.push(`${fmt(job.channels_failed)} channels failed`)
  parts.push(errors ? `<strong>${fmt(errors)} errors</strong> (see Error log)` : "no errors")
  return parts.join(" · ")
}

const render = data => {
  let banner = document.getElementById("job-banner")
  if (!banner) return
  let job = data.job
  let title = document.getElementById("job-title")
  let summary = document.getElementById("job-summary")
  let live = document.getElementById("job-live")
  let fill = document.getElementById("job-bar-fill")
  let dismiss = document.getElementById("job-dismiss")

  let running = data.active && job && job.status === "running"
  let finished = job && job.status !== "running"

  if (!running && (!finished || job.run_id === dismissedRun)) {
    banner.hidden = true
    banner.classList.remove("is-running")
    document.title = BASE_TITLE
    return
  }
  banner.hidden = false
  banner.classList.toggle("is-running", running)
  banner.classList.toggle("is-finished", !running)

  let total = Math.max(job.total_channels, 1)
  let pct = Math.min(100, Math.round(100 * job.channels_done / total))
  fill.style.width = `${running ? pct : 100}%`

  if (running) {
    let elapsed = Date.now() - parseUtc(job.started_at).getTime()
    let current = Math.min(job.channels_done + job.live.length, job.total_channels)
    title.textContent = `Scraping… channel ${fmt(current)} of ${fmt(job.total_channels)} (${pct} %) · running for ${duration(elapsed)}`
    summary.innerHTML = countsLine(job, data.errors)
    live.textContent = job.live
      .filter(w => w.channel_id)
      .map(w => `Now: channel ${w.channel_id} (+${fmt(w.counts.new)} new, ${fmt(w.counts.rechecked)} re-checked)`)
      .join("  |  ")
    dismiss.hidden = true
    document.title = `(${pct} %) ${BASE_TITLE}`
  } else {
    let end = parseUtc(job.finished_at)
    let took = end - parseUtc(job.started_at)
    title.textContent = `${STATUS_TEXT[job.status] || job.status} at ${end.toLocaleTimeString()} · ${fmt(job.channels_done)} of ${fmt(job.total_channels)} channels in ${duration(took)}`
    summary.innerHTML = countsLine(job, data.errors)
    live.textContent = job.status === "aborted"
      ? "Collected data is kept; aborted channels continue where they stopped next time."
      : ""
    dismiss.hidden = false
    document.title = `✓ ${BASE_TITLE}`
  }
}

const poll = async () => {
  let delay = POLL_IDLE_MS
  try {
    let data = await apiGet("/scraper/progress")
    render(data)
    if (data.active) delay = POLL_RUNNING_MS
  } catch (e) { /* backend busy or restarting: try again later */ }
  setTimeout(poll, delay)
}

document.getElementById("job-dismiss")?.addEventListener("click", async () => {
  let data = await apiGet("/scraper/progress")
  if (data.job) {
    dismissedRun = data.job.run_id
    try { sessionStorage.setItem("frog-dismissed-run", dismissedRun) } catch (e) { /* ignore */ }
  }
  render(data)
})

// Other scripts can call this right after starting a job, so the banner
// appears immediately instead of after the next idle poll.
window.frogRefreshJobBanner = async () => render(await apiGet("/scraper/progress"))

poll()
