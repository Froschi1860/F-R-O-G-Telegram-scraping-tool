import { activateBtn, deactivateBtn } from "./util.js"
import { apiGet, apiDelete } from "./api.js"

const ABORT_POLL_MS = 2000
const ABORT_POLL_MAX = 150 // stop polling after 5 minutes

const handleGetActiveScrapersBtnClick = async e => {
  let scraperList = document.getElementById("active-scraper-list")
  scraperList.innerHTML = ""
  deactivateBtn("get-active-scrapers-btn", "Fetching active scrapers...")
  let res = await apiGet("/scraper/active-scrapers")
  activateBtn("get-active-scrapers-btn", handleGetActiveScrapersBtnClick, "Get active scrapers")
  if (res.status === 404) return scraperList.innerHTML = `<li>No active scrapers.</li><li>${res["errors"]} errors occured on last job.</li>`
  if (res.status === 200) {
    scraperList.innerHTML += `<li>${res["errors"]} errors occured on current job</li>`
    let activeScrapers = res["active_scrapers"]
    activeScrapers.forEach(element => {
      scraperList.innerHTML += `
    <li>
      <p>Phone number: ${element["phone"]}</p>
      <p>Scraping currently: ${element["cur_id"]}</p>
      <p>Finished last: ${element["last_scraped"]}</p>
      <button id="abort-scraper-${element["phone"]}" class="abort-scraper-btn" phone="${element["phone"]}">Abort scraper</button>
      <p class="hint">Stops this account's scraper completely (current channel and all remaining channels). Data collected so far is kept; an aborted channel is fetched again from where it stopped next time.</p>
      <p id="abort-scraper-resp-${element["phone"]}"></p>
    </li>`
    });
    Array.from(document.getElementsByClassName("abort-scraper-btn")).forEach(btn => {
      activateBtn(btn.id, handleAbortScraperBtnClick, "Abort scraper")
    })
    return
  }
  scraperList.innerHTML = "<li>An unknown error occured.</li>"
}

const handleAbortScraperBtnClick = async e => {
  let phone = e.target.getAttribute("phone")
  let responseField = document.getElementById(`abort-scraper-resp-${phone}`)
  deactivateBtn(e.target.id, "Aborting scraper...")
  let res = await apiDelete("/scraper/abort-scraper", { "phone": phone })
  if (res.status === 200) {
    responseField.innerHTML = "Stopping… the scraper finishes the Telegram request that is currently running, then stops."
    return waitUntilStopped(phone)
  }
  activateBtn(e.target.id, handleAbortScraperBtnClick, "Abort scraper")
  if (res.status === 400 || res.status === 404) return responseField.innerHTML = res.message
  responseField.innerHTML = "An unknown error occurred."
}

// The list is not live by itself: poll until the aborted scraper is gone.
const waitUntilStopped = async phone => {
  for (let i = 0; i < ABORT_POLL_MAX; i++) {
    await new Promise(resolve => setTimeout(resolve, ABORT_POLL_MS))
    let res = await apiGet("/scraper/active-scrapers")
    let stillActive = res.status === 200 && res["active_scrapers"].some(el => el["phone"] === phone)
    if (!stillActive) return handleGetActiveScrapersBtnClick()
  }
  let responseField = document.getElementById(`abort-scraper-resp-${phone}`)
  if (responseField) responseField.innerHTML = "Still stopping. Telegram may be making the account wait (flood wait). Click \"Get active scrapers\" to check again."
}

await handleGetActiveScrapersBtnClick()
activateBtn("get-active-scrapers-btn", handleGetActiveScrapersBtnClick, "Get active scrapers")