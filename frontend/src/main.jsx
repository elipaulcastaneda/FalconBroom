import React from "react"
import { createRoot } from "react-dom/client"
import { watchSupabaseAccount } from "./supabaseAccountSwitch.mjs"
import { BACKEND, browserConfigError } from "./config"
import "./styles.css"

const rootEl = document.getElementById("root")

function showStartupError(err) {
  const text = String((err && (err.stack || err.message)) || err)
  rootEl.innerHTML = ""
  const box = document.createElement("div")
  box.style.cssText = "max-width:720px;margin:12vh auto;padding:24px;color:#e2e8f0;font-family:system-ui,sans-serif"
  const title = document.createElement("h2")
  title.textContent = "FalconBroom could not start"
  const note = document.createElement("p")
  note.textContent = "Please send this message to support:"
  const pre = document.createElement("pre")
  pre.style.cssText = "white-space:pre-wrap;background:#0b1220;padding:12px;border-radius:8px;font-size:12px"
  pre.textContent = text
  box.append(title, note, pre)
  rootEl.appendChild(box)
}

class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props)
    this.state = { error: null }
  }
  static getDerivedStateFromError(error) {
    return { error }
  }
  componentDidCatch(error) {
    console.error(error)
  }
  render() {
    if (this.state.error) {
      return (
        <div style={{ maxWidth: 720, margin: "12vh auto", padding: 24, color: "#e2e8f0", fontFamily: "system-ui, sans-serif" }}>
          <h2>FalconBroom hit an error</h2>
          <p>Please send this message to support:</p>
          <pre style={{ whiteSpace: "pre-wrap", background: "#0b1220", padding: 12, borderRadius: 8, fontSize: 12 }}>
            {String(this.state.error.stack || this.state.error.message || this.state.error)}
          </pre>
        </div>
      )
    }
    return this.props.children
  }
}

window.addEventListener("error", (e) => {
  if (!rootEl.hasChildNodes()) showStartupError(e.error || e.message)
})

function AuthenticatedAccountBoundary({ App, supabase }) {
  const [account, setAccount] = React.useState({ ready: false, id: null })
  React.useEffect(() => {
    return watchSupabaseAccount(supabase.auth, id => setAccount({ ready: true, id }))
  }, [supabase])
  if (!account.ready) return <div role="status" style={{ padding: 24 }}>Loading account…</div>
  return <App key={account.id || "signed-out"} accountId={account.id} />
}

// App is imported dynamically so an error while loading its modules is shown instead of a blank window.
Promise.all([import("./App"), import("./supabaseClient"), import("./credentialStorage")])
  .then(([{ default: App }, { default: supabase, supabaseConfigured }, { isDesktop }]) => {
    if (!isDesktop && import.meta.env.PROD) {
      if (browserConfigError) {
        showStartupError(new Error(browserConfigError))
        return
      }
      if (!supabaseConfigured) {
        showStartupError(new Error("This web build is missing its Supabase URL or publishable key."))
        return
      }
      if (!BACKEND) {
        showStartupError(new Error("This web build has no configured API URL."))
        return
      }
    }
    createRoot(rootEl).render(
      <ErrorBoundary>
        <AuthenticatedAccountBoundary App={App} supabase={supabase} />
      </ErrorBoundary>,
    )
  })
  .catch(showStartupError)
