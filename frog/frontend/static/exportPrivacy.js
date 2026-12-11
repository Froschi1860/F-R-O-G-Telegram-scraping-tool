// Export pseudonymisation settings shared by all exports of the Data View.

const getExportPrivacy = () => {
  const checkbox = document.getElementById("export-pseudonymize")
  const mode = document.querySelector('input[name="export-key-mode"]:checked')
  return {
    pseudonymize: Boolean(checkbox && checkbox.checked),
    key_mode: mode ? mode.value : "project"
  }
}

const privacyQuery = () => {
  const privacy = getExportPrivacy()
  if (!privacy.pseudonymize) return ""
  return `&pseudonymize=true&key_mode=${encodeURIComponent(privacy.key_mode)}`
}

const describePrivacy = (pseudonymized, keyMode) => {
  if (!pseudonymized) return "Exported with ORIGINAL Telegram user IDs."
  if (keyMode === "one_time") return "Pseudonymised with a one-time key (not linkable to other exports)."
  return "Pseudonymised with the project key (linkable to other project-key exports)."
}

const updatePrivacyState = () => {
  const privacy = getExportPrivacy()
  const fieldset = document.getElementById("export-key-mode")
  const state = document.getElementById("export-privacy-state")
  if (fieldset) fieldset.disabled = !privacy.pseudonymize
  if (state) {
    state.textContent = privacy.pseudonymize
      ? `Exports will be pseudonymised (${privacy.key_mode === "one_time" ? "one-time key" : "project key"}). Message texts are not changed.`
      : "Exports will contain the ORIGINAL Telegram user IDs."
  }
}

const initExportPrivacy = () => {
  const checkbox = document.getElementById("export-pseudonymize")
  if (!checkbox) return
  checkbox.addEventListener("change", updatePrivacyState)
  document.querySelectorAll('input[name="export-key-mode"]')
    .forEach(radio => radio.addEventListener("change", updatePrivacyState))
  updatePrivacyState()
}

initExportPrivacy()

export { getExportPrivacy, privacyQuery, describePrivacy }
