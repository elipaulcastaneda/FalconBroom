import React, {useMemo, useRef, useState, useEffect} from "react"
import { BACKEND } from './config'
import authFetchBase from './utils/authFetch'
import PrivacyAdmin from './PrivacyAdmin'
import SignIn from './components/SignIn'
import SignOut from './components/SignOut'
import SuggestionList from './components/SuggestionList'
import ReusableWorkflows from './components/ReusableWorkflows'
import { useAccountUser } from './auth'
import tokenStore from './tokenStore'
import { readAnalyticsConsent, saveAnalyticsConsent, shouldLoadAnalytics } from './analyticsConsent.mjs'
import { fetchEncryptedZip } from './encryptedDownload.mjs'
import { uploadRequest } from './uploadRequest.mjs'
import {
  enableBrowserWorkflowNotifications,
  notifyWorkflowAttention,
  workflowAttentionEvent,
} from './browserNotifications.mjs'
import { createAccountWorkflowStore } from './accountWorkflowStore.mjs'
import { bindAccountFetch } from './accountBoundFetch.mjs'
import { isDesktop } from './credentialStorage'
import { shouldNotifyWorkflow } from './workflowNotifications.mjs'
import { isDeletionTestProject, isDeletionTestEnabled, isAccountDeletionUiEnabled, testDeletionPublishableKey, passwordRecoveryTracker } from './supabaseClient'
import { checkCoordinatedTestDeletion, hasPendingBrowserDeletion, startCoordinatedTestDeletion, testWorkflowKey, writeCoordinatedWorkflowData } from './testDeletionBrowserReview.mjs'
import { browserWorkflowStorageKey } from './workflowStorageKeys.mjs'
import { authRedirectUrl } from './authRedirect.mjs'
import {
  completeDeletionMfaStepUp,
  listDeletionMfaFactors,
  registerDeletionWebAuthnFactor,
} from './accountDeletionMfa.mjs'
import privacyNotice from '../../docs/customer-privacy-notice-draft.md?raw'
import AccountVaultBackup from './components/AccountVaultBackup'

function BetaDataNotice() {
  return <p>Beta: use synthetic or non-sensitive data. Do not upload sensitive data or data belonging to other people or organizations until FalconBroom's safeguards have been assessed.</p>
}

function deletionWebAuthnConfig() {
  const configuredOrigins = import.meta.env.VITE_SUPABASE_WEBAUTHN_RP_ORIGINS
  return {
    rpId: import.meta.env.VITE_SUPABASE_WEBAUTHN_RP_ID || window.location.hostname,
    rpOrigins: configuredOrigins
      ? configuredOrigins.split(',').map(origin => origin.trim()).filter(Boolean)
      : [window.location.origin],
  }
}

function EncryptedExportOptions({ enabled, setEnabled, password, setPassword, confirmation, setConfirmation, webMode = false }) {
  if (!isDesktop && !webMode) return null
  if (isDesktop && window.__FALCONBROOM_REMOTE_ACTIVE) return <p>Encrypted downloads are available only with the local desktop backend. Remote processing sends data to the configured server.</p>
  return <div>
    <label>
      <input type="checkbox" checked={enabled} onChange={event => {
        setEnabled(event.target.checked)
        setPassword('')
        setConfirmation('')
      }} /> Download encrypted ZIP
    </label>
    <p>Recommended for financial, healthcare and personal information after the app's safeguards have been assessed. The beta is not approved for sensitive data. ZIP filenames and sizes remain visible; use a random passphrase and a compatible tool such as 7-Zip. A lost passphrase cannot be recovered.</p>
    {enabled && <div>
      <label>ZIP passphrase <input type="password" autoComplete="new-password" value={password} onChange={event => setPassword(event.target.value)} /></label>
      <label>Confirm passphrase <input type="password" autoComplete="new-password" value={confirmation} onChange={event => setConfirmation(event.target.value)} /></label>
      <p>Use at least 20 characters; a long randomly generated passphrase is strongly recommended. Ordinary downloads are not encrypted.</p>
    </div>}
  </div>
}

async function downloadEncrypted(payload, password, request) {
  if (isDesktop && window.__FALCONBROOM_REMOTE_ACTIVE) {
    throw new Error('Encrypted downloads require the local desktop backend or authenticated browser account.')
  }
  const blob = await fetchEncryptedZip(
    isDesktop ? window.__FALCONBROOM_CONTROL_URL : BACKEND,
    payload,
    password,
    request,
  )
  const url = URL.createObjectURL(blob)
  try {
    const link = document.createElement('a')
    link.href = url
    link.download = 'falconbroom-encrypted.zip'
    document.body.appendChild(link)
    link.click()
    link.remove()
  } finally {
    URL.revokeObjectURL(url)
  }
}

function PathBasename(p){
  try{
    if(!p) return ''
    const parts = String(p).split(/\\|\//)
    return parts[parts.length-1]
  }catch(e){ return p }
}

function DownloadLink({ url, label, onError, request }){
  async function handleClick(e){
    e && e.preventDefault && e.preventDefault()
    // Fetch through the app session and trigger a blob download.
    try{
      const res = await request(url, { credentials: 'include' })
      if (!res.ok) throw new Error('Download failed')
      const blob = await res.blob()
      // try to parse filename from content-disposition
      let filename = label || 'download'
      try{
        const cd = res.headers.get('content-disposition') || ''
        let m = /filename\*=UTF-8''([^;\n]+)/i.exec(cd)
        if (!m) m = /filename="?([^\";]+)"?/i.exec(cd)
        if (m && m[1]) filename = decodeURIComponent(m[1])
      }catch(e){}
      const objUrl = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = objUrl
      a.download = filename
      // Some environments (embedded webviews) require adding to DOM
      document.body.appendChild(a)
      a.click()
      a.remove()
      try { window.dispatchEvent(new CustomEvent('fb_download_completed', { detail: { filename } })) } catch (e) {}
      URL.revokeObjectURL(objUrl)
      return
    }catch(err){
      console.error('Download failed', err)
      if (onError) onError(err)
    }
  }

  return (
    <button onClick={handleClick}
      style={{background:'none',border:'none',padding:0,color:'var(--link)',textDecoration:'underline',cursor:'pointer'}}>
      {label}
    </button>
  )
}

  // end DownloadLink
// Team collaboration is disabled while FalconBroom is limited to individual accounts.
const TEAM_ENABLED = false
const accountWorkflowEnabled = !isDeletionTestEnabled
const REMOTE_SERVICE_OPTIONS = [
  ['remote_backend', 'Remote processing backend', 'Allows a configured HTTPS backend to process files remotely.'],
  ['google_drive', 'Google Drive and Sheets', 'Allows Google Drive imports and supported Google data operations.'],
  ['geocoding', 'Online geocoding', 'May send addresses to the geocoding provider.'],
  ['exchangerate_host', 'exchangerate.host', 'Allows exchange-rate requests to exchangerate.host.'],
  ['openexchangerates', 'Open Exchange Rates', 'Allows exchange-rate requests to Open Exchange Rates.'],
  ['http_lookup', 'HTTP lookup steps', 'Allows configured lookup URLs, which may contain data from your rows.'],
  ['audit_export', 'Remote audit export', 'Allows configured audit records to be sent to a remote endpoint.'],
  ['smtp', 'Configured SMTP email', 'Allows locally configured SMTP email to be sent.'],
]

const NAV_ITEMS = [
  { section: "Start", id: "source", label: "Source", detail: "Profile and prompt to recipe", icon: "⟡" },
  { section: "Start", id: "uploads", label: "Uploads", detail: "Saved uploads", icon: "⇪" },
  { section: "Build", id: "joins", label: "Joins", detail: "Match and merge hints", icon: "⧉" },
  ...(accountWorkflowEnabled ? [{ section: "Build", id: "reusable_workflows", label: "Workflows", detail: "Review and reuse recipes", icon: "↻" }] : []),
  { section: "Account", id: "settings", label: "Settings", detail: "Account & privacy", icon: "⚙" },
  ...(TEAM_ENABLED ? [{ section: "Account", id: "team", label: "Team", detail: "Team members & sharing", icon: "👥" }] : []),
]

const NAV_SECTIONS = ["Start", "Build", "Account"]

function Card({ eyebrow, title, subtitle, children, className = "" }) {
  return (
    <section className={`card ${className}`.trim()}>
      {(eyebrow || title || subtitle) && (
        <div className="card-header">
          {eyebrow && <span className="eyebrow">{eyebrow}</span>}
          {title && <h2>{title}</h2>}
          {subtitle && <p>{subtitle}</p>}
        </div>
      )}
      {children}
    </section>
  )
}

function Stat({ label, value, tone = "neutral" }) {
  return (
    <div className={`stat stat-${tone}`}>
      <span>{label}</span>
      <strong>{value}</strong>
    </div>
  )
}

function JsonBlock({ value, empty }) {
  if (value === null || value === undefined) {
    return <div className="empty-state">{empty}</div>
  }
  return <pre className="json-block json-block-soft">{JSON.stringify(value, null, 2)}</pre>
}

function formatCount(value) {
  if (value === null || value === undefined) return "—"
  return String(value)
}

function loadUploadHistory(owner) {
  try {
    if (accountWorkflowEnabled) return []
    if (isDeletionTestEnabled && !owner) return []
    const key = isDeletionTestEnabled ? testWorkflowKey(owner, 'history')
      : !isDesktop ? browserWorkflowStorageKey('history', owner) : 'falconbroom-upload-history'
    if (!key) return []
    const raw = window.localStorage.getItem(key)
    if (!raw) return []
    const parsed = JSON.parse(raw)
    if (isDeletionTestEnabled && !Array.isArray(parsed)) throw new Error('Invalid test workflow history')
    return Array.isArray(parsed) ? parsed : []
  } catch (error) {
    if (isDeletionTestEnabled) throw error
    return []
  }
}

function loadUploadDrafts(owner) {
  try {
    if (accountWorkflowEnabled) return {}
    if (isDeletionTestEnabled && !owner) return {}
    const key = isDeletionTestEnabled ? testWorkflowKey(owner, 'drafts')
      : !isDesktop ? browserWorkflowStorageKey('drafts', owner) : 'falconbroom-upload-drafts'
    if (!key) return {}
    const parsed = JSON.parse(window.localStorage.getItem(key) || "{}")
    if (isDeletionTestEnabled && (!parsed || typeof parsed !== 'object' || Array.isArray(parsed))) throw new Error('Invalid test workflow drafts')
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {}
  } catch (error) {
    if (isDeletionTestEnabled) throw error
    return {}
  }
}

function loadWorkflowCheckpoints(userId, owner) {
  try {
    if (accountWorkflowEnabled) return []
    if (isDeletionTestEnabled && !owner) return []
    const key = isDeletionTestEnabled ? testWorkflowKey(owner, 'checkpoints')
      : !isDesktop ? browserWorkflowStorageKey('checkpoints', owner)
        : `falconbroom-workflow-checkpoints:${userId || "local"}`
    if (!key) return []
    const parsed = JSON.parse(window.localStorage.getItem(key) || "[]")
    if (isDeletionTestEnabled && !Array.isArray(parsed)) throw new Error('Invalid test workflow checkpoints')
    return Array.isArray(parsed) ? parsed : []
  } catch (error) {
    if (isDeletionTestEnabled) throw error
    return []
  }
}

const PREVIEW_ROW_HEIGHT = 30
const PREVIEW_OVERSCAN = 10
const PREVIEW_WINDOW_THRESHOLD = 60

// Renders one side (before/after) of the preview diff. Large previews are windowed so only
// the visible rows exist in the DOM; small previews render every row as before.
function PreviewSide({ side, before, after, columns, limit, selectedCells, typeChanges, onToggle, onTip }) {
  const wrapRef = useRef(null)
  const [scrollTop, setScrollTop] = useState(0)
  const [rowH, setRowH] = useState(PREVIEW_ROW_HEIGHT)
  const rows = side === 'before' ? before : after
  const total = limit ? Math.min(limit, rows.length) : rows.length
  const windowed = total > PREVIEW_WINDOW_THRESHOLD
  const viewportRows = Math.ceil(320 / rowH)
  const start = windowed ? Math.max(0, Math.floor(scrollTop / rowH) - PREVIEW_OVERSCAN) : 0
  const end = windowed ? Math.min(total, start + viewportRows + PREVIEW_OVERSCAN * 2) : total

  useEffect(() => {
    if (!windowed || !wrapRef.current) return
    const tr = wrapRef.current.querySelector('tbody tr[data-row]')
    const h = tr ? tr.offsetHeight : 0
    if (h > 0 && Math.abs(h - rowH) > 1) setRowH(h)
  })

  const bodyRows = []
  for (let i = start; i < end; i++) {
    const b = before[i] || {}
    const a = after[i] || {}
    const row = rows[i] || {}
    bodyRows.push(
      <tr key={i} data-row={i}>
        <td>{i + 1}</td>
        {columns.map((col) => {
          const beforeVal = String(b[col] ?? '')
          const afterVal = String(a[col] ?? '')
          const isChanged = beforeVal !== afterVal
          const isSelected = !!selectedCells[`${i}|${col}`]
          const isTypeChanged = !!(typeChanges && typeChanges[col])
          const style = isTypeChanged ? { background: '#ecfdf5', border: '1px solid #10b981' } : (isChanged ? { background: 'linear-gradient(90deg, rgba(245,158,11,0.12), rgba(245,158,11,0.06))' } : {})
          const cls = isChanged ? (isSelected ? 'cell-changed cell-selected' : 'cell-changed') : ''
          return (
            <td key={col} className={cls}
              style={style}
              onClick={() => { if (isChanged) onToggle(i, col) }}
              onMouseEnter={(e) => { if (isChanged) onTip({ x: e.clientX, y: e.clientY, before: beforeVal, after: afterVal, typeChanged: isTypeChanged }) }}
              onMouseLeave={() => onTip(null)}
            >{String(row[col] ?? '')}</td>
          )
        })}
      </tr>
    )
  }

  return (
    <div ref={wrapRef} className="table-wrap" style={{ maxHeight: 320, overflow: 'auto' }}
      onScroll={windowed ? (e) => setScrollTop(e.currentTarget.scrollTop) : undefined}>
      <table className="source-table">
        <thead>
          <tr>
            <th>#</th>
            {columns.map((col) => (<th key={col}>{col}</th>))}
          </tr>
        </thead>
        <tbody>
          {windowed && start > 0 ? <tr aria-hidden="true" style={{ height: start * rowH }}><td colSpan={columns.length + 1} style={{ padding: 0, border: 0 }} /></tr> : null}
          {bodyRows}
          {windowed && end < total ? <tr aria-hidden="true" style={{ height: (total - end) * rowH }}><td colSpan={columns.length + 1} style={{ padding: 0, border: 0 }} /></tr> : null}
        </tbody>
      </table>
    </div>
  )
}

export default function App({ accountId }) {
  const uploadInputRef = useRef(null)
  const recipeNameRef = useRef(null)
  const instructionRef = useRef(null)
  const runFormatRef = useRef(null)
  const INSPECT_PAGE_SIZE = 100
  const [path, setPath] = useState("")
  const [instruction, setInstruction] = useState("")
  const [leftPath, setLeftPath] = useState("")
  const [rightPath, setRightPath] = useState("")
  const [uploadTarget, setUploadTarget] = useState(null) // 'left'|'right'|null
  const [profile, setProfile] = useState(null)
  const [suggest, setSuggest] = useState(null)
  const [cleaningSuggestions, setCleaningSuggestions] = useState(null)
  const [joinSuggestions, setJoinSuggestions] = useState(null)
  const [joinPreviewResult, setJoinPreviewResult] = useState(null)
  const [joinPreviewLoading, setJoinPreviewLoading] = useState(false)
  const [joinExporting, setJoinExporting] = useState(false)
  const [exportFormat, setExportFormat] = useState('csv')
  const [exportFilename, setExportFilename] = useState('joined')
  const [joinEncrypted, setJoinEncrypted] = useState(false)
  const [joinPassword, setJoinPassword] = useState('')
  const [joinPasswordConfirmation, setJoinPasswordConfirmation] = useState('')
  const [sourceEncrypted, setSourceEncrypted] = useState(false)
  const [sourcePassword, setSourcePassword] = useState('')
  const [sourcePasswordConfirmation, setSourcePasswordConfirmation] = useState('')
  const [joinLeftOn, setJoinLeftOn] = useState('')
  const [joinRightOn, setJoinRightOn] = useState('')
  const [joinType, setJoinType] = useState('inner')
  const [joinSampleSize, setJoinSampleSize] = useState(5)
  const [joinLeftPreview, setJoinLeftPreview] = useState(null)
  const [joinRightPreview, setJoinRightPreview] = useState(null)
  const [suffixLeft, setSuffixLeft] = useState('_left')
  const [suffixRight, setSuffixRight] = useState('_right')
  const [preferResolve, setPreferResolve] = useState('left')
  const [mappingText, setMappingText] = useState('')
  const [joinLeftColsOptions, setJoinLeftColsOptions] = useState([])
  const [joinRightColsOptions, setJoinRightColsOptions] = useState([])
  const [joinLeftOnArr, setJoinLeftOnArr] = useState([])
  const [joinRightOnArr, setJoinRightOnArr] = useState([])
  const [leftFilter, setLeftFilter] = useState('')
  const [rightFilter, setRightFilter] = useState('')
  const [compositePairs, setCompositePairs] = useState([])
  const [recipeFromText, setRecipeFromText] = useState(null)
  const [recipeText, setRecipeText] = useState("")
  const [reusableWorkflowName, setReusableWorkflowName] = useState("")
  const [reusableWorkflowSheet, setReusableWorkflowSheet] = useState("")
  const [sourceInspection, setSourceInspection] = useState(null)
  const [sourceSheets, setSourceSheets] = useState([])
  const [sourceSheetName, setSourceSheetName] = useState("")
  const [showAsTable, setShowAsTable] = useState(true)
  const [diagnostics, setDiagnostics] = useState(null)
  const [plainLanguageSuggestions, setPlainLanguageSuggestions] = useState(null)
  const [selectedSuggestionSteps, setSelectedSuggestionSteps] = useState([])

  function addSuggestionToRecipe(s) {
    const text = (s && s.text) || ''
    if (!Array.isArray(s?.json_steps) || !s.json_steps.length) {
      addToast('This suggestion is review-only and has no automatic recipe step.', 'info')
      return
    }
    setSelectedSuggestionSteps((prev) => {
      const next = [...(prev || [])]
      const keys = new Set(next.map((step) => JSON.stringify(step)))
      s.json_steps.forEach((step) => {
        const key = JSON.stringify(step)
        if (!keys.has(key)) { next.push(step); keys.add(key) }
      })
      return next
    })
    setInstruction((prev) => (prev && prev.trim() ? `${prev}\n${text}` : text))
    recordWorkflowAction("source", "Suggestion used")
  }
  async function reviewSuggestion(s) {
    const sourcePath = path || (uploadsList[0] && uploadsList[0].path)
    const res = await authFetch(`${BACKEND}/review-options`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path: sourcePath, text: s.text, column: s.column || null }),
    })
    if (!res.ok) throw new Error(`review failed: ${res.status}`)
    const payload = await res.json()
    recordWorkflowAction("source", "Suggestion reviewed")
    return payload.options || []
  }
  function removeSuggestionFromRecipe(s) {
    const text = ((s && s.text) || '').trim()
    const removed = new Set((s?.json_steps || []).map((step) => JSON.stringify(step)))
    setSelectedSuggestionSteps((prev) => (prev || []).filter((step) => !removed.has(JSON.stringify(step))))
    setInstruction((prev) => {
      const lines = (prev || '').split('\n')
      const index = lines.findIndex((line) => line.trim() === text)
      if (index >= 0) lines.splice(index, 1)
      return lines.join('\n')
    })
    addToast('Suggestion removed from the instruction box.', 'info')
  }
  const [inspectOffset, setInspectOffset] = useState(0)
  const [preview, setPreview] = useState(null)
  const [applyRes, setApplyRes] = useState(null)
  const [recipeId, setRecipeId] = useState("")
  const [recipeStatus, setRecipeStatus] = useState("")
  const [showApproveConfirm, setShowApproveConfirm] = useState(false)
  const [historyList, setHistoryList] = useState([])
  const [historyFilter, setHistoryFilter] = useState('joins')
  const [downloadToken, setDownloadToken] = useState(() => {
    try { return typeof window !== 'undefined' ? window.localStorage.getItem('falconbroom_delete_token') : null } catch(e) { return null }
  })
  const [downloadingAll, setDownloadingAll] = useState(false)
  const [toasts, setToasts] = useState([])
  const [toastArchive, setToastArchive] = useState([])
  const [showToastPanel, setShowToastPanel] = useState(false)

  const toastTimeouts = useRef({})

  function removeToast(id) {
    setToasts((t) => t.filter((x) => x.id !== id))
    const to = toastTimeouts.current[id]
    if (to) {
      clearTimeout(to)
      delete toastTimeouts.current[id]
    }
  }

  function addToast(message, tone = "info", ttl = 4200) {
    const id = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2,8)}`
    setToasts((t) => [...t, { id, message, tone, ttl }])
    // also record into archive for history panel (keep most recent 50)
    const archived = { id, message, tone, ts: new Date().toISOString() }
    setToastArchive((a) => [archived, ...a].slice(0, 50))
    const to = setTimeout(() => {
      setToasts((t) => t.filter((x) => x.id !== id))
      delete toastTimeouts.current[id]
    }, ttl)
    toastTimeouts.current[id] = to
  }
  useEffect(() => {
    if (isDesktop && window.__FALCONBROOM_REMOTE_WARNING) {
      addToast(window.__FALCONBROOM_REMOTE_WARNING + ' Using the local backend.', 'warn', 12000)
    }
  }, [])
  const [uploadHistory, setUploadHistory] = useState(() => loadUploadHistory(accountId))
  const [uploadsList, setUploadsList] = useState([])
  const [uploadExplanationsOpen, setUploadExplanationsOpen] = useState({})
  const [uploadExplanationsData, setUploadExplanationsData] = useState({})
  const [uploadsLoading, setUploadsLoading] = useState(false)
  const [uploadsError, setUploadsError] = useState('')
  const [userId, setUserId] = useState(() => {
    try {
      let id = window.localStorage.getItem('falconbroom_user_id')
      if (!id) {
        id = `user_${Math.random().toString(36).slice(2,9)}`
        window.localStorage.setItem('falconbroom_user_id', id)
      }
      return id
    } catch {
      return null
    }
  })
  const [workflowCheckpoints, setWorkflowCheckpoints] = useState(() => loadWorkflowCheckpoints(userId, accountId))
  const [consent, setConsent] = useState(() => {
    try { return readAnalyticsConsent(window.localStorage) } catch (e) {
      console.warn('Failed to read analytics preference', e)
      return null
    }
  })
  const [consentHistory, setConsentHistory] = useState(null)
  const [showConsentHistory, setShowConsentHistory] = useState(false)
  const [consentExportEncrypted, setConsentExportEncrypted] = useState(false)
  const [consentExportPassword, setConsentExportPassword] = useState('')
  const [consentExportConfirmation, setConsentExportConfirmation] = useState('')
  const [consentExportBusy, setConsentExportBusy] = useState(false)
  const [savingConsent, setSavingConsent] = useState(false)
  const [analyticsId] = useState(() => {
    try { return window.localStorage.getItem('falconbroom_analytics_id') || '' } catch { return '' }
  })
  const [authToken, setAuthToken] = useState(() => { try { return isDesktop ? '' : window.localStorage.getItem('falconbroom_access_token') || '' } catch { return '' } })
  const [showPrivacyNotice, setShowPrivacyNotice] = useState(false)
  const [refreshingAuth, setRefreshingAuth] = useState(false)
  const [accountUser, setAccountUser] = useState(null)
  const authFetch = React.useMemo(
    () => bindAccountFetch(authFetchBase, accountUser?.id),
    [accountUser?.id],
  )
  const [workflowOwner, setWorkflowOwner] = useState(() => (
    !isDesktop && !isDeletionTestEnabled && typeof accountId === 'string' ? accountId.toLowerCase() : null
  ))
  const workflowAccount = useRef(null)
  const desktopWorkflowStore = useRef(null)
  const [workflowStorageError, setWorkflowStorageError] = useState('')
  const [workflowLoadAttempt, setWorkflowLoadAttempt] = useState(0)
  const [interruptedWorkflowSave, setInterruptedWorkflowSave] = useState(false)
  const [scheduleRevision, setScheduleRevision] = useState(0)
  const [dueReminders, setDueReminders] = useState(0)
  const [reminderError, setReminderError] = useState('')
  const [automaticScheduleError, setAutomaticScheduleError] = useState('')
  const [automaticScheduleNotice, setAutomaticScheduleNotice] = useState('')
  const [workflowNotificationError, setWorkflowNotificationError] = useState('')
  workflowAccount.current = typeof accountUser?.id === 'string' ? accountUser.id.toLowerCase() : null
  const schedulePassphrases = useRef({ owner: null, values: {} })
  if (schedulePassphrases.current.owner !== workflowAccount.current) {
    schedulePassphrases.current = { owner: workflowAccount.current, values: {} }
  }
  const passphraseOwner = workflowAccount.current
  function setSchedulePassphrase(id, value) {
    if (!passphraseOwner || workflowAccount.current !== passphraseOwner || schedulePassphrases.current.owner !== passphraseOwner) return
    if (value) schedulePassphrases.current.values[id] = value
    else delete schedulePassphrases.current.values[id]
  }
  async function changeBrowserNotifications(enabled) {
    if (!workflowOwner || workflowOwner !== workflowAccount.current) {
      throw new Error('Sign in before changing workflow notification settings.')
    }
    if (enabled) await enableBrowserWorkflowNotifications()
  }
  const [testDeletions, setTestDeletions] = useState([])
  const [browserRecoveryError, setBrowserRecoveryError] = useState('')
  const [browserDeletionPending, setBrowserDeletionPending] = useState(() => {
    if (!isDeletionTestEnabled) return false
    try { return hasPendingBrowserDeletion(window.localStorage) } catch { return true }
  })
  const workflowSaveWarning = useRef(false)
  const { accountUser: remoteAccountUser, loading: accountLoading, reload: reloadAccount } = useAccountUser()

  useEffect(() => {
    setDueReminders(0)
    setReminderError('')
    if (!accountWorkflowEnabled || !workflowOwner || workflowOwner !== workflowAccount.current) return
    let active = true
    async function checkReminders() {
      try {
        const response = await authFetch(`${BACKEND}/desktop/reusable-workflows/schedules`)
        if (!response.ok) throw new Error(`Could not check workflow reminders (${response.status})`)
        const result = await response.json()
        if (!Array.isArray(result.schedules)) throw new Error('Invalid workflow reminder response')
        if (active) {
          setDueReminders(result.schedules.filter(item => new Date(item.next_due).getTime() <= Date.now()).length)
          setReminderError('')
        }
      } catch (error) {
        if (active) {
          setDueReminders(0)
          setReminderError(String(error.message || error))
        }
      }
    }
    checkReminders()
    const timer = setInterval(checkReminders, 60000)
    return () => { active = false; clearInterval(timer) }
  }, [authFetch, workflowOwner, scheduleRevision])

  useEffect(() => {
    setAutomaticScheduleError('')
    setAutomaticScheduleNotice('')
    setWorkflowNotificationError('')
    if (!accountWorkflowEnabled || !workflowOwner || workflowOwner !== workflowAccount.current) return
    let active = true
    let checking = false
    async function runDueSchedules() {
      if (checking || workflowOwner !== workflowAccount.current || schedulePassphrases.current.owner !== workflowOwner) return
      checking = true
      try {
        if (Object.keys(schedulePassphrases.current.values).length) {
          if (!window.__FALCONBROOM_CONTROL_URL) throw new Error('Scheduled ZIP passphrases require the local desktop backend.')
          const control = new URL(window.__FALCONBROOM_CONTROL_URL)
          if (control.protocol !== 'http:' || control.hostname !== '127.0.0.1' || new URL(BACKEND).origin !== control.origin) {
            throw new Error('Scheduled ZIP passphrases can only be sent to the local desktop backend.')
          }
        }
        const response = await authFetch(`${BACKEND}/desktop/reusable-workflows/automatic-schedules/tick`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ passphrases: schedulePassphrases.current.values }),
        })
        if (response.status === 409) {
          const conflict = await response.json()
          if (conflict.detail === 'An automatic schedule check is already running') return
        }
        if (!response.ok) throw new Error(`Could not check automatic schedules (${response.status})`)
        const result = await response.json()
        if (active && workflowOwner === workflowAccount.current) {
          setAutomaticScheduleError('')
          if (result.schedule) {
            const last = result.schedule.last_result
            setAutomaticScheduleNotice(result.freshness_event
              ? `${result.schedule.workflow_name}: input freshness ${result.freshness_event === 'resolved' ? 'warning resolved' : 'warning; review automatic schedules'}`
              : `${result.schedule.workflow_name}: ${last?.status || result.schedule.state}${last?.message ? ` — ${last.message}` : ''}`)
            setScheduleRevision(value => value + 1)
            if (isDesktop && shouldNotifyWorkflow(result)) {
              try {
                await window.__TAURI_INTERNALS__.invoke('notify_workflow_attention')
                if (active && workflowOwner === workflowAccount.current) setWorkflowNotificationError('')
              } catch (error) {
                if (active && workflowOwner === workflowAccount.current) {
                  setWorkflowNotificationError(`Windows notification failed: ${String(error.message || error)}`)
                }
              }
            }
          }
        }
      } catch (error) {
        if (active) setAutomaticScheduleError(String(error.message || error))
      } finally {
        checking = false
      }
    }
    runDueSchedules()
    const timer = setInterval(runDueSchedules, 60000)
    return () => { active = false; clearInterval(timer) }
  }, [authFetch, workflowOwner])

  useEffect(() => {
    if (isDesktop || !accountWorkflowEnabled
        || !workflowOwner || workflowOwner !== workflowAccount.current) return
    let active = true
    let initialized = false
    const seenEvents = new Map()
    async function checkWorkflowNotifications() {
      try {
        const response = await authFetch(`${BACKEND}/desktop/reusable-workflows/automatic-schedules`)
        if (!response.ok) throw new Error(`Could not check workflow notification events (${response.status})`)
        const result = await response.json()
        if (!Array.isArray(result.schedules)) throw new Error('Invalid workflow notification response')
        if (!active || workflowOwner !== workflowAccount.current) return
        const currentIds = new Set()
        for (const schedule of result.schedules) {
          currentIds.add(schedule.id)
          const event = workflowAttentionEvent(schedule)
          const previous = seenEvents.get(schedule.id)
          if (initialized && event && event !== previous) {
            notifyWorkflowAttention(schedule)
          }
          if (event) seenEvents.set(schedule.id, event)
          else seenEvents.delete(schedule.id)
        }
        for (const scheduleId of seenEvents.keys()) {
          if (!currentIds.has(scheduleId)) seenEvents.delete(scheduleId)
        }
        initialized = true
        setWorkflowNotificationError('')
      } catch (error) {
        if (active) setWorkflowNotificationError(`Browser workflow notifications may be delayed: ${String(error.message || error)}`)
      }
    }
    checkWorkflowNotifications()
    const timer = setInterval(checkWorkflowNotifications, 60000)
    return () => { active = false; clearInterval(timer) }
  }, [authFetch, workflowOwner])

  useEffect(() => {
    if (window.__FALCONBROOM_INTERRUPTED_WORKFLOW_SAVE) {
      setInterruptedWorkflowSave(true)
      window.__FALCONBROOM_INTERRUPTED_WORKFLOW_SAVE = false
    }
  }, [])

  useEffect(() => {
    if (!isDeletionTestEnabled || !workflowAccount.current || workflowOwner) return
    try {
      const owner = workflowAccount.current
      testWorkflowKey(owner, 'history')
      setUploadHistory(loadUploadHistory(owner))
      setWorkflowCheckpoints(loadWorkflowCheckpoints(userId, owner))
      setWorkflowOwner(owner)
    } catch (error) {
      console.warn('Workflow account could not be verified', error)
      addToast('Workflow data is unavailable because the test account identity is invalid.', 'warn', 9000)
    }
  }, [accountUser, workflowOwner])

  useEffect(() => {
    if (!accountWorkflowEnabled || !workflowAccount.current) return
    const owner = workflowAccount.current
    let active = true
    setWorkflowOwner(null)
    setWorkflowStorageError('')
    const store = createAccountWorkflowStore(owner, BACKEND, authFetch, error => {
      if (active) {
        console.error('Account workflow save failed', error)
        setWorkflowStorageError('Workflow saves are paused. Copy any unsaved changes and restart the app before continuing.')
      }
    })
    desktopWorkflowStore.current = store
    store.load().then(() => {
      if (!active || workflowAccount.current !== owner) return
      setUploadHistory(store.get('history'))
      setWorkflowCheckpoints(store.get('checkpoints'))
      setWorkflowOwner(owner)
    }).catch(error => {
      if (active) {
        console.error('Account workflow load failed', error)
        setWorkflowStorageError('Could not load encrypted account workflow data. Check your connection and retry.')
      }
    })
    return () => {
      active = false
      if (store.close()) window.__FALCONBROOM_INTERRUPTED_WORKFLOW_SAVE = true
      if (desktopWorkflowStore.current === store) desktopWorkflowStore.current = null
    }
  }, [accountUser?.id, workflowLoadAttempt])

  // sync remote-loaded account into local state so existing code can call setAccountUser
  useEffect(() => {
    try{
      if (remoteAccountUser && JSON.stringify(remoteAccountUser) !== JSON.stringify(accountUser)) {
        setAccountUser(remoteAccountUser)
      }
    }catch(e){}
  }, [remoteAccountUser])
  const [showPrivacyAdmin, setShowPrivacyAdmin] = useState(false)
  const [signupUsername, setSignupUsername] = useState('')
  const [signupEmail, setSignupEmail] = useState('')
  const [signupPassword, setSignupPassword] = useState('')
  const [recoveryMode, setRecoveryMode] = useState(!isDesktop && passwordRecoveryTracker.active)
  const [recoveryPassword, setRecoveryPassword] = useState('')
  const [signupRole, setSignupRole] = useState('member')
  const [adminUserIdInput, setAdminUserIdInput] = useState('')
  const [adminRoleInput, setAdminRoleInput] = useState('member')
  const [adminActionMsg, setAdminActionMsg] = useState('')
  const [adminActionLoading, setAdminActionLoading] = useState(false)
  const [adminUsers, setAdminUsers] = useState([])
  const [adminQuery, setAdminQuery] = useState('')
  const [adminLoadingUsers, setAdminLoadingUsers] = useState(false)
  const [adminDropdownOpen, setAdminDropdownOpen] = useState(false)
  const [adminDropdownIndex, setAdminDropdownIndex] = useState(-1)
  const [loginIdentity, setLoginIdentity] = useState('')
  const [loginPassword, setLoginPassword] = useState('')
  const [teamName, setTeamName] = useState('')

  // helper to get current access token (from state or secure store)
  async function getCurrentAccess() {
    try {
      if (authToken) return authToken
      const a = await tokenStore.getAccess()
      if (a) { setAuthToken(a); return a }
      return null
    } catch (e) { return null }
  }

  // sync authToken from secure store on mount
  useEffect(() => {
    (async () => {
      try { const a = await tokenStore.getAccess(); if (a) setAuthToken(a) } catch(e){}
    })()
  }, [])
  useEffect(() => {
    function warn() {
      addToast('Secure credential storage is unavailable. Your session may be temporary; sign in again after restarting. Check and remove any saved credentials on this device.', 'warn', 12000)
    }
    window.addEventListener('fb_credential_storage_warning', warn)
    if (window.__FB_CREDENTIAL_STORAGE_WARNING) warn()
    return () => window.removeEventListener('fb_credential_storage_warning', warn)
  }, [])
  const [teamMembers, setTeamMembers] = useState([])
  const [teamMemberObjects, setTeamMemberObjects] = useState([])
  const [pendingInvites, setPendingInvites] = useState([])
  const [sharedUploads, setSharedUploads] = useState([])
  useEffect(()=>{
    if(accountUser) loadDsarPropagation()
  }, [accountUser])

  async function loadAdminUsers(q=''){
    try{
      setAdminLoadingUsers(true)
      const url = `${BACKEND}/admin/users` + (q ? `?q=${encodeURIComponent(q)}` : '')
      const res = await authFetch(url)
      if(!res.ok){ const t = await res.text(); setAdminUsers([]); addToast('Failed to load users: '+t,'error'); return }
      const j = await res.json()
      setAdminUsers(j.users || [])
    }catch(e){ addToast('Load users error: '+e.message,'error'); setAdminUsers([]) }
    finally{ setAdminLoadingUsers(false) }
  }

  useEffect(()=>{
    try{
      if(accountUser && (accountUser.role === 'admin' || accountUser.is_admin)){
        loadAdminUsers('')
      }else{
        setAdminUsers([])
      }
    }catch(e){}
  }, [accountUser])

  // show a welcome-back banner after login if the user had manually signed out earlier
  useEffect(() => {
    try {
      const flagged = window.localStorage.getItem('fb_manual_signed_out')
      if (flagged && accountUser) {
        setShowWelcomeBack(true)
        // clear the flag so we only show once
        window.localStorage.removeItem('fb_manual_signed_out')
      }
    } catch (e) {}
  }, [accountUser])
  const [wsConnected, setWsConnected] = useState(false)
  const [inviteToken, setInviteToken] = useState('')
  const [newMemberRole, setNewMemberRole] = useState('member')
  const [lastInviteToken, setLastInviteToken] = useState('')
  const [newMemberEmail, setNewMemberEmail] = useState('')
  const [deletePassword, setDeletePassword] = useState('')
  const [deleteConfirmTextLocal, setDeleteConfirmTextLocal] = useState('')
  const [deleteMfaCode, setDeleteMfaCode] = useState('')
  const [deleteMfaFactors, setDeleteMfaFactors] = useState([])
  const [deleteMfaUnsupported, setDeleteMfaUnsupported] = useState(false)
  const [deleteMfaFactorsLoaded, setDeleteMfaFactorsLoaded] = useState(false)
  const [deleteMfaFactorId, setDeleteMfaFactorId] = useState('')
  const [deleteMfaFactorType, setDeleteMfaFactorType] = useState('')
  const [deleteWebAuthnName, setDeleteWebAuthnName] = useState('FalconBroom security key')
  const [workspaceDeleteConfirmation, setWorkspaceDeleteConfirmation] = useState('')
  const [inspectionProtectionConfirmation, setInspectionProtectionConfirmation] = useState('')
  const [consentProtectionConfirmation, setConsentProtectionConfirmation] = useState('')
  const [consentJobProtectionConfirmation, setConsentJobProtectionConfirmation] = useState('')
  const [auditProtectionConfirmation, setAuditProtectionConfirmation] = useState('')
  const [dsarAction, setDsarAction] = useState('export')
  const [dsarPassword, setDsarPassword] = useState('')
  const [dsarToken, setDsarToken] = useState('')
  const [dsarStatus, setDsarStatus] = useState({ pending: [], processed: [] })
  const [showAdminAudit, setShowAdminAudit] = useState(false)
  const [adminExports, setAdminExports] = useState([])
  const [adminLogs, setAdminLogs] = useState([])
  const [selectedLog, setSelectedLog] = useState('')
  const [verifyResults, setVerifyResults] = useState(null)
  const [adminQueue, setAdminQueue] = useState({audit_exports: [], propagation: []})
  const [queuePage, setQueuePage] = useState(1)
  const [queuePageSize, setQueuePageSize] = useState(8)
  const [queueFilterText, setQueueFilterText] = useState('')
  const [queueServiceFilter, setQueueServiceFilter] = useState('all')
  const [selectedQueueItem, setSelectedQueueItem] = useState(null)
  const [showWelcomeBack, setShowWelcomeBack] = useState(false)
  const [inspectionLoading, setInspectionLoading] = useState(false)
  const [inspectingPath, setInspectingPath] = useState(null)
  const [profileLoading, setProfileLoading] = useState(false)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [applyLoading, setApplyLoading] = useState(false)
  const [recipeGenerating, setRecipeGenerating] = useState(false)
  const [generatedPreview, setGeneratedPreview] = useState(null)
  const displayPreview = generatedPreview || preview
  const [prevRecipeText, setPrevRecipeText] = useState(null)
  const [rowsToShow, setRowsToShow] = useState(6)
  const [selectedColumns, setSelectedColumns] = useState(null) // null = all
  const [showColumnPicker, setShowColumnPicker] = useState(false)
  const [selectedCells, setSelectedCells] = useState({})
  const [tooltip, setTooltip] = useState(null)
  const previewColumns = (() => {
    const seen = []
    const rows = [...((displayPreview && displayPreview.before) || []), ...((displayPreview && displayPreview.after) || [])]
    rows.forEach((r) => Object.keys(r || {}).forEach((c) => { if (!seen.includes(c)) seen.push(c) }))
    return seen
  })()
  const visibleColumns = selectedColumns ? previewColumns.filter((c) => selectedColumns.includes(c)) : previewColumns
  const [showFullPreview, setShowFullPreview] = useState(false)
  const [showRecipeJson, setShowRecipeJson] = useState(false)
  const [showConfirmModal, setShowConfirmModal] = useState(false)
  const [showDeleteConfirm, setShowDeleteConfirm] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState(null)
  const [deleteConfirmText, setDeleteConfirmText] = useState('')
  const [previewRows, setPreviewRows] = useState(6)
  const [previewAddRowIndex, setPreviewAddRowIndex] = useState(false)
  const [showDedupeConfirm, setShowDedupeConfirm] = useState(false)
  const [dedupeConfirmText, setDedupeConfirmText] = useState('')
  const [candidateColumns, setCandidateColumns] = useState([])
  const [pendingGenerated, setPendingGenerated] = useState(null)
  const [lastGeneratedResponse, setLastGeneratedResponse] = useState(null)
  const [explanations, setExplanations] = useState(null)
  const [showExplanations, setShowExplanations] = useState(false)
  const [explainLoading, setExplainLoading] = useState(false)
  const [showCustomRevisions, setShowCustomRevisions] = useState(false)
  const [showDuplicatesModal, setShowDuplicatesModal] = useState(false)
  const [duplicateGroups, setDuplicateGroups] = useState([])
  const [regressionModel, setRegressionModel] = useState('linear')
  const [regressionFeatures, setRegressionFeatures] = useState('')
  const [regressionGroupBy, setRegressionGroupBy] = useState('')
  const [treatAsMissing, setTreatAsMissing] = useState('')
  const [theme, setTheme] = useState(() => window.localStorage.getItem("falconbroom-theme") || "dark")
  const [railCollapsed, setRailCollapsed] = useState(() => window.localStorage.getItem("falconbroom-rail-collapsed") === "true")
  const [activeTab, setActiveTab] = useState(!isDesktop && passwordRecoveryTracker.active ? "settings" : "source")
  const [remoteServices, setRemoteServices] = useState(null)
  const [savedRemoteServices, setSavedRemoteServices] = useState(null)
  const [remoteServicesError, setRemoteServicesError] = useState('')
  const [remoteServicesSaving, setRemoteServicesSaving] = useState(false)
  const [remoteServicesSaved, setRemoteServicesSaved] = useState(false)
  const [vaultProfiles, setVaultProfiles] = useState(null)
  const [vaultProfile, setVaultProfile] = useState('')
  const [vaultProfileConfirmation, setVaultProfileConfirmation] = useState('')
  const [recoveryPassphrase, setRecoveryPassphrase] = useState('')
  const [recoveryConfirmation, setRecoveryConfirmation] = useState('')
  const [recoveryBusy, setRecoveryBusy] = useState(false)
  const [recoveryStatus, setRecoveryStatus] = useState('')
  async function loadVaultProfiles() {
    try {
      const response = await fetch(`${window.__FALCONBROOM_CONTROL_URL}/desktop/vault/profiles`)
      if (!response.ok) throw new Error(`Could not load profiles (${response.status})`)
      const result = await response.json()
      setVaultProfiles(result)
      setVaultProfile(result.current)
    } catch (error) {
      setRecoveryStatus(String(error.message || error))
    }
  }
  async function exportVaultRecovery() {
    setRecoveryBusy(true)
    setRecoveryStatus('')
    try {
      const destination = await window.__TAURI_INTERNALS__.invoke('choose_recovery_export_path')
      if (!destination) return
      const response = await fetch(`${window.__FALCONBROOM_CONTROL_URL}/desktop/vault/export`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({destination, passphrase: recoveryPassphrase}),
      })
      if (!response.ok) throw new Error((await response.json()).detail || 'Recovery export failed')
      setRecoveryStatus(`Recovery file saved to ${destination}. Keep it and the passphrase separate from your encrypted-data backup.`)
      setRecoveryPassphrase('')
      setRecoveryConfirmation('')
    } catch (error) {
      setRecoveryStatus(String(error.message || error))
    } finally {
      setRecoveryBusy(false)
    }
  }
  async function openVaultProfile() {
    setRecoveryBusy(true)
    setRecoveryStatus('')
    try {
      const response = await fetch(`${window.__FALCONBROOM_CONTROL_URL}/desktop/vault/select`, {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({profile: vaultProfile, confirmation: vaultProfileConfirmation}),
      })
      if (!response.ok) throw new Error((await response.json()).detail || 'Could not select profile')
      setRecoveryStatus('Profile selected. Close all FalconBroom windows and restart to open it.')
    } catch (error) {
      setRecoveryStatus(String(error.message || error))
      setRecoveryBusy(false)
    }
  }
  async function loadRemoteServices() {
    try {
      const response = await fetch(`${window.__FALCONBROOM_CONTROL_URL}/desktop/remote-services`)
      if (!response.ok) throw new Error(`Could not load preferences (${response.status})`)
      const policy = await response.json()
      setRemoteServices(policy)
      setSavedRemoteServices(policy)
      setRemoteServicesError('')
    } catch (error) {
      setRemoteServicesError(String(error.message || error))
    }
  }
  useEffect(() => {
    if (isDesktop && activeTab === 'settings') {
      loadRemoteServices()
      if (!window.__FALCONBROOM_REMOTE_ACTIVE) loadVaultProfiles()
    }
  }, [activeTab])
  async function saveRemoteServices() {
    setRemoteServicesSaving(true)
    setRemoteServicesError('')
    try {
      const saved = await window.__TAURI_INTERNALS__.invoke('set_remote_services', { policy: remoteServices, expected: savedRemoteServices })
      setRemoteServices(saved)
      setSavedRemoteServices(saved)
      setRemoteServicesSaved(true)
    } catch (error) {
      setRemoteServicesError(String(error))
    } finally {
      setRemoteServicesSaving(false)
    }
  }
  const workflowActiveTab = useRef(activeTab)
  const workflowAutosaveTimer = useRef(null)

  // Large selections are transient (they point at preview rows that aren't restored on resume),
  // and serializing them into localStorage on every save freezes the UI.
  const MAX_PERSISTED_SELECTED_CELLS = 200

  function writeWorkflowData(write) {
    if (!isDeletionTestEnabled) return write()
    const report = error => {
      console.warn('Workflow save paused:', error)
      if (!workflowSaveWarning.current) {
        workflowSaveWarning.current = true
        addToast('Workflow saves are paused: test deletion is pending or desktop coordination is unavailable.', 'warn', 9000)
      }
    }
    try {
      if (!workflowOwner || workflowOwner !== workflowAccount.current) throw new Error('Test account changed')
      return writeCoordinatedWorkflowData(window.localStorage, navigator.locks, workflowOwner, () => {
        if (workflowOwner !== workflowAccount.current) throw new Error('Test account changed')
        return write()
      }).catch(report)
    } catch (error) {
      report(error)
    }
  }

  function readWorkflowData(kind) {
    if (accountWorkflowEnabled) {
      if (!desktopWorkflowStore.current || workflowOwner !== workflowAccount.current) {
        throw new Error('Account workflow storage is unavailable')
      }
      return desktopWorkflowStore.current.get(kind)
    }
    if (kind === 'checkpoints') return loadWorkflowCheckpoints(userId, workflowOwner)
    if (kind === 'drafts') return loadUploadDrafts(workflowOwner)
    return loadUploadHistory(workflowOwner)
  }

  function updateWorkflowData(kind, change) {
    const updateDisplay = next => {
      if (kind === 'checkpoints') setWorkflowCheckpoints(next)
      if (kind === 'history') setUploadHistory(next)
    }
    if (accountWorkflowEnabled) {
      try {
        if (!desktopWorkflowStore.current || workflowOwner !== workflowAccount.current) {
          throw new Error('Account workflow storage is unavailable')
        }
        updateDisplay(desktopWorkflowStore.current.update(kind, change))
      } catch (error) {
        console.error('Account workflow save failed', error)
        setWorkflowStorageError('Workflow saves are paused. Copy any unsaved changes and restart the app before continuing.')
      }
      return
    }
    try {
      return writeWorkflowData(() => {
        const next = change(readWorkflowData(kind))
        const key = isDeletionTestEnabled ? testWorkflowKey(workflowOwner, kind)
          : !isDesktop ? browserWorkflowStorageKey(kind, workflowOwner)
            : kind === 'checkpoints' ? `falconbroom-workflow-checkpoints:${userId || "local"}`
              : kind === 'drafts' ? 'falconbroom-upload-drafts' : 'falconbroom-upload-history'
        if (!key) throw new Error('Account storage is unavailable')
        window.localStorage.setItem(key, JSON.stringify(next))
        updateDisplay(next)
      })
    } catch (error) {
      console.error('Workflow save failed', error)
      addToast('Workflow data could not be saved.', 'warn', 9000)
    }
  }

  function captureWorkflowState(kind) {
    if (kind === "source") {
      const persistedSelection = Object.keys(selectedCells || {}).length > MAX_PERSISTED_SELECTED_CELLS ? {} : selectedCells
      return {
        path,
        instruction,
        recipeText,
        recipeFromText,
        recipeId,
        recipeStatus,
        selectedSuggestionSteps,
        regressionModel,
        regressionFeatures,
        regressionGroupBy,
        treatAsMissing,
        selectedCells: persistedSelection,
        selectedColumns,
        previewRows,
      }
    }
    return {
      leftPath,
      rightPath,
      joinLeftOn,
      joinRightOn,
      joinType,
      joinSampleSize,
      suffixLeft,
      suffixRight,
      preferResolve,
      mappingText,
      joinLeftOnArr,
      joinRightOnArr,
      compositePairs,
      exportFormat,
      exportFilename,
    }
  }

  function persistWorkflowCheckpoint(kind, actionLabel = null) {
    const snapshot = captureWorkflowState(kind)
    const identity = kind === "source"
      ? (snapshot.path || "untitled")
      : `${snapshot.leftPath || "no-left"}::${snapshot.rightPath || "no-right"}`
    const id = `${kind}:${identity}`
    updateWorkflowData('checkpoints', checkpoints => {
      const existing = checkpoints.find((item) => item.id === id)
      const timeline = [...(existing?.timeline || [])]
      if (actionLabel) {
        timeline.push({ id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`, label: actionLabel, at: new Date().toISOString() })
      }
      const checkpoint = {
        id,
        kind,
        updated_at: new Date().toISOString(),
        state: snapshot,
        timeline: timeline.slice(-30),
      }
      return [checkpoint, ...checkpoints.filter((item) => item.id !== id)]
        .sort((a, b) => String(b.updated_at || "").localeCompare(String(a.updated_at || "")))
        .slice(0, 12)
    })
  }

  function appendWorkflowCheckpointEvent(id, label) {
    updateWorkflowData('checkpoints', checkpoints =>
      checkpoints.map((item) => item.id === id
        ? {
            ...item,
            updated_at: new Date().toISOString(),
            timeline: [...(item.timeline || []), { id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`, label, at: new Date().toISOString() }].slice(-30),
          }
        : item))
  }

  function recordWorkflowAction(kind, label) {
    persistWorkflowCheckpoint(kind, label)
  }

  function resumeWorkflowCheckpoint(checkpoint) {
    const state = checkpoint?.state || {}
    appendWorkflowCheckpointEvent(checkpoint.id, "Checkpoint resumed")
    if (checkpoint.kind === "source") {
      setPath(state.path || "")
      setInstruction(state.instruction || "")
      setRecipeText(state.recipeText || "")
      setRecipeFromText(state.recipeFromText || null)
      setRecipeId(state.recipeId || "")
      setRecipeStatus(state.recipeStatus || "")
      setSelectedSuggestionSteps(state.selectedSuggestionSteps || [])
      setRegressionModel(state.regressionModel || "linear")
      setRegressionFeatures(state.regressionFeatures || "")
      setRegressionGroupBy(state.regressionGroupBy || "")
      setTreatAsMissing(state.treatAsMissing || "")
      setSelectedCells(state.selectedCells || {})
      setSelectedColumns(state.selectedColumns || null)
      setPreviewRows(state.previewRows ?? 6)
      setPreview(null)
      setGeneratedPreview(null)
      setShowCustomRevisions(true)
      setShowRecipeJson(!!state.recipeText)
      setActiveTab("source")
      if (state.path) {
        setPlainLanguageSuggestions(null)
        try { doInspectSource(state.path, 0) } catch (e) {}
        loadPlainSuggestions(state.path)
      }
      return
    }
    setLeftPath(state.leftPath || "")
    setRightPath(state.rightPath || "")
    setJoinLeftOn(state.joinLeftOn || "")
    setJoinRightOn(state.joinRightOn || "")
    setJoinType(state.joinType || "inner")
    setJoinSampleSize(state.joinSampleSize ?? 5)
    setSuffixLeft(state.suffixLeft || "_left")
    setSuffixRight(state.suffixRight || "_right")
    setPreferResolve(state.preferResolve || "left")
    setMappingText(state.mappingText || "")
    setJoinLeftOnArr(state.joinLeftOnArr || [])
    setJoinRightOnArr(state.joinRightOnArr || [])
    setCompositePairs(state.compositePairs || [])
    setExportFormat(state.exportFormat || "csv")
    setExportFilename(state.exportFilename || "joined")
    setJoinPreviewResult(null)
    setJoinLeftPreview(null)
    setJoinRightPreview(null)
    setActiveTab("joins")
  }

  function deleteWorkflowCheckpoint(id) {
    updateWorkflowData('checkpoints', checkpoints => checkpoints.filter(item => item.id !== id))
  }

  function renderWorkflowCheckpointPanel(kind) {
    const checkpoints = (workflowCheckpoints || []).filter((item) => item.kind === kind)
    return (
      <Card eyebrow="Workflow" title="Saved checkpoints" subtitle="Draft settings and action timeline are stored locally; execution history stays separate.">
        {checkpoints.length ? checkpoints.slice(0, 5).map((item, idx) => {
          const label = kind === "source"
            ? (item.state?.path || "Untitled source workflow")
            : `${item.state?.leftPath || "No left source"} + ${item.state?.rightPath || "No right source"}`
          return (
            <div key={item.id} className="history-item">
              <div style={{flex: "1 1 0", minWidth: 0, overflowWrap: "anywhere"}}>
                <strong title={label}>{label}</strong>{idx === 0 ? <span style={{marginLeft: 8, padding: "1px 8px", borderRadius: 10, fontSize: 11, background: "rgba(16,185,129,0.15)", color: "#047857"}}>Most recent</span> : null}
                <div><small style={{color:"var(--muted)"}}>Saved {item.updated_at ? new Date(item.updated_at).toLocaleString() : ""}</small></div>
                {(item.timeline || []).slice(-4).reverse().map((entry) => (
                  <div key={entry.id}><small style={{color:"var(--muted)"}}>{new Date(entry.at).toLocaleTimeString()} · {entry.label}</small></div>
                ))}
              </div>
              <div className="history-actions" style={{flex: "0 0 auto", display: "flex", gap: 6, whiteSpace: "nowrap"}}>
                <button className="primary" onClick={() => resumeWorkflowCheckpoint(item)}>Continue where I left off</button>
                <button onClick={() => deleteWorkflowCheckpoint(item.id)} aria-label="Delete workflow checkpoint">Delete</button>
              </div>
            </div>
          )
        }) : <div className="empty-state">No checkpoints yet. Changes will be saved as you work.</div>}
      </Card>
    )
  }

  const queueDerived = useMemo(() => {
    // If server returned a paged response, use that directly
    if (adminQueue && adminQueue.queue) {
      const q = adminQueue.queue
      return {
        all: q.items || [],
        filtered: q.items || [],
        page: q.page || 1,
        pageSize: q.page_size || q.pageSize || 10,
        total: q.total || (q.items || []).length,
        pages: q.pages || 1,
        items: q.items || [],
      }
    }

    const a = (adminQueue?.audit_exports || []).map((q) => ({...q, _type: 'audit'}))
    const b = (adminQueue?.propagation || []).map((q) => ({...q, _type: 'propagation'}))
    const all = [...a, ...b]
    const ft = (queueFilterText || '').toLowerCase().trim()
    let filtered = all.filter((it) => {
      if (queueServiceFilter && queueServiceFilter !== 'all') {
        if (queueServiceFilter === 'audit' && it._type !== 'audit') return false
        if (queueServiceFilter === 'prop' && it._type !== 'propagation') return false
      }
      if (!ft) return true
      if ((it.name || '').toLowerCase().includes(ft)) return true
      if ((it.path || '').toLowerCase().includes(ft)) return true
      try {
        const s = JSON.stringify(it.meta || {})
        if (s.toLowerCase().includes(ft)) return true
      } catch (e) {}
      return false
    })
    const page = Math.max(1, queuePage || 1)
    const pageSize = Math.max(1, queuePageSize || 10)
    const total = filtered.length
    const pages = Math.max(1, Math.ceil(total / pageSize))
    const idx = Math.min(page - 1, pages - 1)
    const slice = filtered.slice(idx * pageSize, idx * pageSize + pageSize)
    return { all: all, filtered, page, pageSize, total, pages, items: slice }
  }, [adminQueue, queueFilterText, queueServiceFilter, queuePage, queuePageSize])

  const backgroundBusy = uploadsLoading || inspectionLoading || profileLoading || previewLoading || applyLoading

  const activeItem = NAV_ITEMS.find((item) => item.id === activeTab) || NAV_ITEMS[0]

  const ADMIN_NAV_ITEM = { section: "Account", id: "admin_metrics", label: "Admin", detail: "Metrics & monitoring", icon: "⚑" }

  const navItemsToRender = useMemo(() => {
    try {
      const base = NAV_ITEMS.slice()
      // show admin nav when logged-in user is admin
      if (accountUser && (accountUser.role === 'admin' || accountUser.is_admin)) {
        if (!base.find((i) => i.id === ADMIN_NAV_ITEM.id)) base.push(ADMIN_NAV_ITEM)
      }
      // also show admin nav when an ADMIN_TOKEN is supplied to the desktop app
      try {
        const hasAdminToken = typeof window !== 'undefined' && (
          !!window.localStorage.getItem('ADMIN_TOKEN') ||
          !!window.localStorage.getItem('admin_token') ||
          !!window.localStorage.getItem('falconbroom_admin_token')
        )
        if (hasAdminToken && !base.find((i) => i.id === ADMIN_NAV_ITEM.id)) base.push(ADMIN_NAV_ITEM)
      } catch (e) {
        // ignore access errors
      }
      return base
    } catch (e) { return NAV_ITEMS }
  }, [accountUser])

  const themeClass = theme === "light" ? "theme-light" : "theme-dark"

  function persistTheme(nextTheme) {
    setTheme(nextTheme)
    window.localStorage.setItem("falconbroom-theme", nextTheme)
  }

  function persistRailCollapsed(nextValue) {
    setRailCollapsed(nextValue)
    window.localStorage.setItem("falconbroom-rail-collapsed", String(nextValue))
  }

  function persistUploadHistory(nextHistory) {
    const trimmed = nextHistory.slice(0, 8)
    updateWorkflowData('history', () => trimmed)
  }

  // Admin metrics dashboard: parses Prometheus metrics and shows key values
  function AdminMetricsView() {
    const [metricsText, setMetricsText] = useState('Loading metrics...')
    const [parsed, setParsed] = useState(null)
    const [autoRefresh, setAutoRefresh] = useState(true)
    const [lastRefreshedAt, setLastRefreshedAt] = useState(null)
    useEffect(() => {
      let cancelled = false
      async function load() {
        try {
          const res = await authFetch(`${BACKEND}/metrics`)
          if (!res.ok) {
            const t = await res.text()
            if (!cancelled) setMetricsText('Metrics not available: ' + res.status + ' ' + t)
            return
          }
          const txt = await res.text()
          if (!cancelled) setMetricsText(txt)
          // parse Prometheus text format
          const lines = txt.split(/\r?\n/)
          const metrics = {}
          for (let l of lines) {
            l = l.trim()
            if (!l || l.startsWith('#')) continue
            // split name/labels and value
            const m = l.match(/^(\w+)(\{[^}]*\})?\s+(\S+)$/)
            if (!m) continue
            const name = m[1]
            const labelsRaw = m[2]
            const value = Number(m[3])
            const labels = {}
            if (labelsRaw) {
              const inner = labelsRaw.slice(1, -1)
              // split by comma but ignore commas inside quotes
              const parts = inner.match(/(\w+)="([^"]*)"/g) || []
              parts.forEach(p => {
                const mm = p.match(/(\w+)="([^"]*)"/)
                if (mm) labels[mm[1]] = mm[2]
              })
            }
            if (!metrics[name]) metrics[name] = []
            metrics[name].push({ labels, value })
          }
          // compute summaries
          const previewReq = (metrics['fbroom_preview_requests_total'] || []).reduce((s, e) => s + (isNaN(e.value) ? 0 : e.value), 0)
          const previewWarn = (metrics['fbroom_preview_warnings_total'] || []).reduce((s, e) => s + (isNaN(e.value) ? 0 : e.value), 0)
          const runs = metrics['fbroom_recipe_runs_total'] || []
          const runsByStatus = {}
          const runsByRecipe = {}
          runs.forEach(r => {
            const status = r.labels.status || 'unknown'
            const rid = r.labels.recipe_id || 'unknown'
            runsByStatus[status] = (runsByStatus[status] || 0) + (isNaN(r.value) ? 0 : r.value)
            runsByRecipe[rid] = (runsByRecipe[rid] || 0) + (isNaN(r.value) ? 0 : r.value)
          })
          const topRecipes = Object.entries(runsByRecipe).sort((a,b)=>b[1]-a[1]).slice(0,10)
          if (!cancelled) setParsed({ previewReq, previewWarn, runsByStatus, topRecipes, raw: metrics })
          if (!cancelled) setLastRefreshedAt(new Date().toISOString())
        } catch (e) {
          if (!cancelled) setMetricsText('Metrics fetch failed: ' + e.message)
        }
      }
      // auto-refresh on document processed events
      const handler = () => { load() }
      try { window.addEventListener('fbroom:documentProcessed', handler) } catch (e) {}

      // periodic refresh every 30s when enabled
      let iv = null
      function startInterval() {
        try {
          iv = setInterval(() => { load() }, 30000)
        } catch (e) { iv = null }
      }

      load()
      if (autoRefresh) startInterval()

      return () => {
        cancelled = true
        try { window.removeEventListener('fbroom:documentProcessed', handler) } catch (e) {}
        try { if (iv) clearInterval(iv) } catch (e) {}
      }
    }, [autoRefresh])

    if (!parsed) {
      return (
        <Card eyebrow="Admin" title="Metrics" subtitle="Prometheus metrics endpoint">
          <pre className="json-block json-block-soft">{metricsText}</pre>
        </Card>
      )
    }

    return (
      <div>
        <div style={{display:'flex',justifyContent:'space-between',alignItems:'center',marginBottom:8}}>
          <h3 style={{margin:0}}>Metrics Dashboard</h3>
          <div style={{display:'flex',alignItems:'center',gap:12}}>
            <label style={{fontSize:'0.9rem',color:'var(--muted)'}}>
              <input type="checkbox" checked={autoRefresh} onChange={(e) => setAutoRefresh(Boolean(e.target.checked))} /> Auto-refresh (30s)
            </label>
            {lastRefreshedAt ? <small style={{color:'var(--muted)'}}>Last: {new Date(lastRefreshedAt).toLocaleTimeString()}</small> : null}
          </div>
        </div>

        <div style={{display:'grid',gridTemplateColumns:'repeat(3,1fr)',gap:12}}>
          <Card eyebrow="Preview" title="Preview requests" subtitle="Total preview requests">
            <Stat label="Requests" value={String(parsed.previewReq)} tone="teal" />
            <Stat label="Warnings" value={String(parsed.previewWarn)} tone="amber" />
          </Card>

          <Card eyebrow="Runs" title="Recipe runs" subtitle="Aggregated by status">
            <div style={{display:'flex',flexDirection:'column',gap:6}}>
              {Object.entries(parsed.runsByStatus).length === 0 ? (
                <div className="empty-state">No run metrics yet</div>
              ) : (
                Object.entries(parsed.runsByStatus).map(([s,c]) => (
                  <div key={s} style={{display:'flex',justifyContent:'space-between',alignItems:'center'}}>
                    <div style={{textTransform:'capitalize'}}>{s}</div>
                    <div><strong>{String(c)}</strong></div>
                  </div>
                ))
              )}
            </div>
          </Card>

          <Card eyebrow="Top" title="Top recipes" subtitle="By run count (last scrape)">
            {parsed.topRecipes.length === 0 ? (
              <div className="empty-state">No recipes</div>
            ) : (
              <div style={{display:'flex',flexDirection:'column',gap:6}}>
                {parsed.topRecipes.map(([rid, count]) => (
                  <div key={rid} style={{display:'flex',justifyContent:'space-between'}}>
                    <div style={{overflow:'hidden',textOverflow:'ellipsis'}}>{rid}</div>
                    <div><strong>{String(count)}</strong></div>
                  </div>
                ))}
              </div>
            )}
          </Card>
        </div>

        <div style={{marginTop:12}}>
          <Card eyebrow="Raw" title="Raw metrics" subtitle="Prometheus text">
            <pre className="json-block json-block-soft" style={{whiteSpace:'pre-wrap',maxHeight:320,overflow:'auto'}}>{metricsText}</pre>
          </Card>
        </div>
      </div>
    )
  }

  async function doInspectSource(nextPath, nextOffset = 0, nextSheetName = sourceSheetName) {
    try {
      const requestBody = { path: nextPath, offset: nextOffset, limit: INSPECT_PAGE_SIZE }
      if (nextSheetName) requestBody.sheet_name = nextSheetName
      const res = await authFetch(`${BACKEND}/inspect`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(requestBody),
      })
      if (!res.ok) {
        const text = await res.text()
        console.error('Inspect failed', res.status, text)
        addToast(`Inspect failed: ${res.status}`,'error',6000)
        return
      }
      const j = await res.json()
      const sheets = Array.isArray(j.sheets) ? j.sheets : []
      const sanitized = j.inspection
        ? (sheets.length ? j.inspection : sanitizeInspection(j.inspection))
        : null
      setSourceSheets(sheets)
      setSourceSheetName(j.sheet_name || "")
      setSourceInspection(sanitized)
      setDiagnostics(sanitized?.diagnostics || null)
      // build a lightweight profile from the reconstructed inspection so
      // the UI (uploads tab) shows only data columns, not metadata/extraction cols
      try {
        const p = {}
        const cols = sanitized?.columns || []
        const diag = sanitized?.diagnostics || {}
        cols.forEach((c) => {
          try {
            const info = diag[c] || {}
            p[c] = { dtype: 'str', nulls: info.missing_count || 0, unique: info.unique_count || 0 }
          } catch (e) {
            p[c] = { dtype: 'str', nulls: 0, unique: 0 }
          }
        })
        setProfile(p)
      } catch (e) {
        // ignore profile build errors
      }
      setInspectOffset(nextOffset)
      try {
        // notify admin dashboard that a document was processed/inspected
        if (typeof window !== 'undefined' && window.dispatchEvent) {
          window.dispatchEvent(new CustomEvent('fbroom:documentProcessed', { detail: { path: nextPath } }))
        }
      } catch (e) {}
    // mark last refreshed on uploads list for UI
    setUploadsList((list) => {
      if (!list) return list
      return list.map((it) => {
        try {
          if (_normalizePathMatch(it.path || '', nextPath || '')) {
            return { ...it, last_refreshed: new Date().toISOString() }
          }
        } catch (e) {
          // ignore
        }
        return it
      })
    })
    } catch (err) {
      console.error('Inspect request failed', err)
      addToast('Inspect request failed: ' + (err.message || String(err)), 'error', 6000)
    }
  }

  function chooseSourceWorksheet(sheetName) {
    setSourceSheetName(sheetName)
    setSourceInspection(null)
    setDiagnostics(null)
    if (path) doInspectSource(path, 0, sheetName || null)
  }

  async function loadPlainSuggestions(nextPath) {
    try {
      const mdRes = await authFetch(`${BACKEND}/metadata`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path: nextPath }) })
      if (!mdRes.ok) return
      const md = await mdRes.json()
      const pls = md?.metadata?.plain_language_suggestions || []
      if (Array.isArray(pls)) setPlainLanguageSuggestions(pls)
    } catch (e) {
      // suggestions are optional; the rest of the workflow still works
    }
  }

  async function doProfileForPath(nextPath) {
    setProfileLoading(true)
    try {
      const profileRes = await authFetch(`${BACKEND}/profile`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: nextPath }),
      })
      if (!profileRes.ok) {
        const text = await profileRes.text()
        console.error('Profile failed', profileRes.status, text)
        addToast(`Profile failed: ${profileRes.status}`,'error',6000)
        setProfileLoading(false)
        return
      }
      const profilePayload = await profileRes.json()
      setProfile(profilePayload.profile)
      await doInspectSource(nextPath, 0)
      // fetch metadata (suggestions) to populate plain-language suggestions
      try {
        const mdRes = await authFetch(`${BACKEND}/metadata`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path: nextPath }) })
        if (mdRes.ok) {
          const md = await mdRes.json()
          const pls = md?.metadata?.plain_language_suggestions || []
          if (pls && Array.isArray(pls)) setPlainLanguageSuggestions(pls)
        }
      } catch (e) {
        // ignore
      }
      try {
        if (typeof window !== 'undefined' && window.dispatchEvent) {
          window.dispatchEvent(new CustomEvent('fbroom:documentProcessed', { detail: { path: nextPath } }))
        }
      } catch (e) {}
    } catch (err) {
      console.error('Profile request failed', err)
      addToast('Profile request failed: ' + (err.message || String(err)), 'error', 6000)
    } finally {
      setProfileLoading(false)
    }
  }

  useEffect(() => {
    async function fetchMe() {
      let token = authToken
      try {
        if (!token) token = await tokenStore.getAccess()
        console.debug('fetchMe: initial token present?', !!token)
      } catch (e) {}
      if (!token) {
        // try to refresh via httpOnly cookie
        try {
          try { console.debug('fetchMe: attempting /refresh because no token') } catch (e) {}
            const backendBase = (BACKEND === '/api' ? 'http://127.0.0.1:3009' : BACKEND)
            const rres = await fetch(`${backendBase}/refresh`, { method: 'POST', credentials: 'include' })
          try { console.debug('fetchMe: /refresh status', rres.status) } catch (e) {}
          if (rres.ok) {
            const jr = await rres.json()
            token = jr.access_token
            await saveToken(token)
            try { console.debug('fetchMe: obtained access token from /refresh') } catch (e) {}
          } else {
            // try dev-local fallback: send refresh token from localStorage in Authorization header
            try {
              const devRefresh = await tokenStore.getRefresh()
              if (devRefresh) {
                try { console.debug('fetchMe: attempting /refresh with dev refresh token') } catch (e) {}
                const backendBase = (BACKEND === '/api' ? 'http://127.0.0.1:3009' : BACKEND)
                const r2 = await fetch(`${backendBase}/refresh`, { method: 'POST', headers: { 'Authorization': `Bearer ${devRefresh}` }, credentials: 'include' })
                try { console.debug('fetchMe: /refresh(dev) status', r2.status) } catch (e) {}
                if (r2.ok) {
                  const jr = await r2.json()
                  token = jr.access_token
                  await saveToken(token)
                  try { console.debug('fetchMe: obtained access token from /refresh (dev)') } catch (e) {}
                  try { window.dispatchEvent(new CustomEvent('fb_backend_refresh_success', { detail: { source: 'fetchMe' } })) } catch(e){}
                } else {
                  try { window.dispatchEvent(new CustomEvent('fb_backend_refresh_failure', { detail: { status: r2.status } })) } catch(e){}
                  // clear stale dev refresh tokens on 400/401 responses
                  try {
                    if (r2 && (r2.status === 400 || r2.status === 401)) {
                      await tokenStore.removeRefresh()
                    }
                  } catch (e) {}
                }
              }
            } catch (e) {
              // ignore
            }
          }
        } catch (e) {
          // ignore
        }
      }
      if (!token) return
      try {
        const res = await authFetch(`${BACKEND}/me`, { headers: {} })
        if (!res.ok) {
          setAccountUser(null)
          return
        }
        const j = await res.json()
        setAccountUser(j)
        setTeamName(j.team_name || '')
        setTeamMembers(j.team_members || [])
      } catch (e) {
        // ignore
      }
    }
    fetchMe()
  }, [authToken])

  // unauthenticated view (rendered inside main return to keep hooks order stable)
  const unauthView = !accountUser ? (
    <div className={`auth-root-wrap`}>
      <div className="toasts-root" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast toast-${t.tone || 'info'}`}>
            <div className="toast-left"><span className="toast-icon" aria-hidden>{t.tone === 'success' ? '✔' : t.tone === 'error' ? '✖' : t.tone === 'warn' ? '⚠' : 'ℹ'}</span></div>
            <div className="toast-body">{t.message}</div>
            <button className="toast-close" aria-label="Dismiss" onClick={() => removeToast(t.id)}>✕</button>
            <div className="toast-progress" style={{animationDuration: `${t.ttl || 4200}ms`}} />
          </div>
        ))}
      </div>

      <div className="auth-root" style={{display:'flex',justifyContent:'center',alignItems:'center',minHeight:'100vh',padding:48}}>
        <div style={{maxWidth:920,display:'flex',gap:28,alignItems:'stretch',width:'100%'}}>
          <div className="card" style={{flex:1}}>
            <div className="card-header"><h2>Welcome back</h2><p>Log in to access your account, uploads, and recipes.</p></div>
            <div style={{padding:12}}>
              <label>Email</label>
              <input type="email" value={loginIdentity} onChange={(e)=>setLoginIdentity(e.target.value)} placeholder="you@example.com" />
              <label style={{marginTop:8}}>Password</label>
              <input type="password" value={loginPassword} onChange={(e)=>setLoginPassword(e.target.value)} onKeyDown={(e)=>{ if (e.key === 'Enter') doLogin() }} placeholder="password" />
              <div style={{marginTop:12,display:'flex',gap:8,flexWrap:'wrap'}}>
                <button className="primary" onClick={doLogin}>Log in</button>
                <button onClick={doPasswordReset}>Forgot password?</button>
                <button onClick={doResendVerification}>Resend verification email</button>
              </div>
              <div style={{marginTop:12,color:'var(--muted)'}}>If you don't have an account, create one below.</div>
            </div>
          </div>
          <div className="card" style={{flex:1}}>
            <div className="card-header"><h2>Create account</h2><p>Sign up to save your work and access your account.</p></div>
            <div style={{padding:12}}>
              <label>Username</label>
              <input value={signupUsername} onChange={(e)=>setSignupUsername(e.target.value)} placeholder="username" />
              <label style={{marginTop:8}}>Email</label>
              <input type="email" value={signupEmail} onChange={(e)=>setSignupEmail(e.target.value)} placeholder="you@example.com" />
              <label style={{marginTop:8}}>Password (min 8 characters)</label>
              <input type="password" value={signupPassword} onChange={(e)=>setSignupPassword(e.target.value)} placeholder="password" />
              <div style={{marginTop:12,display:'flex',gap:8}}>
                <button className="primary" onClick={doSignup}>Create account</button>
                <button onClick={()=>{ setSignupUsername(''); setSignupEmail(''); setSignupPassword('') }}>Clear</button>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  ) : null
  async function fetchSharedUploads() {
    try {
      const res = await authFetch(`${BACKEND}/uploads/shared`)
      if (!res.ok) return
      const j = await res.json()
      setSharedUploads(j.uploads || [])
    } catch (e) {
      // ignore
    }
  }

  async function refreshAccount() {
    try {
      const mres = await authFetch(`${BACKEND}/me`, { headers: {} })
      if (mres.ok) { const mj = await mres.json(); setAccountUser(mj); setTeamName(mj.team_name || ''); setTeamMembers(mj.team_members || []) }
    } catch (e) {}
  }

  async function inviteTeamMember() {
    if (!newMemberEmail || !newMemberEmail.includes('@')) { addToast('Enter a valid email', 'warn'); return }
    try {
      const res = await authFetch(`${BACKEND}/team/invite`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email: newMemberEmail, role: newMemberRole, team_name: teamName || undefined }) })
      if (!res.ok) { const t = await res.text(); addToast('Invite failed: ' + t, 'error'); return }
      const j = await res.json()
      if (j.email_sent) {
        addToast('Invite emailed to ' + newMemberEmail, 'success')
      } else {
        addToast('Email is not configured, so the invite was not emailed. Copy the token below and send it to ' + newMemberEmail, 'warn', 8000)
        if (j.token) setLastInviteToken(j.token)
      }
      setNewMemberEmail('')
      await refreshAccount()
      await fetchTeamInvites()
      await fetchTeamMembers()
    } catch (e) { addToast('Invite error: ' + e.message, 'error') }
  }

  async function fetchTeamInvites() {
    try {
      const res = await authFetch(`${BACKEND}/team/invites`, { method: 'GET' })
      if (!res.ok) return
      const j = await res.json()
      setPendingInvites(j.invites || [])
    } catch (e) {
      // ignore
    }
  }

  async function fetchTeamMembers() {
    try {
      const res = await authFetch(`${BACKEND}/team/members`, { method: 'GET' })
      if (!res.ok) return
      const j = await res.json()
      setTeamMemberObjects(j.members || [])
      setTeamName(j.team_name || teamName)
    } catch (e) {}
  }

  async function adminRevokeInvite(inviteId) {
    try {
      if (!window.confirm('Revoke this invite?')) return
      const res = await authFetch(`${BACKEND}/team/invites/${encodeURIComponent(inviteId)}`, { method: 'DELETE' })
      if (!res.ok) { addToast('Revoke failed', 'error'); return }
      addToast('Invite revoked', 'info')
      await fetchTeamInvites()
    } catch (e) { addToast('Revoke error: ' + e.message, 'error') }
  }

  async function changeMemberRole(email, role) {
    try {
      const res = await authFetch(`${BACKEND}/team/members`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action: 'update_role', email, role }) })
      if (!res.ok) { addToast('Role update failed', 'error'); return }
      addToast('Role updated', 'success')
      await fetchTeamMembers()
    } catch (e) { addToast('Role update error: ' + e.message, 'error') }
  }

  async function transferOwnership(email) {
    try {
      if (!window.confirm(`Transfer ownership to ${email}? This will make them the team owner.`)) return
      const res = await authFetch(`${BACKEND}/team/owners`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action: 'transfer', email }) })
      if (!res.ok) { const t = await res.text(); addToast('Transfer failed: ' + t, 'error'); return }
      addToast('Ownership transferred', 'success')
      await fetchTeamMembers()
      await fetchTeamInvites()
    } catch (e) { addToast('Transfer error: ' + e.message, 'error') }
  }

  async function acceptInvite() {
    if (!inviteToken) { addToast('Enter invite token', 'warn'); return }
    try {
      const res = await authFetch(`${BACKEND}/team/accept`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token: inviteToken.trim() }) })
      if (!res.ok) {
        let msg = ''
        try { const j = await res.json(); msg = j.detail || '' } catch (e) { msg = await res.text() }
        if (res.status === 401) msg = 'Sign in (Settings tab) with the invited email first.'
        addToast('Accept failed: ' + msg, 'error', 7000); return
      }
      addToast('Invite accepted', 'success')
      setInviteToken('')
      await refreshAccount()
      await fetchTeamMembers()
      await fetchTeamInvites()
    } catch (e) { addToast('Accept error: ' + e.message, 'error') }
  }

  async function removeTeamMember(email) {
    try {
      // call server-side removal (owner endpoint) if authenticated
      const token = authToken || await tokenStore.getAccess()
      if (token) {
        const res = await authFetch(`${BACKEND}/team/members`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action: 'remove', email }) })
        if (!res.ok) { addToast('Remove failed', 'error'); return }
        addToast('Removed ' + email, 'info')
        await fetchTeamMembers()
        await fetchTeamInvites()
        return
      }
      const next = (teamMembers || []).filter(x => x !== email)
      setTeamMembers(next)
      await saveAccountUpdates()
      addToast('Removed ' + email, 'info')
    } catch (e) { addToast('Remove failed: ' + e.message, 'error') }
  }

  async function toggleShare(upload, share) {
    try {
      const res = await authFetch(`${BACKEND}/uploads/${encodeURIComponent(upload.name)}/share`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ shared: !!share }) })
      if (!res.ok) { const t = await res.text(); addToast('Share failed: ' + t, 'error'); return }
      addToast((share ? 'Shared' : 'Unshared') + ' ' + upload.name, 'success')
      await fetchSharedUploads()
      await fetchUploads()
    } catch (e) { addToast('Share error: ' + e.message, 'error') }
  }

  // Open WebSocket when Team tab is active for live updates
  useEffect(() => {
    // deep link from invite email: /accept-invite?token=...
    try {
      const params = new URLSearchParams(window.location.search)
      const t = params.get('token')
      if (TEAM_ENABLED && t && window.location.pathname.includes('accept-invite')) { setInviteToken(t); setActiveTab('team') }
    } catch (e) {}
  }, [])

  useEffect(() => {
    let ws = null
    let cancelled = false
    if (TEAM_ENABLED && activeTab === 'team') {
      fetchTeamInvites()
      fetchTeamMembers()
      fetchSharedUploads()
      ;(async () => {
        try {
          const tok = authToken || await tokenStore.getAccess()
          if (!tok || cancelled) return
          const wsUrl = (BACKEND || '').replace(/^http/, 'ws') + '/ws/shared?token=' + encodeURIComponent(tok)
          ws = new WebSocket(wsUrl)
          ws.onopen = () => { setWsConnected(true) }
          ws.onmessage = (ev) => {
            try {
              const msg = JSON.parse(ev.data)
              if (msg.type === 'init' && Array.isArray(msg.uploads)) {
                setSharedUploads(msg.uploads)
              } else if (msg.type === 'shared_changed' || msg.type === 'uploads_changed') {
                fetchSharedUploads()
                fetchUploads()
              }
            } catch (e) {
              // ignore parse errors
            }
          }
          ws.onclose = () => { setWsConnected(false) }
          ws.onerror = () => { setWsConnected(false) }
        } catch (e) {
          setWsConnected(false)
        }
      })()
    }
    return () => { cancelled = true; try { if (ws) ws.close() } catch (e) {} }
  }, [activeTab])

  async function saveToken(access) {
    setAuthToken(access)
    try { await tokenStore.setAccess(access) } catch(e){}
  }

  useEffect(() => {
    function handleRefreshed(e) {
      try { if (e && e.detail && e.detail.access_token) saveToken(e.detail.access_token) } catch (err) {}
    }
    function handleRefreshStart() { setRefreshingAuth(true) }
    function handleRefreshDone() { setRefreshingAuth(false) }
    function handleBackendRefreshSuccess() { addToast('Authentication refreshed (backend)', 'success', 3000) }
    function handleBackendRefreshFailure(e) { const s = e && e.detail && e.detail.status ? (' status=' + e.detail.status) : ''; addToast('Backend refresh failed' + s, 'error', 5000) }
    window.addEventListener('fb_access_token_refreshed', handleRefreshed)
    window.addEventListener('fb_refresh_started', handleRefreshStart)
    window.addEventListener('fb_refresh_finished', handleRefreshDone)
    window.addEventListener('fb_backend_refresh_success', handleBackendRefreshSuccess)
    window.addEventListener('fb_backend_refresh_failure', handleBackendRefreshFailure)
    function handleDownload(e){ try { const fn = e && e.detail && e.detail.filename ? e.detail.filename : 'download'; addToast('Downloaded: ' + fn, 'success', 5000) } catch(err) {} }
    window.addEventListener('fb_download_completed', handleDownload)
    return () => { window.removeEventListener('fb_access_token_refreshed', handleRefreshed); window.removeEventListener('fb_download_completed', handleDownload); window.removeEventListener('fb_refresh_started', handleRefreshStart); window.removeEventListener('fb_refresh_finished', handleRefreshDone); window.removeEventListener('fb_backend_refresh_success', handleBackendRefreshSuccess); window.removeEventListener('fb_backend_refresh_failure', handleBackendRefreshFailure) }
  }, [])

  // use global authFetch from ./utils/authFetch

  async function doSignup() {
    const email = (signupEmail || '').trim()
    if (!email || !/^\S+@\S+\.\S+$/.test(email)) { addToast('Enter a valid email address', 'warn'); return }
    if (!signupPassword || signupPassword.length < 8) { addToast('Password must be at least 8 characters', 'warn'); return }
    try {
      // Use Supabase client for signup
      const supabase = (await import('./supabaseClient')).default
      const signupOptions = { data: { username: signupUsername || email } }
      if (!isDesktop) {
        signupOptions.emailRedirectTo = authRedirectUrl(import.meta.env.BASE_URL, window.location.origin)
      }
      const { error } = await supabase.auth.signUp({
        email,
        password: signupPassword,
        options: signupOptions,
      })
      if (error) { addToast('Signup failed: ' + error.message, 'error'); return }
      addToast('Account created. Check ' + email + ' for a verification link, then sign in.', 'success', 8000)
      setLoginIdentity(email)
      setSignupUsername(''); setSignupEmail(''); setSignupPassword('')
    } catch (e) { addToast('Signup error: ' + e.message, 'error') }
  }

  async function doPasswordReset() {
    const email = (loginIdentity || '').trim()
    if (!email || !email.includes('@')) { addToast('Enter your account email in the sign-in box first', 'warn'); return }
    try {
      const supabase = (await import('./supabaseClient')).default
      const { error } = await supabase.auth.resetPasswordForEmail(email, {
        redirectTo: isDesktop
          ? window.location.origin
          : authRedirectUrl(import.meta.env.BASE_URL, window.location.origin),
      })
      if (error) { addToast('Reset failed: ' + error.message, 'error'); return }
      addToast('Password reset email sent to ' + email, 'success', 6000)
    } catch (e) { addToast('Reset error: ' + e.message, 'error') }
  }

  async function doResendVerification() {
    const email = (loginIdentity || '').trim()
    if (!email || !email.includes('@')) { addToast('Enter your account email in the sign-in box first', 'warn'); return }
    try {
      const supabase = (await import('./supabaseClient')).default
      const { error } = await supabase.auth.resend({ type: 'signup', email })
      if (error) { addToast('Resend failed: ' + error.message, 'error'); return }
      addToast('Verification email re-sent to ' + email, 'success', 6000)
    } catch (e) { addToast('Resend error: ' + e.message, 'error') }
  }

  async function doSetNewPassword() {
    if (!recoveryPassword || recoveryPassword.length < 8) { addToast('Password must be at least 8 characters', 'warn'); return }
    try {
      const supabase = (await import('./supabaseClient')).default
      const { error } = await supabase.auth.updateUser({ password: recoveryPassword })
      if (error) { addToast('Password update failed: ' + error.message, 'error'); return }
      addToast('Password updated', 'success')
      setRecoveryPassword(''); setRecoveryMode(false)
    } catch (e) { addToast('Password update error: ' + e.message, 'error') }
  }

  useEffect(() => {
    const unsubscribe = passwordRecoveryTracker.subscribe(() => {
      if (!isDesktop) {
        setRecoveryMode(true)
        setActiveTab('settings')
      }
    })
    return unsubscribe
  }, [])

  async function doLogin() {
    try {
      const supabase = (await import('./supabaseClient')).default
      const { data, error } = await supabase.auth.signInWithPassword({ email: (loginIdentity || '').trim(), password: loginPassword })
      if (error) {
        const unconfirmed = /not confirmed/i.test(error.message || '')
        addToast('Login failed: ' + error.message + (unconfirmed ? ' — use "Resend verification email" below.' : ''), 'error', 7000)
        return
      }
      const access = data?.session?.access_token
      const refresh = data?.session?.refresh_token
      if (access) await saveToken(access)
      if (refresh) {
        try { await tokenStore.setRefresh(refresh) } catch(e){}
      }
      setLoginIdentity(''); setLoginPassword('')
      // refresh local account info
      try { window.dispatchEvent(new CustomEvent('fb_signed_in')) } catch(e){}
      addToast('Logged in', 'success')
    } catch (e) { addToast('Login error: ' + e.message, 'error') }
  }

  async function doLogout() {
    schedulePassphrases.current = { owner: null, values: {} }
    let failed = false
    try {
      const supabase = (await import('./supabaseClient')).default
      const { error } = await supabase.auth.signOut()
      if (error) throw error
    } catch (e) {
      console.error('Sign-out failed', e)
      failed = true
    }
    setAccountUser(null); setAuthToken(''); try { window.localStorage.removeItem('falconbroom_access_token') } catch {}
    // refresh cookie cleared by server during logout
    try { window.localStorage.setItem('fb_manual_signed_out', '1') } catch (e) {}
    for (const remove of [tokenStore.removeAccess, tokenStore.removeRefresh]) {
      try { await remove() } catch (e) { console.error('Credential removal failed', e); failed = true }
    }
    addToast(failed ? 'Sign-out or credential removal failed. Retry and check this device’s saved credentials.' : 'Logged out', failed ? 'error' : 'info')
  }

  async function saveAccountUpdates() {
    try {
      const token = authToken || await tokenStore.getAccess()
      if (!token) { addToast('Not authenticated', 'error'); return }
      const body = { email: accountUser?.email || '' }
      const res = await authFetch(`${BACKEND}/account`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
      if (!res.ok) { addToast('Update failed', 'error'); return }
      const j = await res.json()
      setAccountUser(j)
      addToast('Account updated', 'success')
    } catch (e) { addToast('Update error: ' + e.message, 'error') }
  }

  async function doAccountExport() {
    try {
      const token = authToken || await tokenStore.getAccess()
      if (!token) { addToast('Not authenticated', 'error'); return }
      const res = await authFetch(`${BACKEND}/account/export`, { method: 'POST' })
      if (!res.ok) { addToast('Export request failed', 'error'); return }
      const j = await res.json()
      addToast('Export enqueued: ' + j.job_id, 'info')
    } catch (e) { addToast('Export error: ' + e.message, 'error') }
  }

  async function doOptOut() {
    try {
      const payload = { user_id: accountUser?.id || undefined, email: accountUser?.email || undefined, reason: 'user_requested' }
      const res = await authFetch(`${BACKEND}/privacy/optout`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
      if (!res.ok) { const t = await res.text(); addToast('Opt-out failed: ' + t, 'error'); return }
      addToast('You have opted out of sale/targeted sharing', 'info')
    } catch (e) { addToast('Opt-out error: ' + e.message, 'error') }
  }

  async function doOptIn() {
    try {
      const payload = { user_id: accountUser?.id || undefined, email: accountUser?.email || undefined }
      const res = await authFetch(`${BACKEND}/privacy/optin`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
      if (!res.ok) { const t = await res.text(); addToast('Opt-in failed: ' + t, 'error'); return }
      addToast('You have revoked opt-out and opted in', 'success')
    } catch (e) { addToast('Opt-in error: ' + e.message, 'error') }
  }

  async function doAccountDelete() {
    try {
      const token = authToken || await tokenStore.getAccess()
      if (!token) { addToast('Not authenticated', 'error'); return }
      if (isDeletionTestProject && !isDeletionTestEnabled) {
        addToast('Test account deletion is not enabled in this build.', 'warn')
        return
      }
      if (!isDesktop && !isDeletionTestEnabled && accountUser?.auth_provider === 'supabase') {
        const supabase = (await import('./supabaseClient')).default
        const inventory = await listDeletionMfaFactors(supabase.auth)
        const factors = [...inventory.totp, ...inventory.webauthn]
        setDeleteMfaFactors(factors)
        setDeleteMfaUnsupported(inventory.unsupported)
        setDeleteMfaFactorsLoaded(true)
        if (factors.length || inventory.unsupported) {
          const selected = factors.find(factor => factor.id === deleteMfaFactorId) ||
            (factors.length === 1 ? factors[0] : null)
          const session = await completeDeletionMfaStepUp(
            supabase.auth,
            selected?.id || '',
            selected?.type || '',
            deleteMfaCode,
            deletionWebAuthnConfig(),
          )
          if (session) {
            await saveToken(session.access_token)
            if (session.refresh_token) await tokenStore.setRefresh(session.refresh_token)
          }
        }
      }
      const payload = { password: deletePassword, confirm_text: deleteConfirmTextLocal }
      if (isDeletionTestEnabled) {
        if (!workflowOwner || workflowOwner !== workflowAccount.current) throw new Error('Test account changed; restart the app')
        payload.test_anon_key = testDeletionPublishableKey
        payload.test_user_id = workflowOwner
      }
      const start = async () => {
        const res = await authFetch(`${BACKEND}/account/delete`, { method: 'POST', headers: { 'Content-Type':'application/json' }, body: JSON.stringify(payload) })
        if (!res.ok) throw new Error(await res.text())
        return res.json()
      }
      const result = isDeletionTestEnabled
        ? await startCoordinatedTestDeletion(window.localStorage, navigator.locks, workflowOwner, fetchTestDeletionStatus, start)
        : await start()
      if (!isDeletionTestProject && result.ok === false) {
        const reason = result.status === 'billing_review_required'
          ? 'billing status needs review. Resolve any subscription with its provider, then retry.'
          : `${result.status || 'review required'}. No further local cleanup was performed.`
        addToast(`Deletion paused: ${reason}`, 'warn', 9000)
        return
      }
      if (isDeletionTestProject && !result.ok) {
        addToast(`Deletion paused: ${result.status}. No further local cleanup was performed.`, 'warn', 9000)
        return
      }
      if (isDeletionTestProject) {
        addToast(`Local cleanup: ${result.local_status}; cloud deletion: ${result.status}. Check test deletion status below.`, 'info', 9000)
        await refreshTestDeletions()
      } else if (result.status === 'completed') {
        addToast('Account and associated app data deleted', 'success')
      } else if (result.status === 'ready' || result.status === 'processing') {
        addToast(`Account deletion is queued for secure processing. Reference: ${result.job_id || 'contact support'}.`, 'info', 9000)
      } else {
        addToast(`Deletion needs attention. Contact support with job ${result.job_id}.`, 'warn', 9000)
      }
      setDeletePassword('')
      await doLogout()
    } catch (e) { addToast('Delete error: ' + e.message, 'error') }
    finally {
      setDeleteMfaCode('')
      if (isDeletionTestEnabled) {
        try { setBrowserDeletionPending(hasPendingBrowserDeletion(window.localStorage)) }
        catch { setBrowserDeletionPending(true) }
      }
    }
  }

  async function fetchTestDeletionStatus() {
    const res = await authFetch(`${BACKEND}/desktop/test-deletions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ test_anon_key: testDeletionPublishableKey }),
    })
    if (!res.ok) throw new Error(await res.text())
    return res.json()
  }

  async function refreshTestDeletions() {
    try {
      const result = isDesktop
        ? await checkCoordinatedTestDeletion(window.localStorage, navigator.locks, fetchTestDeletionStatus)
        : await fetchTestDeletionStatus()
      setTestDeletions(result.deletions)
      setBrowserRecoveryError('')
      if (!result.local_pending) workflowSaveWarning.current = false
    } catch (e) {
      setBrowserRecoveryError(e.message)
      addToast(`Could not check deletion status: ${e.message}`, 'error')
    } finally {
      if (isDeletionTestEnabled) {
        try { setBrowserDeletionPending(hasPendingBrowserDeletion(window.localStorage)) }
        catch { setBrowserDeletionPending(true) }
      }
    }
  }

  useEffect(() => {
    if (isDeletionTestEnabled && browserDeletionPending) refreshTestDeletions()
  }, [])

  async function clearDesktopWorkspace() {
    try {
      const res = await authFetch(`${BACKEND}/desktop/clear-workspace`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm_text: workspaceDeleteConfirmation }),
      })
      if (!res.ok) {
        const detail = await res.text()
        addToast(`Local workspace cleanup failed: ${detail}`, 'error')
        return
      }
      setWorkspaceDeleteConfirmation('')
      addToast('Local workspace files deleted. Restart FalconBroom to clear the current view.', 'success')
    } catch (e) {
      addToast(`Local workspace cleanup failed: ${e.message}`, 'error')
    }
  }

  async function protectInspections() {
    try {
      const res = await authFetch(`${BACKEND}/desktop/protect-inspections`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm_text: inspectionProtectionConfirmation }),
      })
      if (!res.ok) {
        addToast(`Inspection protection failed: ${await res.text()}`, 'error')
        return
      }
      const result = await res.json()
      setInspectionProtectionConfirmation('')
      addToast(`Protected ${result.migrated} existing inspection records.`, 'success')
    } catch (e) {
      addToast(`Inspection protection failed: ${e.message}`, 'error')
    }
  }

  async function protectConsents() {
    try {
      const res = await authFetch(`${BACKEND}/desktop/protect-consents`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm_text: consentProtectionConfirmation }),
      })
      if (!res.ok) {
        addToast(`Consent protection failed: ${await res.text()}`, 'error')
        return
      }
      const result = await res.json()
      setConsentProtectionConfirmation('')
      addToast(`Protected ${result.migrated} existing consent records.`, 'success')
    } catch (e) {
      addToast(`Consent protection failed: ${e.message}`, 'error')
    }
  }

  async function protectConsentJobs() {
    try {
      const res = await authFetch(`${BACKEND}/desktop/protect-consent-jobs`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm_text: consentJobProtectionConfirmation }),
      })
      if (!res.ok) throw new Error(await res.text())
      const result = await res.json()
      setConsentJobProtectionConfirmation('')
      addToast(`Protected ${result.migrated} consent jobs.`, 'success')
    } catch (e) {
      addToast(`Consent job protection failed: ${e.message}`, 'error')
    }
  }

  async function protectAudit() {
    try {
      const res = await authFetch(`${BACKEND}/desktop/protect-audit`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ confirm_text: auditProtectionConfirmation }),
      })
      if (!res.ok) throw new Error(await res.text())
      const result = await res.json()
      setAuditProtectionConfirmation('')
      addToast(`Protected ${result.migrated} legacy audit files.`, 'success')
    } catch (e) {
      addToast(`Audit protection failed: ${e.message}`, 'error')
    }
  }

  async function doDsarRequest(action) {
    try {
      const token = authToken || await tokenStore.getAccess()
      if (!token) { addToast('Not authenticated', 'error'); return }
      const payload = { action }
      if (action === 'delete' && dsarPassword) payload.password = dsarPassword
      const res = await authFetch(`${BACKEND}/dsar/request`, { method: 'POST', headers: { 'Content-Type':'application/json' }, body: JSON.stringify(payload) })
      if (!res.ok) { const t = await res.text(); addToast('DSAR request failed: ' + t, 'error'); return }
      const j = await res.json()
      addToast('DSAR requested: ' + j.dsar_id + ' status=' + (j.status||''), 'info')
      loadDsarPropagation()
    } catch (e) { addToast('DSAR request error: ' + e.message, 'error') }
  }

  async function doDsarVerify() {
    try {
      if (!dsarToken) { addToast('Enter verification token', 'error'); return }
      const res = await authFetch(`${BACKEND}/dsar/verify`, { method: 'POST', headers: { 'Content-Type':'application/json' }, body: JSON.stringify({ token: dsarToken }) })
      if (!res.ok) { const t = await res.text(); addToast('Verify failed: ' + t, 'error'); return }
      const j = await res.json()
      addToast('DSAR verified: ' + j.dsar_id, 'success')
      setDsarToken('')
      loadDsarPropagation()
    } catch (e) { addToast('Verify error: ' + e.message, 'error') }
  }

  async function loadDsarPropagation() {
    try {
      const res = await authFetch(`${BACKEND}/dsar/propagation`)
      if (!res.ok) { return }
      const j = await res.json()
      setDsarStatus(j)
    } catch (e) { /* ignore */ }
  }

  async function loadAdminExports() {
    try {
      const res = await authFetch(`${BACKEND}/admin/audit/exports`)
      if (!res.ok) return
      const j = await res.json()
      setAdminExports(j.exports || [])
    } catch (e) { }
  }

  async function loadAdminLogs() {
    try {
      const res = await authFetch(`${BACKEND}/admin/audit/logs`)
      if (!res.ok) return
      const j = await res.json()
      setAdminLogs(j.logs || [])
    } catch (e) { }
  }

  async function loadAdminQueue() {
    try {
      const params = new URLSearchParams()
      // request server-side pagination
      params.set('page', String(queuePage || 1))
      params.set('page_size', String(queuePageSize || 8))
      if (queueFilterText) params.set('filter', queueFilterText)
      if (queueServiceFilter) params.set('service', queueServiceFilter)
      const res = await authFetch(`${BACKEND}/admin/queue?${params.toString()}`)
      if (!res.ok) return
      const j = await res.json()
      // normalize into adminQueue; if server returned {queue:...} keep it
      setAdminQueue(j)
    } catch (e) { }
  }

  async function runQueueItem(path) {
    try {
      const res = await authFetch(`${BACKEND}/admin/queue/run`, { method: 'POST', headers: { 'Content-Type':'application/json' }, body: JSON.stringify({ path }) })
      if (!res.ok) { const t = await res.text(); addToast('Run failed: ' + t, 'error'); return }
      const j = await res.json()
      addToast('Run result: ' + (j.status || 'ok'), 'success')
      await loadAdminQueue()
    } catch (e) { addToast('Run error: ' + e.message, 'error') }
  }

  async function deleteQueueItem(path) {
    try {
      const res = await authFetch(`${BACKEND}/admin/queue`, { method: 'DELETE', headers: { 'Content-Type':'application/json' }, body: JSON.stringify({ path }) })
      if (!res.ok) { const t = await res.text(); addToast('Delete failed: ' + t, 'error'); return }
      addToast('Deleted', 'success')
      await loadAdminQueue()
    } catch (e) { addToast('Delete error: ' + e.message, 'error') }
  }

  async function verifyChain(path) {
    try {
      setVerifyResults(null)
      const res = await authFetch(`${BACKEND}/admin/audit/verify_chain`, { method: 'POST', headers: { 'Content-Type':'application/json' }, body: JSON.stringify({ file: path }) })
      if (!res.ok) { const t = await res.text(); addToast('Verify failed: ' + t, 'error'); return }
      const j = await res.json()
      setVerifyResults(j.results || j)
    } catch (e) { addToast('Verify error: ' + e.message, 'error') }
  }

  async function doProfile() {
    await doProfileForPath(path)
  }

  // reload admin queue when pagination/filter state changes while admin panel is visible
  useEffect(() => {
    let mounted = true
    async function reload() {
      if (showAdminAudit) {
        await loadAdminQueue()
      }
    }
    reload()
    return () => { mounted = false }
  }, [queuePage, queuePageSize, queueFilterText, queueServiceFilter, showAdminAudit])

  async function uploadSelectedFile(file) {
    if (!file) return
    setSelectedSuggestionSteps([])
    setSourceSheets([])
    setSourceSheetName("")
    setSourceInspection(null)
    setDiagnostics(null)

    const upload = uploadRequest(file, isDesktop && !window.__FALCONBROOM_REMOTE_ACTIVE)
    const res = await authFetch(`${BACKEND}${upload.path}`, upload.options)

    if (!res.ok) {
      const text = await res.text()
      throw new Error(text || "Upload failed")
    }

    const payload = await res.json()
    setPath(payload.path)
    // If upload was triggered from the Joins tab, set the appropriate path
    try {
      if (uploadTarget === 'left') setLeftPath(payload.path)
      else if (uploadTarget === 'right') setRightPath(payload.path)
    } catch (e) {}
    // reset upload target after use
    setUploadTarget(null)

    const historyItem = {
      name: payload.name || file.name,
      path: payload.path,
      size: payload.size || file.size,
      uploadedAt: new Date().toISOString(),
    }
    const deduped = [historyItem, ...uploadHistory.filter((item) => item.path !== historyItem.path)]
    persistUploadHistory(deduped)
    // refresh server-side uploads list
    fetchUploads()

    // show custom revisions box after upload
    setShowCustomRevisions(true)

    // If the upload response included immediate metadata, use it to populate UI
    try {
      const isXlsx = payload.source_kind === "xlsx" || /\.xlsx$/i.test(file.name)
      if (payload.profile && !isXlsx) {
        setProfile(payload.profile)
      }
      if (payload.inspect_preview && !isXlsx) {
        const sanitized = sanitizeInspection(payload.inspect_preview)
        setSourceInspection(sanitized)
        setDiagnostics(sanitized?.diagnostics || null)
      }
      if (payload.suggestions) {
        setCleaningSuggestions(payload.suggestions)
      }
      if (payload.plain_language_suggestions) {
        // store suggestions for user to apply explicitly via the "Use" button
        setPlainLanguageSuggestions(payload.plain_language_suggestions)
      }
      if (isXlsx) {
        await doInspectSource(payload.path, 0, null)
        return
      }
      // only fall back to server-side profile/inspect if payload lacked them
      if (!payload.profile && !payload.inspect_preview) {
        await doProfileForPath(payload.path)
      }
    } catch (e) {
      // fallback to existing behavior
      await doProfileForPath(payload.path)
    }
  }

  async function fetchUploads() {
    setUploadsLoading(true)
    try {
      const res = await authFetch(`${BACKEND}/uploads`)
      if (!res.ok) throw new Error(`Could not load account uploads (${res.status})`)
      const j = await res.json()
      setUploadsList(j.uploads || [])
      setUploadsError('')
    } catch (error) {
      console.error('Failed to load account uploads', error)
      setUploadsList([])
      setUploadsError("Could not load this account's uploads. Refresh to try again.")
    } finally {
      setUploadsLoading(false)
    }
  }

  async function toggleUploadExplanations(item) {
    const key = item.path
    setUploadExplanationsOpen((s) => ({ ...(s || {}), [key]: !(s && s[key]) }))
    // if opening, fetch persisted explanations (server) or use in-memory
    if (!uploadExplanationsOpen[key]) {
      // try to use item.explanations_history if present
      const hist = item.explanations_history || []
      if (hist && hist.length > 0) {
        // enrich each entry by fetching recipe metadata to ensure it's approved
        const enriched = []
        for (const entry of hist) {
          try {
            const rid = entry.recipe_id
            let recipe_name = null
            let status = null
            try {
              const rres = await authFetch(`${BACKEND}/recipes/${encodeURIComponent(rid)}`)
              if (rres.ok) {
                const rj = await rres.json()
                status = rj.status || null
                recipe_name = rj.name || null
              }
            } catch (e) {}
            // only include entries with approved recipes
            if (status === 'approved') {
              enriched.push({ recipe_id: rid, recipe_name, timestamp: entry.timestamp, explanations: entry.explanations })
            }
          } catch (e) {
            continue
          }
        }
        setUploadExplanationsData((s) => ({ ...(s || {}), [key]: enriched }))
      } else {
        setUploadExplanationsData((s) => ({ ...(s || {}), [key]: [] }))
      }
    }
  }

  React.useEffect(() => {
    if (!isDesktop || window.__FALCONBROOM_REMOTE_ACTIVE || workflowOwner) fetchUploads()
  }, [workflowOwner, accountUser?.id])

  React.useEffect(() => {
    if (activeTab !== "uploads" || !showCustomRevisions || !path) return
    updateWorkflowData('drafts', drafts => ({ ...drafts, [path]: { instruction, recipeText } }))
  }, [activeTab, showCustomRevisions, path, instruction, recipeText])

  React.useEffect(() => {
    const previousTab = workflowActiveTab.current
    if (previousTab !== activeTab) {
      if ((previousTab === "source" || previousTab === "uploads") && path) persistWorkflowCheckpoint("source")
      if (previousTab === "joins" && (leftPath || rightPath)) persistWorkflowCheckpoint("joins")
      workflowActiveTab.current = activeTab
    }
  }, [activeTab])

  React.useEffect(() => {
    const kind = activeTab === "joins" ? "joins" : "source"
    if (kind === "source" && (!path || (activeTab !== "source" && activeTab !== "uploads"))) return
    if (kind === "joins" && !leftPath && !rightPath) return
    workflowAutosaveTimer.current = setTimeout(() => persistWorkflowCheckpoint(kind), 650)
    return () => {
      clearTimeout(workflowAutosaveTimer.current)
      workflowAutosaveTimer.current = null
    }
  }, [
    activeTab, path, instruction, recipeText, recipeFromText, recipeId, recipeStatus, selectedSuggestionSteps,
    regressionModel, regressionFeatures, regressionGroupBy, treatAsMissing,
    selectedCells, selectedColumns, previewRows, leftPath, rightPath, joinLeftOn,
    joinRightOn, joinType, joinSampleSize, suffixLeft, suffixRight, preferResolve,
    mappingText, joinLeftOnArr, joinRightOnArr, compositePairs, exportFormat, exportFilename,
  ])

  // When the generated recipe or the rowsToShow selection changes, refresh the generated preview
  React.useEffect(() => {
    if (!recipeFromText) return
    let cancelled = false
    ;(async () => {
      try {
        const nParam = typeof rowsToShow === 'number' ? rowsToShow : Number(rowsToShow)
        const previewQs = []
        if (nParam != null) previewQs.push(`n=${encodeURIComponent(nParam)}`)
        const previewUrl = `${BACKEND}/preview${previewQs.length ? `?${previewQs.join('&')}` : ''}`
        const res = await authFetch(previewUrl, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(recipeFromText) })
        if (!res.ok) {
          const error = await res.text()
          if (!cancelled) {
            setGeneratedPreview(null)
            addToast('Generated preview failed: ' + error, 'error')
          }
          return
        }
        const pj = await res.json()
        if (!cancelled) setGeneratedPreview(sanitizePreview(pj.preview))
      } catch (e) {
        console.warn('Failed to refresh generated preview', e)
      }
    })()
    return () => { cancelled = true }
  }, [rowsToShow, recipeFromText])

  React.useEffect(() => {
    if (showCustomRevisions) {
      // small delay to ensure modal is mounted
      setTimeout(() => instructionRef.current?.focus(), 80)
    }
    function onKey(e){
      if(!showCustomRevisions) return
      if(e.key === 'Escape'){
        setShowCustomRevisions(false)
      }
      if((e.ctrlKey || e.metaKey) && e.key === 'Enter'){
        // accept generated recipe if present
        if(generatedPreview) acceptGenerated()
      }
    }
    window.addEventListener('keydown', onKey)
    return ()=> window.removeEventListener('keydown', onKey)
  }, [showCustomRevisions])

  // populate column options for left/right when paths change and are present in uploads
  React.useEffect(() => {
    let cancelled = false
    async function fetchLeftCols() {
      if (!leftPath) { setJoinLeftColsOptions([]); return }
      try {
        const presentPaths = (uploadsList || []).map((u) => u.path)
        if (!presentPaths.includes(leftPath)) { setJoinLeftColsOptions([]); return }
        const res = await authFetch(`${BACKEND}/inspect`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path: leftPath, offset: 0, limit: 1 }) })
        if (!res.ok) return
        const j = await res.json()
        if (cancelled) return
        const insp = j.inspection || j
        let cols = []
        if (insp && insp.columns && Array.isArray(insp.columns)) cols = insp.columns
        else if (insp && insp.rows && Array.isArray(insp.rows) && insp.rows.length > 0 && typeof insp.rows[0] === 'object') cols = Object.keys(insp.rows[0])
        setJoinLeftColsOptions(cols || [])
      } catch (e) { setJoinLeftColsOptions([]) }
    }
    fetchLeftCols()
    return () => { cancelled = true }
  }, [leftPath, uploadsList])

  React.useEffect(() => {
    let cancelled = false
    async function fetchRightCols() {
      if (!rightPath) { setJoinRightColsOptions([]); return }
      try {
        const presentPaths = (uploadsList || []).map((u) => u.path)
        if (!presentPaths.includes(rightPath)) { setJoinRightColsOptions([]); return }
        const res = await authFetch(`${BACKEND}/inspect`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path: rightPath, offset: 0, limit: 1 }) })
        if (!res.ok) return
        const j = await res.json()
        if (cancelled) return
        const insp = j.inspection || j
        let cols = []
        if (insp && insp.columns && Array.isArray(insp.columns)) cols = insp.columns
        else if (insp && insp.rows && Array.isArray(insp.rows) && insp.rows.length > 0 && typeof insp.rows[0] === 'object') cols = Object.keys(insp.rows[0])
        setJoinRightColsOptions(cols || [])
      } catch (e) { setJoinRightColsOptions([]) }
    }
    fetchRightCols()
    return () => { cancelled = true }
  }, [rightPath, uploadsList])

  // If both sides contain any of the preferred keys, default and limit choices
  React.useEffect(()=>{
    try{
      // configurable preference order
      const preferredKeys = ['customer_id','id']
      if(!joinLeftColsOptions || !joinRightColsOptions) return
      // find first preferred key present on both sides
      const commonPref = preferredKeys.find(k => joinLeftColsOptions.includes(k) && joinRightColsOptions.includes(k))
      // only auto-default/limit when both sides have it and user hasn't selected keys yet
      if(commonPref && (!joinLeftOnArr || joinLeftOnArr.length===0) && (!joinRightOnArr || joinRightOnArr.length===0)){
        setJoinLeftColsOptions([commonPref])
        setJoinRightColsOptions([commonPref])
        setJoinLeftOnArr([commonPref]); setJoinRightOnArr([commonPref])
        setJoinLeftOn(commonPref); setJoinRightOn(commonPref)
        setCompositePairs([{ left: commonPref, right: commonPref }])
      }
    }catch(e){/* ignore */}
  }, [joinLeftColsOptions, joinRightColsOptions, joinLeftOnArr, joinRightOnArr])

  // keep compositePairs in sync with selected arrays
  React.useEffect(()=>{
    const maxLen = Math.max((joinLeftOnArr||[]).length, (joinRightOnArr||[]).length)
    const next = []
    for(let i=0;i<maxLen;i++) next.push({ left: joinLeftOnArr[i] || '', right: joinRightOnArr[i] || '' })
    setCompositePairs(next)
  }, [joinLeftOnArr, joinRightOnArr])

  const pairWarnings = React.useMemo(()=>{
    const msgs = []
    if(!compositePairs || !compositePairs.length) return msgs
    const empty = compositePairs.filter(p=> !p.left || !p.right)
    if(empty.length) msgs.push(`${empty.length} pair(s) missing left or right value`)
    const lefts = compositePairs.map(p=>p.left).filter(Boolean)
    const rights = compositePairs.map(p=>p.right).filter(Boolean)
    const dupLefts = lefts.filter((v,i,a)=> a.indexOf(v)!==i)
    const dupRights = rights.filter((v,i,a)=> a.indexOf(v)!==i)
    if(dupLefts.length) msgs.push(`Duplicate left keys: ${[...new Set(dupLefts)].join(', ')}`)
    if(dupRights.length) msgs.push(`Duplicate right keys: ${[...new Set(dupRights)].join(', ')}`)
    return msgs
  }, [compositePairs])

  // Remove metadata keys (starting with `_`) from preview rows before rendering
  function _stripMeta(obj) {
    if (!obj || typeof obj !== 'object') return obj
    const out = {}
    Object.entries(obj).forEach(([k, v]) => {
      if (!k || typeof k !== 'string') return
      // skip internal underscore keys
      if (k.startsWith('_')) return
      // skip known metadata keys
      const metaKeys = ['container_name', 'sheet_name', 'slide_number', 'paragraph_index', 'table_index', 'column_index', 'cell_label', 'source_kind', 'source_name', 'source_path', 'unit_kind', 'row_index']
      if (metaKeys.includes(k)) return
      out[k] = v
    })
    return out
  }

  const META_KEYS = ['container_name','sheet_name','slide_number','paragraph_index','table_index','column_index','cell_label','source_kind','source_name','source_path','unit_kind','row_index']

  function sanitizePreview(p) {
    if (!p) return p
    const copy = { ...p }
    try {
      copy.before = (p.before || []).map((r) => _stripMeta(r))
      copy.after = (p.after || []).map((r) => _stripMeta(r))
      // preserve type information if backend provided it
      try {
        copy.types_before = p.types_before || {}
        copy.types_after = p.types_after || {}
        copy.type_changes = p.type_changes || {}
      } catch (e) {
        copy.types_before = {}
        copy.types_after = {}
        copy.type_changes = {}
      }
    } catch (e) {
      // if unexpected shape, return original
      return p
    }
    return copy
  }

  function sanitizeInspection(ins) {
    if (!ins) return ins
    try {
      const metaKeys = ['container_name', 'sheet_name', 'slide_number', 'paragraph_index', 'table_index', 'column_index', 'cell_label', 'source_kind', 'source_name', 'source_path', 'unit_kind', 'row_index']
      // remove metadata columns from columns array
      const cols = (ins.columns || []).filter((c) => !metaKeys.includes(c))
      // strip metadata keys from each row
      const rows = (ins.rows || []).map((r) => {
        const out = {}
        Object.entries(r || {}).forEach(([k, v]) => {
          if (!k || typeof k !== 'string') return
          if (k.startsWith('_')) return
          if (metaKeys.includes(k)) return
          out[k] = v
        })
        return out
      })
      // prune diagnostics entries for metadata columns
      const diag = ins.diagnostics || {}
      const newDiag = Object.entries(diag).reduce((acc, [k, v]) => {
        if (!metaKeys.includes(k)) acc[k] = v
        return acc
      }, {})
      return { ...ins, columns: cols, rows, diagnostics: newDiag }
    } catch (e) {
      return ins
    }
  }

  // Remove cleaning steps that target metadata/internal columns
  function sanitizeRecipe(r) {
    if (!r) return r
    try {
      const metaKeys = ['container_name', 'sheet_name', 'slide_number', 'paragraph_index', 'table_index', 'column_index', 'cell_label', 'source_kind', 'source_name', 'source_path', 'unit_kind', 'row_index']
      const copy = JSON.parse(JSON.stringify(r))
      if (Array.isArray(copy.cleaning_steps)) {
        copy.cleaning_steps = copy.cleaning_steps.filter((s) => {
          try {
            const col = s && s.column
            if (!col || typeof col !== 'string') return true
            if (metaKeys.includes(col)) return false
            if (col.startsWith('_')) return false
            return true
          } catch (e) {
            return true
          }
        })
      }
      return copy
    } catch (e) {
      return r
    }
  }

  function _cellKey(rowIndex, col) { return `${rowIndex}|${col}` }
  function toggleCellSelection(rowIndex, col) {
    const k = _cellKey(rowIndex, col)
    setSelectedCells((s) => {
      const next = { ...(s || {}) }
      if (next[k]) delete next[k]
      else next[k] = true
      return next
    })
    recordWorkflowAction("source", "Changed-cell selection updated")
  }

  function selectAllChangedCells() {
    const beforeRows = (displayPreview && displayPreview.before) || []
    const afterRows = (displayPreview && displayPreview.after) || []
    const selected = {}
    const limit = rowsToShow ? Math.min(rowsToShow, beforeRows.length) : beforeRows.length
    for (let rowIndex = 0; rowIndex < limit; rowIndex++) {
      const b = beforeRows[rowIndex] || {}
      const a = afterRows[rowIndex] || {}
      for (const col of visibleColumns) {
        if (String(b[col] ?? '') !== String(a[col] ?? '')) selected[`${rowIndex}|${col}`] = true
      }
    }
    setSelectedCells(selected)
    recordWorkflowAction("source", `Selected ${Object.keys(selected).length} changed cells`)
  }

  async function applySelectedChanges() {
    const patches = []
    const usePreview = generatedPreview || preview
    if (!usePreview) {
      addToast('No preview to apply selected changes from', 'warn')
      return
    }
    const before = (usePreview && usePreview.before) || []
    const after = (usePreview && usePreview.after) || []
    let recipeForApply = null
    try {
      if (recipeText && recipeText.trim()) recipeForApply = JSON.parse(recipeText)
    } catch { recipeForApply = null }
    if (!recipeForApply) recipeForApply = recipeFromText || null
    const rowsAligned = before.length === after.length
    let totalChanged = 0
    if (rowsAligned) {
      for (let i = 0; i < before.length; i++) {
        const b = before[i] || {}
        const a = after[i] || {}
        for (const col of new Set([...Object.keys(b), ...Object.keys(a)])) {
          if (String(b[col] ?? '') !== String(a[col] ?? '')) totalChanged++
        }
      }
    }
    const selectedCount = Object.keys(selectedCells || {}).length
    // Cell patches pair rows by position, so they only work while no step dropped rows and every change is selected-or-partial.
    const runWholeRecipe = !!recipeForApply && selectedCount > 0 && (!rowsAligned || selectedCount >= totalChanged)
    if (runWholeRecipe) {
      try {
        persistWorkflowCheckpoint("source")
        const res = await authFetch(`${BACKEND}/apply-patch`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ path, patches: [], recipe: recipeForApply })
        })
        if (!res.ok) {
          addToast('Apply selected failed: ' + (await res.text()), 'error')
          return
        }
        const j = await res.json()
        addToast(`Applied all ${j.applied || 0} recipe steps to the whole file`, 'success')
        recordWorkflowAction("source", "Applied the full recipe from Apply Selected")
        if (j && (j.upload_path || j.patched_path)) {
          const usePath = j.upload_path || j.patched_path
          const parts = String(usePath).split(/\\|\//)
          const newItem = { name: parts[parts.length - 1], path: usePath, size: j.size || 0, modified_at: j.modified_at || new Date().toISOString() }
          setUploadsList((u) => [newItem, ...(u || []).filter(x => x.path !== newItem.path)])
          try { await openUploadItem(newItem, { preserveRecipe: true }) } catch (err) { console.warn('Failed opening patched item', err) }
        }
        setSelectedCells({})
      } catch (e) {
        addToast('Apply selected failed: ' + (e.message || e), 'error')
      }
      return
    }
    Object.keys(selectedCells || {}).forEach((k) => {
      const [r, col] = k.split('|')
      const ri = Number(r)
      const newVal = (after[ri] || {})[col]
      patches.push({ row: ri, column: col, value: newVal })
    })
    if (patches.length === 0) {
      addToast('No cells selected', 'warn')
      return
    }
    try {
      persistWorkflowCheckpoint("source")
      const res = await authFetch(`${BACKEND}/apply-patch`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path, patches })
      })
      if (!res.ok) {
        let txt = await res.text()
        addToast('Apply selected failed: ' + txt, 'error')
        return
      }
      const j = await res.json()
      addToast(`Applied ${patches.length} selected changes`, 'success')
      recordWorkflowAction("source", `Applied ${patches.length} selected changes`)
      // if server returned a patched file, add it to uploads list and open it
      if (j && (j.upload_path || j.patched_path)) {
        const usePath = j.upload_path || j.patched_path
        const parts = String(usePath).split(/\\|\//)
        const name = parts[parts.length-1]
        const newItem = { name, path: usePath, size: j.size || 0, modified_at: j.modified_at || new Date().toISOString() }
        setUploadsList((u) => {
          const existing = (u || []).filter(x => x.path !== newItem.path)
          return [newItem, ...existing]
        })
        // open and inspect the patched file
        try { await openUploadItem(newItem, { preserveRecipe: true }) } catch (err) { console.warn('Failed opening patched item', err) }
      }
      // clear selection and refresh preview/inspection
      setSelectedCells({})
      // try to refresh preview if possible
      try { await doPreview() } catch {}
    } catch (e) {
      addToast('Apply selected failed: ' + (e.message || e), 'error')
    }
  }

  // Removed automatic generation. Users must click "Generate JSON".

  function _normalizePathMatch(a, b) {
    if (!a || !b) return false
    const na = a.replace(/\\/g, '/').toLowerCase()
    const nb = b.replace(/\\/g, '/').toLowerCase()
    return na === nb || na.endsWith(nb) || nb.endsWith(na) || na.includes(nb) || nb.includes(na)
  }

  async function openUploadItem(item, options = {}) {
    // item: {name, path, ...}
    const preserveRecipe = options.preserveRecipe === true
    const isXlsx = /\.xlsx$/i.test(String(item.name || item.source_name || item.path || ""))
    setSelectedSuggestionSteps([])
    setSourceSheets([])
    setSourceSheetName("")
    setSourceInspection(null)
    setDiagnostics(null)
    const sameFileWorkspace = path === item.path
    const draft = sameFileWorkspace
      ? { instruction, recipeText }
      : readWorkflowData('drafts')[item.path]
    setPath(item.path)
    if (!preserveRecipe) {
      setInstruction(draft?.instruction || "")
      setRecipeText(draft?.recipeText || "")
      if (!sameFileWorkspace) setRecipeFromText(null)
    }
    setPreview(null)
    setGeneratedPreview(null)
    // show custom revisions when opening an upload
    setShowCustomRevisions(true)
    // show full data preview for saved uploads
    setShowFullPreview(true)
    // hide raw recipe JSON by default (use instruction -> auto-generate)
    if (!preserveRecipe) setShowRecipeJson(false)
    setInspectionLoading(true)
    setInspectingPath(item.path)
    if (isXlsx) {
      await doInspectSource(item.path, 0, null)
      setInspectionLoading(false)
      setInspectingPath(null)
      return
    }
    // look for an existing inspection saved for this path
    try {
      const res = await authFetch(`${BACKEND}/inspections`)
      const j = await res.json()
      const candidates = (j.inspections || []).filter((ins) => _normalizePathMatch(ins.path || '', item.path || ''))
      if (candidates.length > 0) {
        // pick the latest created
        const latest = candidates.sort((a,b)=> (a.created_at < b.created_at ? 1 : -1))[0]
        const got = await authFetch(`${BACKEND}/inspections/${encodeURIComponent(latest.id)}`)
        const payload = await got.json()
        const inspection = payload.inspection || payload
        const sanitized = sanitizeInspection(inspection)
        setSourceInspection(sanitized)
        setDiagnostics(sanitized?.diagnostics || null)
        // build profile from inspection so uploads view matches source view
        try {
          const p = {}
          const cols = sanitized?.columns || []
          const diag = sanitized?.diagnostics || {}
          cols.forEach((c) => {
            try {
              const info = diag[c] || {}
              p[c] = { dtype: 'str', nulls: info.missing_count || 0, unique: info.unique_count || 0 }
            } catch (e) {
              p[c] = { dtype: 'str', nulls: 0, unique: 0 }
            }
          })
          setProfile(p)
        } catch (e) {
          // ignore
        }
        setInspectOffset(sanitized?.offset || 0)
        setInspectionLoading(false)
        setInspectingPath(null)
        // fetch metadata to populate plain-language suggestions
        try {
          const mdRes = await authFetch(`${BACKEND}/metadata`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path: item.path }) })
          if (mdRes.ok) {
            const md = await mdRes.json()
            const pls = md?.metadata?.plain_language_suggestions || []
            if (pls && Array.isArray(pls)) setPlainLanguageSuggestions(pls)
          }
        } catch (e) {
          // ignore metadata failures
        }
        return
      }
    } catch (e) {
      // ignore and fall back to inspect
    }

    // no saved inspection found — call POST /inspect to generate one
    try {
      await doInspectSource(item.path, 0, null)
      setInspectionLoading(false)
      setInspectingPath(null)
    } catch (e) {
      addToast('Inspect failed: ' + (e.message || e), 'error')
      setInspectionLoading(false)
      setInspectingPath(null)
    }
  }

  async function refreshInspection(item) {
    setInspectionLoading(true)
    setInspectingPath(item.path)
    try {
      await doInspectSource(item.path, 0, null)
      addToast('Refreshed inspection for ' + item.name, 'success')
    } catch (e) {
      addToast('Refresh failed: ' + (e.message || e), 'error')
    } finally {
      setInspectionLoading(false)
      setInspectingPath(null)
    }
  }

  async function fetchDuplicates(){
    try{
      const res = await authFetch(`${BACKEND}/uploads/duplicates`)
      if(!res.ok){ addToast('Failed to check duplicates','error'); return }
      const j = await res.json()
      setDuplicateGroups(j.duplicates || [])
      if(!(j.duplicates || []).length) addToast('No duplicates found','info')
      else setShowDuplicatesModal(true)
    }catch(e){ addToast('Duplicate check failed: '+(e.message||e),'error') }
  }

  async function deleteUploadFromModal(path){
    try{
      const res = await authFetch(`${BACKEND}/uploads/delete`, { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({path}) })
      if(!res.ok){ const txt = await res.text(); addToast('Delete failed: '+txt,'error'); return }
      // remove from uploads list
      setUploadsList((u)=> (u||[]).filter(x=> x.path !== path))
      // remove from duplicate groups state
      setDuplicateGroups((groups)=> groups.map(g=> ({...g, paths: g.paths.filter(p=> p !== path)})).filter(g=> g.paths && g.paths.length>1))
      addToast('Deleted ' + path, 'success')
    }catch(e){ addToast('Delete failed: '+(e.message||e),'error') }
  }

  async function deleteOthersInGroup(group, keepPath){
    if(!group || !group.paths || group.paths.length < 2) return
    const confirmMsg = `Delete ${group.paths.length - 1} files in this group and keep ${keepPath}? This is permanent.`
    if(!window.confirm(confirmMsg)) return
    for(const p of group.paths){
      if(p === keepPath) continue
      // await deletion sequentially
      // eslint-disable-next-line no-await-in-loop
      await deleteUploadFromModal(p)
    }
    // refresh duplicate groups
    try{ await fetchDuplicates() } catch {}
  }

  async function onUploadInputChange(e) {
    const file = e.target.files?.[0]
    try {
      await uploadSelectedFile(file)
    } catch (err) {
      addToast(`Upload failed: ${err.message || err}`, "error")
    } finally {
      e.target.value = ""
    }
  }

  function openUploadPicker() {
    uploadInputRef.current?.click()
  }

  async function doCleaningSuggestions() {
    const res = await authFetch(`${BACKEND}/cleaning-suggestions`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: path || (uploadsList[0] && uploadsList[0].path) }),
    })
    const j = await res.json()
    setCleaningSuggestions(j.suggestions)
  }

  async function doRecipeFromText() {
    setRecipeGenerating(true)
    setPrevRecipeText(recipeText)
    try {
      // parse sentinel input into an array of values (numbers when numeric)
      const parseSentinels = (s) => {
        if (!s) return null
        return s.split(/\s*,\s*/).map((tok) => {
          if (tok === '') return tok
          const n = Number(tok)
          if (!Number.isNaN(n) && String(n) === tok) return n
          // also allow quoted strings, strip surrounding quotes
          const m = tok.match(/^['"](.*)['"]$/)
          if (m) return m[1]
          return tok
        })
      }
      const sentinelsArr = parseSentinels(treatAsMissing)

      const res = await authFetch(`${BACKEND}/recipe-from-text`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          instruction,
          source_path: path || (uploadsList[0] && uploadsList[0].path),
          output_path: "output_from_text.csv",
          regression_model: regressionModel,
          regression_features: regressionFeatures ? regressionFeatures.split(/\s*,\s*/) : null,
          regression_group_by: regressionGroupBy || null,
          treat_as_missing: sentinelsArr,
          suggested_steps: selectedSuggestionSteps,
        }),
      })
      const j = await res.json()
      if (!res.ok) throw new Error(j.detail || `Recipe generation failed (${res.status})`)
      setLastGeneratedResponse(j)
      // embed parsed sentinels into impute steps for display if the user provided any
      const recipeObj = sanitizeRecipe(j.recipe || j)
      if (sentinelsArr && Array.isArray(sentinelsArr) && sentinelsArr.length > 0 && recipeObj && Array.isArray(recipeObj.cleaning_steps)) {
        recipeObj.cleaning_steps = recipeObj.cleaning_steps.map((step) => {
          try {
            if (step && step.action === 'impute') {
              const params = step.params ? { ...step.params } : {}
              // set the treat_as_missing sentinel array from user input
              params.treat_as_missing = sentinelsArr
              return { ...step, params }
            }
          } catch (e) {
            // swallow and return original step
          }
          return step
        })
      }
      // store only the generated recipe for the Generated recipe panel
      setRecipeFromText(recipeObj)
      // also populate the editable recipe text so Preview callers always have the generated steps
      try {
        const safeRecipeJson = JSON.stringify(sanitizeRecipe(recipeObj), null, 2)
        setRecipeText(safeRecipeJson)
      } catch (e) {
        // ignore formatting errors and leave recipeText unchanged
      }
      // if multiple candidate columns, ask for confirmation before applying
        if (j.column_candidates && j.column_candidates.length > 1) {
        // filter out metadata columns (underscore-prefixed or known meta keys)
        try{
          const rawCols = j.column_candidates.map((c) => c[0])
          let filtered = rawCols.filter(col => col && !col.startsWith('_') && !META_KEYS.includes(col))
          // if filtering removed everything, fall back to raw list
          if(!filtered || filtered.length === 0) filtered = rawCols
          setCandidateColumns(filtered)
        }catch(e){
          setCandidateColumns(j.column_candidates.map((c) => c[0]))
        }
        setPendingGenerated(j)
        setShowConfirmModal(true)
      } else {
        const safeRecipe = sanitizeRecipe(j.recipe)
        const json = JSON.stringify(safeRecipe, null, 2)
        setRecipeText(json)
        // auto-show generated JSON so users see the recipe immediately
        setShowRecipeJson(true)
        setPendingGenerated(null)
      }
      // fetch generated preview sized to the current Generated preview Rows selector
      try {
        const nParam = typeof rowsToShow === 'number' ? rowsToShow : Number(rowsToShow)
        const previewQs = []
        if (nParam != null) previewQs.push(`n=${encodeURIComponent(nParam)}`)
        if (j && j.id) previewQs.push(`recipe_id=${encodeURIComponent(j.id)}`)
        const previewUrl = `${BACKEND}/preview${previewQs.length ? `?${previewQs.join('&')}` : ''}`
        const previewRes = await authFetch(previewUrl, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(j.recipe),
        })
        const pj = await previewRes.json()
        if (!previewRes.ok) throw new Error(pj.detail || `Preview failed (${previewRes.status})`)
        setGeneratedPreview(sanitizePreview(pj.preview))
      } catch (pe) {
        console.warn('Failed to fetch generated preview', pe)
        setGeneratedPreview(null)
        addToast('Generated preview failed: ' + pe.message, 'error')
      }
    } catch (error) {
      addToast('Recipe generation failed: ' + (error.message || error), 'error')
    } finally {
      setRecipeGenerating(false)
    }
  }

  function confirmCandidate(col) {
    if (!pendingGenerated) return
    const j = pendingGenerated
    // coerce recipe to use selected column where applicable
    try {
      const r = sanitizeRecipe(j.recipe)
      if (r && r.cleaning_steps) {
        r.cleaning_steps = r.cleaning_steps.map((s) => ({ ...s, column: s.column || col }))
      }
      const json = JSON.stringify(r, null, 2)
      setRecipeText(json)
      setShowRecipeJson(true)
      addToast(`Using column '${col}' for generated recipe`, 'info')
    } catch (e) {
      addToast('Failed to accept generated recipe: ' + e.message, 'error')
    }
    setShowConfirmModal(false)
    setPendingGenerated(null)
    setCandidateColumns([])
  }

  async function doJoinSuggestions() {
    // only allow suggestions for files that are present in uploads list
    const presentPaths = (uploadsList || []).map((u) => u.path)
    if (!presentPaths.includes(leftPath)) { addToast('Left path must be an uploaded file', 'error'); return }
    if (!presentPaths.includes(rightPath)) { addToast('Right path must be an uploaded file', 'error'); return }

    let j
    try {
      const res = await authFetch(`${BACKEND}/join-suggestions`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ left_path: leftPath, right_path: rightPath }),
      })
      if (!res.ok) {
        let detail = ''
        try { const ej = await res.json(); detail = ej.detail || '' } catch (e) { detail = await res.text().catch(() => '') }
        addToast('Join suggestions failed: ' + (detail || res.status), 'error')
        return
      }
      j = await res.json()
    } catch (e) {
      addToast('Join suggestions failed: ' + (e.message || e), 'error')
      return
    }
    setJoinSuggestions(j.joins)
    if (!j.joins || j.joins.length === 0) addToast('No likely join keys found between these files. Pick keys manually below.', 'info', 6000)

    // auto-fill join keys with top suggestion when available
    try {
      if (j.joins && j.joins.length > 0) {
        const top = j.joins[0]
        const lkeys = Array.isArray(top.left_on) ? top.left_on : []
        const rkeys = Array.isArray(top.right_on) ? top.right_on : []
        if (lkeys.length) { setJoinLeftOn(lkeys.join(',')); setJoinLeftOnArr(lkeys) }
        if (rkeys.length) { setJoinRightOn(rkeys.join(',')); setJoinRightOnArr(rkeys) }
      }
    } catch (e) {}

    // also fetch cleaning suggestions for both sides and merge into suggested step list
    try {
      const [ls, rs] = await Promise.all([
        authFetch(`${BACKEND}/suggest`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path: leftPath }) }).then(r => r.json()).catch(() => ({ suggestions: [] })),
        authFetch(`${BACKEND}/suggest`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path: rightPath }) }).then(r => r.json()).catch(() => ({ suggestions: [] })),
      ])
      // combine and set as `suggest` for Recipe preview card
      const combined = []
      if (ls && ls.suggestions) combined.push(...ls.suggestions.map(s => ({ ...s, source: 'left' })))
      if (rs && rs.suggestions) combined.push(...rs.suggestions.map(s => ({ ...s, source: 'right' })))
      setSuggest(combined)
    } catch (e) { console.warn('Failed to fetch cleaning suggestions', e) }
  }

  async function doJoinPreview() {
    setJoinPreviewLoading(true)
    try {
      // validate upload presence
      const presentPaths = (uploadsList || []).map((u) => u.path)
      if (!presentPaths.includes(leftPath)) { addToast('Left path must be an uploaded file', 'error'); setJoinPreviewLoading(false); return }
      if (!presentPaths.includes(rightPath)) { addToast('Right path must be an uploaded file', 'error'); setJoinPreviewLoading(false); return }

      // prefer explicit compositePairs ordering when present
      let left_on, right_on
      const validPairs = (compositePairs || []).filter(p=>p && p.left && p.right)
      if(validPairs.length) {
        left_on = validPairs.map(p=>p.left)
        right_on = validPairs.map(p=>p.right)
      } else {
        // normalize joinLeftOn/joinRightOn in case they are arrays or other types
        const joinLeftOnVal = Array.isArray(joinLeftOn) ? joinLeftOn.join(',') : (joinLeftOn || '')
        const joinRightOnVal = Array.isArray(joinRightOn) ? joinRightOn.join(',') : (joinRightOn || '')
        left_on = (joinLeftOnArr && joinLeftOnArr.length>0) ? joinLeftOnArr : (joinLeftOnVal ? joinLeftOnVal.split(',').map(s => String(s).trim()).filter(Boolean) : undefined)
        right_on = (joinRightOnArr && joinRightOnArr.length>0) ? joinRightOnArr : (joinRightOnVal ? joinRightOnVal.split(',').map(s => String(s).trim()).filter(Boolean) : undefined)
      }
      // if compositePairs exist but have incomplete pairs, alert user
      const hasAnyPairs = (compositePairs || []).length > 0
      const incomplete = (compositePairs || []).some(p=> !p.left || !p.right)
      if(hasAnyPairs && incomplete) { addToast('Cannot preview: some composite pairs are incomplete', 'error'); setJoinPreviewLoading(false); return }
      // parse rename mappings from textarea
      const mappings = []
      const mappingTextNormalized = Array.isArray(mappingText) ? mappingText.join('\n') : (mappingText || '')
      mappingTextNormalized.split('\n').map(l=>String(l).trim()).filter(Boolean).forEach(line=>{
        const m = line.match(/^(left|right)\s*:\s*(.+?)\s*->\s*(.+)$/i)
        if(m){ mappings.push({ side: m[1].toLowerCase(), from: m[2].trim(), to: m[3].trim() }) }
      })
      const conflict = { suffix_left: suffixLeft, suffix_right: suffixRight, prefer: preferResolve, rename_map: mappings }
      const payload = { left_path: leftPath, right_path: rightPath, left_on, right_on, join_type: joinType, sample: Number(joinSampleSize), conflict_resolution: conflict }
      console.log('join-preview payload:', payload)
      const res = await authFetch(`${BACKEND}/join-preview`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) })
      if(!res.ok) {
        const txt = await res.text()
        throw new Error(txt || 'Join preview failed')
      }
      const j = await res.json()
      setJoinPreviewResult(j)
      recordWorkflowAction("joins", "Join preview generated")
      // also fetch before-samples for left and right via /inspect to show before/after
      try{
        const [linsp, rins] = await Promise.all([
          authFetch(`${BACKEND}/inspect`, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({path:leftPath, offset:0, limit: Number(joinSampleSize)})}).then(r=>r.json()).catch(()=>null),
          authFetch(`${BACKEND}/inspect`, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({path:rightPath, offset:0, limit: Number(joinSampleSize)})}).then(r=>r.json()).catch(()=>null),
        ])
        setJoinLeftPreview(linsp && linsp.inspection && linsp.inspection.rows ? linsp.inspection.rows : (linsp && linsp.inspection? linsp.inspection : null))
        setJoinRightPreview(rins && rins.inspection && rins.inspection.rows ? rins.inspection.rows : (rins && rins.inspection? rins.inspection : null))
      }catch(e){console.warn('inspect failed', e); setJoinLeftPreview(null); setJoinRightPreview(null)}
    } catch (e) {
      addToast('Join preview failed: '+(e.message||e), 'error')
      setJoinPreviewResult(null)
    } finally {
      setJoinPreviewLoading(false)
    }
  }

  async function doJoinExport() {
    if (joinEncrypted && (joinPassword.length < 20 || joinPassword !== joinPasswordConfirmation)) {
      addToast('Enter matching ZIP passphrases of at least 20 characters.', 'error')
      return
    }
    setJoinExporting(true)
    try {
      const presentPaths = (uploadsList || []).map((u) => u.path)
      if (!presentPaths.includes(leftPath)) { addToast('Left path must be an uploaded file', 'error'); setJoinExporting(false); return }
      if (!presentPaths.includes(rightPath)) { addToast('Right path must be an uploaded file', 'error'); setJoinExporting(false); return }
      let left_on, right_on
      const validPairs = (compositePairs || []).filter(p=>p && p.left && p.right)
      if(validPairs.length) {
        left_on = validPairs.map(p=>p.left)
        right_on = validPairs.map(p=>p.right)
      } else {
        // keep same normalization logic as doJoinPreview
        const joinLeftOnVal = Array.isArray(joinLeftOn) ? joinLeftOn.join(',') : (joinLeftOn || '')
        const joinRightOnVal = Array.isArray(joinRightOn) ? joinRightOn.join(',') : (joinRightOn || '')
        left_on = (joinLeftOnArr && joinLeftOnArr.length>0) ? joinLeftOnArr : (joinLeftOnVal ? joinLeftOnVal.split(',').map(s=>String(s).trim()).filter(Boolean) : undefined)
        right_on = (joinRightOnArr && joinRightOnArr.length>0) ? joinRightOnArr : (joinRightOnVal ? joinRightOnVal.split(',').map(s=>String(s).trim()).filter(Boolean) : undefined)
      }
      const hasAnyPairs = (compositePairs || []).length > 0
      const incomplete = (compositePairs || []).some(p=> !p.left || !p.right)
      if(hasAnyPairs && incomplete) { addToast('Cannot export: some composite pairs are incomplete', 'error'); setJoinExporting(false); return }
      const mappings = []
      const mappingTextNormalized = Array.isArray(mappingText) ? mappingText.join('\n') : (mappingText || '')
      mappingTextNormalized.split('\n').map(l=>String(l).trim()).filter(Boolean).forEach(line=>{
        const m = line.match(/^(left|right)\s*:\s*(.+?)\s*->\s*(.+)$/i)
        if(m){ mappings.push({ side: m[1].toLowerCase(), from: m[2].trim(), to: m[3].trim() }) }
      })
      const conflict = { suffix_left: suffixLeft, suffix_right: suffixRight, prefer: preferResolve, rename_map: mappings }
      const payload = { left_path: leftPath, right_path: rightPath, left_on, right_on, join_type: joinType, export_format: exportFormat, filename: exportFilename, conflict_resolution: conflict }
      console.log('join-export payload:', payload)
      persistWorkflowCheckpoint("joins")
      const res = await authFetch(`${BACKEND}/join-export`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
      })
      if(!res.ok) {
        const txt = await res.text()
        throw new Error(txt || 'Join export failed')
      }
      const j = await res.json()
      addToast('Export created: ' + (j.export_path || ''), 'success')
      recordWorkflowAction("joins", "Join exported")
      // surface download link to user
      setApplyRes((prev)=> ({...(prev||{}), last_export: j.export_path}))
      if (joinEncrypted) {
        if (!j.export_path) throw new Error('The join output path is missing')
        await downloadEncrypted({path: j.export_path}, joinPassword, authFetch)
        addToast('Encrypted ZIP download started', 'success')
        return
      }
      // Auto-download the created export through the authenticated backend request.
      try {
          if (j && j.export_path) {
          const dl = `${BACKEND}/download?path=${encodeURIComponent(j.export_path)}`
          try {
            const res2 = await authFetch(dl)
            if (!res2.ok) throw new Error('Download fetch failed')
            const blob = await res2.blob()
            // prefer server-provided filename (preserves extension), fall back to `exportFilename`
            let filename = 'download'
            try {
              if (j && j.export_path) {
                const parts = String(j.export_path).split(/\\|\//)
                if (parts.length) filename = parts[parts.length-1]
              }
            } catch (e) {}
            if (!filename || filename === 'download') filename = (exportFilename && String(exportFilename).trim()) || 'download'
            try{
              const cd = res2.headers.get('content-disposition') || ''
              let m = /filename\*=UTF-8''([^;\n]+)/i.exec(cd)
              if (!m) m = /filename="?([^";]+)"?/i.exec(cd)
              if (m && m[1]) filename = decodeURIComponent(m[1])
            }catch(e){}
            const objUrl = URL.createObjectURL(blob)
            const a = document.createElement('a')
            a.href = objUrl
            a.download = filename
            document.body.appendChild(a)
            a.click()
            a.remove()
            try { window.dispatchEvent(new CustomEvent('fb_download_completed', { detail: { filename } })) } catch (e) {}
            URL.revokeObjectURL(objUrl)
          } catch (e) {
            console.warn('auto-download failed', e)
          }
        }
      } catch (e) {
        console.warn('auto-download failed', e)
      }
    } catch (e) {
      addToast('Join export failed: '+(e.message||e), 'error')
    } finally {
      if (joinEncrypted) {
        setJoinPassword('')
        setJoinPasswordConfirmation('')
      }
      setJoinExporting(false)
    }
  }

  async function doPreview() {
    setPreviewLoading(true)
    try {
      let recipe = null
      if (recipeText && recipeText.trim()) {
        try {
          recipe = JSON.parse(recipeText)
        } catch (err) {
          // fallback to in-memory generated recipe if available
          if (recipeFromText) recipe = recipeFromText
          else throw new Error('Recipe JSON is invalid or incomplete')
        }
      } else if (recipeFromText) {
        recipe = recipeFromText
      } else {
        throw new Error('No recipe available to preview')
      }
      // include requested preview rows (n=0 means full dataset)
      const nParam = typeof previewRows === 'number' ? previewRows : Number(previewRows)
      const qs = []
      if (nParam != null) qs.push(`n=${encodeURIComponent(nParam)}`)
      if (recipeId) qs.push(`recipe_id=${encodeURIComponent(recipeId)}`)
      const url = `${BACKEND}/preview${qs.length ? `?${qs.join('&')}` : ''}`
      // ensure recipe targets the currently selected source path to avoid previewing a different upload
      try {
        if (recipe && Array.isArray(recipe.sources)) {
          if (!recipe.sources[0] || recipe.sources[0].path !== path) {
            recipe.sources = [{ path: path }]
          }
        } else {
          recipe = { ...(recipe || {}), sources: [{ path: path }] }
        }
      } catch (e) {}

      const res = await authFetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(recipe),
      })
      const j = await res.json()
      if (!res.ok) throw new Error(j.detail || `Preview failed (${res.status})`)
      setPreview(sanitizePreview(j.preview))
      if (activeTab === "uploads") setGeneratedPreview(null)
      if (j.schema_warnings) {
        // lightweight notification
        setApplyRes((prev) => ({ ...(prev || {}), schema_warnings: j.schema_warnings }))
        addToast(`Schema warnings: ${JSON.stringify(j.schema_warnings)}`, "warn")
      }
    } catch (e) {
      setPreview(null)
      addToast("Preview failed: " + e.message, "error")
    } finally {
      setPreviewLoading(false)
    }
  }

  async function loadExplanations() {
    // prefer last generated response if available
    try {
      setExplainLoading(true)
      if (lastGeneratedResponse && lastGeneratedResponse.explanations) {
        const ex = lastGeneratedResponse.explanations || []
        setExplanations(ex)
        // only auto-open when there are explanations
        if (ex && ex.length > 0) setShowExplanations(true)
        setExplainLoading(false)
        // attempt to log into uploads if recipe id present and uploads available
        try {
          const maybeId = lastGeneratedResponse.id || recipeId
          if (maybeId && ex && ex.length > 0) {
            // fetch saved recipe to find source path
            try {
              const rres = await authFetch(`${BACKEND}/recipes/${encodeURIComponent(maybeId)}`)
              if (rres.ok) {
                const rj = await rres.json()
                const src = (rj.recipe && rj.recipe.sources && rj.recipe.sources[0] && rj.recipe.sources[0].path) || null
                  if (src) {
                  // persist on server and refresh uploads listing
                  try {
                    const pres = await authFetch(`${BACKEND}/uploads/explanations`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ source_path: src, recipe_id: maybeId, explanations: ex }) })
                    if (pres && pres.ok) await fetchUploads()
                  } catch (e) {}
                  setUploadsList((list) => {
                    if (!list) return list
                    return list.map((it) => {
                      try {
                        if (it.path === src) {
                          const hist = (it.explanations_history && Array.isArray(it.explanations_history)) ? it.explanations_history.slice() : []
                          hist.unshift({ recipe_id: maybeId, timestamp: new Date().toISOString(), explanations: ex })
                          return { ...it, explanations_history: hist }
                        }
                      } catch (e) {}
                      return it
                    })
                  })
                }
              }
            } catch (e) {}
          }
        } catch (e) {}
        return
      }
      if (!recipeId) {
        addToast('No saved recipe and no generated explanations available', 'warn')
        setExplainLoading(false)
        return
      }
      const qs = []
      const nParam = typeof rowsToShow === 'number' ? rowsToShow : Number(rowsToShow)
      if (nParam != null) qs.push(`sample_rows=${encodeURIComponent(nParam)}`)
      const url = `${BACKEND}/recipes/${encodeURIComponent(recipeId)}/explain${qs.length ? `?${qs.join('&')}` : ''}`
      const res = await authFetch(url)
      if (!res.ok) {
        const txt = await res.text()
        throw new Error(txt || 'Explain fetch failed')
      }
      const j = await res.json()
      const ex = j.explanations || null
      setExplanations(ex)
      if (ex && ex.length > 0) setShowExplanations(true)
      // if we have explanations and a recipe id, log into matching upload's explanations_history
      try {
        if (ex && ex.length > 0 && recipeId) {
          const rres = await authFetch(`${BACKEND}/recipes/${encodeURIComponent(recipeId)}`)
          if (rres.ok) {
            const rj = await rres.json()
            const src = (rj.recipe && rj.recipe.sources && rj.recipe.sources[0] && rj.recipe.sources[0].path) || null
            if (src) {
              // persist on server and refresh uploads listing
              try {
                const pres = await authFetch(`${BACKEND}/uploads/explanations`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ source_path: src, recipe_id: recipeId, explanations: ex }) })
                if (pres && pres.ok) await fetchUploads()
              } catch (e) {}
              setUploadsList((list) => {
                if (!list) return list
                return list.map((it) => {
                  try {
                    if (it.path === src) {
                      const hist = (it.explanations_history && Array.isArray(it.explanations_history)) ? it.explanations_history.slice() : []
                      hist.unshift({ recipe_id: recipeId, timestamp: new Date().toISOString(), explanations: ex })
                      return { ...it, explanations_history: hist }
                    }
                  } catch (e) {}
                  return it
                })
              })
            }
          }
        }
      } catch (e) {}
    } catch (e) {
      addToast('Failed to load explanations: ' + (e.message || e), 'error')
      setExplanations(null)
      setShowExplanations(false)
    } finally {
      setExplainLoading(false)
    }
  }

  async function persistConsent(consents) {
    const controller = new AbortController()
    const timeout = setTimeout(() => controller.abort(), 5000)
    try {
      const payload = { user_id: userId, consents, user_agent: navigator.userAgent }
      const res = await authFetch(`${BACKEND}/consent`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload), signal: controller.signal })
      if (!res.ok) throw new Error(`Consent history request failed (${res.status})`)
      if (showConsentHistory) fetchConsentHistory()
    } catch (e) {
      console.warn('Failed to persist consent', e)
      addToast('Analytics preference saved on this device, but consent history could not be saved.', 'warn')
    } finally {
      clearTimeout(timeout)
    }
  }

  async function fetchConsentHistory() {
    try {
      const res = await authFetch(`${BACKEND}/consent?user_id=${encodeURIComponent(userId)}`)
      if (!res.ok) return
      const j = await res.json()
      setConsentHistory(j.consents || [])
    } catch (e) { console.warn('Failed to fetch consent history', e) }
  }

  async function downloadConsentHistory() {
    if (!userId) {
      addToast('Consent history is unavailable without a local user ID.', 'error')
      return
    }
    if (consentExportEncrypted && (consentExportPassword.length < 20 || consentExportPassword !== consentExportConfirmation)) {
      addToast('Enter matching passphrases of at least 20 characters.', 'error')
      return
    }
    setConsentExportBusy(true)
    try {
      const job = await authFetch(`${BACKEND}/consent/export-job?user_id=${encodeURIComponent(userId)}`, {method: 'POST'})
      if (!job.ok) throw new Error(await job.text())
      const {job_id} = await job.json()
      const response = consentExportEncrypted
        ? await authFetch(`${BACKEND}/jobs/${encodeURIComponent(job_id)}/encrypted-download`, {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({password: consentExportPassword}),
          })
        : await authFetch(`${BACKEND}/jobs/${encodeURIComponent(job_id)}?download=true`)
      if (!response.ok) throw new Error(await response.text())
      const url = URL.createObjectURL(await response.blob())
      try {
        const link = document.createElement('a')
        link.href = url
        link.download = consentExportEncrypted ? 'falconbroom-consents.zip' : 'falconbroom-consents.json'
        document.body.appendChild(link)
        link.click()
        link.remove()
      } finally {
        URL.revokeObjectURL(url)
      }
      setConsentExportPassword('')
      setConsentExportConfirmation('')
    } catch (e) {
      addToast(`Consent download failed: ${e.message}`, 'error')
    } finally {
      setConsentExportBusy(false)
    }
  }

  async function updateAnalyticsConsent(allowed) {
    let next
    try {
      next = saveAnalyticsConsent(window.localStorage, allowed)
    } catch (e) {
      console.warn('Failed to save analytics preference', e)
      addToast('Could not save your analytics preference on this device.', 'error')
      return
    }
    const shouldReload = !isDesktop && consent?.analytics && !allowed && analyticsId
    setConsent(next)
    setSavingConsent(true)
    try {
      await persistConsent(next)
      if (shouldReload) window.location.reload()
    } finally {
      setSavingConsent(false)
    }
  }

  React.useEffect(() => {
    if (!shouldLoadAnalytics(isDesktop, consent, analyticsId)) return
    const script = document.createElement('script')
    script.id = 'analytics-script'
    script.async = true
    script.src = `https://www.googletagmanager.com/gtag/js?id=${encodeURIComponent(analyticsId)}`
    script.onload = () => {
      window.dataLayer = window.dataLayer || []
      window.gtag = function(){ window.dataLayer.push(arguments) }
      window.gtag('js', new Date())
      window.gtag('config', analyticsId)
    }
    script.onerror = () => addToast('Could not load Google Analytics.', 'warn')
    document.head.appendChild(script)
    return () => {
      script.onload = null
      script.onerror = null
      script.remove()
      delete window.gtag
    }
  }, [consent?.analytics, analyticsId])

  async function doApply() {
    setApplyLoading(true)
    try {
      let recipe = null
      if (recipeText && recipeText.trim()) {
        try {
          recipe = JSON.parse(recipeText)
        } catch (err) {
          if (recipeFromText) recipe = recipeFromText
          else throw new Error('Recipe JSON is invalid or incomplete')
        }
      } else if (recipeFromText) {
        recipe = recipeFromText
      } else {
        throw new Error('No recipe available to apply')
      }
      persistWorkflowCheckpoint("source")
      const res = await authFetch(`${BACKEND}/apply`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(recipe),
      })
      const j = await res.json()
      if (!res.ok) throw new Error(j.detail || `Apply failed (${res.status})`)
      setApplyRes(j.result)
      recordWorkflowAction("source", "Recipe applied")
    } catch (e) {
      setApplyRes(null)
      addToast("Apply failed: " + e.message, "error")
    } finally {
      setApplyLoading(false)
    }
  }

  function acceptGenerated(){
    // accept current recipeText (already set) and clear preview
    setGeneratedPreview(null)
    setPrevRecipeText(null)
    setShowCustomRevisions(false)
    addToast('Accepted generated recipe', 'success')
  }

  async function saveReusableWorkflow(baseWorkflow = null, blank = false) {
    try {
      let steps = []
      if (!blank) {
        const recipe = recipeText.trim() ? JSON.parse(recipeText) : recipeFromText
        if (!recipe || !Array.isArray(recipe.cleaning_steps)) throw new Error('Generate a recipe first.')
        if (!recipe.cleaning_steps.length) throw new Error('The recipe has no cleaning steps. Use Save blank workflow instead.')
        if (!recipe.sources?.[0]?.path || recipe.sources[0].path !== path) {
          throw new Error('The recipe source does not match the selected file. Generate the recipe again.')
        }
        steps = recipe.cleaning_steps
      }
      const response = await authFetch(`${BACKEND}/desktop/reusable-workflows`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: baseWorkflow ? baseWorkflow.name : reusableWorkflowName,
          base_workflow_id: baseWorkflow ? baseWorkflow.id : null,
          source_path: path,
          sheet_name: reusableWorkflowSheet.trim() || null,
          steps,
        }),
      })
      const result = await response.json()
      if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Could not save workflow')
      setReusableWorkflowName('')
      addToast('Workflow saved as a draft. Open Workflows to review and approve it.', 'success')
      return result.workflow
    } catch (error) {
      addToast(`Could not save workflow: ${error.message}`, 'error')
      throw error
    }
  }

  async function saveRecipe(name) {
    try {
      // If recipeText is empty (e.g. user worked from generated preview),
      // fall back to the in-memory `recipeFromText` object. Provide a
      // clearer error if neither is present.
      let recipe = null
      if (recipeText && recipeText.trim()) {
        try {
          recipe = JSON.parse(recipeText)
        } catch (err) {
          throw new Error('Recipe JSON is invalid')
        }
      } else if (recipeFromText) {
        recipe = recipeFromText
      } else {
        throw new Error('No recipe to save')
      }

      recordWorkflowAction("source", "Recipe save requested")
      const res = await authFetch(`${BACKEND}/recipes`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, recipe }),
      })
      let j = null
      if (res.ok) {
        try {
          j = await res.json()
        } catch (err) {
          // backend returned empty body; construct a minimal response
          j = { id: null }
        }
      } else {
        const txt = await res.text()
        throw new Error(txt || `Save failed: ${res.status}`)
      }
      setRecipeId(j.id)
      // fetch saved record to get status
      if (j.id) {
        const saved = await authFetch(`${BACKEND}/recipes/${encodeURIComponent(j.id)}`)
        if (saved.ok) {
          const sdata = await saved.json()
          setRecipeStatus(sdata.status || "draft")
        }
      }
      addToast(`Saved recipe ${name}`, "success")
      recordWorkflowAction("source", "Recipe saved")
      // auto-fetch explanations after save to surface step-level rationale
      try {
        await loadExplanations()
      } catch (e) {
        // ignore: loadExplanations handles its own errors and toasts
      }
    } catch (e) {
      addToast("Failed to save recipe: " + e.message, "error")
    }
  }

  async function approveSavedRecipe() {
    // open confirmation modal
    if (!recipeId) {
      addToast("No saved recipe to approve", "warn")
      return
    }
    setShowApproveConfirm(true)
  }

  async function confirmApprove() {
    if (!recipeId) {
      addToast("No saved recipe to approve", "warn")
      setShowApproveConfirm(false)
      return
    }
    try {
      const res = await authFetch(`${BACKEND}/recipes/${encodeURIComponent(recipeId)}/approve`, { method: "POST" })
      if (!res.ok) {
        const txt = await res.text()
        throw new Error(txt || 'Approve failed')
      }
      const j = await res.json()
      setRecipeStatus(j.status)
      setShowApproveConfirm(false)
      addToast(`Recipe ${recipeId} approved`, "success")
      // auto-refresh explanations after approval
      try {
        await loadExplanations()
      } catch (e) {
        // ignore; loadExplanations handles errors/toasts
      }
    } catch (e) {
      setShowApproveConfirm(false)
      addToast("Failed to approve: " + (e.message || e), "error")
    }
  }

  async function runSavedRecipe(format = "csv") {
    if (!recipeId) {
      addToast("Save recipe before running", "warn")
      return
    }
    if (recipeStatus !== 'approved') {
      addToast('Approve the recipe before running', 'warn')
      return
    }
    try {
      recordWorkflowAction("source", "Run requested")
      const res = await authFetch(`${BACKEND}/recipes/${encodeURIComponent(recipeId)}/run?export_format=${encodeURIComponent(format)}`, { method: "POST" })
      const j = await res.json()
      // add to history UI
      setHistoryList((h) => [j.run, ...h])
      recordWorkflowAction("source", "Run started")
      addToast(`Run started: ${j.run.id}`, "info")
    } catch (e) {
      addToast("Failed to run recipe: " + e.message, "error")
    }
  }

  // debug helper to surface client state and attempt run+download; useful when clicks produce no network traffic
  async function debugRunDownload(format = 'csv') {
    console.log('debugRunDownload invoked', { recipeId, format, recipeTextSnapshot: recipeText && recipeText.slice(0,200) })
    addToast(`Debug: recipeId=${recipeId || '<none>'}`, 'info', 6000)
    // if no recipeId, still show the current recipeText in console for inspection
    if (!recipeId) {
      console.warn('debugRunDownload: no recipeId; cannot run. Current recipeText (truncated):', recipeText && recipeText.slice(0,1000))
      return
    }
    // delegate to the real runner which also logs progress
    try {
      await runAndDownloadSavedRecipe(format)
    } catch (e) {
      console.error('debugRunDownload: runAndDownloadSavedRecipe threw', e)
      addToast('Debug run failed: ' + (e.message || e), 'error')
    }
  }

  const [runDownloadLoading, setRunDownloadLoading] = useState(false)
  const [outputDownloadName, setOutputDownloadName] = useState('')

  function renamedDownload(defaultName, format) {
    const base = String(outputDownloadName || '').trim().replace(/[\\/:*?"<>|\x00-\x1f]/g, '_').replace(/^\.+/, '')
    if (!base) return defaultName
    const ext = format === 'sqlite' ? 'sqlite' : format
    return base.toLowerCase().endsWith('.' + ext) ? base : `${base}.${ext}`
  }

  async function runAndDownloadSavedRecipe(format = "csv") {
    console.log('runAndDownloadSavedRecipe invoked', { recipeId, format })
    if (!recipeId) {
      addToast('Save recipe before running', 'warn')
      console.warn('runAndDownloadSavedRecipe aborted: no recipeId')
      return
    }
    if (recipeStatus !== 'approved') {
      addToast('Approve the recipe before running', 'warn')
      console.warn('runAndDownloadSavedRecipe aborted: not approved')
      return
    }
    if (sourceEncrypted && (sourcePassword.length < 20 || sourcePassword !== sourcePasswordConfirmation)) {
      addToast('Enter matching ZIP passphrases of at least 20 characters.', 'error')
      return
    }
    try {
      recordWorkflowAction("source", "Run and download requested")
      setRunDownloadLoading(true)
      addToast('Running recipe on server...', 'info')
      const res = await authFetch(`${BACKEND}/recipes/${encodeURIComponent(recipeId)}/run?export_format=${encodeURIComponent(format)}`, { method: 'POST' })
      if (!res.ok) {
        let err = 'Run failed'
        try { const j = await res.json(); err = j.detail || j.message || JSON.stringify(j) } catch { err = await res.text() }
        addToast(err, 'error')
        setRunDownloadLoading(false)
        return
      }
      const j = await res.json()
      console.log('run response', j)
      recordWorkflowAction("source", "Run started and download requested")
      const out = j.run && j.run.output_path
      if (!out) {
        addToast('Run completed but no output path found', 'warn')
        console.warn('Run completed but response had no output_path', j)
        setRunDownloadLoading(false)
        return
      }
      if (sourceEncrypted) {
        await downloadEncrypted({path: out}, sourcePassword, authFetch)
        addToast('Encrypted ZIP download started', 'success')
        return
      }
      // Fetch the generated file and trigger a blob download (more reliable than opening a new tab)
      const downloadUrl = `${BACKEND}/download?path=${encodeURIComponent(out)}`
      console.log('Download URL', downloadUrl)
      try {
        const fileRes = await authFetch(downloadUrl)
        if (!fileRes.ok) {
          let err = 'Download failed'
          try { const js = await fileRes.json(); err = js.detail || js.message || JSON.stringify(js) } catch { err = await fileRes.text() }
          addToast(err, 'error')
          setRunDownloadLoading(false)
          return
        }
        const blob = await fileRes.blob()
        const url = URL.createObjectURL(blob)
        const a = document.createElement('a')
        a.href = url
        // derive filename from output path
        try {
          const parts = String(out).split(/\\|\//)
          a.download = renamedDownload(parts[parts.length - 1] || `falconbroom_output_${Date.now()}`, format)
        } catch {
          a.download = renamedDownload(`falconbroom_output_${Date.now()}`, format)
        }
        document.body.appendChild(a)
        a.click()
        a.remove()
        URL.revokeObjectURL(url)
        addToast('Download started', 'success')
      } catch (e) {
        addToast('Download failed: ' + (e.message || e), 'error')
      } finally {
        setRunDownloadLoading(false)
      }
    } catch (e) {
      console.error(e)
      addToast('Run & Download failed: ' + (e.message || e), 'error')
      setRunDownloadLoading(false)
    } finally {
      if (sourceEncrypted) {
        setSourcePassword('')
        setSourcePasswordConfirmation('')
        setRunDownloadLoading(false)
      }
    }
  }

  async function fetchHistory() {
    try {
      const res = await authFetch(`${BACKEND}/history`)
      const j = await res.json()
      setHistoryList(j.history || [])
    } catch (e) {
      addToast("Failed to fetch history: " + e.message, "error")
    }
  }

  async function handleDownloadAll() {
    setDownloadingAll(true)
    try {
      const backendBase = (BACKEND === '/api' ? 'http://127.0.0.1:3009' : BACKEND)
      const res = await authFetch(`${backendBase}/admin/history/download_all_zip`, { method: 'GET' })
      if (!res.ok) {
        let text = await res.text()
        addToast('Download all failed: ' + text, 'error')
        return
      }
      const deleteToken = res.headers.get('X-Delete-Token')
      const blob = await res.blob()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = 'history_lineage.zip'
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
      if (deleteToken) {
        setDownloadToken(deleteToken)
        writeWorkflowData(() => window.localStorage.setItem('falconbroom_delete_token', deleteToken))
      }
      addToast('Downloaded history and lineage', 'success')
    } catch (e) {
      console.error(e)
      addToast('Download all failed: ' + (e.message || e), 'error')
    } finally {
      setDownloadingAll(false)
    }
  }

  async function handleDeleteAll() {
    // If we don't have a delete token, request one automatically.
    if (!downloadToken) {
      try {
        const backendBase = (BACKEND === '/api' ? 'http://127.0.0.1:3009' : BACKEND)
        const r = await authFetch(`${backendBase}/admin/history/request_delete_token`, { method: 'POST' })
        if (!r.ok) {
          const t = await r.text()
          addToast('Request delete token failed: ' + t, 'error')
          return
        }
        const j = await r.json()
        if (j && j.delete_token) {
          setDownloadToken(j.delete_token)
          writeWorkflowData(() => window.localStorage.setItem('falconbroom_delete_token', j.delete_token))
          addToast('Delete token obtained', 'success')
        } else {
          addToast('Request delete token failed: no token in response', 'error')
          return
        }
      } catch (e) {
        addToast('Request delete token failed: ' + (e.message || e), 'error')
        return
      }
    }

    // confirmation: require typing DELETE to proceed
    try {
      const v = window.prompt('Type DELETE to confirm permanent deletion of all history')
      if (v === null) { addToast('Delete cancelled', 'info'); return }
      if (String(v).trim() !== 'DELETE') { addToast('Delete cancelled (confirmation mismatch)', 'info'); return }
    } catch (e) {}
    try {
      const backendBase = (BACKEND === '/api' ? 'http://127.0.0.1:3009' : BACKEND)
      const res = await authFetch(`${backendBase}/history/delete_all`, { method: 'POST', headers: { 'X-Delete-Token': downloadToken } })
      if (!res.ok) {
        let text = await res.text()
        // clear stale token on 400/401/403 to avoid repeated failures
        try { if (res.status === 400 || res.status === 401 || res.status === 403) { window.localStorage.removeItem('falconbroom_delete_token'); setDownloadToken(null) } } catch(e){}
        addToast('Delete all failed: ' + text, 'error')
        return
      }
      const j = await res.json()
      addToast('Deleted history: ' + JSON.stringify(j.deleted), 'success')
      setHistoryList([])
      setDownloadToken(null)
      try { window.localStorage.removeItem('falconbroom_delete_token') } catch(e){}
    } catch (e) {
      console.error(e)
      addToast('Delete all failed: ' + (e.message || e), 'error')
    }
  }

  async function rollbackRun(runId) {
    try {
      const res = await authFetch(`${BACKEND}/history/${encodeURIComponent(runId)}/rollback`, { method: "POST" })
      const j = await res.json()
      addToast(`Rollback created: ${j.rollback.rollback_path}`, "success")
      fetchHistory()
    } catch (e) {
      addToast("Rollback failed: " + e.message, "error")
    }
  }

  async function exportToSheets() {
    if (!recipeId) {
      addToast("Save recipe before exporting to Google Sheets", "warn")
      return
    }
    try {
      const res = await authFetch(`${BACKEND}/recipes/${encodeURIComponent(recipeId)}/export_sheets`, { method: "POST" })
      if (res.ok) {
        const j = await res.json()
        addToast(`Export queued: ${j.export_id || 'queued'}`, "info")
      } else {
        let text = "Export failed"
        try {
          const j = await res.json()
          text = j.detail || j.message || JSON.stringify(j)
        } catch {
          text = await res.text()
        }
        addToast(text, "warn")
      }
    } catch (e) {
      addToast("Export failed: " + e.message, "error")
    }
  }

  async function deleteHistory(runId) {
    try {
      const res = await authFetch(`${BACKEND}/history/${encodeURIComponent(runId)}`, { method: "DELETE" })
      if (res.ok) {
        const j = await res.json()
        addToast(`Deleted run ${j.deleted}`, 'success')
        fetchHistory()
      } else {
        let text = 'Delete failed'
        try { const j = await res.json(); text = j.detail || JSON.stringify(j) } catch { text = await res.text() }
        addToast(text, 'error')
      }
    } catch (e) {
      addToast('Delete failed: ' + e.message, 'error')
    }
  }

  async function dedupeHistory() {
    try {
      const res = await authFetch(`${BACKEND}/history/dedupe`, { method: "POST" })
      const j = await res.json()
      addToast(`Removed ${j.removed.length} duplicate runs`, 'info')
      fetchHistory()
    } catch (e) {
      addToast('Dedupe failed: ' + e.message, 'error')
    }
  }

  async function downloadPreviewCsv() {
    const usePreview = generatedPreview || preview
    if (!usePreview || !usePreview.after) {
      addToast('No preview available to download. Run Preview or generate a recipe.', 'warn')
      return
    }
    if (sourceEncrypted && (sourcePassword.length < 20 || sourcePassword !== sourcePasswordConfirmation)) {
      addToast('Enter matching ZIP passphrases of at least 20 characters.', 'error')
      return
    }
    try {
      const rows = usePreview.after || []
      if (rows.length === 0) {
        addToast('Preview is empty; nothing to download.', 'warn')
        return
      }
      const cols = selectedColumns && selectedColumns.length > 0 ? selectedColumns : Object.keys(rows[0])
      const includeIndex = !!previewAddRowIndex
      const escapeCell = (v) => {
        if (v === null || v === undefined) return ''
        const s = String(v)
        if (s.includes('"') || s.includes(',') || s.includes('\n')) return '"' + s.replace(/"/g, '""') + '"'
        return s
      }
      const header = (includeIndex ? ['#', ...cols] : cols).join(',')
      const csvRows = rows.map((r, idx) => {
        const rowVals = cols.map(c => escapeCell(r[c] ?? ''))
        return includeIndex ? [String(idx+1), ...rowVals].join(',') : rowVals.join(',')
      })
      const csv = [header, ...csvRows].join('\n')
      if (sourceEncrypted) {
        await downloadEncrypted({preview_csv: csv}, sourcePassword, authFetch)
        recordWorkflowAction("source", "Encrypted preview downloaded")
        addToast('Encrypted ZIP download started', 'success')
        return
      }
      const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `falconbroom_preview_${Date.now()}.csv`
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
      recordWorkflowAction("source", "Preview CSV downloaded")
      addToast('Downloaded CSV', 'success')
    } catch (e) {
      console.error(e)
      addToast('Failed to generate CSV: ' + (e.message || e), 'error')
    } finally {
      if (sourceEncrypted) {
        setSourcePassword('')
        setSourcePasswordConfirmation('')
      }
    }
  }

  // poll history while any runs are running
  React.useEffect(() => {
    let timer = null
    const list = historyList || []
    const hasRunning = list.some((h) => h && h.status === "running")
    if (hasRunning) {
      timer = setInterval(fetchHistory, 3000)
    }
    return () => {
      if (timer) clearInterval(timer)
    }
  }, [historyList])

  // fetch history on mount
  React.useEffect(() => {
    fetchHistory()
  }, [])

  function renderTab() {
    if (activeTab === "reusable_workflows" && accountWorkflowEnabled) {
      return       <ReusableWorkflows key={accountUser?.id} request={authFetch} DownloadLink={DownloadLink} EncryptedExportOptions={EncryptedExportOptions} downloadEncrypted={downloadEncrypted} onSaveVersion={saveReusableWorkflow} scheduleRevision={scheduleRevision} onSchedulesChanged={() => setScheduleRevision(value => value + 1)} setSchedulePassphrase={setSchedulePassphrase} schedulePassphrases={schedulePassphrases.current.values} webMode={!isDesktop || Boolean(window.__FALCONBROOM_REMOTE_ACTIVE)} browserMode={!isDesktop} helperAccountId={accountUser?.id} browserNotificationError={workflowNotificationError} onBrowserNotificationsChange={changeBrowserNotifications} />
    }
    if (activeTab === "source") {
      return (
        <div className="tab-stack tab-panel">
          <Card
            eyebrow="Source"
            title="Data file and task setup"
            subtitle="Choose a local file, write an instruction, and let the engine build a deterministic recipe."
          >
            <BetaDataNotice />
            <label>Local file path</label>
            <input value={path} onChange={(e) => {
              setPath(e.target.value)
              setSourceSheets([])
              setSourceSheetName("")
              setSourceInspection(null)
              setDiagnostics(null)
            }} placeholder="C:/data/customers.csv" />
            <input
              ref={uploadInputRef}
              type="file"
              accept=".csv,.tsv,.txt,.md,.xlsx,.docx,.pptx,.gdoc,.gsheet,.gslides"
              onChange={onUploadInputChange}
              style={{ display: "none" }}
            />

            {/* Plain-English instruction moved to Custom Revisions - see that panel */}

            <div className="source-data-peek">
              <div className="source-data-peek-header">
                <h3>Raw data grid</h3>
                <div style={{display:'flex',gap:8,alignItems:'center'}}>
                  <label style={{fontSize:'0.82rem',color:'var(--muted)'}}>Show as table</label>
                  <input type="checkbox" checked={showAsTable} onChange={(e)=>setShowAsTable(e.target.checked)} />
                </div>
                {sourceInspection ? (
                  <div className="source-data-peek-stats">
                    <span className="chip">Rows {sourceInspection.offset + 1}-{sourceInspection.offset + sourceInspection.returned_rows}</span>
                    <span className="chip">of {sourceInspection.row_count}</span>
                  </div>
                ) : null}
              </div>

              {sourceSheets.length > 0 && <label>Worksheet preview
                <select value={sourceSheetName} onChange={(event) => chooseSourceWorksheet(event.target.value)}>
                  <option value="">Select a worksheet</option>
                  {sourceSheets.map((sheet) => <option key={sheet} value={sheet}>{sheet}</option>)}
                </select>
              </label>}
              {sourceSheets.length > 0 && !sourceInspection && <p>Select a worksheet to preview its rows and columns.</p>}

              {sourceInspection ? (
                <>
                  <div className="table-wrap">
                    {showAsTable ? (
                      <table className="source-table">
                        <thead>
                          <tr>
                            <th>#</th>
                            {sourceInspection.columns.map((col) => (
                              <th key={col}>{col}</th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {sourceInspection.rows.map((row, rowIndex) => (
                            <tr key={rowIndex}>
                              <td>{sourceInspection.offset + rowIndex + 1}</td>
                              {sourceInspection.columns.map((col) => (
                                <td key={`${rowIndex}-${col}`}>{String(row[col] ?? "")}</td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    ) : (
                      <table className="source-table">
                        <thead>
                          <tr><th>#</th><th>Raw extracted text</th></tr>
                        </thead>
                        <tbody>
                          {(sourceInspection.raw_preview || sourceInspection.rows || []).map((r, i) => (
                            <tr key={i}>
                              <td>{sourceInspection.offset + i + 1}</td>
                              <td>{r.text ?? JSON.stringify(r)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}
                  </div>

                  <div className="button-row">
                    <button
                      onClick={() => doInspectSource(path, Math.max(0, inspectOffset - INSPECT_PAGE_SIZE))}
                      disabled={!sourceInspection.has_prev}
                    >
                      Previous 100 rows
                    </button>
                    <button
                      onClick={() => doInspectSource(path, inspectOffset + INSPECT_PAGE_SIZE)}
                      disabled={!sourceInspection.has_next}
                    >
                      Next 100 rows
                    </button>
                  </div>
                  {/* Diagnostics panel */}
                  {diagnostics && Object.keys(diagnostics).length > 0 && (
                    <div className="diagnostics-panel">
                      <h4>Data diagnostics</h4>
                      <div className="diagnostics-list">
                        {Object.entries(diagnostics).map(([col, info]) => (
                          <div key={col} className="diag-item">
                            <div className="diag-key">{col}</div>
                            <div className="diag-value">
                              <div>Missing: {info.missing_count ?? info.missing_count}</div>
                              {info.missing_positions_sample && info.missing_positions_sample.length > 0 && (
                                <div>Missing examples: {info.missing_positions_sample.slice(0,5).join(", ")}</div>
                              )}
                              <div>Unique values: {info.unique_count ?? info.unique_count}</div>
                              {info.mixed_type ? <div style={{color:'#f59e0b'}}>Mixed types detected</div> : null}
                              {info.constant ? <div style={{color:'#fb7185'}}>Constant/low-variance column</div> : null}
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </>
              ) : (
                <div className="empty-state">No data preview yet. Upload a file or click Profile data.</div>
              )}
            </div>

            <div className="button-row">
              <button className="primary" onClick={openUploadPicker}>Upload file</button>
              <button onClick={doProfile}>Profile data</button>
              <button onClick={() => doInspectSource(path, 0)}>Refresh data grid</button>
              <button onClick={doRecipeFromText}>Build recipe</button>
              <button onClick={doCleaningSuggestions}>Suggest columns to clean</button>
            </div>
            {accountWorkflowEnabled && <div>
              <h3>Start a blank workflow</h3>
              <p>Use the selected uploaded CSV, TSV or supported XLSX file to define the columns. No cleaning steps are added; review and approve the draft in Workflows.</p>
              <label>Workflow name <input value={reusableWorkflowName} onChange={event => setReusableWorkflowName(event.target.value)} maxLength={100} /></label>
              <label>Worksheet name (required for multi-sheet XLSX) <input value={reusableWorkflowSheet} onChange={event => setReusableWorkflowSheet(event.target.value)} /></label>
              <button disabled={!path || !reusableWorkflowName.trim()} onClick={() => saveReusableWorkflow(null, true).catch(() => {})}>Save blank workflow</button>
            </div>}
          </Card>

          {/* Uploads moved to its own tab */}

          {/* Custom revisions modal rendered globally */}

          {renderWorkflowCheckpointPanel("source")}

          <Card eyebrow="Run history" title="Runs and lineage" subtitle="View previous runs, outputs, and create rollbacks.">
              <div className="button-row">
                  <button onClick={fetchHistory}>Refresh history</button>
                  <button onClick={() => setShowDedupeConfirm(true)}>Remove duplicates</button>
                      <button onClick={handleDownloadAll} disabled={downloadingAll}>{downloadingAll ? 'Downloading...' : 'Download All'}</button>
                      <button onClick={handleDeleteAll} disabled={!downloadToken}>Delete All</button>
            </div>
            {historyList.length ? (
              <div className="history-list">
                {/* Filter buttons */}
                <div style={{display:'flex',gap:8,marginBottom:12}}>
                  <button className={historyFilter === 'joins' ? 'primary' : ''} onClick={() => setHistoryFilter('joins')}>Joins</button>
                  <button className={historyFilter === 'transforms' ? 'primary' : ''} onClick={() => setHistoryFilter('transforms')}>Transformations</button>
                </div>
                {(() => {
                  const joins = (historyList || []).filter((h) => (h && h.type) === 'join')
                  const transforms = (historyList || []).filter((h) => (h && h.type) !== 'join')
                  if (historyFilter === 'joins') {
                    return joins.length ? (
                      joins.map((r, idx) => (
                        <div key={r && (r.id || r.run_id) ? (r.id || r.run_id) : `join-${idx}`} className="history-item">
                          <div style={{flex:'1 1 0'}}>
                            <div className="history-top">
                              <strong>{r.id}</strong>
                              <small style={{marginLeft:8}}>{r.recipe_id} • {r.status}</small>
                            </div>
                            <div className="history-body">
                              <div>Started: {r.started_at}</div>
                              {r.finished_at && <div>Finished: {r.finished_at}</div>}
                              {r.output_path && (
                                <div>Output: <small>{r.output_path}</small> <DownloadLink request={authFetch} url={`${BACKEND}/download?path=${encodeURIComponent(r.output_path)}`} label="Download" /></div>
                              )}
                              {r.warnings && <div style={{color:'#f59e0b'}}>Warnings: {JSON.stringify(r.warnings)}</div>}
                            </div>
                          </div>
                          <div className="history-actions">
                            <button onClick={() => rollbackRun(r.id)}>Rollback</button>
                            <button onClick={() => { setDeleteTarget(r.id); setShowDeleteConfirm(true) }} style={{marginLeft:8,color:'#fff',background:'#ef4444',border:'none',padding:'6px 8px'}}>Delete</button>
                          </div>
                        </div>
                      ))
                    ) : (
                      <div className="empty-state">No join history yet.</div>
                    )
                  }
                  // transforms
                  return transforms.length ? (
                    transforms.map((r, idx) => (
                      <div key={r && (r.id || r.run_id) ? (r.id || r.run_id) : `transform-${idx}`} className="history-item">
                        <div style={{flex:'1 1 0'}}>
                          <div className="history-top">
                            <strong>{r.id}</strong>
                            <small style={{marginLeft:8}}>{r.recipe_id} • {r.status}</small>
                          </div>
                          <div className="history-body">
                            <div>Started: {r.started_at}</div>
                            {r.finished_at && <div>Finished: {r.finished_at}</div>}
                            {r.output_path && (
                              <div>Output: <small>{r.output_path}</small> <DownloadLink request={authFetch} url={`${BACKEND}/download?path=${encodeURIComponent(r.output_path)}`} label="Download" /></div>
                            )}
                            {r.warnings && <div style={{color:'#f59e0b'}}>Warnings: {JSON.stringify(r.warnings)}</div>}
                          </div>
                        </div>
                        <div className="history-actions">
                          <button onClick={() => rollbackRun(r.id)}>Rollback</button>
                          <button onClick={() => { setDeleteTarget(r.id); setShowDeleteConfirm(true) }} style={{marginLeft:8,color:'#fff',background:'#ef4444',border:'none',padding:'6px 8px'}}>Delete</button>
                        </div>
                      </div>
                    ))
                  ) : (
                    <div className="empty-state">No transformation runs yet.</div>
                  )
                })()}
              </div>
            ) : (
              <div className="empty-state">No runs yet. Run a saved recipe to populate history.</div>
            )}
          </Card>

          <Card eyebrow="Recipe" title="Generated recipe" subtitle="The recipe produced from the analyst prompt or heuristic suggestions.">
            <JsonBlock value={recipeFromText} empty="No generated recipe yet." />
          </Card>

          <Card eyebrow="Apply" title="Last apply result" subtitle="The latest output path and summary from applying your recipe.">
            <JsonBlock value={applyRes} empty="Nothing applied yet." />
          </Card>
        </div>
      )
    }

    if (activeTab === "joins") {
      return (
        <div className="tab-stack tab-panel">
          <input
            ref={uploadInputRef}
            type="file"
            accept=".csv,.tsv,.txt,.xlsx"
            onChange={onUploadInputChange}
            style={{ display: "none" }}
          />
          {renderWorkflowCheckpointPanel("joins")}
          <Card eyebrow="Joins" title="Join hints" subtitle="Find the most likely keys before blending datasets.">
            <BetaDataNotice />
            <div className="inline-grid">
              <div>
                <label>Left CSV</label>
                <div style={{display:'flex',gap:8,alignItems:'center'}}>
                  <select
                    value={leftPath}
                    onChange={(e) => setLeftPath(e.target.value)}
                    style={{flex:1}}
                  >
                    <option value="">-- select upload --</option>
                    {(uploadsList || []).map((u) => (
                      <option key={u.path} value={u.path}>{u.name || u.path}</option>
                    ))}
                  </select>
                  <button onClick={() => { setUploadTarget('left'); uploadInputRef.current?.click() }} title="Upload left file">Upload</button>
                </div>
              </div>
              <div>
                <label>Right CSV</label>
                <div style={{display:'flex',gap:8,alignItems:'center'}}>
                  <select
                    value={rightPath}
                    onChange={(e) => setRightPath(e.target.value)}
                    style={{flex:1}}
                  >
                    <option value="">-- select upload --</option>
                    {(uploadsList || []).map((u) => (
                      <option key={u.path} value={u.path}>{u.name || u.path}</option>
                    ))}
                  </select>
                  <button onClick={() => { setUploadTarget('right'); uploadInputRef.current?.click() }} title="Upload right file">Upload</button>
                </div>
              </div>
            </div>
            <div className="button-row">
              <button className="primary" onClick={doJoinSuggestions}>Suggest joins</button>
            </div>
            <JsonBlock value={joinSuggestions} empty="No join suggestions yet." />
          </Card>

          <Card eyebrow="Recipe preview" title="Suggested step list" subtitle="What the current recipe suggestion engine produced.">
            <JsonBlock value={suggest} empty="No suggestion set yet." />
          </Card>
          <Card eyebrow="Join actions" title="Preview & export" subtitle="Preview the join and export results in multiple formats.">
            <div style={{display:'grid',gridTemplateColumns:'1fr 1fr',gap:8}}>
              <div>
                <label>Left keys (select)</label>
                <div style={{display:'flex',flexDirection:'column',gap:6}}>
                  <input placeholder="Filter..." value={leftFilter} onChange={(e)=>setLeftFilter(e.target.value)} />
                  <div style={{maxHeight:160,overflow:'auto',border:'1px solid var(--muted)',padding:6}}>
                    {(joinLeftColsOptions||[]).filter(c=>!leftFilter || c.toLowerCase().includes(leftFilter.toLowerCase())).map(c=> (
                      <label key={c} style={{display:'block',marginBottom:4}}>
                        <input type="checkbox" checked={joinLeftOnArr.includes(c)} onChange={(e)=>{
                          const next = e.target.checked ? [...joinLeftOnArr, c] : joinLeftOnArr.filter(x=>x!==c)
                          setJoinLeftOnArr(next)
                          setJoinLeftOn(next.join(','))
                          // regenerate pairs when selections change
                          const maxLen = Math.max(next.length, joinRightOnArr.length)
                          const newPairs = []
                          for(let i=0;i<maxLen;i++) newPairs.push({ left: next[i] || '', right: joinRightOnArr[i] || '' })
                          setCompositePairs(newPairs)
                        }} /> {c}
                      </label>
                    ))}
                  </div>
                </div>
              </div>
              <div>
                <label>Right keys (select)</label>
                <div style={{display:'flex',flexDirection:'column',gap:6}}>
                  <input placeholder="Filter..." value={rightFilter} onChange={(e)=>setRightFilter(e.target.value)} />
                  <div style={{maxHeight:160,overflow:'auto',border:'1px solid var(--muted)',padding:6}}>
                    {(joinRightColsOptions||[]).filter(c=>!rightFilter || c.toLowerCase().includes(rightFilter.toLowerCase())).map(c=> (
                      <label key={c} style={{display:'block',marginBottom:4}}>
                        <input type="checkbox" checked={joinRightOnArr.includes(c)} onChange={(e)=>{
                          const next = e.target.checked ? [...joinRightOnArr, c] : joinRightOnArr.filter(x=>x!==c)
                          setJoinRightOnArr(next)
                          setJoinRightOn(next.join(','))
                          const maxLen = Math.max(joinLeftOnArr.length, next.length)
                          const newPairs = []
                          for(let i=0;i<maxLen;i++) newPairs.push({ left: joinLeftOnArr[i] || '', right: next[i] || '' })
                          setCompositePairs(newPairs)
                        }} /> {c}
                      </label>
                    ))}
                  </div>
                </div>
              </div>

              {/* Composite pairing UI */}
              <div style={{gridColumn:'1 / -1',marginTop:8}}>
                <label>Composite key mapping (pair left → right)</label>
                <div style={{display:'flex',flexDirection:'column',gap:6,marginTop:6}}>
                  {pairWarnings && pairWarnings.length ? (
                    <div style={{background:'#fff4e5',border:'1px solid #ffd8a8',padding:8,borderRadius:4}}>
                      {pairWarnings.map((m,mi)=> <div key={mi} style={{color:'#92400e'}}>{m}</div>)}
                    </div>
                  ) : null}
                  {compositePairs && compositePairs.length ? compositePairs.map((p, idx)=> (
                    <div key={idx} style={{display:'flex',gap:8,alignItems:'center'}}>
                      <div style={{display:'flex',flexDirection:'column'}}>
                        <button title="Move up" disabled={idx===0} onClick={()=>{
                          if(idx===0) return
                          const next = compositePairs.slice()
                          const item = next.splice(idx,1)[0]
                          next.splice(idx-1,0,item)
                          setCompositePairs(next)
                          const lefts = next.map(x=>x.left).filter(Boolean)
                          const rights = next.map(x=>x.right).filter(Boolean)
                          setJoinLeftOnArr(lefts); setJoinRightOnArr(rights)
                          setJoinLeftOn(lefts.join(',')); setJoinRightOn(rights.join(','))
                        }}>▲</button>
                        <button title="Move down" disabled={idx===compositePairs.length-1} onClick={()=>{
                          if(idx===compositePairs.length-1) return
                          const next = compositePairs.slice()
                          const item = next.splice(idx,1)[0]
                          next.splice(idx+1,0,item)
                          setCompositePairs(next)
                          const lefts = next.map(x=>x.left).filter(Boolean)
                          const rights = next.map(x=>x.right).filter(Boolean)
                          setJoinLeftOnArr(lefts); setJoinRightOnArr(rights)
                          setJoinLeftOn(lefts.join(',')); setJoinRightOn(rights.join(','))
                        }}>▼</button>
                      </div>
                      <select value={p.left} onChange={(e)=>{
                        const next = compositePairs.slice(); next[idx] = { ...next[idx], left: e.target.value }
                        setCompositePairs(next)
                        // propagate to arrays
                        const lefts = next.map(x=>x.left).filter(Boolean)
                        const rights = next.map(x=>x.right).filter(Boolean)
                        setJoinLeftOnArr(lefts); setJoinRightOnArr(rights)
                        setJoinLeftOn(lefts.join(',')); setJoinRightOn(rights.join(','))
                      }}>
                        <option value="">-- select left --</option>
                        {(joinLeftColsOptions||[]).map(c=> <option key={c} value={c}>{c}</option>)}
                      </select>
                      <div style={{flex:'0 0 24px',textAlign:'center'}}>→</div>
                      <select value={p.right} onChange={(e)=>{
                        const next = compositePairs.slice(); next[idx] = { ...next[idx], right: e.target.value }
                        setCompositePairs(next)
                        const lefts = next.map(x=>x.left).filter(Boolean)
                        const rights = next.map(x=>x.right).filter(Boolean)
                        setJoinLeftOnArr(lefts); setJoinRightOnArr(rights)
                        setJoinLeftOn(lefts.join(',')); setJoinRightOn(rights.join(','))
                      }}>
                        <option value="">-- select right --</option>
                        {(joinRightColsOptions||[]).map(c=> <option key={c} value={c}>{c}</option>)}
                      </select>
                      <button onClick={()=>{
                        const next = compositePairs.slice(); next.splice(idx,1)
                        setCompositePairs(next)
                        const lefts = next.map(x=>x.left).filter(Boolean)
                        const rights = next.map(x=>x.right).filter(Boolean)
                        setJoinLeftOnArr(lefts); setJoinRightOnArr(rights)
                        setJoinLeftOn(lefts.join(',')); setJoinRightOn(rights.join(','))
                      }}>Remove</button>
                    </div>
                  )) : <div className="empty-state">No key pairs yet — select keys above or add pairs.</div>}
                  <div>
                    <button onClick={()=>{
                      const next = (compositePairs || []).concat([{ left: '', right: '' }])
                      setCompositePairs(next)
                    }}>Add pair</button>
                  </div>
                </div>
              </div>
              <div>
                <label>Join type</label>
                <select value={joinType} onChange={(e)=>setJoinType(e.target.value)}>
                  <option value="inner">Inner</option>
                  <option value="left">Left</option>
                  <option value="right">Right</option>
                  <option value="outer">Full outer</option>
                  <option value="anti">Anti</option>
                </select>
              </div>
              <div>
                <label>Sample rows</label>
                <input type="number" value={joinSampleSize} onChange={(e)=>setJoinSampleSize(Number(e.target.value))} />
              </div>
            </div>
            <div className="button-row" style={{marginTop:8}}>
              <button className="primary" onClick={doJoinPreview} disabled={joinPreviewLoading}> {joinPreviewLoading ? 'Previewing…' : 'Preview Join'}</button>
              <button onClick={doJoinSuggestions}>Suggest keys</button>
            </div>
            <div style={{display:'grid',gridTemplateColumns:'1fr 1fr',gap:8,marginTop:10}}>
              <div>
                <label>Suffix (left)</label>
                <input value={suffixLeft} onChange={(e)=>setSuffixLeft(e.target.value)} />
              </div>
              <div>
                <label>Suffix (right)</label>
                <input value={suffixRight} onChange={(e)=>setSuffixRight(e.target.value)} />
              </div>
              <div>
                <label>Conflict preference</label>
                <select value={preferResolve} onChange={(e)=>setPreferResolve(e.target.value)}>
                  <option value="left">Prefer left</option>
                  <option value="right">Prefer right (overwrite)</option>
                </select>
              </div>
              <div>
                <label>Rename mappings (one per line: side:left|right from-&gt;to)</label>
                <textarea value={mappingText} onChange={(e)=>setMappingText(e.target.value)} rows={3} placeholder="left:old_col-&gt;new_col" />
              </div>
            </div>
            {joinPreviewResult ? (
              <div style={{marginTop:12}}>
                <div style={{display:'flex',gap:12}}>
                  <div><strong>Left:</strong> {joinPreviewResult.stats && joinPreviewResult.stats.left_count}</div>
                  <div><strong>Right:</strong> {joinPreviewResult.stats && joinPreviewResult.stats.right_count}</div>
                  <div><strong>Joined:</strong> {joinPreviewResult.stats && joinPreviewResult.stats.joined_count}</div>
                </div>
                <div style={{marginTop:8,display:'grid',gridTemplateColumns:'1fr 1fr',gap:8}}>
                  <div>
                    <label>Before (left sample)</label>
                    <JsonBlock value={joinLeftPreview} empty="No sample" />
                  </div>
                  <div>
                    <label>Before (right sample)</label>
                    <JsonBlock value={joinRightPreview} empty="No sample" />
                  </div>
                </div>
                <div style={{marginTop:8}}>
                  <label>Preview rows</label>
                  <JsonBlock value={joinPreviewResult.preview} empty="No preview rows" />
                </div>
                <div style={{marginTop:8,display:'grid',gridTemplateColumns:'1fr 1fr',gap:8}}>
                  <div>
                    <label>Unmatched (left)</label>
                    <JsonBlock value={joinPreviewResult.unmatched_left_sample} empty="None" />
                  </div>
                  <div>
                    <label>Unmatched (right)</label>
                    <JsonBlock value={joinPreviewResult.unmatched_right_sample} empty="None" />
                  </div>
                </div>
              </div>
            ) : null}

            <hr />
            <div style={{display:'flex',gap:8,alignItems:'center'}}>
              <label style={{marginRight:8}}>Export format</label>
              <select value={exportFormat} onChange={(e)=>setExportFormat(e.target.value)}>
                <option value="csv">CSV</option>
                <option value="xlsx">XLSX</option>
                <option value="pandas">Pandas (pkl)</option>
                <option value="sql">SQLite</option>
              </select>
              <input value={exportFilename} onChange={(e)=>setExportFilename(e.target.value)} placeholder="filename" style={{marginLeft:8}} />
              <button className="primary" onClick={doJoinExport} disabled={joinExporting}>{joinExporting ? 'Exporting…' : 'Export Join'}</button>
            </div>
            <EncryptedExportOptions enabled={joinEncrypted} setEnabled={setJoinEncrypted} password={joinPassword} setPassword={setJoinPassword} confirmation={joinPasswordConfirmation} setConfirmation={setJoinPasswordConfirmation} />
            {applyRes && applyRes.last_export ? (
              <div style={{marginTop:8}}>Unencrypted download: <DownloadLink request={authFetch} url={`${BACKEND}/download?path=${encodeURIComponent(applyRes.last_export)}`} label={applyRes.last_export} /></div>
            ) : null}
          </Card>
        </div>
      )
    }

    if (activeTab === "uploads") {
      return (
        <div className="tab-stack tab-panel">
          <Card eyebrow="Uploads" title="Saved uploads" subtitle="Uploaded files are persisted and reusable across app reloads.">
            <div style={{display:'flex',gap:8,marginBottom:8}}>
              <button onClick={fetchUploads}>Refresh uploads</button>
              <button onClick={fetchDuplicates}>Find duplicates</button>
            </div>
            {uploadsError && <div role="alert">{uploadsError}</div>}
            {uploadsLoading ? (
              <div style={{padding:12,display:'flex',alignItems:'center',gap:8}}>
                <div>⏳</div>
                <div>Loading uploads…</div>
              </div>
            ) : uploadsList && uploadsList.length ? (
              <div className="upload-history">
                {uploadsList.map((item) => (
                  <div key={item.path} className="upload-item-row">
                      <div style={{flex:'1 1 0'}}>
                      <div className="upload-item-name">{item.name}</div>
                      <small style={{display:'block',color:'var(--muted)'}}>{item.path}</small>
                      {(item.last_refreshed || item.inspected_at || item.uploadedAt || item.modified_at) && (
                        <small style={{display:'block',color:'var(--muted)',marginTop:4}}>
                          Last refreshed: {new Date(item.last_refreshed || item.inspected_at || item.uploadedAt || item.modified_at).toLocaleString()}
                        </small>
                      )}
                      {/* Extra info: row count, warnings, download links, related files */}
                      {(item.row_count || (item.warnings && item.warnings.length) || (item.related_files && item.related_files.length) || (item.metadata_paths && item.metadata_paths.length)) && (
                        <div style={{marginTop:8}}>
                          {item.row_count != null && <small style={{display:'inline-block',marginRight:12}}>Rows: <strong>{item.row_count}</strong></small>}
                          {item.warnings && item.warnings.length > 0 && <small style={{display:'inline-block',marginRight:12,color:'var(--muted)'}}>Warnings: {item.warnings.length}</small>}
                                      {item.path && (
                                        <small style={{display:'inline-block',marginRight:12}}>
                                          <DownloadLink request={authFetch} url={`${BACKEND}/download?path=${encodeURIComponent(item.path)}`} label={'Download CSV'} />
                                        </small>
                                      )}
                          {item.metadata_paths && item.metadata_paths.length > 0 && (
                            <small style={{display:'block',marginTop:6}}>
                              {item.metadata_paths.map((mp) => (
                                <span key={mp} style={{display:'inline-block',marginRight:8}}>
                                  <DownloadLink request={authFetch} url={`${BACKEND}/download?path=${encodeURIComponent(mp)}`} label={'Recipe JSON'} />
                                </span>
                              ))}
                            </small>
                          )}
                          {item.related_files && item.related_files.length > 0 && (
                            <small style={{display:'block',marginTop:6,color:'var(--muted)'}}>
                              Related: {item.related_files.map((rf, idx) => (
                                <span key={rf} style={{marginRight:8}}>
                                  <DownloadLink request={authFetch} url={`${BACKEND}/download?path=${encodeURIComponent(rf)}`} label={PathBasename(rf) || rf} />
                                </span>
                              ))}
                            </small>
                          )}
                        </div>
                      )}
                    </div>
                    <div style={{display:'flex',gap:8}}>
                      <button
                        onClick={() => openUploadItem(item)}
                        disabled={uploadsLoading || (inspectionLoading && inspectingPath === item.path)}
                      >
                        {inspectionLoading && inspectingPath === item.path ? 'Opening…' : 'Open'}
                      </button>
                      <button
                        onClick={() => { setLeftPath(item.path); setActiveTab('joins'); }}
                        title="Use this upload as Left for joins"
                      >
                        Use as left
                      </button>
                      <button
                        onClick={() => { setRightPath(item.path); setActiveTab('joins'); }}
                        title="Use this upload as Right for joins"
                      >
                        Use as right
                      </button>
                      <button
                        onClick={() => { setPath(item.path); doProfileForPath(item.path) }}
                        disabled={uploadsLoading}
                      >
                        Profile
                      </button>
                      <button
                        onClick={() => refreshInspection(item)}
                        disabled={uploadsLoading || (inspectionLoading && inspectingPath === item.path)}
                      >
                        {inspectionLoading && inspectingPath === item.path ? 'Refreshing…' : 'Refresh'}
                      </button>
                      <button
                        onClick={async ()=>{
                          try{
                            const res = await authFetch(`${BACKEND}/uploads/delete`, { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({path: item.path}) })
                            if(!res.ok){ const txt = await res.text(); addToast('Delete failed: '+txt,'error'); return }
                            setUploadsList((u)=> (u||[]).filter(x=> x.path !== item.path))
                            addToast('Deleted ' + item.name, 'success')
                          }catch(e){ addToast('Delete failed: '+(e.message||e),'error') }
                        }}
                      >
                        Delete
                      </button>
                      {item.explanations_history && item.explanations_history.length > 0 ? (
                        <button onClick={() => toggleUploadExplanations(item)} style={{marginLeft:8}}>
                          {uploadExplanationsOpen[item.path] ? 'Hide explanations' : `Explanations (${item.explanations_history.length})`}
                        </button>
                      ) : null}
                    </div>
                    <div style={{width:'100%'}}>
                      {uploadExplanationsOpen[item.path] && (
                        <div style={{marginTop:8,borderTop:'1px dashed rgba(255,255,255,0.04)',paddingTop:8}}>
                          {uploadExplanationsData[item.path] ? (
                            uploadExplanationsData[item.path].length === 0 ? (
                              <div className="empty-state">No approved-recipe explanations for this upload.</div>
                            ) : (
                              uploadExplanationsData[item.path].map((e, idx) => (
                                <div key={idx} style={{padding:'6px 0',borderBottom:'1px solid rgba(255,255,255,0.02)'}}>
                                  <div style={{display:'flex',justifyContent:'space-between',alignItems:'center'}}>
                                    <div><strong>{e.recipe_name || e.recipe_id}</strong> <small style={{color:'var(--muted)'}}>({e.recipe_id})</small></div>
                                    <div><small style={{color:'var(--muted)'}}>{new Date(e.timestamp).toLocaleString()}</small></div>
                                  </div>
                                  <div style={{marginTop:6}}>
                                    {e.explanations && e.explanations.length ? (
                                      <div style={{fontSize:'0.95rem',color:'var(--muted)'}}>{e.explanations[0].reason || JSON.stringify(e.explanations[0].step)}</div>
                                    ) : <div className="empty-state">No explanation details.</div>}
                                  </div>
                                </div>
                              ))
                            )
                          ) : (
                            <div style={{display:'flex',gap:8,alignItems:'center'}}><div>⏳</div><div>Loading explanations…</div></div>
                          )}
                        </div>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <div className="empty-state">No uploads yet. Use Upload CSV to add one.</div>
            )}
          </Card>
        </div>
      )
    }

    if (activeTab === "editor") {
      return (
        <div className="tab-stack tab-panel">
          <Card eyebrow="Moved" title="Recipe revision moved to Source" subtitle="Upload, instruct, edit recipe JSON, preview, and apply now live in the Source tab.">
            <div className="button-row">
              <button className="primary" onClick={() => setActiveTab("source")}>Open Source workflow</button>
            </div>
          </Card>
        </div>
      )
    }

    if (activeTab === "admin_metrics") {
      return (
        <div className="tab-stack tab-panel">
          <AdminMetricsView />
        </div>
      )
    }

    if (TEAM_ENABLED && activeTab === "team") {
      return (
        <div className="tab-stack tab-panel">
          <Card eyebrow="Team" title="Team collaboration" subtitle="Invite members and share files with your team">
            <div style={{display:'grid',gap:12}}>
              <div>
                <h4 style={{margin:0}}>{teamName || 'Your team'}</h4>
                <div style={{color:'var(--muted)'}}>Members</div>
                <div style={{marginTop:8}}>
                  {((teamMemberObjects && teamMemberObjects.length) || (teamMembers && teamMembers.length)) === 0 && <div className="empty-state">No team members yet.</div>}
                  {(teamMemberObjects && teamMemberObjects.length ? teamMemberObjects : (teamMembers || [])).map((m) => {
                    const email = m.email || m
                    const role = (m.role || (teamMemberObjects && m.role) || 'member')
                    return (
                      <div key={email} style={{display:'flex',justifyContent:'space-between',alignItems:'center',padding:'6px 0',borderBottom:'1px solid rgba(255,255,255,0.03)'}}>
                        <div>
                          <div>{m.username || email}</div>
                          <small style={{color:'var(--muted)'}}>Role: {role}</small>
                        </div>
                        <div style={{display:'flex',gap:8}}>
                          {accountUser && accountUser.team_name && role !== 'owner' && <>
                            <select value={role} onChange={(e) => changeMemberRole(email, e.target.value)}>
                              <option value="member">member</option>
                              <option value="admin">admin</option>
                              <option value="guest">guest</option>
                            </select>
                            <button onClick={() => removeTeamMember(email)}>Remove</button>
                            {accountUser.team_owner && accountUser.email !== email && (
                              <button onClick={() => transferOwnership(email)}>Transfer ownership</button>
                            )}
                          </>}
                        </div>
                      </div>
                    )
                  })}
                </div>
              </div>

              <div>
                <h5>Invite member</h5>
                <div style={{display:'flex',gap:8}}>
                  <input value={newMemberEmail} onChange={(e)=>setNewMemberEmail(e.target.value)} placeholder="email@example.com" />
                  <select value={newMemberRole} onChange={(e)=>setNewMemberRole(e.target.value)}>
                    <option value="member">member</option>
                    <option value="admin">admin</option>
                    <option value="guest">guest</option>
                  </select>
                  <button className="primary" onClick={inviteTeamMember}>Send invite</button>
                </div>
                {lastInviteToken ? (
                  <div style={{marginTop:8}}>
                    <small style={{color:'var(--muted)'}}>Invite token (share it with the invitee; it expires in 7 days):</small>
                    <input readOnly value={lastInviteToken} onFocus={(e)=>e.target.select()} />
                  </div>
                ) : null}
                <div style={{marginTop:12}}>
                  <h6>Accept invite (token)</h6>
                  <small style={{color:'var(--muted)'}}>Sign in first with the email address that was invited.</small>
                  <div style={{display:'flex',gap:8,marginTop:4}}>
                    <input value={inviteToken} onChange={(e)=>setInviteToken(e.target.value)} placeholder="invite token" />
                    <button onClick={acceptInvite}>Accept</button>
                  </div>
                </div>
              </div>

              <div>
                <h5>Pending invites</h5>
                <div style={{marginTop:8}}>
                  {(!pendingInvites || pendingInvites.length === 0) && <div className="empty-state">No pending invites.</div>}
                  {(pendingInvites || []).map((inv) => (
                    <div key={inv.id} style={{display:'flex',justifyContent:'space-between',alignItems:'center',padding:'6px 0',borderBottom:'1px solid rgba(255,255,255,0.03)'}}>
                      <div>
                        <div>{inv.email} {inv.inviter_username ? <small style={{color:'var(--muted)', marginLeft:8}}>invited by {inv.inviter_username}</small> : null}</div>
                        <small style={{color:'var(--muted)'}}>
                          Role: {inv.role || 'member'} • Created: {inv.created_at ? new Date(inv.created_at).toLocaleString() : ''}
                          {inv.token_payload && inv.token_payload.exp ? (
                            <span> • Expires: {new Date(inv.token_payload.exp * 1000).toLocaleString()}</span>
                          ) : null}
                        </small>
                      </div>
                      <div style={{display:'flex',gap:8}}>
                        {accountUser && accountUser.team_name && inv.can_manage && <button onClick={() => adminRevokeInvite(inv.id)}>Revoke</button>}
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              <div>
                <h5>Shared files</h5>
                <div style={{marginTop:8}}>
                  {sharedUploads.length === 0 && <div className="empty-state">No files shared with your team.</div>}
                  {sharedUploads.map((s) => (
                    <div key={s.path} style={{display:'flex',justifyContent:'space-between',alignItems:'center',padding:'6px 0',borderBottom:'1px solid rgba(255,255,255,0.03)'}}>
                      <div>
                        <div><strong>{s.name}</strong></div>
                        <small style={{color:'var(--muted)'}}>Shared by {s.shared_by || 'unknown'} • {s.shared_at ? new Date(s.shared_at).toLocaleString() : ''}</small>
                      </div>
                      <div style={{display:'flex',gap:8}}>
                        <button onClick={() => { if(window.confirm('Unshare this file?')) toggleShare({name: s.name}, false) }}>Unshare</button>
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              <div>
                <h5>All uploads</h5>
                <div style={{maxHeight:220, overflow:'auto', marginTop:8}}>
                  {(uploadsList || []).map((u) => {
                    const isShared = (sharedUploads || []).some(s => s.name === u.name)
                    return (
                      <div key={u.path} style={{display:'flex',justifyContent:'space-between',alignItems:'center',padding:'6px 0',borderBottom:'1px solid rgba(255,255,255,0.03)'}}>
                        <div style={{flex:'1 1 0'}}>
                          <div><strong>{u.name}</strong></div>
                          <small style={{color:'var(--muted)'}}>{u.path}</small>
                        </div>
                        <div style={{display:'flex',gap:8}}>
                          <button onClick={() => toggleShare(u, !isShared)}>{isShared ? 'Unshare' : 'Share'}</button>
                        </div>
                      </div>
                    )
                  })}
                </div>
              </div>
            </div>
          </Card>
        </div>
      )
    }

    if (activeTab === "settings") {
      return (
        <div className="tab-stack tab-panel">
          <Card eyebrow="Appearance" title="Theme" subtitle="Switch between dark and light modes.">
            <div className="theme-toggle-panel">
              <div>
                <strong>{theme === "light" ? "Light theme" : "Dark theme"}</strong>
              </div>
              <button
                className="theme-toggle"
                onClick={() => persistTheme(theme === "dark" ? "light" : "dark")}
                aria-pressed={theme === "light"}
              >
                {theme === "light" ? "Switch to dark" : "Switch to light"}
              </button>
            </div>
          </Card>
          <Card eyebrow="Account" title="Settings" subtitle="Manage your account and privacy preferences">
            <div style={{display:'grid',gridTemplateColumns:'1fr',gap:12}}>
              {!isDeletionTestEnabled && accountUser && (!isDesktop || Boolean(window.__FALCONBROOM_REMOTE_ACTIVE)) && <AccountVaultBackup request={authFetch} />}
              {isDesktop && !window.__FALCONBROOM_REMOTE_ACTIVE && <div>
                <h4>Desktop vault recovery</h4>
                <p>Save an encrypted recovery key outside FalconBroom app data. Use a long, randomly generated passphrase and keep it separately. The key file is not a backup of your data; back up the encrypted files too. Inspection records may also depend on this Windows profile.</p>
                <label>Recovery passphrase <input type="password" autoComplete="new-password" value={recoveryPassphrase} onChange={event => setRecoveryPassphrase(event.target.value)} /></label>
                <label>Repeat passphrase <input type="password" autoComplete="new-password" value={recoveryConfirmation} onChange={event => setRecoveryConfirmation(event.target.value)} /></label>
                <button disabled={recoveryBusy || recoveryPassphrase.length < 20 || recoveryPassphrase !== recoveryConfirmation} onClick={exportVaultRecovery}>Export encrypted recovery key</button>
                <p>Export a separate recovery key for each profile before deleting app data. Close older app versions and workers before switching profiles. Your account data remains separated within each profile.</p>
                {vaultProfiles && <div>
                  <label>Profile <select value={vaultProfile} onChange={event => setVaultProfile(event.target.value)}>
                    {vaultProfiles.profiles.map(profile => <option key={profile} value={profile}>{profile === 'legacy' ? 'Original profile' : `Fresh profile ${profile.slice(0, 8)}`}{profile === vaultProfiles.current ? ' (current)' : ''}</option>)}
                  </select></label>
                  <label>Type OPEN PROFILE to switch <input value={vaultProfileConfirmation} onChange={event => setVaultProfileConfirmation(event.target.value)} /></label>
                  <button disabled={recoveryBusy || vaultProfile === vaultProfiles.current || vaultProfileConfirmation !== 'OPEN PROFILE'} onClick={openVaultProfile}>Open selected profile</button>
                </div>}
                {recoveryStatus && <p role="status">{recoveryStatus}</p>}
              </div>}
              {isDesktop && <div>
                <h4>Optional remote services</h4>
                <p>These preferences apply to this desktop profile. Supabase sign-in still uses the internet. Cloud-synced folders, independently started workers, and other applications are not controlled here.</p>
                <p>HTTP lookup and audit export can be configured to contact arbitrary addresses, including services whose individual integration is disabled. Disable those options too if you do not want those requests.</p>
                <p>Disabling any service blocks the configured remote backend, because FalconBroom cannot enforce these choices on that server. A remote backend requires HTTPS. Remote server jobs already accepted may continue.</p>
                <p>Saving waits for active coordinated desktop requests and optional-service calls. If they do not finish in time, saving fails; retry after they finish.</p>
                {window.__FALCONBROOM_REMOTE_WARNING && <p role="status">{window.__FALCONBROOM_REMOTE_WARNING}</p>}
                {REMOTE_SERVICE_OPTIONS.map(([key, label, description]) => <label key={key} style={{display:'block',marginBottom:8}}>
                  <input type="checkbox" checked={Boolean(remoteServices?.[key])} disabled={!remoteServices || remoteServicesSaving}
                    onChange={event => { setRemoteServices(previous => ({...previous, [key]: event.target.checked})); setRemoteServicesSaved(false) }} />
                  {' '}<strong>{label}</strong> — {description}
                </label>)}
                <button disabled={!remoteServices || remoteServicesSaving} onClick={saveRemoteServices}>{remoteServicesSaving ? 'Waiting and saving…' : 'Save remote-service choices'}</button>
                {remoteServicesError && <p role="alert">{remoteServicesError} <button onClick={loadRemoteServices}>Retry loading</button></p>}
                {remoteServicesSaved && <p role="status">Saved. Restart FalconBroom to switch between local and remote backends. Disabled integrations are blocked in the local backend immediately.</p>}
              </div>}
              {isDesktop && !window.__FALCONBROOM_REMOTE_ACTIVE && <div>
                <h4>Protect existing consent records</h4>
                <p>Back up your workspace and close older app versions and workers first. This protects existing local consent receipts, not audit logs, exports, backups or other copies. If records conflict or cannot be read, protection stops and can be retried after review.</p>
                <label style={{display:'flex',flexDirection:'column',gap:6}}>
                  <span>After backing up, type exactly: PROTECT CONSENTS</span>
                  <input value={consentProtectionConfirmation} onChange={(e) => setConsentProtectionConfirmation(e.target.value)} />
                </label>
                <button disabled={consentProtectionConfirmation !== 'PROTECT CONSENTS'} onClick={protectConsents}>Protect existing consents</button>
              </div>}
              {isDesktop && !window.__FALCONBROOM_REMOTE_ACTIVE && <div>
                <h4>Protect existing consent job records</h4>
                <p>Back up your workspace and close older app versions and workers first. This protects existing consent job metadata, not audit logs, exports or backups. Conflicts and unreadable records require review.</p>
                <label style={{display:'flex',flexDirection:'column',gap:6}}>
                  <span>After backing up, type exactly: PROTECT CONSENT JOBS</span>
                  <input value={consentJobProtectionConfirmation} onChange={(e) => setConsentJobProtectionConfirmation(e.target.value)} />
                </label>
                <button disabled={consentJobProtectionConfirmation !== 'PROTECT CONSENT JOBS'} onClick={protectConsentJobs}>Protect existing consent jobs</button>
              </div>}
              {isDesktop && !window.__FALCONBROOM_REMOTE_ACTIVE && <div>
                <h4>Protect legacy audit files</h4>
                <p>Back up your workspace and close older app versions and workers first. This encrypts legacy audit files but does not verify their historical integrity or protect backups and exports. Conflicts and unreadable files require review.</p>
                <label style={{display:'flex',flexDirection:'column',gap:6}}>
                  <span>After backing up, type exactly: PROTECT AUDIT</span>
                  <input value={auditProtectionConfirmation} onChange={(e) => setAuditProtectionConfirmation(e.target.value)} />
                </label>
                <button disabled={auditProtectionConfirmation !== 'PROTECT AUDIT'} onClick={protectAudit}>Protect legacy audit files</button>
              </div>}
              <div>
                <h4>Privacy notice (draft)</h4>
                <button onClick={() => setShowPrivacyNotice(value => !value)}>{showPrivacyNotice ? 'Hide privacy notice' : 'Read privacy notice'}</button>
                {showPrivacyNotice && <pre style={{whiteSpace:'pre-wrap', overflowWrap:'anywhere', fontFamily:'inherit'}}>{privacyNotice}</pre>}
              </div>
              {isDeletionTestProject && <div>
                <h4>Test account deletion status</h4>
                <p>Test account deletion is not yet available. Unowned local files, exports, backups and other devices require separate review.</p>
                <button onClick={refreshTestDeletions}>Check test deletion status</button>
                {testDeletions.map((job, index) => <p key={job.job_id || index}>Job {job.job_id || 'not confirmed'}: local {job.local_status || 'unknown'}; cloud {job.status}.</p>)}
              </div>}
              <div>
                <h4>Clear local workspace</h4>
                <p>Some local data is protected, but other outputs and temporary files may contain plaintext. Use device encryption and avoid sensitive data.</p>
                <p>This permanently deletes FalconBroom uploads, outputs, recipes, inspections, history and snapshots on this device for every account, and abandoned protected workspaces. Active workspaces, older untracked temporary files, accounts, consent records, downloaded exports, backups and files elsewhere are not deleted.</p>
                <label style={{display:'flex',flexDirection:'column',gap:6}}>
                  <span>Type exactly: DELETE LOCAL WORKSPACE</span>
                  <input value={workspaceDeleteConfirmation} onChange={(e) => setWorkspaceDeleteConfirmation(e.target.value)} />
                </label>
                <button disabled={workspaceDeleteConfirmation !== 'DELETE LOCAL WORKSPACE'} onClick={clearDesktopWorkspace}>Delete local workspace</button>
              </div>
              {isDesktop && <div>
                <h4>Protect existing inspection records</h4>
                <p>With the local desktop backend, new inspections use Windows user-bound protection. Managed uploads, recipes, workflow schedules, history, snapshots and outputs from supported processing routes are encrypted. Processing can expose plaintext in memory or temporary files; older records, logs, backups and exports may remain plaintext. Existing shared workspace files are not automatically assigned to an account. These protections do not stop software running as your Windows user. Back up your workspace before upgrading or migrating older inspections; some protected data may require this Windows profile.</p>
                <label style={{display:'flex',flexDirection:'column',gap:6}}>
                  <span>After backing up, type exactly: PROTECT INSPECTIONS</span>
                  <input value={inspectionProtectionConfirmation} onChange={(e) => setInspectionProtectionConfirmation(e.target.value)} />
                </label>
                <button disabled={inspectionProtectionConfirmation !== 'PROTECT INSPECTIONS'} onClick={protectInspections}>Protect existing inspections</button>
              </div>}
              <div>
                <h4>Analytics preference</h4>
                {isDesktop ? <p>Analytics is disabled in this desktop release.</p> : <>
                <p>Optional Google Analytics loads only if configured and allowed. Changing this choice may reload the app; previously stored analytics cookies may remain.</p>
                <p>Current choice: {!consent ? 'Not set' : consent.analytics ? 'Allowed' : 'Not allowed'}</p>
                <div style={{display:'flex',gap:8,flexWrap:'wrap'}}>
                  <button disabled={savingConsent} onClick={() => updateAnalyticsConsent(true)}>Allow analytics</button>
                  <button disabled={savingConsent} onClick={() => updateAnalyticsConsent(false)}>Do not allow analytics</button>
                </div>
                </>}
              </div>
              <div>
                <h4>Account</h4>
                {!accountUser ? (
                  <div style={{display:'grid',gridTemplateColumns:'1fr 1fr',gap:12}}>
                    <div>
                      <h5>Create account</h5>
                      <label style={{display:'flex',flexDirection:'column',gap:6}}>
                        <span style={{fontSize:12,color:'var(--muted)'}}>Username</span>
                        <input value={signupUsername} onChange={(e)=>setSignupUsername(e.target.value)} placeholder="username" />
                      </label>
                      <label style={{display:'flex',flexDirection:'column',gap:6,marginTop:8}}>
                        <span style={{fontSize:12,color:'var(--muted)'}}>Email</span>
                        <input type="email" value={signupEmail} onChange={(e)=>setSignupEmail(e.target.value)} placeholder="you@example.com" />
                      </label>
                      <label style={{display:'flex',flexDirection:'column',gap:6,marginTop:8}}>
                        <span style={{fontSize:12,color:'var(--muted)'}}>Password (min 8 characters)</span>
                        <input type="password" value={signupPassword} onChange={(e)=>setSignupPassword(e.target.value)} placeholder="choose a password" />
                      </label>
                      <div style={{marginTop:10}}>
                        <button className="primary" onClick={doSignup}>Create account</button>
                      </div>
                    </div>
                    <div>
                      <h5>Sign in</h5>
                      <label style={{display:'flex',flexDirection:'column',gap:6}}>
                        <span style={{fontSize:12,color:'var(--muted)'}}>Email</span>
                        <input value={loginIdentity} onChange={(e)=>setLoginIdentity(e.target.value)} placeholder="you@example.com" />
                      </label>
                      <label style={{display:'flex',flexDirection:'column',gap:6,marginTop:8}}>
                        <span style={{fontSize:12,color:'var(--muted)'}}>Password</span>
                        <input type="password" value={loginPassword} onChange={(e)=>setLoginPassword(e.target.value)} onKeyDown={(e)=>{ if (e.key === 'Enter') doLogin() }} placeholder="password" />
                      </label>
                      <div style={{marginTop:10,display:'flex',gap:8,flexWrap:'wrap'}}>
                        <button className="primary" onClick={doLogin}>Sign in</button>
                        <button onClick={doPasswordReset}>Forgot password?</button>
                        <button onClick={doResendVerification}>Resend verification email</button>
                      </div>
                    </div>
                  </div>
                ) : (
                  <div>
                    <div style={{display:'flex',justifyContent:'space-between',alignItems:'center'}}>
                      <div>
                        <strong>{accountUser.username}</strong>
                        <div style={{color:'var(--muted)'}}>{accountUser.email || ''}</div>
                        <div style={{color:'var(--muted)'}}>Member since {accountUser.created_at ? new Date(accountUser.created_at).toLocaleDateString() : 'n/a'}</div>
                      </div>
                    </div>
                    {recoveryMode ? (
                      <div style={{marginTop:12}}>
                        <h5>Set a new password</h5>
                        <div style={{display:'flex',gap:8}}>
                          <input type="password" value={recoveryPassword} onChange={(e)=>setRecoveryPassword(e.target.value)} placeholder="new password (min 8 characters)" />
                          <button className="primary" onClick={doSetNewPassword}>Update password</button>
                        </div>
                      </div>
                    ) : null}
                    <div style={{marginTop:12}}>
                      <div style={{marginTop:8}}>
                        <button className="primary" onClick={doLogout}>Logout</button>
                        <button style={{marginLeft:8}} onClick={doAccountExport}>Export data</button>
                        <div style={{display:'inline-block',marginLeft:12}}>
                          <button onClick={doOptOut} title="Opt out of sale/targeted sharing">Opt-out of sale/targeting</button>
                          <button style={{marginLeft:8}} onClick={doOptIn} title="Revoke opt-out and opt back in">Revoke opt-out</button>
                        </div>
                      </div>
                      <div style={{marginTop:12,borderTop:'1px dashed rgba(255,255,255,0.04)',paddingTop:12}}>
                        <h5 style={{margin:0}}>Danger zone</h5>
                        {!isDeletionTestEnabled && (isDesktop || (accountUser?.auth_provider === 'supabase' && !isAccountDeletionUiEnabled)) && <p>Automated Supabase account and cloud-data deletion is paused because the coordinated service has not passed hosted production verification. No data will be removed by the in-app deletion flow. Contact the privacy address in the notice for manual review.</p>}
                        <div style={{marginTop:8}}>
                          <label style={{display:'flex',flexDirection:'column',gap:6}}>
                            <span style={{fontSize:12,color:'var(--muted)'}}>Confirm password</span>
                            <input type="password" value={deletePassword} onChange={(e)=>setDeletePassword(e.target.value)} />
                          </label>
                          <label style={{display:'flex',flexDirection:'column',gap:6,marginTop:8}}>
                            <span style={{fontSize:12,color:'var(--muted)'}}>Type exactly: DELETE MY ACCOUNT</span>
                            <input value={deleteConfirmTextLocal} onChange={(e)=>setDeleteConfirmTextLocal(e.target.value)} />
                          </label>
                          {!isDesktop && !isDeletionTestEnabled && accountUser?.auth_provider === 'supabase' && <div style={{marginTop:8}}>
                            <button type="button" onClick={async () => {
                              try {
                                const supabase = (await import('./supabaseClient')).default
                                const factors = await listDeletionMfaFactors(supabase.auth)
                                const available = [...factors.totp, ...factors.webauthn]
                                setDeleteMfaFactors(available)
                                setDeleteMfaUnsupported(factors.unsupported)
                                setDeleteMfaFactorsLoaded(true)
                                if (available.length === 1) {
                                  setDeleteMfaFactorId(available[0].id)
                                  setDeleteMfaFactorType(available[0].type)
                                } else if (!available.some(factor => factor.id === deleteMfaFactorId)) {
                                  setDeleteMfaFactorId('')
                                  setDeleteMfaFactorType('')
                                }
                              } catch (error) {
                                addToast(error.message, 'error')
                              }
                            }}>Load MFA options</button>
                            <label style={{display:'flex',flexDirection:'column',gap:6,marginTop:8}}>
                              <span style={{fontSize:12,color:'var(--muted)'}}>Security-key name</span>
                              <input value={deleteWebAuthnName} maxLength={100}
                                onChange={event => setDeleteWebAuthnName(event.target.value)} />
                            </label>
                            <button type="button" onClick={async () => {
                              try {
                                const supabase = (await import('./supabaseClient')).default
                                const session = await registerDeletionWebAuthnFactor(
                                  supabase.auth, deleteWebAuthnName, deletionWebAuthnConfig(),
                                )
                                await saveToken(session.access_token)
                                if (session.refresh_token) await tokenStore.setRefresh(session.refresh_token)
                                const factors = await listDeletionMfaFactors(supabase.auth)
                                const available = [...factors.totp, ...factors.webauthn]
                                setDeleteMfaFactors(available)
                                setDeleteMfaUnsupported(factors.unsupported)
                                setDeleteMfaFactorsLoaded(true)
                                const registered = factors.webauthn.find(item => item.label === deleteWebAuthnName.trim())
                                if (registered) {
                                  setDeleteMfaFactorId(registered.id)
                                  setDeleteMfaFactorType(registered.type)
                                }
                                addToast('WebAuthn security key registered for account step-up.', 'success')
                              } catch (error) {
                                addToast(error.message, 'error')
                              }
                            }}>Register WebAuthn security key/passkey</button>
                            {deleteMfaFactorsLoaded && deleteMfaFactors.length > 0 && <>
                              <label style={{display:'flex',flexDirection:'column',gap:6,marginTop:8}}>
                                <span style={{fontSize:12,color:'var(--muted)'}}>Verified MFA factor</span>
                                <select value={deleteMfaFactorId} onChange={event => {
                                  const factor = deleteMfaFactors.find(item => item.id === event.target.value)
                                  setDeleteMfaFactorId(event.target.value)
                                  setDeleteMfaFactorType(factor?.type || '')
                                }}>
                                  <option value="">Choose an MFA factor</option>
                                  {deleteMfaFactors.map(factor => <option key={factor.id} value={factor.id}>
                                    {factor.type === 'webauthn' ? 'WebAuthn: ' : 'TOTP: '}{factor.label}
                                  </option>)}
                                </select>
                              </label>
                              {deleteMfaFactorType === 'totp' && <label style={{display:'flex',flexDirection:'column',gap:6,marginTop:8}}>
                                <span style={{fontSize:12,color:'var(--muted)'}}>Six-digit authenticator code</span>
                                <input
                                  type="text"
                                  inputMode="numeric"
                                  autoComplete="one-time-code"
                                  maxLength={6}
                                  value={deleteMfaCode}
                                  onChange={event => setDeleteMfaCode(event.target.value.replace(/\D/g, '').slice(0, 6))}
                                />
                              </label>}
                            </>}
                            {deleteMfaFactorsLoaded && deleteMfaUnsupported && <p>Automated deletion requires a verified TOTP or WebAuthn factor. Other MFA methods require support review.</p>}
                            <p>WebAuthn MFA is experimental in the installed Supabase Auth SDK and must be enabled and tested in your Supabase project. It uses the browser’s built-in authenticator; no separate provider account is used.</p>
                          </div>}
                          <div style={{marginTop:8}}>
                            <button onClick={doAccountDelete} disabled={!isDeletionTestEnabled && (isDesktop || (accountUser?.auth_provider === 'supabase' && !isAccountDeletionUiEnabled))} style={{background:'#a33',color:'#fff'}}>Delete account</button>
                            <div style={{marginTop:12}}>
                              <h6 style={{margin: '6px 0'}}>Data Subject Access Request (DSAR)</h6>
                              <label style={{display:'inline-flex',alignItems:'center',gap:8}}>
                                <select value={dsarAction} onChange={(e)=>setDsarAction(e.target.value)}>
                                  <option value="export">Export my data</option>
                                  <option value="delete">Delete my data</option>
                                </select>
                              </label>
                              {dsarAction === 'delete' && (
                                <label style={{display:'flex',flexDirection:'column',gap:6,marginTop:8}}>
                                  <span style={{fontSize:12,color:'var(--muted)'}}>Confirm password (optional — will trigger email verification if omitted)</span>
                                  <input type="password" value={dsarPassword} onChange={(e)=>setDsarPassword(e.target.value)} />
                                </label>
                              )}
                              <div style={{marginTop:8}}>
                                <button onClick={()=>doDsarRequest(dsarAction)}>Request DSAR</button>
                              </div>
                              <div style={{marginTop:8}}>
                                <label style={{display:'flex',flexDirection:'column',gap:6}}>
                                  <span style={{fontSize:12,color:'var(--muted)'}}>Verification token (from email)</span>
                                  <input value={dsarToken} onChange={(e)=>setDsarToken(e.target.value)} placeholder="paste token here" />
                                </label>
                                <div style={{marginTop:6}}>
                                  <button onClick={doDsarVerify}>Verify token</button>
                                  <button style={{marginLeft:8}} onClick={loadDsarPropagation}>Refresh propagation status</button>
                                </div>
                              </div>
                              <div style={{marginTop:8}}>
                                <strong>Propagation status</strong>
                                <div style={{maxHeight:160,overflow:'auto',marginTop:6}}>
                                  <div style={{fontSize:12,color:'var(--muted)'}}>Pending:</div>
                                  {dsarStatus.pending && dsarStatus.pending.length>0 ? dsarStatus.pending.map(p=> (
                                    <div key={p.file} style={{fontSize:12}}>{p.file}</div>
                                  )) : <div style={{fontSize:12,color:'var(--muted)'}}>None</div>}
                                  <div style={{height:6}} />
                                  <div style={{fontSize:12,color:'var(--muted)'}}>Processed:</div>
                                  {dsarStatus.processed && dsarStatus.processed.length>0 ? dsarStatus.processed.map(p=> (
                                    <div key={p.file} style={{fontSize:12}}>{p.file}</div>
                                  )) : <div style={{fontSize:12,color:'var(--muted)'}}>None</div>}
                                </div>
                              </div>
                              {accountUser && (accountUser.role === 'admin' || accountUser.is_admin) && (
                                <div style={{marginTop:12,borderTop:'1px dashed rgba(255,255,255,0.04)',paddingTop:12}}>
                                  <h5>Admin: Manage users</h5>
                                  <div style={{display:'flex',gap:8,alignItems:'center',marginTop:8}}>
                                    <input placeholder="Search users (id, username, email)" value={adminQuery} onChange={(e)=>setAdminQuery(e.target.value)} />
                                    <button onClick={async ()=>{ await loadAdminUsers(adminQuery) }}>Search</button>
                                    <button onClick={async ()=>{ setAdminQuery(''); await loadAdminUsers('') }} style={{marginLeft:8}}>Refresh</button>
                                  </div>
                                  <div style={{marginTop:8,display:'flex',gap:12}}>
                                    <div style={{flex:1,maxHeight:200,overflow:'auto',border:'1px solid rgba(255,255,255,0.03)',padding:8}}>
                                      {adminLoadingUsers ? <div>Loading...</div> : (
                                        adminUsers.length===0 ? <div className="empty-state">No users</div> : adminUsers.map(u => (
                                          <div key={u.id} style={{padding:'6px 0',borderBottom:'1px solid rgba(255,255,255,0.02)',display:'flex',justifyContent:'space-between',alignItems:'center'}}>
                                            <div>
                                              <div><strong>{u.username}</strong> <small style={{color:'var(--muted)'}}>{u.id}</small></div>
                                              <div style={{color:'var(--muted)'}}>{u.email || ''} • {u.role || 'member'}</div>
                                            </div>
                                            <div style={{display:'flex',gap:8}}>
                                              <button onClick={()=>{ setAdminUserIdInput(u.id); setAdminRoleInput(u.role || 'member') }}>Select</button>
                                            </div>
                                          </div>
                                        ))
                                      )}
                                    </div>
                                    <div style={{width:320}}>
                                      <div style={{display:'flex',gap:8,alignItems:'center'}}>
                                        <div style={{position:'relative',flex:1}}>
                                          <input
                                            placeholder="search or paste user id (e.g. user_abc123)"
                                            value={adminUserIdInput}
                                            onChange={(e)=>{ setAdminUserIdInput(e.target.value); setAdminDropdownOpen(true); setAdminDropdownIndex(-1) }}
                                            onFocus={()=>{ setAdminDropdownOpen(true); setAdminDropdownIndex(-1) }}
                                            onKeyDown={(e)=>{
                                              const suggestions = adminUsers.filter(u => {
                                                const q = (adminUserIdInput||'').toLowerCase()
                                                return (u.username||'').toLowerCase().includes(q) || (u.email||'').toLowerCase().includes(q) || (u.id||'').toLowerCase().includes(q)
                                              }).slice(0,20)
                                              if(e.key === 'ArrowDown'){
                                                e.preventDefault(); setAdminDropdownIndex(i => Math.min(i+1, suggestions.length-1))
                                              }else if(e.key === 'ArrowUp'){
                                                e.preventDefault(); setAdminDropdownIndex(i => Math.max(i-1, 0))
                                              }else if(e.key === 'Enter'){
                                                if(adminDropdownIndex >= 0 && adminDropdownIndex < suggestions.length){
                                                  const u = suggestions[adminDropdownIndex]
                                                  setAdminUserIdInput(u.id); setAdminRoleInput(u.role || 'member'); setAdminDropdownOpen(false)
                                                  e.preventDefault()
                                                }
                                              }else if(e.key === 'Escape'){
                                                setAdminDropdownOpen(false)
                                              }
                                            }}
                                            style={{width:'100%'}}
                                          />
                                          {adminDropdownOpen && adminUsers && adminUsers.length>0 && (
                                            <div style={{position:'absolute',left:0,right:0,top:'42px',zIndex:40,maxHeight:220,overflow:'auto',background:'#111',border:'1px solid rgba(255,255,255,0.04)',borderRadius:6,padding:6}}>
                                              {adminUsers.filter(u => {
                                                const q = (adminUserIdInput||'').toLowerCase()
                                                return !q || (u.username||'').toLowerCase().includes(q) || (u.email||'').toLowerCase().includes(q) || (u.id||'').toLowerCase().includes(q)
                                              }).slice(0,20).map((u, idx) => (
                                                <div key={u.id} onMouseDown={(ev)=>{ ev.preventDefault(); setAdminUserIdInput(u.id); setAdminRoleInput(u.role || 'member'); setAdminDropdownOpen(false) }}
                                                  style={{padding:6,borderRadius:4,background: idx === adminDropdownIndex ? 'rgba(255,255,255,0.04)' : 'transparent',cursor:'pointer'}}>
                                                  <div style={{fontSize:13}}><strong>{u.username}</strong> <small style={{color:'var(--muted)'}}>{u.id}</small></div>
                                                  <div style={{fontSize:12,color:'var(--muted)'}}>{u.email || ''} • {u.role || 'member'}</div>
                                                </div>
                                              ))}
                                            </div>
                                          )}
                                        </div>
                                      </div>
                                      <div style={{marginTop:8,display:'flex',gap:8,alignItems:'center'}}>
                                        <select value={adminRoleInput} onChange={(e)=>setAdminRoleInput(e.target.value)}>
                                          <option value="member">Member</option>
                                          <option value="admin">Admin</option>
                                        </select>
                                        <button className="primary" onClick={async ()=>{
                                          try{
                                            setAdminActionLoading(true); setAdminActionMsg('')
                                            if(!adminUserIdInput) { setAdminActionMsg('Enter user id'); setAdminActionLoading(false); return }
                                            const res = await authFetch(`${BACKEND}/admin/users/${encodeURIComponent(adminUserIdInput)}/role`, { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({ role: adminRoleInput }) })
                                            if(!res.ok){ const t = await res.text(); setAdminActionMsg('Error: '+t); setAdminActionLoading(false); return }
                                            const j = await res.json()
                                            setAdminActionMsg('Updated '+(j.user?.id || adminUserIdInput))
                                            // refresh list to reflect change
                                            await loadAdminUsers(adminQuery)
                                          }catch(e){ setAdminActionMsg('Error: '+e.message) }finally{ setAdminActionLoading(false) }
                                        }}>{adminActionLoading ? 'Working...' : 'Set role'}</button>
                                      </div>
                                      {adminActionMsg && <div style={{marginTop:8,color:'var(--muted)'}}>{adminActionMsg}</div>}
                                    </div>
                                  </div>
                                </div>
                              )}
                            </div>
                          </div>
                        </div>
                      </div>
                    </div>
                  </div>
                )}

                {accountUser && (accountUser.role === 'admin' || accountUser.is_admin) && (
                  <div style={{marginTop:12}}>
                    <button onClick={() => setShowPrivacyAdmin(s => !s)}>{showPrivacyAdmin ? 'Hide' : 'Manage'} privacy inventory & DPIAs</button>
                  </div>
                )}
                {showPrivacyAdmin && (accountUser && (accountUser.role === 'admin' || accountUser.is_admin)) && <PrivacyAdmin addToast={addToast} authFetch={authFetch} />}

                {accountUser && (accountUser.role === 'admin' || accountUser.is_admin) && (
                  <div style={{marginTop:18}}>
                    <h5>Audit Admin</h5>
                    <div style={{display:'flex',gap:8,alignItems:'center'}}>
                      <button onClick={async ()=>{ setShowAdminAudit(s=>!s); if(!showAdminAudit) { await loadAdminExports(); await loadAdminLogs(); await loadAdminQueue(); } }}>{showAdminAudit ? 'Hide' : 'Show'} audit admin</button>
                      <button onClick={async ()=>{ await loadAdminExports(); await loadAdminLogs(); }}>Refresh</button>
                    </div>
                    {showAdminAudit && (
                      <div style={{marginTop:8,border:'1px solid rgba(255,255,255,0.04)',padding:8}}>
                        <div style={{display:'flex',gap:12}}>
                          <div style={{flex:1}}>
                            <strong>Exports</strong>
                            <div style={{maxHeight:160,overflow:'auto',marginTop:6}}>
                              {adminExports.length===0 ? <div className="empty-state">No exports</div> : adminExports.map(e=> (
                                <div key={e.path} style={{display:'flex',justifyContent:'space-between',alignItems:'center',padding:'4px 0'}}>
                                  <div style={{fontSize:12}}>{e.name}</div>
                                  <div><DownloadLink request={authFetch} url={`${BACKEND}/admin/audit/download?path=${encodeURIComponent(e.path)}`} label="Download" onError={error => addToast('Download failed: ' + error.message, 'error')} /></div>
                                </div>
                              ))}
                            </div>
                          </div>
                          <div style={{flex:1}}>
                            <strong>Logs</strong>
                            <div style={{maxHeight:160,overflow:'auto',marginTop:6}}>
                              {adminLogs.length===0 ? <div className="empty-state">No logs</div> : adminLogs.map(l=> (
                                <div key={l.path} style={{display:'flex',justifyContent:'space-between',alignItems:'center',padding:'4px 0'}}>
                                  <div style={{fontSize:12}} onClick={()=>setSelectedLog(l.path)}>{l.dir}/{l.name}</div>
                                  <div style={{display:'flex',gap:6}}>
                                    <button onClick={()=>{ setSelectedLog(l.path); verifyChain(l.path); }}>Verify</button>
                                    <DownloadLink request={authFetch} url={`${BACKEND}/admin/audit/download?path=${encodeURIComponent(l.path)}`} label="Download" onError={error => addToast('Download failed: ' + error.message, 'error')} />
                                  </div>
                                </div>
                              ))}
                            </div>
                          </div>
                          <div style={{flex:1}}>
                            <strong>Retry Queue</strong>
                            <div style={{marginTop:6,display:'flex',gap:8,alignItems:'center'}}>
                              <input placeholder="filter by name, path or metadata" style={{flex:1}} value={queueFilterText} onChange={(e)=>{ setQueueFilterText(e.target.value); setQueuePage(1) }} />
                              <select value={queueServiceFilter} onChange={(e)=>{ setQueueServiceFilter(e.target.value); setQueuePage(1) }}>
                                <option value="all">All</option>
                                <option value="audit">Audit exports</option>
                                <option value="prop">Propagation</option>
                              </select>
                              <select value={queuePageSize} onChange={(e)=>{ setQueuePageSize(parseInt(e.target.value||8)); setQueuePage(1) }}>
                                <option value={5}>5</option>
                                <option value={8}>8</option>
                                <option value={15}>15</option>
                                <option value={50}>50</option>
                              </select>
                            </div>
                            <div style={{maxHeight:160,overflow:'auto',marginTop:6}}>
                              {(!queueDerived || queueDerived.total===0) ? <div className="empty-state">No queued items</div> : (
                                <div>
                                  {queueDerived.items.map(q=> (
                                    <div key={q.path} style={{display:'flex',justifyContent:'space-between',alignItems:'center',padding:'4px 0'}}>
                                      <div style={{fontSize:12,cursor:'pointer'}} onClick={()=>setSelectedQueueItem(q)}>
                                        {q.name} <small style={{color:'var(--muted)'}}>({q._type})</small>
                                      </div>
                                      <div style={{display:'flex',gap:6}}>
                                        <button onClick={()=>runQueueItem(q.path)}>Run</button>
                                        <button onClick={()=>deleteQueueItem(q.path)}>Delete</button>
                                      </div>
                                    </div>
                                  ))}
                                </div>
                              )}
                            </div>
                            <div style={{display:'flex',justifyContent:'space-between',alignItems:'center',marginTop:8}}>
                              <div style={{fontSize:12,color:'var(--muted)'}}>Showing {(queueDerived?.filtered?.length||0)} items — page {queueDerived?.page||1} / {queueDerived?.pages||1}</div>
                              <div style={{display:'flex',gap:6,alignItems:'center'}}>
                                <button onClick={()=>{ setQueuePage(p=>Math.max(1,p-1)) }} disabled={(queueDerived?.page||1) <= 1}>Prev</button>
                                <button onClick={()=>{ setQueuePage(p=>Math.min((queueDerived?.pages||1),p+1)) }} disabled={(queueDerived?.page||1) >= (queueDerived?.pages||1)}>Next</button>
                              </div>
                            </div>
                            {selectedQueueItem && (
                              <div style={{marginTop:8,background:'rgba(0,0,0,0.04)',padding:8,maxHeight:220,overflow:'auto'}}>
                                <div style={{display:'flex',justifyContent:'space-between',alignItems:'center'}}>
                                  <strong style={{fontSize:13}}>{selectedQueueItem.name}</strong>
                                  <div style={{display:'flex',gap:6}}>
                                    <button onClick={()=>runQueueItem(selectedQueueItem.path)}>Run</button>
                                    <button onClick={()=>deleteQueueItem(selectedQueueItem.path)}>Delete</button>
                                    <button onClick={()=>setSelectedQueueItem(null)}>Close</button>
                                  </div>
                                </div>
                                <div style={{marginTop:8,fontSize:12}}>
                                  <pre style={{whiteSpace:'pre-wrap',fontSize:11}}>{JSON.stringify(selectedQueueItem.meta || selectedQueueItem, null, 2)}</pre>
                                </div>
                              </div>
                            )}
                          </div>
                        
                        
                        </div>
                        <div style={{marginTop:8}}>
                          <strong>Selected log:</strong> <span style={{fontSize:12}}>{selectedLog||'None'}</span>
                          {verifyResults && (
                            <div style={{marginTop:8,maxHeight:240,overflow:'auto',background:'rgba(0,0,0,0.04)',padding:8}}>
                              <pre style={{whiteSpace:'pre-wrap',fontSize:12}}>{JSON.stringify(verifyResults, null, 2)}</pre>
                            </div>
                          )}
                        </div>
                      </div>
                    )}
                  </div>
                )}

                {TEAM_ENABLED && <div style={{marginTop:18}}>
                  <h5>Team settings</h5>
                  <label style={{display:'flex',flexDirection:'column',gap:6}}>
                    <span style={{fontSize:12,color:'var(--muted)'}}>Team name</span>
                    <input value={teamName} onChange={(e)=>setTeamName(e.target.value)} placeholder="Your team" />
                  </label>
                  <div style={{marginTop:8}}>
                    <div style={{display:'flex',gap:8}}>
                      <input value={newMemberEmail} onChange={(e)=>setNewMemberEmail(e.target.value)} placeholder="invite member email" />
                      <button onClick={()=>{ if(newMemberEmail && !teamMembers.includes(newMemberEmail)){ setTeamMembers([...teamMembers,newMemberEmail]); setNewMemberEmail('') } }}>Add</button>
                    </div>
                    <div style={{marginTop:8}}>
                      {teamMembers.length === 0 ? <div className="empty-state">No team members</div> : (
                        teamMembers.map((m)=> (
                          <div key={m} style={{display:'flex',justifyContent:'space-between',alignItems:'center',padding:'6px 0'}}>
                            <div>{m}</div>
                            <button onClick={()=>setTeamMembers(teamMembers.filter(x=>x!==m))}>Remove</button>
                          </div>
                        ))
                      )}
                    </div>
                    <div style={{marginTop:10}}>
                      <button className="primary" onClick={saveAccountUpdates}>Save team</button>
                    </div>
                  </div>
                </div>}
              </div>
              <div>
                <div style={{display:'flex',justifyContent:'space-between',alignItems:'center'}}>
                  <h4 style={{margin:0}}>Consent history</h4>
                  <div>
                    <button onClick={async () => { if (!showConsentHistory) await fetchConsentHistory(); setShowConsentHistory(s => !s); }}>{showConsentHistory ? 'Hide' : 'Show'}</button>
                  </div>
                </div>
                {showConsentHistory && (
                  <div style={{maxHeight:320,overflow:'auto',marginTop:8}}>
                    {!consentHistory ? (
                      <div className="empty-state">No consent history loaded. <button onClick={()=>fetchConsentHistory()}>Load</button></div>
                    ) : consentHistory.length === 0 ? (
                      <div className="empty-state">No consent records</div>
                    ) : (
                      consentHistory.map((c) => (
                        <div key={c.id} style={{borderBottom:'1px solid rgba(255,255,255,0.03)',padding:'8px 0'}}>
                          <div style={{display:'flex',justifyContent:'space-between'}}>
                            <div><strong>{c.id}</strong></div>
                            <div><small style={{color:'var(--muted)'}}>{new Date(c.timestamp).toLocaleString()}</small></div>
                          </div>
                          <div style={{marginTop:6}}><pre style={{fontFamily:'monospace',margin:0}}>{JSON.stringify(c.consents,null,2)}</pre></div>
                        </div>
                      ))
                    )}
                    {isDesktop && !window.__FALCONBROOM_REMOTE_ACTIVE && <div>
                      <EncryptedExportOptions enabled={consentExportEncrypted} setEnabled={setConsentExportEncrypted} password={consentExportPassword} setPassword={setConsentExportPassword} confirmation={consentExportConfirmation} setConfirmation={setConsentExportConfirmation} />
                      <button disabled={consentExportBusy || !userId} onClick={downloadConsentHistory}>{consentExportBusy ? 'Preparing…' : 'Download consent history'}</button>
                    </div>}
                  </div>
                )}
              </div>
            </div>
          </Card>

          <Card eyebrow="About" title="Data credits" subtitle="Reference data used by the cleaning suggestions.">
            <p style={{ margin: 0 }}>
              Place names used to recognise cities, regions and countries come from{' '}
              <a href="https://www.geonames.org" target="_blank" rel="noreferrer">GeoNames</a>, licensed under{' '}
              <a href="https://creativecommons.org/licenses/by/4.0/" target="_blank" rel="noreferrer">CC BY 4.0</a>.
              The data was reduced to a name list.
            </p>
          </Card>
        </div>
      )
    }

    return (
      <div className="tab-stack tab-panel">
        <div className="insight-grid">
          <Card eyebrow="Profile" title="Column profile" subtitle="A quick summary of each field in the source file.">
            <JsonBlock value={profile} empty="No profile yet." />
          </Card>

          <Card eyebrow="Suggestions" title="Deterministic cleaning hints" subtitle="Rule-based recommendations derived from the data profile.">
            <JsonBlock value={cleaningSuggestions} empty="No cleaning suggestions yet." />
          </Card>
        </div>

        <Card eyebrow="Workflow" title="Current tab and controls" subtitle={`You are viewing ${activeItem.label.toLowerCase()}.`}>
          <div className="button-row">
            <button className="primary" onClick={doCleaningSuggestions}>Refresh suggestions</button>
            <button onClick={() => setActiveTab("source")}>Go to source</button>
          </div>
        </Card>
      </div>
    )
  }

  // If not authenticated, render only the unauthenticated/login view so
  // users see the sign-in screen as the first thing (hide rails/main UI).
  if (!accountUser) {
    return (
      <div className={`auth-page ${themeClass}`} data-theme={theme}>
        {interruptedWorkflowSave && <p role="alert">An account change interrupted a workflow save. Recent changes may not have been saved.</p>}
        {isDeletionTestEnabled && browserDeletionPending && <div className="card">
          <p>Test account deletion recovery is pending. Workflow saves remain paused.</p>
          {browserRecoveryError && <p>Recovery check failed: {browserRecoveryError}</p>}
          <button onClick={refreshTestDeletions}>Retry deletion recovery</button>
        </div>}
        {unauthView}
      </div>
    )
  }

  if (isDeletionTestEnabled && (!workflowOwner || workflowOwner !== workflowAccount.current)) {
    return <div className={`auth-page ${themeClass}`} data-theme={theme}>
      Test account changed or could not be verified. Restart the app before continuing.
    </div>
  }

  if (accountWorkflowEnabled && (!workflowOwner || workflowOwner !== workflowAccount.current)) {
    return <div className={`auth-page ${themeClass}`} data-theme={theme}>
      {interruptedWorkflowSave && <p role="alert">An account change interrupted a workflow save. Recent changes may not have been saved.</p>}
      <p>{workflowStorageError || 'Loading encrypted account workflow data...'}</p>
      {workflowStorageError && <button onClick={() => setWorkflowLoadAttempt(n => n + 1)}>Retry</button>}
      <button onClick={doLogout}>Sign out</button>
    </div>
  }

  return (
    <div className={`app-shell ${themeClass}`} data-theme={theme}>
      {interruptedWorkflowSave && <div role="alert">An account change interrupted a workflow save. Recent changes may not have been saved.</div>}
      {accountWorkflowEnabled && workflowStorageError && <div role="alert">{workflowStorageError}</div>}
      <header className="app-header">
        <div className="logo-wrap">
          <img src={`${import.meta.env.BASE_URL}logo.svg`} alt="FalconBroom logo" className="app-logo" />
          <h1 className="app-title">FalconBroom</h1>
        </div>
      </header>
      {!isDesktop && !consent && (
        <div className="cmp-banner card" style={{display:'flex',justifyContent:'space-between',alignItems:'center',padding:12}}>
          <div>
            <strong>Privacy and analytics</strong>
            <div style={{color:'var(--muted)'}}>This browser stores session-related data and preferences. Files and workflow data you upload are sent to the FalconBroom account service for storage and processing. Optional Google Analytics loads only if configured and allowed. You can change your analytics choice in Settings.</div>
            <button onClick={() => { setActiveTab('settings'); setShowPrivacyNotice(true) }}>Read privacy notice (draft)</button>
          </div>
          <div style={{display:'flex',gap:8,flexWrap:'wrap'}}>
            <button disabled={savingConsent} onClick={() => updateAnalyticsConsent(true)}>Allow analytics</button>
            <button disabled={savingConsent} onClick={() => updateAnalyticsConsent(false)}>Do not allow analytics</button>
          </div>
        </div>
      )}
      
      {/* header styles moved to styles.css */}
      {/* If the user manually signed out previously, show a small welcome-back banner first after they log back in */}
      {showWelcomeBack && (
        <div style={{padding:12}}>
          <div className="card">
            <div className="card-header"><h2>Welcome back</h2><p>Thanks for signing in again.</p></div>
            <div style={{padding:12,display:'flex',justifyContent:'space-between',alignItems:'center'}}>
              <div style={{color:'var(--muted)'}}>Your account and uploads are ready.</div>
              <div style={{display:'flex',gap:8}}>
                <button onClick={()=>setShowWelcomeBack(false)}>Dismiss</button>
              </div>
            </div>
          </div>
        </div>
      )}
      {unauthView}
      {/* Toasts container */}
      <div className="toasts-root" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast toast-${t.tone || 'info'}`}>
            <div className="toast-left">
              <span className="toast-icon" aria-hidden>
                {t.tone === 'success' ? '✔' : t.tone === 'error' ? '✖' : t.tone === 'warn' ? '⚠' : 'ℹ'}
              </span>
            </div>
            <div className="toast-body">{t.message}</div>
            <button className="toast-close" aria-label="Dismiss" onClick={() => removeToast(t.id)}>✕</button>
            <div className="toast-progress" style={{animationDuration: `${t.ttl || 4200}ms`}} />
          </div>
        ))}

        <button className="toast-archive-toggle" onClick={() => setShowToastPanel((s) => !s)} aria-expanded={showToastPanel} title="Show notifications history">
          {showToastPanel ? 'Hide notifications' : 'Notifications'}
        </button>

        {showToastPanel && (
          <div className="toast-panel" role="dialog" aria-label="Notifications history">
            <div className="toast-panel-header">
              <strong>Notifications</strong>
              <div style={{display:'flex',gap:8,alignItems:'center'}}>
                <button className="toast-archive-clear" onClick={() => setToastArchive([])}>Clear</button>
                <button onClick={() => setShowToastPanel(false)}>Close</button>
              </div>
            </div>
            <div className="toast-panel-list">
              {toastArchive.length === 0 && <div className="empty-state" style={{padding:12}}>No notifications yet.</div>}
              {toastArchive.map((a) => (
                <div key={a.id} className="toast-archive-item">
                  <div className="toast-left">
                    <span className="toast-icon" aria-hidden>{a.tone === 'success' ? '✔' : a.tone === 'error' ? '✖' : a.tone === 'warn' ? '⚠' : 'ℹ'}</span>
                  </div>
                  <div className="toast-archive-body">
                    <div className="toast-archive-msg">{a.message}</div>
                    <div className="toast-archive-ts">{new Date(a.ts).toLocaleString()}</div>
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
        {showApproveConfirm && (
          <div className="modal-overlay" onClick={() => setShowApproveConfirm(false)}>
            <div className="modal-panel card" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="Approve recipe">
              <div style={{display:'flex',justifyContent:'space-between',alignItems:'center'}}>
                <div>
                  <h3>Confirm approve</h3>
                  <div style={{color:'var(--muted)'}}>Approving this recipe marks it as ready to run. This is required before executing runs.</div>
                </div>
                <div>
                  <button onClick={() => setShowApproveConfirm(false)}>Close</button>
                </div>
              </div>
              <div style={{marginTop:12}}>
                <p>Are you sure you want to approve recipe <strong>{recipeId || '(unsaved)'}</strong>?</p>
                <div style={{display:'flex',gap:8,marginTop:12}}>
                  <button className="primary" onClick={confirmApprove}>Approve</button>
                  <button className="close" onClick={() => setShowApproveConfirm(false)}>Cancel</button>
                </div>
              </div>
            </div>
          </div>
        )}
      </div>
      <div className="app-bg app-bg-a" />
      <div className="app-bg app-bg-b" />
      <div className="app-bg app-bg-c" />

      <aside className="side-rail card">
        <div className="brand-block">
          <div className="brand-row">
            <span className="eyebrow">FalconBroom</span>
            <button
              className="rail-collapse"
              onClick={() => persistRailCollapsed(!railCollapsed)}
              aria-label={railCollapsed ? "Expand navigation rail" : "Collapse navigation rail"}
              title={railCollapsed ? "Expand rail" : "Collapse rail"}
            >
              {railCollapsed ? "⟩" : "⟨"}
            </button>
          </div>
          <h1>{railCollapsed ? "WB" : "Workspace"}</h1>
          <p className={railCollapsed ? "rail-copy rail-copy-hidden" : "rail-copy"}>Data cleaning, join orchestration, and preview-first recipe authoring.</p>
        </div>

        <nav className="side-nav" aria-label="Primary">
          {NAV_SECTIONS.map((sectionName, index) => {
            const sectionItems = navItemsToRender.filter((item) => item.section === sectionName)
            return (
              <div key={sectionName} className="nav-group">
                <div className={`nav-section-label ${railCollapsed ? "nav-section-label-collapsed" : ""}`}>
                  {!railCollapsed && <span>{sectionName}</span>}
                  {railCollapsed && index !== 0 && <span className="nav-divider" />}
                </div>
                <div className="nav-group-items">
                  {sectionItems.map((item) => (
                    <button
                      key={item.id}
                      className={`nav-item ${activeTab === item.id ? "active" : ""} ${railCollapsed ? "nav-item-collapsed" : ""}`.trim()}
                      onClick={() => setActiveTab(item.id)}
                    >
                      <span className="nav-topline">
                        <span className="nav-icon" aria-hidden="true">{item.icon}</span>
                        <span className="nav-label">{item.label}</span>
                      </span>
                      {!railCollapsed && <small>{item.detail}</small>}
                    </button>
                  ))}
                </div>
              </div>
            )
          })}
        </nav>

      </aside>

      <main className="main-pane">
        {dueReminders > 0 && <div className="card" role="status">
          {dueReminders} workflow {dueReminders === 1 ? 'reminder is' : 'reminders are'} due.
          <button onClick={() => setActiveTab('reusable_workflows')}>Review reminders</button>
        </div>}
        {reminderError && <div className="card" role="alert">{reminderError}. Reminders may be unavailable.</div>}
        {automaticScheduleError && <div className="card" role="alert">{automaticScheduleError}. Automatic runs may be unavailable.</div>}
        {workflowNotificationError && <div className="card" role="alert">{workflowNotificationError}. Check Windows notification settings and review workflows in the app.</div>}
        {automaticScheduleNotice && <div className="card" role="status">{automaticScheduleNotice}
          <button onClick={() => setActiveTab('reusable_workflows')}>View automatic schedules</button>
          <button onClick={() => setAutomaticScheduleNotice('')}>Dismiss</button>
        </div>}
        <header className="top-bar card">
          <div>
            <span className="eyebrow">{activeItem.label}</span>
            <h2>{activeItem.detail}</h2>
          </div>
          <div className="top-bar-status">
            <span className="chip">Left rail navigation</span>
            <span className="chip">Tab: {activeItem.label}</span>
            {backgroundBusy && (
              <span className="chip" title="Background tasks running">Loading…</span>
            )}
            {refreshingAuth && (
              <span className="chip" title="Refreshing authentication">Refreshing auth…</span>
            )}
          </div>
        </header>

        {renderTab()}

        {showCustomRevisions && (
          <div className="modal-overlay" onClick={() => setShowCustomRevisions(false)}>
            <div className="modal-panel card" style={{position:'relative'}} onClick={(e) => e.stopPropagation()} role="dialog" aria-label="Custom revisions">
              <div style={{display:'flex',justifyContent:'space-between',alignItems:'center',gap:12}}>
                <div>
                  <h3>Custom revisions</h3>
                  <div style={{color:'var(--muted)',fontSize:'0.9rem'}}>Refine transformation steps and instruction.</div>
                </div>
                <div>
                  <span style={{display:'inline-flex',alignItems:'center',gap:8}}>
                    {recipeGenerating ? <span className="chip">Generating…</span> : <span className="chip">Auto-generate</span>}
                    <button onClick={() => setShowCustomRevisions(false)} aria-label="Close custom revisions">✕</button>
                  </span>
                </div>
              </div>

              <div style={{marginTop:12}}>
                <label>Plain-English instruction</label>
                {sourceSheets.length > 0 && <label>Worksheet preview
                  <select value={sourceSheetName} onChange={(event) => chooseSourceWorksheet(event.target.value)}>
                    <option value="">Select a worksheet</option>
                    {sourceSheets.map((sheet) => <option key={sheet} value={sheet}>{sheet}</option>)}
                  </select>
                </label>}
                {sourceSheets.length > 0 && !sourceInspection && <p>Select a worksheet to preview its rows and columns.</p>}
                {sourceInspection ? (
                  <div style={{marginTop:8, marginBottom:8}}>
                    <div style={{fontSize:'0.9rem',color:'var(--muted)',marginBottom:6}}>
                      Raw data preview {showFullPreview ? '(full)' : '(first rows)'}
                      <button style={{marginLeft:12}} onClick={() => setShowFullPreview((s)=>!s)}>{showFullPreview ? 'Collapse' : 'Show full'}</button>
                    </div>
                    <div className="table-wrap" style={{maxHeight: showFullPreview ? 560 : 180, overflow:'auto'}}>
                      <table className="source-table">
                        <thead>
                          <tr>
                            <th>#</th>
                            {(showFullPreview ? sourceInspection.columns : sourceInspection.columns.slice(0,8)).map((col) => (<th key={col}>{col}</th>))}
                          </tr>
                        </thead>
                        <tbody>
                          {(showFullPreview ? sourceInspection.rows : sourceInspection.rows.slice(0,5)).map((row, rowIndex) => (
                            <tr key={rowIndex}>
                              <td>{sourceInspection.offset + rowIndex + 1}</td>
                              {(showFullPreview ? sourceInspection.columns : sourceInspection.columns.slice(0,8)).map((col) => (<td key={col}>{String(row[col] ?? '')}</td>))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                    {/* Condensed diagnostics summary placed between raw preview and instruction */}
                    {diagnostics && Object.keys(diagnostics).length > 0 && (
                      <div className="diagnostics-panel" style={{marginTop:8}}>
                        <h4>Data diagnostics summary</h4>
                        <div className="column-meta-grid">
                              {Object.entries(diagnostics)
                                .filter(([col, info]) => (info.missing_count || info.mixed_type || info.constant))
                                .slice(0, 12)
                                .map(([col, info]) => {
                                  // compute simple type counts from the inspection sample when available
                                  const rows = (sourceInspection && Array.isArray(sourceInspection.rows)) ? sourceInspection.rows.slice(0, 500) : [];
                                  let numeric = 0, dateCnt = 0, empty = 0, text = 0, other = 0;
                                  for (let i = 0; i < rows.length; i++) {
                                    try {
                                      const v = rows[i][col];
                                      if (v === null || v === undefined || (typeof v === 'string' && v.trim() === '')) { empty++; continue; }
                                      const s = String(v).trim();
                                      // integer
                                      if (/^[+-]?\d+$/.test(s)) { numeric++; continue; }
                                      // float-ish
                                      if (/^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$/.test(s)) { numeric++; continue; }
                                      // ISO-ish date detection
                                      const dt = Date.parse(s);
                                      if (!isNaN(dt)) { dateCnt++; continue; }
                                      // otherwise treat as text
                                      text++;
                                    } catch (e) { other++; }
                                  }
                                  const totalSample = Math.max(1, numeric + dateCnt + empty + text + other);
                                  const pct = (n) => Math.round((n/totalSample)*100);
                                  return (
                                    <div key={col} className="column-meta-item">
                                      <strong>{col}</strong>
                                      <small>Missing: {info.missing_count ?? '—'}</small>
                                      <small>Unique: {info.unique_count ?? '—'}</small>
                                      {info.mixed_type ? <small style={{color:'#f59e0b'}}>Mixed types</small> : null}
                                      {info.constant ? <small style={{color:'#fb7185'}}>Constant</small> : null}
                                      <div style={{marginTop:6,fontSize:'0.85rem',color:'var(--muted)'}}>
                                        <div>Types (sample {totalSample}): {numeric} numeric ({pct(numeric)}%), {dateCnt} date ({pct(dateCnt)}%), {text} text ({pct(text)}%), {empty} empty ({pct(empty)}%)</div>
                                      </div>
                                    </div>
                                  )
                                })}
                            </div>
                      </div>
                    )}
                    {/* Plain-language suggestions rendered directly under diagnostics for quick use */}
                    {plainLanguageSuggestions && Array.isArray(plainLanguageSuggestions) && plainLanguageSuggestions.length > 0 && (
                      <div style={{marginTop:8}} className="pl-suggestions">
                        <SuggestionList
                          suggestions={plainLanguageSuggestions}
                          selectedSteps={selectedSuggestionSteps}
                          onUse={addSuggestionToRecipe}
                          onUndo={removeSuggestionFromRecipe}
                          onReview={reviewSuggestion}
                        />
                      </div>
                    )}
                  </div>
                ) : null}
                <textarea
                  ref={instructionRef}
                  value={instruction}
                  onChange={(e) => { setInstruction(e.target.value); setSelectedSuggestionSteps([]) }}
                  rows={3}
                  placeholder="e.g. fill missing age values, lowercase email, and remove duplicate customers"
                />
                
                <div style={{marginTop:8, display:'flex', gap:8, alignItems:'center', flexWrap:'wrap'}}>
                  <small style={{color:'var(--muted)'}}>Regression options:</small>
                  <label style={{fontSize:'0.85rem'}}>Model
                    <select value={regressionModel} onChange={(e)=>setRegressionModel(e.target.value)} style={{marginLeft:6}}>
                      <option value="linear">Linear</option>
                      <option value="ridge">Ridge</option>
                    </select>
                  </label>
                  <label style={{fontSize:'0.85rem'}}>Features
                    <input value={regressionFeatures} onChange={(e)=>setRegressionFeatures(e.target.value)} placeholder="HEIGHT, WEIGHT" style={{marginLeft:6}} />
                  </label>
                  <label style={{fontSize:'0.85rem'}}>Group by
                    <input value={regressionGroupBy} onChange={(e)=>setRegressionGroupBy(e.target.value)} placeholder="city" style={{marginLeft:6}} />
                  </label>
                  <label style={{fontSize:'0.85rem'}}>Treat as missing
                    <input value={treatAsMissing} onChange={(e)=>setTreatAsMissing(e.target.value)} placeholder="e.g. 0, NA, ''" style={{marginLeft:6}} />
                  </label>
                  <button onClick={() => setInstruction("Predict AGE from HEIGHT and WEIGHT using regression")}>Regression example</button>
                  <button onClick={() => setInstruction("Impute AGE from BIRTH_YEAR using mean")}>Mean impute example</button>
                  <button onClick={() => setInstruction("drop rows where AGE is blank")}>Drop rows example</button>
                </div>
                <div style={{marginTop:8}}>
                  <button className="primary" onClick={() => doRecipeFromText()} disabled={recipeGenerating || !instruction || instruction.trim().length===0}>
                    {recipeGenerating ? 'Generating…' : 'Generate JSON'}
                  </button>
                </div>
              </div>

              <div style={{marginTop:12}}>
                <div style={{display:'flex',justifyContent:'space-between',alignItems:'center'}}>
                  <label>Recipe JSON</label>
                  <div style={{display:'flex',gap:8,alignItems:'center'}}>
                    <small style={{color:'var(--muted)'}}>Optional — generated from instruction</small>
                    <button onClick={() => setShowRecipeJson((s)=>!s)}>{showRecipeJson ? 'Hide JSON' : 'Show JSON'}</button>
                    <button onClick={() => loadExplanations()} style={{marginLeft:8}}>{explainLoading ? 'Loading…' : 'Show explanations'}</button>
                  </div>
                </div>
                {showRecipeJson ? (
                  <textarea value={recipeText} onChange={(e) => setRecipeText(e.target.value)} rows={10} className="editor" />
                ) : (
                  <div className="empty-state">Recipe JSON hidden. Click "Generate JSON" below the instruction to create a recipe JSON. Click "Show JSON" to edit manually.</div>
                )}
                {showExplanations && explanations ? (
                  <div style={{marginTop:12}}>
                    <div style={{display:'flex',alignItems:'center',gap:8}}>
                      <h4 style={{margin:0}}>Explanations</h4>
                      {explainLoading && <div style={{fontSize:'0.9rem',color:'var(--muted)'}}>Loading explanations…</div>}
                    </div>
                    {explanations.length === 0 && <div className="empty-state">No explanations available.</div>}
                    {explanations.map((exp, i) => (
                      <div key={i} style={{borderTop:'1px solid rgba(255,255,255,0.03)', paddingTop:8, marginTop:8}}>
                        <div style={{display:'flex',justifyContent:'space-between',alignItems:'center'}}>
                          <div><strong>{exp.step?.action || exp.step?.action}</strong> <small style={{color:'var(--muted)'}}>confidence: {Number(exp.confidence).toFixed(2)}</small></div>
                          <div><button onClick={() => { setShowExplanations(false); setExplanations(null) }}>Close</button></div>
                        </div>
                        <div style={{marginTop:6}}><div style={{fontSize:'0.95rem'}}>{exp.reason}</div></div>
                        {exp.preview && (
                          <div style={{marginTop:8, display:'flex', gap:12}}>
                            <div><strong>Before</strong><pre style={{fontFamily:'monospace', margin:0}}>{JSON.stringify(exp.preview.before)}</pre></div>
                            <div><strong>After</strong><pre style={{fontFamily:'monospace', margin:0}}>{JSON.stringify(exp.preview.after)}</pre></div>
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                ) : null}
                {showConfirmModal ? (
                  <div className="modal">
                    <div className="modal-content">
                      <h3>Confirm column</h3>
                      <p>Multiple columns match your instruction. Choose the correct column:</p>
                      <div style={{display:'flex',gap:8,flexWrap:'wrap'}}>
                        {candidateColumns.map((c) => (
                          <button key={c} onClick={() => confirmCandidate(c)}>{c}</button>
                        ))}
                      </div>
                      <div style={{marginTop:12}}>
                        <button className="close" onClick={() => setShowConfirmModal(false)}>Cancel</button>
                      </div>
                    </div>
                  </div>
                ) : null}
              </div>

              {((generatedPreview || preview)) && (
                <div style={{marginTop:12}}>
                  {/* Use displayPreview to show either generated or manual preview */}
                  {(() => { try { window.__fb_display_preview = generatedPreview || preview } catch(e){} })()}
                  <h4>Generated preview (sample)</h4>
                  {(generatedPreview || preview).warnings && (generatedPreview || preview).warnings.length > 0 && (
                    <div style={{marginBottom:8}}>
                      {(generatedPreview || preview).warnings.map((w, i) => (
                        <div key={i} style={{color:'#f59e0b', fontSize:'0.95rem'}}>
                          {w.message || (w.step === 'impute' ? `Imputed ${w.column}: ${w.rows_changed || 0} rows changed` : JSON.stringify(w))}
                        </div>
                      ))}
                      {(() => {
                        const useWarnings = (generatedPreview || preview).warnings || []
                        const castWarnings = (useWarnings || []).filter((w) => {
                          try {
                            if (w && (w.step === 'cast' || w.action === 'cast')) return true
                            if (w && w.message && /cast|convert|parse|failed|cannot convert/i.test(w.message)) return true
                            return false
                          } catch (e) { return false }
                        })
                        if (!castWarnings || castWarnings.length === 0) return null
                        return (
                          <div style={{marginTop:6}}>
                            <div style={{fontWeight:600, color:'#ef4444'}}>Cast warnings</div>
                            {castWarnings.map((cw, j) => {
                              const col = cw.column || (cw.step && cw.step.column) || (cw.params && cw.params.column) || null
                              const toType = (cw.params && (cw.params.to || cw.params.type || cw.params.to_type)) || cw.to || cw.to_type || null
                              const failed = cw.failed_rows || cw.failed_count || cw.rows_changed || cw.rows_failed || null
                              return (
                                <div key={j} style={{color:'#ef4444', fontSize:'0.9rem', marginTop:4}}>
                                  {col ? <span>Column <strong>{col}</strong>: </span> : null}
                                  {toType ? <span>Attempted cast to <strong>{toType}</strong>. </span> : null}
                                  {failed !== null ? <span>{String(failed)} non-empty value(s) could not be converted and were set to empty. </span> : null}
                                  {cw.message ? <span style={{opacity:0.9}}>{cw.message}</span> : <span>{JSON.stringify(cw)}</span>}
                                </div>
                              )
                            })}
                          </div>
                        )
                      })()}
                    </div>
                  )}
                  <div style={{marginTop:8}}>
                    <button onClick={() => { const el = document.getElementById('fb-raw-previews'); if(el) el.style.display = el.style.display === 'none' ? 'block' : 'none' }}>Toggle raw preview JSON</button>
                    <div id="fb-raw-previews" style={{display:'none', marginTop:8}}>
                      <div style={{marginTop:6}}><strong>generatedPreview</strong></div>
                      <pre style={{maxHeight:200, overflow:'auto'}}>{JSON.stringify(generatedPreview, null, 2)}</pre>
                      <div style={{marginTop:6}}><strong>preview</strong></div>
                      <pre style={{maxHeight:200, overflow:'auto'}}>{JSON.stringify(preview, null, 2)}</pre>
                    </div>
                  </div>
                  <div style={{display:'flex',gap:12,alignItems:'center',marginBottom:8}}>
                    <div style={{display:'flex',gap:8,alignItems:'center'}}>
                      <label style={{fontSize:'0.9rem',color:'var(--muted)'}}>Rows</label>
                      <select value={rowsToShow} onChange={(e)=>setRowsToShow(Number(e.target.value))}>
                        <option value={6}>6</option>
                        <option value={12}>12</option>
                        <option value={20}>20</option>
                        <option value={0}>All</option>
                      </select>
                    </div>
                    <div style={{display:'flex',gap:8,alignItems:'center'}}>
                      <label style={{fontSize:'0.9rem',color:'var(--muted)'}}>Columns</label>
                      <button onClick={()=>setShowColumnPicker((s)=>!s)}>{showColumnPicker ? 'Hide' : 'Select'}</button>
                      <button onClick={()=>setSelectedColumns(null)}>All</button>
                    </div>
                  </div>

                  {showColumnPicker && (
                    <div style={{display:'flex',flexWrap:'wrap',gap:6,marginBottom:8}}>
                      {previewColumns.map((col)=> (
                        <label key={col} style={{display:'inline-flex',alignItems:'center',gap:6}}>
                          <input type="checkbox" checked={selectedColumns ? selectedColumns.includes(col) : true} onChange={(e)=>{
                            if(!selectedColumns){ setSelectedColumns(previewColumns.filter(c=>c!==col)) }
                            else if(e.target.checked) setSelectedColumns([...selectedColumns, col])
                            else setSelectedColumns(selectedColumns.filter(c=>c!==col))
                          }} />
                          <small style={{color:'var(--muted)'}}>{col}</small>
                        </label>
                      ))}
                    </div>
                  )}

                  <div style={{display:'flex',justifyContent:'space-between',alignItems:'center',gap:12,marginBottom:8}}>
                    <div style={{display:'flex',gap:8,alignItems:'center'}}>
                        <div style={{display:'inline-flex',alignItems:'center',gap:8}}>
                          <div style={{width:12,height:12,background:'#ecfdf5',border:'1px solid #10b981'}} />
                          <small style={{color:'var(--muted)'}}>Type changed</small>
                        </div>
                        <div style={{display:'inline-flex',alignItems:'center',gap:8}}>
                          <div style={{width:12,height:12,background:'linear-gradient(90deg, rgba(245,158,11,0.12), rgba(245,158,11,0.06))',borderBottom:'2px solid rgba(245,158,11,0.18)'}} />
                          <small style={{color:'var(--muted)'}}>Value changed</small>
                        </div>
                        <div style={{display:'inline-flex',alignItems:'center',gap:8}}>
                          <div style={{width:12,height:12,background:'#f59e0b',opacity:0.18,border:'1px solid rgba(245,158,11,0.22)'}} />
                          <small style={{color:'var(--muted)'}}>Selected</small>
                        </div>
                    </div>
                    <div style={{display:'flex',gap:8}}>
                      <button onClick={selectAllChangedCells}>Select all changes</button>
                      <button onClick={() => setSelectedCells({})}>Clear selection</button>
                      <button onClick={applySelectedChanges} className="primary">Apply Selected</button>
                    </div>
                  </div>

                  <div className="preview-grid" style={{gridTemplateColumns:'1fr 1fr', gap:12}}>
                    <div>
                      <h5>Before</h5>
                      <PreviewSide side="before" before={(displayPreview && displayPreview.before) || []} after={(displayPreview && displayPreview.after) || []}
                        columns={visibleColumns} limit={rowsToShow} selectedCells={selectedCells}
                        typeChanges={(displayPreview && displayPreview.type_changes) || {}} onToggle={toggleCellSelection} onTip={setTooltip} />
                    </div>
                    <div>
                      <h5>After</h5>
                      <PreviewSide side="after" before={(displayPreview && displayPreview.before) || []} after={(displayPreview && displayPreview.after) || []}
                        columns={visibleColumns} limit={rowsToShow} selectedCells={selectedCells}
                        typeChanges={(displayPreview && displayPreview.type_changes) || {}} onToggle={toggleCellSelection} onTip={setTooltip} />
                    </div>
                  </div>

                  {/* Schema diff */}
                  <div style={{marginTop:10}}>
                    <h5>Schema changes</h5>
                    <div className="schema-diff">
                      {(() => {
                        const typesBefore = (displayPreview && displayPreview.types_before) || {}
                        const typesAfter = (displayPreview && displayPreview.types_after) || {}
                        const rowColumns = (rows) => (rows || []).flatMap((row) => Object.keys(row || {}))
                        const beforeCols = Array.from(new Set([
                          ...Object.keys(typesBefore),
                          ...rowColumns(displayPreview && displayPreview.before),
                        ]))
                        const afterCols = Array.from(new Set([
                          ...Object.keys(typesAfter),
                          ...rowColumns(displayPreview && displayPreview.after),
                        ]))
                        const added = afterCols.filter(c=>!beforeCols.includes(c))
                        const removed = beforeCols.filter(c=>!afterCols.includes(c))
                        return (
                          <div>
                            {added.length>0 && <div style={{color:'#10b981'}}>Added: {added.join(', ')}</div>}
                            {removed.length>0 && <div style={{color:'#ef4444'}}>Removed: {removed.join(', ')}</div>}
                            {added.length===0 && removed.length===0 && <div style={{color:'var(--muted)'}}>No schema changes detected</div>}
                          </div>
                        )
                      })()}
                    </div>
                  </div>

                    {/* Type changes */}
                    <div style={{marginTop:10}}>
                      <h5>Type changes</h5>
                      <div className="schema-diff">
                        {(() => {
                          try {
                            const tb = (displayPreview && displayPreview.types_before) || {}
                            const ta = (displayPreview && displayPreview.types_after) || {}
                            const typeChanges = (displayPreview && displayPreview.type_changes) || {}
                            const allCols = Array.from(new Set([
                              ...Object.keys(tb || {}),
                              ...Object.keys(ta || {}),
                              ...Object.keys(typeChanges || {}),
                            ])).sort()
                            const changedTypes = allCols.filter((column) => {
                              const change = typeChanges[column]
                              return !!change || tb[column] !== ta[column]
                            })
                            if (!allCols || allCols.length === 0) return <div style={{color:'var(--muted)'}}>No type information available</div>
                            return (
                              <div style={{display:'flex',flexDirection:'column',gap:8}}>
                                {changedTypes.length > 0 ? (
                                  <div style={{color:'#10b981'}}>
                                    Changed: {changedTypes.map((column) => {
                                      const change = typeChanges[column] || { before: tb[column], after: ta[column] }
                                      return `${column}: ${change.before ?? '—'} => ${change.after ?? '—'}`
                                    }).join('; ')}
                                  </div>
                                ) : (
                                  <div style={{color:'var(--muted)'}}>No type changes detected</div>
                                )}
                                <table style={{width:'100%',borderCollapse:'collapse'}}>
                                  <thead>
                                    <tr>
                                      <th style={{textAlign:'left',padding:6}}>Column</th>
                                      <th style={{textAlign:'left',padding:6}}>Before</th>
                                      <th style={{textAlign:'left',padding:6}}>After</th>
                                    </tr>
                                  </thead>
                                  <tbody>
                                    {allCols.map((c) => {
                                      const beforeType = tb[c] == null ? '—' : String(tb[c])
                                      const afterType = ta[c] == null ? '—' : String(ta[c])
                                      const isTypeChanged = !!typeChanges[c] || beforeType !== afterType
                                      return (
                                        <tr key={c} style={{borderTop:'1px solid rgba(255,255,255,0.03)'}}>
                                          <td style={{padding:6,width:260}}><strong>{c}</strong></td>
                                          <td style={{padding:6}}>{beforeType}</td>
                                          <td style={{padding:6, background: isTypeChanged ? '#ecfdf5' : 'transparent', border: isTypeChanged ? '1px solid #10b981' : 'none'}}>{afterType}</td>
                                        </tr>
                                      )
                                    })}
                                  </tbody>
                                </table>
                                <div style={{marginTop:6}}>
                                  <small style={{color:'var(--muted)'}}>Columns highlighted in green had type changes.</small>
                                </div>
                              </div>
                            )
                          } catch (e) {
                            return <div style={{color:'var(--muted)'}}>No type information available</div>
                          }
                        })()}
                      </div>
                    </div>

                  <div style={{marginTop:8,display:'flex',gap:8}}>
                    <button className="primary" onClick={() => { acceptGenerated(); }}>Accept generated</button>
                    <button onClick={() => { setRecipeText(prevRecipeText || ''); setGeneratedPreview(null); setSelectedCells({}); addToast('Rejected generated recipe', 'info') }}>Reject</button>
                  </div>
                </div>
              )}

              {/* Tooltip popup */}
              {tooltip && (
                <div className="tooltip-popup" style={{left: tooltip.x + 8, top: tooltip.y + 8}}>
                  <div style={{display:'flex',gap:8,alignItems:'center',marginBottom:6}}>
                    {tooltip.typeChanged ? (
                      <div style={{width:10,height:10,background:'#10b981',borderRadius:6}} />
                    ) : (
                      <div style={{width:10,height:10,background:'#f59e0b',borderRadius:6}} />
                    )}
                    <div style={{fontSize:'0.9rem',color:'var(--muted)'}}>{tooltip.typeChanged ? 'Type change' : 'Value change'}</div>
                  </div>
                  <div><strong>Before</strong>: <span style={{fontFamily:'monospace'}}>{tooltip.before}</span></div>
                  <div><strong>After</strong>: <span style={{fontFamily:'monospace'}}>{tooltip.after}</span></div>
                </div>
              )}

              <div style={{marginTop:10}} className="button-row">
                <label style={{display:'inline-flex',alignItems:'center',gap:8}}>
                  <span style={{fontSize:'0.85rem',color:'var(--muted)'}}>Preview rows</span>
                  <select value={previewRows} onChange={(e) => setPreviewRows(Number(e.target.value))}>
                    <option value={6}>6</option>
                    <option value={20}>20</option>
                    <option value={0}>All</option>
                  </select>
                </label>
                <button className="primary" onClick={() => saveRecipe(recipeNameRef.current?.value || `recipe_${Date.now()}`)}>Save</button>
                {accountWorkflowEnabled && <>
                  <label>Workflow name <input value={reusableWorkflowName} onChange={event => setReusableWorkflowName(event.target.value)} maxLength={100} /></label>
                  <label>Worksheet name (required for multi-sheet XLSX) <input value={reusableWorkflowSheet} onChange={event => setReusableWorkflowSheet(event.target.value)} /></label>
                  <button disabled={!reusableWorkflowName.trim()} onClick={() => saveReusableWorkflow().catch(() => {})}>Save as workflow</button>
                </>}
                <button onClick={doPreview} disabled={previewLoading}>Preview</button>
                <button onClick={doApply} disabled={applyLoading}>Apply</button>
                <button
                  onClick={approveSavedRecipe}
                  disabled={!(applyRes && (applyRes.written || applyRes.written === 0)) || !recipeId}
                  style={{ background: '#0ea5a4', color: '#fff', border: 'none', padding: '6px 10px', borderRadius: 4 }}
                >
                  Approve
                </button>
                <label style={{display:'inline-flex',alignItems:'center',gap:8}}>
                  <span>Run as</span>
                  <select defaultValue="csv" ref={runFormatRef}>
                    <option value="csv">CSV</option>
                    <option value="xlsx">XLSX</option>
                    <option value="pkl">PKL</option>
                    <option value="sqlite">SQLITE</option>
                  </select>
                </label>
                <button onClick={() => runSavedRecipe(runFormatRef.current?.value || 'csv')} disabled={!recipeId || recipeStatus !== 'approved'}>Run</button>
                <label>Output file name <input value={outputDownloadName} onChange={(e)=>setOutputDownloadName(e.target.value)} placeholder="optional, extension added automatically" style={{marginLeft:8}} /></label>
                <button onClick={() => runAndDownloadSavedRecipe('csv')} disabled={!recipeId || recipeStatus !== 'approved' || runDownloadLoading}>{runDownloadLoading ? 'Running…' : 'Run & Download CSV'}</button>
                <button onClick={() => runAndDownloadSavedRecipe('xlsx')} disabled={!recipeId || recipeStatus !== 'approved' || runDownloadLoading}>Run &amp; Download XLSX</button>
                <button onClick={() => runAndDownloadSavedRecipe('pkl')} disabled={!recipeId || recipeStatus !== 'approved' || runDownloadLoading}>Run &amp; Download PKL</button>
                <button onClick={() => runAndDownloadSavedRecipe('sqlite')} disabled={!recipeId || recipeStatus !== 'approved' || runDownloadLoading}>Run &amp; Download SQLITE</button>
                <button onClick={downloadPreviewCsv} disabled={!generatedPreview && !preview}>Download preview CSV</button>
                {/* Google Sheets export is not connected yet.
                <button onClick={exportToSheets} disabled={!recipeId}>Export to Google Sheets</button>
                */}
                <button disabled title="Google Sheets export is coming soon">Export to Google Sheets (coming soon)</button>
              </div>
              <EncryptedExportOptions enabled={sourceEncrypted} setEnabled={setSourceEncrypted} password={sourcePassword} setPassword={setSourcePassword} confirmation={sourcePasswordConfirmation} setConfirmation={setSourcePasswordConfirmation} />
            </div>
          </div>
        )}
        {showDuplicatesModal && (
          <div className="modal-overlay" onClick={() => setShowDuplicatesModal(false)}>
            <div className="modal-panel card" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="Duplicate uploads">
              <div style={{display:'flex',justifyContent:'space-between',alignItems:'center'}}>
                <div>
                  <h3>Duplicate files</h3>
                  <div style={{color:'var(--muted)'}}>Review duplicate groups and delete unwanted copies.</div>
                </div>
                <div>
                  <button onClick={() => setShowDuplicatesModal(false)}>Close</button>
                </div>
              </div>
              <div style={{marginTop:12}}>
                {duplicateGroups.length === 0 && <div className="empty-state">No duplicates found.</div>}
                {duplicateGroups.map((g, gi) => (
                  <div key={g.hash || gi} style={{borderTop:'1px solid rgba(255,255,255,0.03)', paddingTop:10, marginTop:10}}>
                    <div style={{display:'flex',justifyContent:'space-between',alignItems:'center'}}>
                      <div><strong>Group</strong> <small style={{color:'var(--muted)'}}>size: {g.size}</small></div>
                      <div style={{display:'flex',gap:8,alignItems:'center'}}>
                        <small style={{color:'var(--muted)'}}>{g.hash}</small>
                        <button onClick={()=>{ if(window.confirm('Keep first file and delete others in this group?')) deleteOthersInGroup(g, g.paths[0]) }}>Keep first / Delete others</button>
                      </div>
                    </div>
                    <div style={{marginTop:8,display:'flex',flexDirection:'column',gap:8}}>
                      {g.paths.map((p) => (
                        <div key={p} style={{display:'flex',justifyContent:'space-between',alignItems:'center',gap:8}}>
                          <div style={{flex:'1 1 0'}}><small style={{color:'var(--muted)'}}>{p}</small></div>
                          <div style={{display:'flex',gap:8}}>
                            <button onClick={()=>{ navigator.clipboard?.writeText(p); addToast('Copied path to clipboard','info') }}>Copy</button>
                            <button onClick={()=>{ deleteUploadFromModal(p) }}>Delete</button>
                            <button onClick={()=>{ if(window.confirm('Keep this file and delete other duplicates in group?')) deleteOthersInGroup(g, p) }}>Keep</button>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}
        {showDeleteConfirm && (
          <div className="modal-overlay" onClick={() => setShowDeleteConfirm(false)}>
            <div className="modal-panel card" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="Confirm delete">
              <div style={{display:'flex',justifyContent:'space-between',alignItems:'center'}}>
                <div>
                  <h3>Confirm delete</h3>
                  <div style={{color:'var(--muted)'}}>Are you sure you want to delete this run record? This action cannot be undone.</div>
                </div>
                <div>
                  <button onClick={() => setShowDeleteConfirm(false)}>Cancel</button>
                </div>
              </div>
              <div style={{marginTop:12}}>
                <div style={{marginBottom:8}}>
                  <label style={{display:'block', fontSize:'0.95rem'}}>Type "DELETE" to confirm:</label>
                  <input value={deleteConfirmText} onChange={(e) => setDeleteConfirmText(e.target.value)} placeholder="DELETE" />
                </div>
                <div style={{display:'flex', gap:8}}>
                  <button
                    disabled={deleteConfirmText.trim().toUpperCase() !== 'DELETE'}
                    onClick={async () => { await deleteHistory(deleteTarget); setShowDeleteConfirm(false); setDeleteTarget(null); setDeleteConfirmText('') }}
                    style={{background:'#ef4444', color:'#fff', border:'none', padding:'8px 12px'}}
                  >
                    Delete
                  </button>
                  <button onClick={() => { setShowDeleteConfirm(false); setDeleteTarget(null); setDeleteConfirmText('') }}>Cancel</button>
                </div>
              </div>
            </div>
          </div>
        )}

        {showDedupeConfirm && (
          <div className="modal-overlay" onClick={() => setShowDedupeConfirm(false)}>
            <div className="modal-panel card" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="Confirm dedupe">
              <div style={{display:'flex',justifyContent:'space-between',alignItems:'center'}}>
                <div>
                  <h3>Remove duplicate runs</h3>
                  <div style={{color:'var(--muted)'}}>This will remove duplicate run records (keeps the most recent per output). Proceed?</div>
                </div>
                <div>
                  <button onClick={() => setShowDedupeConfirm(false)}>Close</button>
                </div>
              </div>
              <div style={{marginTop:12}}>
                <div style={{marginBottom:8}}>
                  <label style={{display:'block', fontSize:'0.95rem'}}>Type "REMOVE DUPLICATES" to confirm:</label>
                  <input value={dedupeConfirmText} onChange={(e) => setDedupeConfirmText(e.target.value)} placeholder="REMOVE DUPLICATES" />
                </div>
                <div style={{display:'flex', gap:8}}>
                  <button
                    disabled={dedupeConfirmText.trim().toUpperCase() !== 'REMOVE DUPLICATES'}
                    onClick={async () => { await dedupeHistory(); setShowDedupeConfirm(false); setDedupeConfirmText('') }}
                    style={{background:'#ef4444', color:'#fff', border:'none', padding:'8px 12px'}}
                  >
                    Remove duplicates
                  </button>
                  <button onClick={() => setShowDedupeConfirm(false)}>Cancel</button>
                </div>
              </div>
            </div>
          </div>
        )}
      </main>
    </div>
  )
}
