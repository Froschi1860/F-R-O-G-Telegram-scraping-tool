import { apiGet, apiPut } from "./api.js"
import { activateBtn, deactivateBtn } from "./util.js"

const setForm = cfg => {
  document.getElementById("cfg-recheck-hours").value = cfg["recheck_hours"].join(", ")
  document.getElementById("cfg-full-recheck").checked = cfg["full_recheck"]
  document.getElementById("cfg-collect-profiles").checked = cfg["collect_profiles"]
  document.getElementById("cfg-media-download").checked = cfg["media_download"]
  document.getElementById("cfg-media-max-mb").value = cfg["media_max_mb"]
  document.querySelectorAll(".cfg-media-type").forEach(box => {
    box.checked = cfg["media_categories"].includes(box.value)
  })
  updateMediaFields()
}

const updateMediaFields = () => {
  const enabled = document.getElementById("cfg-media-download").checked
  document.querySelectorAll(".cfg-media-type").forEach(box => box.disabled = !enabled)
  document.getElementById("cfg-media-max-mb").disabled = !enabled
}

const loadMeasurementCfg = async () => {
  const res = await apiGet("/scraper/measurement-config")
  if (res.status === 200) setForm(res)
}

const handleSaveMeasurementCfg = async e => {
  const resField = document.getElementById("measurement-cfg-response")
  const hours = document.getElementById("cfg-recheck-hours").value
    .split(",").map(v => v.trim()).filter(v => v !== "").map(Number)
  if (hours.length === 0 || hours.some(h => isNaN(h) || h <= 0)) {
    return resField.innerHTML = "Re-check hours must be positive numbers, e.g. 1, 6, 24."
  }
  const mediaDownload = document.getElementById("cfg-media-download").checked
  if (mediaDownload && !window.confirm(
    "Downloading media can store illegal content from the channels you study. " +
    "Continue only if storage and legal grounds are clarified with your institution.")) {
    return resField.innerHTML = "Settings not saved."
  }
  const body = {
    recheck_hours: hours,
    full_recheck: document.getElementById("cfg-full-recheck").checked,
    collect_profiles: document.getElementById("cfg-collect-profiles").checked,
    media_download: mediaDownload,
    media_categories: Array.from(document.querySelectorAll(".cfg-media-type"))
      .filter(box => box.checked).map(box => box.value),
    media_max_mb: Number(document.getElementById("cfg-media-max-mb").value)
  }
  deactivateBtn("update-measurement-cfg", "Saving...")
  const res = await apiPut("/scraper/measurement-config", body)
  activateBtn("update-measurement-cfg", handleSaveMeasurementCfg, "Save measurement settings")
  if (res.status === 200) {
    setForm(res)
    return resField.innerHTML = "Measurement settings saved."
  }
  resField.innerHTML = res.message || "Unknown error."
}

document.getElementById("cfg-media-download").addEventListener("change", updateMediaFields)
activateBtn("update-measurement-cfg", handleSaveMeasurementCfg, "Save measurement settings")
await loadMeasurementCfg()
