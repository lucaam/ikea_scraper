/*
 * Italian labels of every value the console shows (frozen tables).
 *
 * Icons are Bootstrap Icons names WITHOUT the "bi-" prefix (use dom.icon()).
 * Tones are Bootstrap theme colours: primary, secondary, success, danger,
 * warning, info (used as .iks-badge.tone-<tone>).
 */

const freeze = (table) => Object.freeze(Object.fromEntries(
  Object.entries(table).map(([key, value]) => [key, Object.freeze(value)])
))

function lookup (table, key, fallback) {
  return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : fallback
}

/** Scan runs (db.ScanStatus). */
export const SCAN_STATUS = freeze({
  queued: { label: 'In coda', tone: 'primary', icon: 'clock' },
  running: { label: 'In corso', tone: 'primary', icon: 'arrow-repeat' },
  done: { label: 'Completata', tone: 'success', icon: 'check-circle' },
  partial: { label: 'Con errori', tone: 'warning', icon: 'exclamation-triangle' },
  failed: { label: 'Fallita', tone: 'danger', icon: 'x-octagon' },
  cancelled: { label: 'Annullata', tone: 'secondary', icon: 'slash-circle' },
  unknown: { label: 'Sconosciuto', tone: 'secondary', icon: 'question-circle' }
})

export function scanStatusMeta (status) {
  return lookup(SCAN_STATUS, status, SCAN_STATUS.unknown)
}

/** Who started a scan (db.ScanTrigger). */
export const SCAN_TRIGGER = freeze({
  schedule: { label: 'Pianificata', icon: 'calendar-check' },
  startup: { label: "All'avvio", icon: 'power' },
  manual: { label: 'Manuale', icon: 'hand-index' }
})

export function scanTriggerMeta (trigger) {
  return lookup(SCAN_TRIGGER, trigger, { label: trigger ? String(trigger) : '—', icon: 'dot' })
}

/** One product search inside a scan (db.ResultStatus). */
export const RESULT_STATUS = freeze({
  ok: { label: 'Completa', tone: 'success', icon: 'check-circle' },
  truncated: { label: 'Troncata', tone: 'warning', icon: 'scissors', hint: 'Più risultati del numero massimo di pagine: le offerte oltre l\'ultima pagina non sono state viste.' },
  error: { label: 'Errore', tone: 'danger', icon: 'x-octagon' },
  skipped: { label: 'Saltata', tone: 'secondary', icon: 'skip-forward', hint: 'Nessun negozio attivo per questo prodotto.' },
  unknown: { label: 'Mai cercato', tone: 'secondary', icon: 'dash-circle' }
})

export function resultStatusMeta (status) {
  return lookup(RESULT_STATUS, status, RESULT_STATUS.unknown)
}

/** How a watched product matches the offers (db.MatchMode). */
export const MATCH_MODE = freeze({
  exact: { label: 'Nome esatto', icon: 'bullseye', description: 'Il nome del prodotto IKEA è uguale a quello cercato (per esempio "BILLY").' },
  words: { label: 'Tutte le parole', icon: 'fonts', description: 'Ogni parola cercata compare nel nome o nella descrizione (per esempio "divano letto").' },
  any: { label: 'Qualsiasi risultato', icon: 'asterisk', description: 'Ogni risultato della ricerca di IKEA, senza altri filtri.' }
})

export function matchModeMeta (mode) {
  return lookup(MATCH_MODE, mode, { label: mode ? String(mode) : '—', icon: 'dot', description: '' })
}

/** Telegram messages (db.NotificationKind / NotificationStatus). */
export const NOTIFICATION_KIND = freeze({
  new: { label: 'Nuova offerta', icon: 'stars', tone: 'primary' },
  price_drop: { label: 'Calo di prezzo', icon: 'graph-down-arrow', tone: 'info' },
  test: { label: 'Messaggio di prova', icon: 'send-check', tone: 'secondary' }
})

export function notificationKindMeta (kind) {
  return lookup(NOTIFICATION_KIND, kind, { label: kind ? String(kind) : '—', icon: 'bell', tone: 'secondary' })
}

export const NOTIFICATION_STATUS = freeze({
  sent: { label: 'Inviata', tone: 'success', icon: 'check2-circle' },
  failed: { label: 'Non inviata', tone: 'danger', icon: 'exclamation-octagon' }
})

export function notificationStatusMeta (status) {
  return lookup(NOTIFICATION_STATUS, status, { label: status ? String(status) : '—', tone: 'secondary', icon: 'question-circle' })
}

/** Offer list filter (db.OfferStatus). */
export const OFFER_STATUS = Object.freeze({
  available: 'Disponibili',
  gone: 'Non più disponibili',
  all: 'Tutte'
})

/** Product condition codes of the IKEA "Circular" offers. */
export const CONDITION = freeze({
  NEW: { label: 'Nuovo', tone: 'success' },
  AS_NEW: { label: 'Come nuovo', tone: 'success' },
  VERY_GOOD: { label: 'Ottime condizioni', tone: 'success' },
  GOOD: { label: 'Buone condizioni', tone: 'info' },
  FAIR: { label: 'Condizioni discrete', tone: 'warning' },
  WELL_USED: { label: 'Usato', tone: 'warning' },
  DAMAGED: { label: 'Danneggiato', tone: 'danger' }
})

export function conditionMeta (code) {
  if (!code) return null
  return lookup(CONDITION, code, { label: String(code).toLowerCase().replaceAll('_', ' '), tone: 'secondary' })
}

/** Discount reasons (reasonForDiscount); IKEA's own Italian text wins when present. */
export const REASON = Object.freeze({
  EX_SHOW_ROOM: 'Esposizione',
  CUSTOMER_RETURN: 'Reso',
  DAMAGED_PACKAGING: 'Imballo danneggiato',
  DISCONTINUED: 'Fuori assortimento',
  MISSING_PARTS: 'Parti mancanti',
  REFURBISHED: 'Ricondizionato'
})

export function reasonLabel (code, text) {
  if (text) return String(text)
  if (!code) return null
  return lookup(REASON, code, String(code).toLowerCase().replaceAll('_', ' '))
}

/** IKEA store classification (buClassification). */
export const STORE_KIND = Object.freeze({
  STORE: 'Negozio',
  SMALL: 'Negozio di città',
  PAOP: 'Punto di progettazione'
})

export function storeKindLabel (kind) {
  if (!kind) return null
  return lookup(STORE_KIND, kind, String(kind))
}

/** Commands queued for the scanner (db.CommandKind / CommandStatus). */
export const COMMAND_KIND = Object.freeze({
  refresh_stores: 'Aggiornamento dell\'elenco dei negozi',
  test_notification: 'Messaggio di prova'
})

export const COMMAND_STATUS = freeze({
  queued: { label: 'In attesa dello scanner', tone: 'primary', icon: 'clock' },
  running: { label: 'In corso', tone: 'primary', icon: 'arrow-repeat' },
  done: { label: 'Completato', tone: 'success', icon: 'check-circle' },
  failed: { label: 'Fallito', tone: 'danger', icon: 'x-octagon' },
  cancelled: { label: 'Annullato', tone: 'secondary', icon: 'slash-circle' }
})

export function commandStatusMeta (status) {
  return lookup(COMMAND_STATUS, status, { label: status ? String(status) : '—', tone: 'secondary', icon: 'question-circle' })
}

/** Event-log types (db.EventType): label, icon and category. */
export const EVENT = freeze({
  scan_queued: { label: 'Scansione richiesta', icon: 'hourglass', category: 'scan' },
  scan_started: { label: 'Scansione avviata', icon: 'play-circle', category: 'scan' },
  scan_finished: { label: 'Scansione terminata', icon: 'flag', category: 'scan' },
  scan_cancelled: { label: 'Scansione annullata', icon: 'slash-circle', category: 'scan' },
  offer_new: { label: 'Nuova offerta', icon: 'stars', category: 'offer' },
  offer_price_drop: { label: 'Calo di prezzo', icon: 'graph-down-arrow', category: 'offer' },
  offer_gone: { label: 'Offerta non più disponibile', icon: 'bag-x', category: 'offer' },
  offer_back: { label: 'Offerta di nuovo disponibile', icon: 'bag-check', category: 'offer' },
  notification_sent: { label: 'Notifica inviata', icon: 'send-check', category: 'notification' },
  notification_failed: { label: 'Notifica non inviata', icon: 'send-x', category: 'notification' },
  notifications_skipped: { label: 'Notifiche saltate', icon: 'bell-slash', category: 'notification' },
  watch_created: { label: 'Prodotto aggiunto', icon: 'plus-circle', category: 'config' },
  watch_updated: { label: 'Prodotto modificato', icon: 'pencil-square', category: 'config' },
  watch_deleted: { label: 'Prodotto eliminato', icon: 'trash', category: 'config' },
  store_updated: { label: 'Negozio modificato', icon: 'shop', category: 'config' },
  stores_refreshed: { label: 'Elenco dei negozi aggiornato', icon: 'arrow-repeat', category: 'config' },
  settings_updated: { label: 'Impostazioni modificate', icon: 'sliders', category: 'config' },
  recipient_created: { label: 'Destinatario aggiunto', icon: 'person-plus', category: 'notification' },
  recipient_updated: { label: 'Destinatario modificato', icon: 'person-gear', category: 'notification' },
  recipient_deleted: { label: 'Destinatario eliminato', icon: 'person-dash', category: 'notification' },
  command_queued: { label: 'Richiesta allo scanner', icon: 'send', category: 'system' },
  command_finished: { label: 'Richiesta completata', icon: 'check2-square', category: 'system' },
  legacy_imported: { label: 'Dati della versione precedente importati', icon: 'box-arrow-in-down', category: 'system' },
  history_pruned: { label: 'Pulizia automatica', icon: 'recycle', category: 'system' },
  scanner_started: { label: 'Scanner avviato', icon: 'power', category: 'system' },
  scanner_stopped: { label: 'Scanner fermato', icon: 'stop-circle', category: 'system' },
  gui_login: { label: 'Accesso alla console', icon: 'box-arrow-in-right', category: 'access' },
  gui_logout: { label: 'Uscita dalla console', icon: 'box-arrow-right', category: 'access' },
  gui_sessions_revoked: { label: 'Sessioni terminate', icon: 'person-x', category: 'access' },
  user_created: { label: 'Utente aggiunto', icon: 'person-plus', category: 'access' },
  user_updated: { label: 'Ruolo modificato', icon: 'person-gear', category: 'access' },
  user_deleted: { label: 'Utente eliminato', icon: 'person-dash', category: 'access' }
})

export const EVENT_CATEGORY = Object.freeze({
  scan: 'Scansioni',
  offer: 'Offerte',
  notification: 'Notifiche',
  config: 'Configurazione',
  access: 'Accessi',
  system: 'Sistema',
  other: 'Altro'
})

export function eventMeta (type) {
  return lookup(EVENT, type, Object.freeze({ label: type ? String(type) : 'Evento', icon: 'dot', category: 'other' }))
}

/** Field names of 422 validation errors ("Dati non validi: <campo>"). */
export const FIELD_NAMES = Object.freeze({
  q: 'ricerca',
  status: 'stato',
  query: 'nome del prodotto',
  match_mode: 'modalità',
  max_price: 'prezzo massimo',
  store_ids: 'negozi',
  enabled: 'attivo',
  note: 'nota',
  chat_id: 'ID chat',
  label: 'etichetta',
  watch_ids: 'prodotti',
  limit: 'righe',
  offset: 'pagina',
  email: 'e-mail',
  username: 'nome utente',
  role: 'ruolo',
  type: 'tipo',
  scan_interval_seconds: 'intervallo di scansione'
})

/** Scanner heartbeat (the "state" of the scanner view). */
export const SCANNER_STATE = freeze({
  online: { label: 'Scanner attivo', short: 'attivo', tone: 'success', icon: 'cpu' },
  stale: { label: 'Scanner in ritardo', short: 'in ritardo', tone: 'warning', icon: 'hourglass-split' },
  offline: { label: 'Scanner non raggiungibile', short: 'non raggiungibile', tone: 'danger', icon: 'exclamation-octagon' },
  never: { label: 'Scanner mai visto', short: 'mai visto', tone: 'warning', icon: 'question-diamond' }
})

export function scannerStateMeta (state) {
  return lookup(SCANNER_STATE, state, SCANNER_STATE.never)
}

/** What the scanner is doing (the "activity" of the scanner view). */
export const SCANNER_ACTIVITY = Object.freeze({
  starting: 'in avvio',
  idle: 'in attesa',
  scanning: 'scansione in corso',
  stopping: 'in arresto'
})

/** Live-update connection (core/live.js). */
export const LIVE_STATE = freeze({
  online: { label: 'In tempo reale', tone: 'success', icon: 'broadcast', title: 'Aggiornamenti in tempo reale attivi' },
  connecting: { label: 'Connessione…', tone: 'secondary', icon: 'arrow-repeat', title: 'Connessione agli aggiornamenti in corso' },
  offline: { label: 'Non in tempo reale', tone: 'warning', icon: 'wifi-off', title: 'Connessione persa: aggiornamento periodico finché non si riconnette' }
})

export const AUTH_METHOD = Object.freeze({
  token: 'Token',
  oauth: 'OAuth',
  bearer: 'Token Bearer'
})

export const ROLE = Object.freeze({
  admin: 'Amministratore',
  user: 'Utente'
})

/**
 * Console settings (api/settings): Italian label, help text and unit.
 * Units: minutes (stored in seconds), bool.
 */
export const APP_SETTINGS = freeze({
  scan_interval_seconds: {
    label: 'Intervallo tra le scansioni',
    unit: 'minutes',
    help: 'Ogni quanto lo scanner cerca le offerte di tutti i prodotti attivi.'
  },
  scans_paused: {
    label: 'Sospendi le scansioni pianificate',
    unit: 'bool',
    help: 'Le scansioni avviate a mano da questa console vengono eseguite comunque.'
  },
  notify_new_offers: {
    label: 'Notifica le nuove offerte',
    unit: 'bool',
    help: 'Un messaggio Telegram per ogni nuova offerta che corrisponde a un prodotto monitorato.'
  },
  notify_price_drops: {
    label: 'Notifica i cali di prezzo',
    unit: 'bool',
    help: 'Un messaggio quando un\'offerta già notificata costa meno di prima.'
  },
  send_photos: {
    label: 'Invia la foto del prodotto',
    unit: 'bool',
    help: 'Altrimenti i messaggi contengono solo il testo con il link.'
  }
})

export const SETTING_SOURCE = Object.freeze({
  default: 'Valore predefinito',
  console: 'Impostato nella console'
})

/**
 * Deployment settings published by the scanner (config.summary()): label
 * and unit for Sistema. Units: seconds, hours, days, bool, count, text.
 */
export const DEPLOY_SETTINGS = freeze({
  ikea_country: { label: 'Paese IKEA', unit: 'text' },
  ikea_language: { label: 'Lingua IKEA', unit: 'text' },
  ikea_timeout_seconds: { label: 'Timeout delle richieste a IKEA', unit: 'seconds' },
  ikea_max_retries: { label: 'Tentativi per richiesta a IKEA', unit: 'count' },
  ikea_request_delay_seconds: { label: 'Pausa tra le richieste a IKEA', unit: 'seconds' },
  ikea_page_size: { label: 'Risultati per pagina', unit: 'count' },
  ikea_max_pages: { label: 'Pagine massime per ricerca', unit: 'count' },
  ikea_proxy_configured: { label: 'Proxy verso IKEA', unit: 'bool' },
  scan_interval_default_seconds: { label: 'Intervallo predefinito', unit: 'seconds' },
  scan_on_start: { label: 'Scansione all\'avvio', unit: 'bool' },
  stores_refresh_hours: { label: 'Aggiornamento dell\'elenco dei negozi', unit: 'hours' },
  telegram_configured: { label: 'Bot Telegram configurato', unit: 'bool' },
  telegram_env_recipients: { label: 'Destinatari da variabili d\'ambiente', unit: 'count' },
  local_bot_api: { label: 'Bot API locale', unit: 'bool' },
  sqlite_journal_mode: { label: 'Journal di SQLite', unit: 'text' },
  scan_retention_days: { label: 'Conservazione delle scansioni', unit: 'days' },
  events_retention_days: { label: 'Conservazione di attività e notifiche', unit: 'days' },
  gone_offers_retention_days: { label: 'Conservazione delle offerte non più disponibili', unit: 'days' }
})

/** Overview warnings (api/overview "warnings" codes): where to fix them. */
export const WARNING = freeze({
  no_stores_enabled: { view: 'stores', action: 'Scegli i negozi', icon: 'shop' },
  no_watches: { view: 'watches', action: 'Aggiungi un prodotto', icon: 'bookmark-plus' },
  no_recipients: { view: 'notifications', action: 'Aggiungi un destinatario', icon: 'person-plus' },
  telegram_not_configured: { view: 'system', action: 'Vedi Sistema', icon: 'telegram' },
  scanner_offline: { view: 'system', action: 'Vedi Sistema', icon: 'exclamation-octagon' },
  scanner_never: { view: 'system', action: 'Vedi Sistema', icon: 'question-diamond' },
  scans_paused: { view: 'settings', action: 'Vedi Impostazioni', icon: 'pause-circle' }
})
