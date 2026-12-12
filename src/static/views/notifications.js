/*
 * Notifiche (#/notifications): who gets the Telegram messages and what was
 * sent.
 *
 * - Destinatari: the chats added here (label, enable / disable, delete,
 *   "Invia messaggio di prova": a command the scanner runs, the view waits
 *   for its result) and the read-only ones of TELEGRAM_CHAT_IDS.
 * - Messaggi inviati: the notification log, with filters and pages.
 */
import { runAction } from '../core/actions.js'
import * as api from '../core/api.js'
import { chatIdLabel, enabledBadge, notificationKindBadge, notificationStatusBadge, offerLink, toneBadge } from '../core/badges.js'
import { confirmDialog, formDialog } from '../core/dialog.js'
import { h, icon, timeEl } from '../core/dom.js'
import { selectField } from '../core/filters.js'
import { fmtPrice } from '../core/format.js'
import { NOTIFICATION_KIND, NOTIFICATION_STATUS } from '../core/labels.js'
import { pageSizeSelect, pager } from '../core/pager.js'
import { setQuery } from '../core/router.js'
import { dataTable } from '../core/table.js'
import { getPref, setPref } from '../core/theme.js'
import { toast } from '../core/toast.js'
import { card, nextId, storeName, waitForCommand } from '../core/ui.js'


const PAGE_SIZES = [25, 50, 100]
const CHAT_PATTERN = '-?\\d{1,20}|@[A-Za-z][A-Za-z0-9_]{3,31}'

function pageSize () {
  const value = Number(getPref('page-size', '25'))
  return PAGE_SIZES.includes(value) ? value : 25
}

function readFilters (route) {
  const status = route.query.get('status') || ''
  const kind = route.query.get('kind') || ''
  return {
    status: Object.prototype.hasOwnProperty.call(NOTIFICATION_STATUS, status) ? status : '',
    kind: Object.prototype.hasOwnProperty.call(NOTIFICATION_KIND, kind) ? kind : '',
    offset: Math.max(0, Number(route.query.get('offset')) || 0)
  }
}

export default function createView (ctx) {
  let filters = readFilters(ctx.route())
  let limit = pageSize()
  let telegramConfigured = true
  const commandAbort = new AbortController()

  ctx.header({ title: 'Notifiche', description: 'I destinatari dei messaggi Telegram e i messaggi inviati.' })

  // ------------------------------------------------------------ recipients
  const telegramWarning = h('div', { class: 'alert alert-warning d-flex gap-2 align-items-start', role: 'status', hidden: true },
    icon('exclamation-triangle'),
    h('div', null,
      h('strong', { text: 'Bot Telegram non configurato. ' }),
      h('span', { text: 'Imposta TELEGRAM_BOT_TOKEN nello scanner: finché manca, le offerte vengono registrate ma nessun messaggio viene inviato.' })))

  const chatInput = h('input', {
    class: 'form-control form-control-sm iks-mono',
    type: 'text',
    name: 'chat_id',
    placeholder: '123456789 o @canale',
    attrs: { required: true, pattern: CHAT_PATTERN, maxlength: 33, autocomplete: 'off', spellcheck: 'false' }
  })
  const labelInput = h('input', { class: 'form-control form-control-sm', type: 'text', name: 'label', placeholder: 'Facoltativa', attrs: { maxlength: 100, autocomplete: 'off' } })
  const chatId = nextId('chat')
  const labelId = nextId('label')
  chatInput.id = chatId
  labelInput.id = labelId
  const addBtn = h('button', { type: 'submit', class: 'btn btn-sm btn-primary', data: { action: 'add-recipient' } }, icon('person-plus'), h('span', { class: 'ms-1', text: 'Aggiungi' }))
  const addError = h('p', { class: 'iks-form-error w-100 mb-0', role: 'alert', hidden: true })
  const addForm = h('form', { class: 'iks-inline-form', attrs: { novalidate: true }, aria: { label: 'Aggiungi un destinatario' } },
    h('div', { class: 'iks-field' }, h('label', { class: 'form-label', for: chatId, text: 'ID della chat' }), chatInput),
    h('div', { class: 'iks-field' }, h('label', { class: 'form-label', for: labelId, text: 'Etichetta' }), labelInput),
    addBtn, addError)
  addForm.addEventListener('submit', async (event) => {
    event.preventDefault()
    addError.hidden = true
    const value = chatInput.value.trim()
    chatInput.value = value
    if (!chatInput.checkValidity()) {
      chatInput.classList.add('is-invalid')
      chatInput.setAttribute('aria-invalid', 'true')
      addError.textContent = "L'ID della chat è un numero (negativo per i gruppi) oppure @nomecanale."
      addError.hidden = false
      chatInput.focus()
      return
    }
    chatInput.classList.remove('is-invalid')
    chatInput.removeAttribute('aria-invalid')
    const created = await runAction(addBtn, () => api.post('api/recipients', { chat_id: value, label: labelInput.value.trim() || null }, { quiet: true }).catch((error) => {
      addError.textContent = (error && error.detail) || 'Aggiunta non riuscita'
      addError.hidden = false
      error.toasted = true
      throw error
    }), { success: () => 'Destinatario aggiunto' })
    if (created) {
      chatInput.value = ''
      labelInput.value = ''
      recipients.load({ force: true })
    }
  })

  async function sendTest (button, chat) {
    if (!telegramConfigured) {
      toast('Il bot Telegram non è configurato: imposta TELEGRAM_BOT_TOKEN nello scanner', { tone: 'warning' })
      return
    }
    const queued = await runAction(button, () => api.post('api/recipients/test', { chat_id: chat }), { busyText: 'Invio del messaggio di prova' })
    if (!queued) return
    toast('Messaggio di prova in coda: lo scanner lo invia a breve', { tone: 'info' })
    button.disabled = true
    try {
      const command = await waitForCommand(queued.command_id, { signal: commandAbort.signal })
      if (!command || ['queued', 'running'].includes(command.status)) {
        toast('Lo scanner non ha ancora inviato il messaggio di prova: controlla che sia attivo', { tone: 'warning' })
      } else if (command.status === 'done') {
        toast('Messaggio di prova inviato a ' + chat, { tone: 'success' })
      } else {
        toast('Messaggio di prova non inviato' + (command.error ? ': ' + command.error : ''), { tone: 'danger' })
      }
    } finally {
      button.disabled = false
      recipients.load({ force: true })
      log.load({ force: true })
    }
  }

  async function editLabel (recipient) {
    const id = nextId('edit-label')
    const input = h('input', { id, class: 'form-control', type: 'text', name: 'label', value: recipient.label || '', attrs: { maxlength: 100, autocomplete: 'off' } })
    const ok = await formDialog({
      title: 'Etichetta di ' + recipient.chat_id,
      body: h('div', null, h('label', { class: 'form-label', for: id, text: 'Etichetta' }), input, h('p', { class: 'iks-help', text: 'Lascia vuoto per toglierla.' })),
      submitLabel: 'Salva',
      onSubmit: async () => {
        try {
          await api.request('api/recipients/' + encodeURIComponent(recipient.id), { method: 'PATCH', body: { label: input.value.trim() || null }, quiet: true })
          return true
        } catch (error) {
          return (error && error.detail) || 'Salvataggio non riuscito'
        }
      }
    })
    if (ok) recipients.load({ force: true })
  }

  async function toggle (input, recipient) {
    input.disabled = true
    try {
      await api.request('api/recipients/' + encodeURIComponent(recipient.id), { method: 'PATCH', body: { enabled: input.checked } })
      toast(recipient.chat_id + (input.checked ? ' riceverà le notifiche' : ' non riceverà più le notifiche'), { tone: 'success' })
      recipients.load({ force: true })
    } catch (error) {
      input.checked = !input.checked
    } finally {
      input.disabled = false
    }
  }

  async function remove (recipient) {
    const ok = await confirmDialog({
      title: 'Eliminare il destinatario?',
      message: (recipient.label ? recipient.label + ' (' + recipient.chat_id + ')' : recipient.chat_id) + ' non riceverà più le notifiche.',
      confirmLabel: 'Elimina',
      tone: 'danger'
    })
    if (!ok) return
    try {
      await api.del('api/recipients/' + encodeURIComponent(recipient.id))
      toast('Destinatario eliminato', { tone: 'success' })
      recipients.load({ force: true })
    } catch (error) { /* toasted */ }
  }

  const recipientTable = dataTable({
    caption: 'Destinatari',
    rowKey: (row) => row.source + ':' + (row.id || row.chat_id),
    empty: { icon: 'people', title: 'Nessun destinatario', text: "Aggiungi l'ID di una chat Telegram: scrivi al bot e usa l'ID del tuo utente, oppure aggiungi il bot a un gruppo." },
    columns: [
      { key: 'chat', label: 'Chat', lead: true, render: (row) => chatIdLabel(row.chat_id, row.label) },
      {
        key: 'source',
        label: 'Origine',
        render: (row) => row.source === 'environment'
          ? toneBadge("Variabile d'ambiente", 'info', 'lock')
          : toneBadge('Console', 'secondary', 'window')
      },
      {
        key: 'status',
        label: 'Ultimo invio',
        render: (row) => {
          if (row.source === 'environment') return h('span', { class: 'iks-muted', text: 'gestito dal deployment' })
          const parts = []
          if (row.last_sent_at) parts.push(h('span', null, 'inviato ', timeEl(row.last_sent_at)))
          if (row.last_error && (!row.last_sent_at || String(row.last_error_at) > String(row.last_sent_at))) {
            parts.push(h('span', { class: 'text-danger-emphasis small', text: 'Errore: ' + row.last_error }))
          }
          return parts.length ? h('div', { class: 'd-flex flex-column' }, ...parts) : h('span', { class: 'iks-muted', text: 'mai' })
        }
      },
      {
        key: 'enabled',
        label: 'Attivo',
        render: (row) => {
          if (row.source === 'environment') return enabledBadge(true)
          const id = nextId('rcp-enabled')
          const input = h('input', { id, class: 'form-check-input', type: 'checkbox', role: 'switch', checked: Boolean(row.enabled), data: { action: 'toggle' } })
          input.addEventListener('change', () => toggle(input, row))
          return h('div', { class: 'form-check form-switch mb-0' }, input, h('label', { class: 'visually-hidden', for: id, text: (row.enabled ? 'Disattiva ' : 'Attiva ') + row.chat_id }))
        }
      },
      {
        key: 'actions',
        label: '',
        render: (row) => {
          const test = h('button', { type: 'button', class: 'btn btn-sm btn-outline-primary', data: { action: 'test' }, aria: { label: 'Invia un messaggio di prova a ' + row.chat_id }, title: 'Invia un messaggio di prova' }, icon('send'), h('span', { class: 'ms-1 d-none d-md-inline', text: 'Prova' }))
          test.addEventListener('click', () => sendTest(test, row.chat_id))
          if (row.source === 'environment') return h('div', { class: 'iks-row-actions' }, test)
          const edit = h('button', { type: 'button', class: 'btn btn-sm btn-outline-secondary', data: { action: 'edit' }, aria: { label: "Modifica l'etichetta di " + row.chat_id }, title: "Modifica l'etichetta" }, icon('pencil'))
          edit.addEventListener('click', () => editLabel(row))
          const del = h('button', { type: 'button', class: 'btn btn-sm btn-outline-danger', data: { action: 'delete' }, aria: { label: 'Elimina ' + row.chat_id }, title: 'Elimina' }, icon('trash'))
          del.addEventListener('click', () => remove(row))
          return h('div', { class: 'iks-row-actions' }, test, edit, del)
        }
      }
    ]
  })

  // ------------------------------------------------------------------- log
  const statusField = selectField({
    label: 'Esito',
    allLabel: 'Tutti',
    options: Object.entries(NOTIFICATION_STATUS).map(([value, meta]) => ({ value, label: meta.label })),
    value: filters.status,
    onChange: (value) => setQuery({ status: value || null, offset: null })
  })
  const kindField = selectField({
    label: 'Tipo',
    allLabel: 'Tutti',
    options: Object.entries(NOTIFICATION_KIND).map(([value, meta]) => ({ value, label: meta.label })),
    value: filters.kind,
    onChange: (value) => setQuery({ kind: value || null, offset: null })
  })
  const logTable = dataTable({
    caption: 'Messaggi inviati',
    rowKey: (row) => row.id,
    empty: { icon: 'bell', title: 'Nessun messaggio', text: 'I messaggi compaiono qui appena lo scanner ne invia uno.' },
    columns: [
      { key: 'when', label: 'Quando', class: 'iks-nowrap', render: (row) => timeEl(row.created_at) },
      { key: 'kind', label: 'Tipo', render: (row) => notificationKindBadge(row.kind) },
      {
        key: 'offer',
        label: 'Offerta',
        render: (row) => row.offer_id
          ? h('div', { class: 'd-flex flex-column' }, offerLink(row.offer_id, row.title || '#' + row.offer_id),
            h('span', { class: 'iks-offer-desc', text: [row.store_name ? storeName(row.store_name, row.store_id) : null, row.price !== null && row.price !== undefined ? fmtPrice(row.price) : null].filter(Boolean).join(' · ') }))
          : h('span', { class: 'iks-muted', text: row.title || '—' })
      },
      { key: 'chat', label: 'Destinatario', render: (row) => chatIdLabel(row.chat_id, row.recipient_label) },
      { key: 'status', label: 'Esito', render: (row) => h('div', { class: 'd-flex flex-column gap-1 align-items-start' }, notificationStatusBadge(row.status), row.error ? h('span', { class: 'text-danger-emphasis small', text: row.error }) : null) }
    ]
  })
  const paging = pager({ label: 'Pagine dei messaggi', onChange: (offset) => setQuery({ offset: offset || null }, { replace: false }) })
  const sizeSelect = pageSizeSelect({
    value: limit,
    options: PAGE_SIZES,
    onChange: (value) => {
      setPref('page-size', value)
      limit = value
      setQuery({ offset: null })
      log.load({ force: true })
    }
  })

  ctx.root.append(
    card('Destinatari', { subtitle: 'Ogni nuova offerta e ogni calo di prezzo vengono inviati a tutti i destinatari attivi.' },
      telegramWarning, addForm, h('div', { class: 'mt-3' }, recipientTable.el)),
    card('Messaggi inviati', null,
      h('div', { class: 'iks-toolbar', role: 'search', aria: { label: 'Filtri dei messaggi' } }, statusField, kindField),
      logTable.el,
      h('div', { class: 'iks-list-footer' }, paging.el, sizeSelect)))

  const recipients = ctx.resource((signal) => api.get('api/recipients', null, { signal }), {
    name: 'recipients',
    primary: true,
    reloadOn: ['recipient_created', 'recipient_updated', 'recipient_deleted', 'notification_sent', 'notification_failed'],
    minIntervalMs: 1500,
    onLoading: (loading) => { if (loading) recipientTable.setLoading() },
    onData: (data) => {
      telegramConfigured = data.telegram_configured !== false
      telegramWarning.hidden = telegramConfigured
      const env = (data.env || []).map((item) => ({ ...item, source: 'environment' }))
      const consoleItems = (data.items || []).map((item) => ({ ...item, source: item.source || 'console' }))
      recipientTable.setRows([...consoleItems, ...env])
    },
    onError: (error) => recipientTable.setError(error, () => recipients.load({ force: true }))
  })

  const log = ctx.resource((signal) => api.get('api/notifications', {
    status: filters.status || null, kind: filters.kind || null, limit, offset: filters.offset
  }, { signal }), {
    name: 'notifications',
    primary: true,
    reloadOn: ['notification_sent', 'notification_failed', 'history_pruned'],
    minIntervalMs: 1500,
    onLoading: (loading) => { if (loading) logTable.setLoading() },
    onData: (data) => {
      logTable.setRows(data.items || [])
      paging.update({ total: data.total, offset: data.offset ?? filters.offset, limit: data.limit || limit })
    },
    onError: (error) => logTable.setError(error, () => log.load({ force: true }))
  })

  return {
    show (route) {
      const next = readFilters(route)
      const changed = JSON.stringify(next) !== JSON.stringify(filters)
      filters = next
      statusField.setValue(filters.status)
      kindField.setValue(filters.kind)
      if (changed) log.load({ force: true })
    },
    dispose () { commandAbort.abort() }
  }
}
