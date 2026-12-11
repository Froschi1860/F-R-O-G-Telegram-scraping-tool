import { apiGet, apiPost } from "./api.js"

// Login steps: code (with resend) -> optional two-step password -> done.
// Every answer carries the state; the page simply shows the matching step.

const $ = id => document.getElementById(id)
const phone = $("login-phone").textContent.trim()
let busy = false

const show = state => {
  $("code-step").hidden = state !== "code_needed"
  $("password-step").hidden = state !== "password_needed"
  $("restart-step").hidden = !["idle", "failed", "cancelled"].includes(state)
  $("login-cancel").hidden = !["code_needed", "password_needed"].includes(state)
}

const render = res => {
  const state = res.state || "failed"
  show(state)
  const info = $("login-info"), msg = $("login-message")
  msg.classList.toggle("login-error", Boolean(res.error))
  msg.textContent = res.message || ""
  if (state === "code_needed") {
    info.textContent = `Telegram sent the code ${res.code_via || ""}.`
      + (res.next_via ? ` If it does not arrive, "Send a new code" sends it ${res.next_via}.` : "")
    $("login-code").focus()
  } else if (state === "password_needed") {
    info.textContent = "Code accepted."
    $("password-hint").textContent = res.password_hint ? `(hint: ${res.password_hint})` : ""
    $("login-password").focus()
  } else if (state === "authorized") {
    info.textContent = ""
    msg.textContent = `Logged in${res.account_name ? " as " + res.account_name : ""}. The account can now be used for scraping.`
  } else if (state === "idle" || state === "cancelled") {
    info.textContent = "No login in progress."
  } else {
    info.textContent = "The login did not succeed."
  }
}

const step = async (button, request) => {
  if (busy) return
  busy = true
  const label = button.textContent
  button.disabled = true
  button.textContent = "Please wait…"
  try {
    render(await request())
  } finally {
    busy = false
    button.disabled = false
    button.textContent = label
  }
}

$("code-step").addEventListener("submit", e => {
  e.preventDefault()
  const code = $("login-code").value.replace(/\s/g, "")
  if (!/^[0-9]+$/.test(code)) return render({ state: "code_needed", error: "wrong_code", message: "The code consists of digits only." })
  step($("code-submit"), () => apiPost("/authorize-client/code", { phone, code }))
})

$("code-resend").addEventListener("click", () => {
  $("login-code").value = ""
  step($("code-resend"), () => apiPost("/authorize-client/resend", { phone }))
})

$("password-step").addEventListener("submit", e => {
  e.preventDefault()
  const password = $("login-password").value
  step($("password-submit"), async () => {
    const res = await apiPost("/authorize-client/password", { phone, password })
    $("login-password").value = ""
    return res
  })
})

$("password-show").addEventListener("change", e => {
  $("login-password").type = e.target.checked ? "text" : "password"
})

$("login-restart").addEventListener("click", () =>
  step($("login-restart"), () => apiGet(`/authorize-client?phone=${encodeURIComponent(phone)}`)))

$("login-cancel").addEventListener("click", async () => {
  render(await apiPost("/authorize-client/cancel", { phone }))
})

render(await apiGet(`/authorize-client/state?phone=${encodeURIComponent(phone)}`))
