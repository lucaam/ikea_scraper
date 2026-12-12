/*
 * Sistema (#/system): versions, the scanner heartbeat and its deployment
 * settings, the database, configuration warnings, the recent requests to
 * the scanner and the preferences of this browser.
 *
 * Data: GET api/system (primary; also stored as 'runtimeConfig' so the
 * banner and the nav badge follow, and its scanner view as 'scanner').
 */
import * as api from '../core/api.js'
import { commandStatusBadge, scannerPill, toneBadge } from '../core/badges.js'
import { emptyState, errorState, h, icon, loadStylesheet, timeEl } from '../core/dom.js'
import { switchField } from '../core/filters.js'
import { fmtBytes, fmtEvery, fmtNumber, fmtSetting, fmtWindow } from '../core/format.js'
import { COMMAND_KIND, DEPLOY_SETTINGS, SCANNER_ACTIVITY, scannerStateMeta } from '../core/labels.js'
import { pageSizeSelect } from '../core/pager.js'
import * as store from '../core/state.js'
import { dataTable } from '../core/table.js'
import { getPref, getPreference, getPrivacy, setPref, setPreference, setPrivacy } from '../core/theme.js'
import { card, facts, nextId, plural } from '../core/ui.js'

loadStylesheet('static/views/system.css')

const THEMES = [
  { value: 'light', label: 'Chiaro', icon: 'sun' },
  { value: 'dark', label: 'Scuro', icon: 'moon-stars' },
  { value: 'auto', label: 'Automatico (sistema)', icon: 'circle-half' }
]
const PAGE_SIZES = [25, 50, 100]
const TABLES = Object.freeze({
  stores: 'Negozi',
  watches: 'Prodotti monitorati',
  offers: 'Offerte',
  offer_prices: 'Prezzi registrati',
  watch_matches: 'Corrispondenze',
  recipients: 'Destinatari',
  notifications: 'Notifiche',
  scan_runs: 'Scansioni',
  scan_results: 'Risultati delle ricerche',
  commands: 'Richieste allo scanner',
  events: 'Eventi',
  users: 'Utenti',
  gui_sessions: 'Sessioni della console'
})
const GUI_FACTS = Object.freeze({
  token_login: { label: 'Accesso con token', unit: 'bool' },
  oauth: { label: 'Accesso con OAuth', unit: 'bool' },
  oauth_configured: { label: 'Accesso con OAuth', unit: 'bool' },
  admin_token_set: { label: 'Accesso con token', unit: 'bool' },
  session_max_age: { label: 'Durata massima della sessione', unit: 'seconds' },
  session_max_age_seconds: { label: 'Durata massima della sessione', unit: 'seconds' },
  idle_timeout: { label: 'Sessione chiusa dopo inattività', unit: 'seconds' },
  session_idle_timeout_seconds: { label: 'Sessione chiusa dopo inattività', unit: 'seconds' },
  cookie_secure: { label: 'Cookie Secure', unit: 'text' },
  secret_key_ephemeral: { label: 'SECRET_KEY casuale (sessioni perse al riavvio)', unit: 'bool' },
  ws_clients: { label: 'Console collegate in tempo reale', unit: 'count' },
  admin_groups: { label: 'Gruppi amministratori (OAuth)', unit: 'list' },
  trusted_origins: { label: 'Origini fidate', unit: 'list' }
})

function guiValue (meta, value) {
  if (value === null || value === undefined) return '—'
  switch (meta.unit) {
    case 'bool': return value ? 'sì' : 'no'
    case 'seconds': return typeof value === 'number' ? (value === 0 ? 'mai' : fmtWindow(value)) : String(value)
    case 'count': return fmtNumber(value)
    case 'list': return Array.isArray(value) ? (value.length ? value.join(', ') : 'nessuno') : String(value)
    default: return typeof value === 'object' ? JSON.stringify(value) : String(value)
  }
}

/** What a command did, in Italian (the raw result for unknown kinds). */
function commandOutcome (command) {
  if (command.error) return h('span', { class: 'text-danger-emphasis', text: command.error })
  const r = command.result && typeof command.result === 'object' ? command.result : null
  if (!r || !Object.keys(r).length) return null
  if (command.kind === 'refresh_stores' && r.total !== undefined) {
    const parts = [plural(r.total, 'negozio', 'negozi')]
    if (r.added) parts.push(plural(r.added, 'nuovo', 'nuovi'))
    if (r.updated) parts.push(plural(r.updated, 'aggiornato', 'aggiornati'))
    if (r.missing) parts.push(plural(r.missing, 'non più nell\'elenco', 'non più nell\'elenco'))
    return parts.join(', ')
  }
  if (command.kind === 'test_notification') return r.chat_id ? 'inviato a ' + r.chat_id : 'inviato'
  return h('span', { class: 'iks-mono small', text: JSON.stringify(r) })
}

function skeleton (lines) {
  return Array.from({ length: lines }, () => h('span', { class: 'iks-skeleton iks-system-skeleton', aria: { hidden: 'true' } }))
}

export default function createView (ctx) {
  ctx.header({ title: 'Sistema', description: 'Versioni, stato dello scanner, configurazione effettiva e database.' })

  const versionBody = h('div', null, ...skeleton(3))
  const scannerBody = h('div', null, ...skeleton(6))
  const warningsBody = h('div', null, ...skeleton(2))
  const configBody = h('div', null, ...skeleton(8))
  const dbBody = h('div', null, ...skeleton(6))
  const commandsBody = h('div')

  // ---------------------------------------------------------- preferences
  const themeName = nextId('theme')
  const themeInputs = THEMES.map((theme) => {
    const id = nextId('theme-' + theme.value)
    const input = h('input', { id, type: 'radio', name: themeName, value: theme.value, class: 'btn-check', attrs: { autocomplete: 'off' } })
    input.addEventListener('change', () => { if (input.checked) setPreference(theme.value) })
    return { input, label: h('label', { class: 'btn btn-sm btn-outline-primary', for: id }, icon(theme.icon), h('span', { class: 'ms-1', text: theme.label })) }
  })
  const themeLegendId = nextId('theme-legend')
  const themeGroup = h('div', { class: 'iks-system-pref' },
    h('span', { id: themeLegendId, class: 'form-label d-block', text: 'Tema' }),
    h('div', { class: 'btn-group flex-wrap', role: 'radiogroup', aria: { labelledby: themeLegendId } },
      ...themeInputs.flatMap((item) => [item.input, item.label])))
  const privacySwitch = switchField({ label: 'Modalità riservata', checked: getPrivacy(), onChange: (on) => setPrivacy(on) })
  const privacyHintId = nextId('privacy-hint')
  privacySwitch.input.setAttribute('aria-describedby', privacyHintId)
  const pageSize = pageSizeSelect({
    value: PAGE_SIZES.includes(Number(getPref('page-size', '25'))) ? Number(getPref('page-size', '25')) : 25,
    options: PAGE_SIZES,
    onChange: (n) => setPref('page-size', String(n))
  })
  const prefsCard = card('Preferenze della console', null,
    h('p', { class: 'iks-system-note text-body-secondary', text: 'Salvate solo in questo browser.' }),
    themeGroup,
    h('div', { class: 'iks-system-pref' },
      privacySwitch,
      h('div', { id: privacyHintId, class: 'form-text', text: 'Sfoca ID delle chat ed e-mail quando condividi lo schermo. Non è un controllo di sicurezza.' })),
    h('div', { class: 'iks-system-pref' }, pageSize))

  function syncPrefs () {
    const pref = getPreference()
    for (const item of themeInputs) item.input.checked = item.input.value === pref
    privacySwitch.setValue(getPrivacy())
  }
  ctx.onThemeChange(() => syncPrefs())
  const onPrivacy = () => privacySwitch.setValue(getPrivacy())
  document.addEventListener('iks-privacy', onPrivacy)
  syncPrefs()

  const errorBox = h('div', { class: 'iks-system-error', hidden: true })
  ctx.root.append(errorBox, h('div', { class: 'iks-system-grid' },
    card('Versione', null, versionBody),
    card('Scanner', null, scannerBody),
    card('Avvisi di configurazione', null, warningsBody),
    card('Database', null, dbBody),
    card('Configurazione dello scanner', { class: 'iks-system-wide', subtitle: 'Variabili d\'ambiente del deployment, come le riporta lo scanner.' }, configBody),
    card('Richieste recenti allo scanner', { class: 'iks-system-wide' }, commandsBody),
    prefsCard))

  // ------------------------------------------------------------ rendering
  function renderVersion (data) {
    const gui = data.gui || {}
    const scanner = data.scanner || {}
    const pairs = [
      ['Console', h('span', { class: 'iks-mono', text: String(data.version || gui.version || '—') }), 'gui-version'],
      ['Scanner', h('span', { class: 'iks-mono', text: String(scanner.version || '—') }), 'scanner-version']
    ]
    if (data.version && scanner.version && data.version !== scanner.version) {
      pairs.push(['Attenzione', toneBadge('Console e scanner hanno versioni diverse', 'warning', 'exclamation-triangle')])
    }
    for (const [key, meta] of Object.entries(GUI_FACTS)) {
      if (Object.prototype.hasOwnProperty.call(gui, key)) pairs.push([meta.label, guiValue(meta, gui[key]), 'gui-' + key])
    }
    versionBody.replaceChildren(facts(pairs))
  }

  function renderScanner (scanner) {
    if (!scanner) {
      scannerBody.replaceChildren(...skeleton(4))
      return
    }
    const meta = scannerStateMeta(scanner.state)
    scannerBody.replaceChildren(
      h('div', { class: 'mb-3' }, scannerPill(scanner)),
      facts([
        ['Stato', meta.label, 'state'],
        scanner.activity ? ['Attività', SCANNER_ACTIVITY[scanner.activity] || scanner.activity] : null,
        scanner.heartbeat_at ? ['Ultimo segnale', timeEl(scanner.heartbeat_at)] : ['Ultimo segnale', 'mai'],
        scanner.heartbeat_seconds ? ['Segnale atteso', fmtEvery(scanner.heartbeat_seconds)] : null,
        scanner.started_at ? ['Avviato', timeEl(scanner.started_at)] : null,
        scanner.pid ? ['PID', String(scanner.pid)] : null,
        scanner.scans_paused ? ['Scansioni pianificate', toneBadge('Sospese', 'warning', 'pause-circle')] : null,
        scanner.next_scan_at ? ['Prossima scansione', timeEl(scanner.next_scan_at)] : null,
        scanner.scan_interval_seconds ? ['Frequenza', fmtEvery(scanner.scan_interval_seconds)] : null,
        ['Bot Telegram', scanner.telegram_configured ? toneBadge('Configurato', 'success', 'check2') : toneBadge('Non configurato', 'warning', 'exclamation-triangle'), 'telegram'],
        Array.isArray(scanner.env_recipients) ? ['Destinatari da variabili d\'ambiente', fmtNumber(scanner.env_recipients.length)] : null,
        ['Elenco dei negozi', scanner.stores_refreshed_at ? timeEl(scanner.stores_refreshed_at, { prefix: 'aggiornato ' }) : 'mai scaricato'],
        scanner.last_error ? ['Ultimo errore', h('span', { class: 'text-danger-emphasis', text: scanner.last_error })] : null
      ]))
  }

  function renderWarnings (data) {
    const items = [
      ...(Array.isArray(data.config_warnings) ? data.config_warnings : []).map((text) => ({ source: 'Console', text })),
      ...((data.scanner && Array.isArray(data.scanner.warnings)) ? data.scanner.warnings : []).map((text) => ({ source: 'Scanner', text }))
    ]
    if (!items.length) {
      warningsBody.replaceChildren(emptyState({ icon: 'check-circle', title: 'Nessun avviso', text: 'La configurazione non ha problemi noti.' }))
      return
    }
    warningsBody.replaceChildren(h('ul', { class: 'iks-system-warnings' }, ...items.map((item) => h('li', { class: 'iks-system-warning' },
      icon('exclamation-triangle', { class: 'text-warning-emphasis' }),
      h('span', null, h('strong', { text: item.source + ': ' }), String(typeof item.text === 'object' ? JSON.stringify(item.text) : item.text))))))
  }

  function renderConfig (scanner) {
    const summary = scanner && scanner.config && typeof scanner.config === 'object' ? scanner.config : null
    if (!summary) {
      configBody.replaceChildren(emptyState({ icon: 'sliders', title: 'Configurazione non disponibile', text: 'Lo scanner la pubblica nel suo heartbeat quando è attivo.' }))
      return
    }
    const keys = [...Object.keys(DEPLOY_SETTINGS).filter((key) => key in summary), ...Object.keys(summary).filter((key) => !(key in DEPLOY_SETTINGS))]
    const table = h('table', { class: 'table table-sm iks-system-settings-table mb-0' },
      h('caption', { class: 'visually-hidden', text: 'Configurazione dello scanner' }),
      h('thead', null, h('tr', null, h('th', { attrs: { scope: 'col' }, text: 'Impostazione' }), h('th', { attrs: { scope: 'col' }, text: 'Valore' }))),
      h('tbody', null, ...keys.map((key) => h('tr', { data: { setting: key } },
        h('th', { attrs: { scope: 'row' } },
          DEPLOY_SETTINGS[key]
            ? h('span', { class: 'iks-system-setting-label', text: DEPLOY_SETTINGS[key].label })
            : h('span', { class: 'iks-system-setting-label iks-mono', text: key })),
        h('td', { text: fmtSetting(key, summary[key]) })))))
    configBody.replaceChildren(h('div', { class: 'table-responsive' }, table))
  }

  function renderDb (info) {
    if (!info) {
      dbBody.replaceChildren(emptyState({ icon: 'database', title: 'Informazioni non disponibili' }))
      return
    }
    const counts = info.counts || {}
    const mismatch = info.schema_version !== undefined && info.code_schema_version !== undefined && info.schema_version !== info.code_schema_version
    const journalNote = info.journal_mode_setting && info.journal_mode && info.journal_mode !== info.journal_mode_setting
      ? toneBadge('impostato ' + info.journal_mode_setting + ': cambia appena nessun altro processo usa il file', 'warning', 'hourglass-split')
      : null
    dbBody.replaceChildren(
      facts([
        ['File', h('span', { class: 'iks-mono text-break', text: String(info.path || '—') }), 'path'],
        ['Dimensione', fmtBytes(info.size_bytes), 'size'],
        ['Versione dello schema', h('span', null, String(info.schema_version ?? '—'), mismatch ? toneBadge('il codice usa la ' + info.code_schema_version, 'warning', 'exclamation-triangle') : null), 'schema'],
        ['Journal', h('span', { class: 'd-inline-flex flex-wrap gap-2 align-items-center' }, h('span', { class: 'iks-mono', text: String(info.journal_mode || '—') }), journalNote), 'journal'],
        info.legacy_table ? ['Dati della versione precedente', 'conservati nella tabella legacy_scans'] : null
      ]),
      h('details', { class: 'mt-3' },
        h('summary', { text: 'Righe per tabella' }),
        h('table', { class: 'table table-sm mt-2 mb-0' },
          h('caption', { class: 'visually-hidden', text: 'Righe per tabella' }),
          h('tbody', null, ...Object.entries(counts).map(([table, n]) => h('tr', null,
            h('th', { attrs: { scope: 'row' }, text: TABLES[table] || table }),
            h('td', { class: 'text-end iks-number', text: fmtNumber(n) })))))))
  }

  const commandTable = dataTable({
    caption: 'Richieste recenti allo scanner',
    rowKey: (row) => row.id,
    empty: { icon: 'send', title: 'Nessuna richiesta', text: 'Aggiornamenti dell\'elenco dei negozi e messaggi di prova compaiono qui.' },
    columns: [
      { key: 'kind', label: 'Richiesta', render: (row) => COMMAND_KIND[row.kind] || row.kind },
      { key: 'status', label: 'Stato', render: (row) => commandStatusBadge(row.status) },
      { key: 'created', label: 'Richiesta', render: (row) => timeEl(row.created_at) },
      { key: 'by', label: 'Da', mobileHidden: true, render: (row) => row.requested_by || null },
      { key: 'error', label: 'Esito', render: (row) => commandOutcome(row) }
    ]
  })
  commandsBody.append(commandTable.el)

  const system = ctx.resource((signal) => api.get('api/system', null, { signal }), {
    name: 'system',
    primary: true,
    reloadOn: ['command_queued', 'command_finished', 'settings_updated', 'stores_refreshed', 'scanner_started', 'scanner_stopped', 'history_pruned'],
    minIntervalMs: 3000,
    onData: (data) => {
      errorBox.hidden = true
      store.set('runtimeConfig', data)
      if (data.scanner) store.set('scanner', data.scanner)
      renderVersion(data)
      renderScanner(data.scanner)
      renderWarnings(data)
      renderConfig(data.scanner)
      renderDb(data.db)
      commandTable.setRows(Array.isArray(data.commands) ? data.commands : [])
    },
    onError: (error) => {
      errorBox.hidden = false
      errorBox.replaceChildren(errorState(error, () => system.load({ force: true })))
    }
  })

  ctx.onScanner((scanner) => renderScanner(scanner))
  ctx.every(30000, () => system.load())

  return {
    show () {},
    dispose () { document.removeEventListener('iks-privacy', onPrivacy) }
  }
}
