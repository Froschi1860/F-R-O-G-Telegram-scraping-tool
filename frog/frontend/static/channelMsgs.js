import { activateBtn, deactivateBtn } from "./util.js"
import { apiGet, apiPost } from "./api.js"
import { allKnownChannelIds } from "./index.js"
import { getExportPrivacy, privacyQuery, describePrivacy } from "./exportPrivacy.js"



const handleExportAllBtnClick = async e => {
  const includeMeta = document.getElementById("export-all-include-meta").checked
  const responseField = document.getElementById("export-all-info")
  responseField.innerHTML = ""
  deactivateBtn("export-all-json", "Exporting...")
  deactivateBtn("export-all-csv", "Exporting...")
  let filetype = ""
  if (e.target.id == "export-all-json") filetype = "json"
  if (e.target.id == "export-all-csv") filetype = "csv"
  let url = "/data/export-multiple"
  let body = {
    "channel_ids": allKnownChannelIds,
    "filetype": filetype,
    "include_meta": includeMeta,
    ...getExportPrivacy()
  }
  let res = await apiPost(url, body)
  if (res.status === 400) {
    responseField.innerHTML = "Error: Bad request"
    activateBtn("export-all-json", handleExportAllBtnClick, "As JSON")
    activateBtn("export-all-csv", handleExportAllBtnClick, "As CSV")
    return
  }
  if (res.status === 409) {
    responseField.innerHTML = "Error: Output directory does not exist"
    activateBtn("export-all-json", handleExportAllBtnClick, "As JSON")
    activateBtn("export-all-csv", handleExportAllBtnClick, "As CSV")
    return
  }
  if (res.status === 500) {
    responseField.innerHTML = `Error: Internal server error. Not found: ${res["not_found"]}; Output path: ${res["path"]}; Written:<ul>`
    res["written"].forEach(el => responseField.innerHTML += `<li>${el}</li>`)
    responseField.innerHTML += "</ul>"
    activateBtn("export-all-json", handleExportAllBtnClick, "As JSON")
    activateBtn("export-all-csv", handleExportAllBtnClick, "As CSV")
    return
  }
  if (res.status === 200) {
    responseField.innerHTML = "No channels exported."
    activateBtn("export-all-json", handleExportAllBtnClick, "As JSON")
    activateBtn("export-all-csv", handleExportAllBtnClick, "As CSV")
    return
  }
  if (res.status === 201) {
    responseField.innerHTML = `Success. ${describePrivacy(res["pseudonymized"], res["key_mode"])} Not found: ${res["not_found"]}; Output path: ${res["path"]}; Written:<ul>`
    res["written"].forEach(el => responseField.innerHTML += `<li>${el}</li>`)
    responseField.innerHTML += "</ul>"
    activateBtn("export-all-json", handleExportAllBtnClick, "As JSON")
    activateBtn("export-all-csv", handleExportAllBtnClick, "As CSV")
    return
  }
  responseField.innerHTML = "An unknown error occured."
  activateBtn("export-all-json", handleExportAllBtnClick, "As JSON")
  activateBtn("export-all-csv", handleExportAllBtnClick, "As CSV")
}

const handleExportBtnClick = async e => {
  let channelId = document.getElementById("inp-channel-id-msgs").value
  let responseField = document.getElementById("export-msgs-info")
  if (!channelId) {
    responseField.innerHTML = "Enter an ID to start"
    return
  }
  if (isNaN(channelId) || Number(channelId) < 1) {
    responseField.innerHTML = "ID must be a positive integer."
    return
  }
  deactivateBtn("export-csv", "Exporting...")
  deactivateBtn("export-json", "Exporting...")
  let url = `/data/export-msgs?channel_id=${channelId}&filetype=`
  if (e.target.id === "export-csv") url += "csv"
  if (e.target.id === "export-json") url += "json"
  url += privacyQuery()
  responseField.innerHTML = "Exporting data..."
  let res = await apiGet(url)
  if (res.status === 300) {
    let overwrite = confirm("The file already exists. Do you want to overwrite it?")
    if (!overwrite) {
      responseField.innerHTML = `Existing file was not overwritten. Output directory: ${res.path}`
      activateBtn("export-csv", handleExportBtnClick, "Export messages as CSV")
      activateBtn("export-json", handleExportBtnClick, "Export messages as JSON")
      return
    }
    res = await apiGet(url += "&overwrite=true")
  }
  if (res.status === 400) {
    responseField.innerHTML = "Error: Bad request."
    activateBtn("export-csv", handleExportBtnClick, "Export messages as CSV")
    activateBtn("export-json", handleExportBtnClick, "Export messages as JSON")
    return
  }
  if (res.status === 404) {
    responseField.innerHTML = "Error: Channel not found."
    activateBtn("export-csv", handleExportBtnClick, "Export messages as CSV")
    activateBtn("export-json", handleExportBtnClick, "Export messages as JSON")
    return
  }
  if (res.status === 409) {
    responseField.innerHTML = "Error: Output directory does not exist."
    activateBtn("export-csv", handleExportBtnClick, "Export messages as CSV")
    activateBtn("export-json", handleExportBtnClick, "Export messages as JSON")
    return
  }
  if (res.status === 500) {
    responseField.innerHTML = "Error: Internal server error. Refer to error log."
    activateBtn("export-csv", handleExportBtnClick, "Export messages as CSV")
    activateBtn("export-json", handleExportBtnClick, "Export messages as JSON")
    return
  }
  if (res.status === 200) {
    responseField.innerHTML = `Export successful. ${describePrivacy(res.pseudonymized, res.key_mode)} Output directory: ${res.path}`
    activateBtn("export-csv", handleExportBtnClick, "Export messages as CSV")
    activateBtn("export-json", handleExportBtnClick, "Export messages as JSON")
    return
  }
  responseField.innerHTML = `An unknown error occured.`
  activateBtn("export-csv", handleExportBtnClick, "Export messages as CSV")
  activateBtn("export-json", handleExportBtnClick, "Export messages as JSON")
}

activateBtn("export-csv", handleExportBtnClick, "Export messages as CSV")
activateBtn("export-json", handleExportBtnClick, "Export messages as JSON")
activateBtn("export-all-json", handleExportAllBtnClick, "As JSON")
activateBtn("export-all-csv", handleExportAllBtnClick, "As CSV")