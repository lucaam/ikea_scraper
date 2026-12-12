/*
 * Attività (#/activity): the event log (api/events), newest first, grouped
 * by day, with category filters (the "cat" query key) and "Mostra altri"
 * (before_id). New events arrive over the WebSocket and reload the list.
 * Every event has an Italian sentence built from its payload, and the raw
 * payload under "Dettagli".
 */
import * as api from '../core/api.js'
import { offerLink, scanLink, watchLink } from '../core/badges.js'
import { emptyState, errorState, h, icon, loadStylesheet, pii } from '../core/dom.js'
import { fmtDay, fmtNumber, fmtPrice, fmtSeconds, fmtTime } from '../core/format.js'
import {
  APP_SETTINGS, COMMAND_KIND, EVENT, EVENT_CATEGORY, eventMeta, notificationKindMeta, scanStatusMeta, scanTriggerMeta
} from '../core/labels.js'
import { setQuery } from '../core/router.js'
import { card, plural } from '../core/ui.js'

loadStylesheet('static/views/activity.css')

const PAGE = 100
const CATEGORIES = Object.keys(EVENT_CATEGORY).filter((key) => key !== 'other')

function typesOf (categories) {
  return Object.entries(EVENT).filter(([, meta]) => categories.includes(meta.category)).map(([type]) => type)
}

function readCategories (route) {
  return String(route.query.get('cat') || '').split(',').filter((item) => CATEGORIES.includes(item))
}

function actor (payload) {
  const who = payload && payload.actor
  if (!who) return null
  const text = String(who).replace(/^gui:oauth:/, '').replace(/^gui:token$/, 'amministratore (token)').replace(/^gui:bearer$/, 'API (token)')
  return pii(h('span', { class: 'iks-activity-actor', text }))
}

function by (payload) {
  const who = actor(payload)
  return who ? [' da ', who] : []
}

function changesText (changes) {
  if (!changes || typeof changes !== 'object') return ''
  const labels = { query: 'nome', match_mode: 'modalità', max_price: 'prezzo massimo', store_ids: 'negozi', enabled: 'stato', note: 'nota', label: 'etichetta' }
  return Object.keys(changes).map((key) => (APP_SETTINGS[key] ? APP_SETTINGS[key].label.toLowerCase() : labels[key] || key)).join(', ')
}

/** The Italian sentence of an event (nodes). */
export function sentence (event) {
  const p = event.payload || {}
  const run = p.run_id ? scanLink(p.run_id, '#' + p.run_id) : '#?'
  switch (event.type) {
    case 'scan_queued':
      return ['Scansione ', run, Array.isArray(p.watch_ids) ? ' di ' + plural(p.watch_ids.length, 'prodotto', 'prodotti') : '', ' richiesta', ...by(p)]
    case 'scan_started':
      return ['Scansione ', run, ' avviata (' + scanTriggerMeta(p.trigger).label.toLowerCase() + ')']
    case 'scan_finished': {
      const parts = [scanStatusMeta(p.status).label.toLowerCase()]
      if (p.new_offers) parts.push(plural(p.new_offers, 'nuova offerta', 'nuove offerte'))
      if (p.notifications_sent) parts.push(plural(p.notifications_sent, 'notifica', 'notifiche'))
      if (p.errors) parts.push(plural(p.errors, 'errore', 'errori'))
      if (p.duration_seconds !== null && p.duration_seconds !== undefined) parts.push(fmtSeconds(p.duration_seconds))
      return ['Scansione ', run, ': ' + parts.join(', ')]
    }
    case 'scan_cancelled':
      return ['Scansione ', run, ' annullata', ...by(p)]
    case 'offer_new':
    case 'offer_gone':
    case 'offer_back':
      return [p.offer_id ? offerLink(p.offer_id, p.title || '#' + p.offer_id) : (p.title || 'Offerta'),
        p.price !== null && p.price !== undefined ? ' a ' + fmtPrice(p.price) : '', p.query ? ' (' + p.query + ')' : '']
    case 'offer_price_drop':
      return [p.offer_id ? offerLink(p.offer_id, p.title || '#' + p.offer_id) : (p.title || 'Offerta'),
        p.old_price !== undefined && p.price !== undefined ? ': da ' + fmtPrice(p.old_price) + ' a ' + fmtPrice(p.price) : '']
    case 'notification_sent':
    case 'notification_failed':
      return [notificationKindMeta(p.kind).label, ' a ', pii(h('span', { class: 'iks-mono', text: String(p.chat_id || '?') })),
        p.offer_id ? [' per ', offerLink(p.offer_id, '#' + p.offer_id)] : '',
        p.error ? h('span', { class: 'text-danger-emphasis', text: ': ' + p.error }) : '']
    case 'notifications_skipped':
      return [plural(p.offers, 'offerta non notificata', 'offerte non notificate'), p.reason ? ' (' + p.reason + ')' : '']
    case 'watch_created':
    case 'watch_deleted':
      return [p.watch_id && event.type === 'watch_created' ? watchLink(p.watch_id, p.query || '#' + p.watch_id) : '"' + (p.query || '?') + '"', ...by(p)]
    case 'watch_updated':
      return [p.watch_id ? watchLink(p.watch_id, '#' + p.watch_id) : 'Prodotto', changesText(p.changes) ? ': ' + changesText(p.changes) : '', ...by(p)]
    case 'store_updated':
      return ['Negozio ' + (p.store_id || '?') + (p.enabled === true ? ' attivato' : p.enabled === false ? ' disattivato' : ' modificato'), ...by(p)]
    case 'stores_refreshed':
      return [plural(p.total, 'negozio', 'negozi') + (p.added ? ', ' + plural(p.added, 'nuovo', 'nuovi') : '') + (p.missing ? ', ' + plural(p.missing, 'non più nell\'elenco', 'non più nell\'elenco') : '')]
    case 'settings_updated':
      return [changesText(p.changes) || 'Impostazioni', ...by(p)]
    case 'recipient_created':
    case 'recipient_updated':
    case 'recipient_deleted':
      return [p.chat_id ? pii(h('span', { class: 'iks-mono', text: String(p.chat_id) })) : 'Destinatario #' + (p.recipient_id || '?'),
        p.changes ? ': ' + changesText(p.changes) : '', ...by(p)]
    case 'command_queued':
    case 'command_finished':
      return [COMMAND_KIND[p.kind] || p.kind || 'Richiesta', p.status ? ' (' + (p.status === 'done' ? 'completata' : p.status === 'failed' ? 'non riuscita' : p.status) + ')' : '',
        p.error ? h('span', { class: 'text-danger-emphasis', text: ': ' + p.error }) : '', ...by(p)]
    case 'history_pruned': {
      const counts = Object.entries(p).filter(([, value]) => Number(value) > 0).map(([key, value]) => fmtNumber(value) + ' ' + key.replaceAll('_', ' '))
      return [counts.length ? 'Eliminati: ' + counts.join(', ') : 'Nessuna riga eliminata']
    }
    case 'legacy_imported': {
      const counts = Object.entries(p).filter(([, value]) => typeof value === 'number' && value > 0).map(([key, value]) => fmtNumber(value) + ' ' + key.replaceAll('_', ' '))
      return [counts.length ? counts.join(', ') : 'Dati importati']
    }
    case 'scanner_started':
    case 'scanner_stopped':
      return [p.version ? 'versione ' + p.version : '']
    case 'gui_login':
      return [p.who ? pii(h('span', { text: String(p.who) })) : 'Accesso', p.auth ? ' (' + (p.auth === 'oauth' ? 'OAuth' : 'token') + ')' : '', p.client ? ' da ' + p.client : '']
    case 'gui_logout':
    case 'gui_sessions_revoked':
      return [Array.isArray(p.session_ids) ? plural(p.session_ids.length, 'sessione', 'sessioni') : 'Sessione', ...by(p)]
    case 'user_created':
    case 'user_updated':
    case 'user_deleted':
      return [p.email ? pii(h('span', { text: String(p.email) })) : 'Utente #' + (p.user_id || '?'), p.role ? ' (' + (p.role === 'admin' ? 'amministratore' : 'utente') + ')' : '', ...by(p)]
    default:
      return ['']
  }
}

export default function createView (ctx) {
  let categories = readCategories(ctx.route())
  let items = []
  let total = null
  let more = false

  ctx.header({ title: 'Attività', description: 'Tutto quello che è successo: scansioni, offerte, notifiche e modifiche fatte dagli amministratori.' })

  const chips = CATEGORIES.map((category) => {
    const btn = h('button', { type: 'button', class: 'iks-chip', aria: { pressed: categories.includes(category) ? 'true' : 'false' }, data: { value: category } },
      h('span', { text: EVENT_CATEGORY[category] }))
    btn.addEventListener('click', () => {
      const next = categories.includes(category) ? categories.filter((c) => c !== category) : [...categories, category]
      setQuery({ cat: next.length ? next : null })
    })
    return btn
  })
  const chipGroup = h('div', { class: 'iks-chips', role: 'group', aria: { label: 'Categorie' } }, ...chips)
  const totalText = h('p', { class: 'iks-muted mb-0 ms-auto', aria: { live: 'polite' } })
  const list = h('div', { class: 'iks-activity-list' })
  const moreBtn = h('button', { type: 'button', class: 'btn btn-sm btn-outline-secondary', hidden: true, text: 'Mostra altri', data: { action: 'more' } })
  moreBtn.addEventListener('click', () => loadMore())

  ctx.root.append(card('Registro attività', null,
    h('div', { class: 'iks-toolbar' }, h('div', null, h('p', { class: 'form-label mb-1', text: 'Mostra solo' }), chipGroup), totalText),
    list, h('div', { class: 'iks-list-footer justify-content-center' }, moreBtn)))

  function renderList () {
    if (!items.length) {
      list.replaceChildren(emptyState({ icon: 'journal-text', title: 'Nessuna attività', text: categories.length ? 'Nessun evento per le categorie scelte.' : 'Gli eventi compaiono qui man mano che succedono.' }))
      moreBtn.hidden = true
      return
    }
    const groups = []
    let current = null
    for (const event of items) {
      const day = fmtDay(event.created_at)
      if (!current || current.day !== day) {
        current = { day, events: [] }
        groups.push(current)
      }
      current.events.push(event)
    }
    list.replaceChildren(...groups.map((group) => h('section', { class: 'iks-activity-day' },
      h('h3', { class: 'iks-activity-day-title', text: group.day }),
      h('ol', { class: 'iks-activity-items' }, ...group.events.map((event) => {
        const meta = eventMeta(event.type)
        const details = h('details', { class: 'iks-activity-details' },
          h('summary', { text: 'Dettagli' }),
          h('pre', { class: 'iks-pre', text: JSON.stringify(event.payload || {}, null, 2) }))
        return h('li', { class: 'iks-activity-item', data: { type: event.type, key: String(event.id) } },
          h('span', { class: 'iks-activity-time', title: event.created_at, text: fmtTime(event.created_at) }),
          h('span', { class: ['iks-activity-type', 'iks-activity-cat-' + meta.category] }, icon(meta.icon)),
          h('div', { class: 'iks-activity-text' },
            h('p', { class: 'iks-activity-sentence' }, h('strong', { text: meta.label }), ' · ', ...sentence(event).flat()),
            details))
      })))))
    moreBtn.hidden = !more
  }

  function query (beforeId) {
    return { type: categories.length ? typesOf(categories) : null, before_id: beforeId || null, limit: PAGE }
  }

  async function loadMore () {
    const last = items[items.length - 1]
    if (!last) return
    moreBtn.disabled = true
    try {
      const data = await api.get('api/events', query(last.id))
      const next = (data && data.items) || []
      items = items.concat(next)
      more = next.length >= PAGE
      renderList()
    } catch (error) { /* toasted */ } finally {
      moreBtn.disabled = false
    }
  }

  const events = ctx.resource((signal) => api.get('api/events', query(null), { signal }), {
    name: 'events',
    primary: true,
    reloadOn: (event) => !categories.length || categories.includes(eventMeta(event.type).category),
    minIntervalMs: 2000,
    onData: (data) => {
      items = (data && data.items) || []
      total = data && data.total !== undefined ? data.total : null
      more = items.length >= PAGE
      totalText.textContent = total !== null ? plural(total, 'evento', 'eventi') : ''
      renderList()
    },
    onError: (error) => list.replaceChildren(errorState(error, () => events.load({ force: true })))
  })

  return {
    show (route) {
      const next = readCategories(route)
      if (next.join(',') !== categories.join(',')) {
        categories = next
        for (const chip of chips) chip.setAttribute('aria-pressed', categories.includes(chip.dataset.value) ? 'true' : 'false')
        events.load({ force: true })
      }
    }
  }
}
