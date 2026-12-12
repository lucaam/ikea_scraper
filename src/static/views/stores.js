/*
 * Negozi (#/stores): the IKEA stores of the country, as the scanner last
 * downloaded them. Only the enabled ones are searched. "Aggiorna elenco"
 * asks the scanner for a fresh list (a command: the view waits for it).
 */
import { runAction } from '../core/actions.js'
import * as api from '../core/api.js'
import { toneBadge } from '../core/badges.js'
import { h, icon, internalLink, timeEl } from '../core/dom.js'
import { searchField, selectField } from '../core/filters.js'
import { fmtNumber } from '../core/format.js'
import { storeKindLabel } from '../core/labels.js'
import { href } from '../core/router.js'
import { dataTable } from '../core/table.js'
import { toast } from '../core/toast.js'
import { card, nextId, plural, storeName, waitForCommand } from '../core/ui.js'


const RELOAD_ON = ['stores_refreshed', 'store_updated', 'offer_new', 'offer_gone', 'offer_back', 'watch_created', 'watch_updated', 'watch_deleted']

export default function createView (ctx) {
  let rows = []
  let filterText = ''
  let filterState = ''
  const commandAbort = new AbortController()

  const refreshBtn = h('button', { type: 'button', class: 'btn btn-outline-primary btn-sm', data: { action: 'refresh-stores' } }, icon('cloud-download'), h('span', { class: 'ms-1', text: 'Aggiorna elenco' }))
  refreshBtn.addEventListener('click', async () => {
    const queued = await runAction(refreshBtn, () => api.post('api/stores/refresh', {}), { busyText: "Richiesta dell'elenco dei negozi" })
    if (!queued) return
    toast("Richiesta inviata: lo scanner scarica l'elenco dei negozi da IKEA", { tone: 'info' })
    refreshBtn.disabled = true
    try {
      const command = await waitForCommand(queued.command_id, { signal: commandAbort.signal })
      if (!command || ['queued', 'running'].includes(command.status)) {
        toast("Lo scanner non ha ancora aggiornato l'elenco: controlla che sia attivo", { tone: 'warning' })
      } else if (command.status === 'done') {
        const r = command.result || {}
        toast('Elenco aggiornato: ' + plural(r.total, 'negozio', 'negozi') + (r.added ? ', ' + plural(r.added, 'nuovo', 'nuovi') : ''), { tone: 'success' })
      } else {
        toast("Aggiornamento dell'elenco non riuscito" + (command.error ? ': ' + command.error : ''), { tone: 'danger' })
      }
    } finally {
      refreshBtn.disabled = false
      storesResource.load({ force: true })
    }
  })
  ctx.header({ title: 'Negozi', description: 'Lo scanner cerca le offerte solo nei negozi attivi.', actions: [refreshBtn] })

  const search = searchField({ label: 'Cerca', placeholder: 'Negozio o città', onInput: (value) => { filterText = value.toLowerCase(); render() } })
  search.classList.add('iks-field-grow')
  const stateField = selectField({
    label: 'Stato',
    allLabel: 'Tutti',
    options: [{ value: 'enabled', label: 'Attivi' }, { value: 'disabled', label: 'Non attivi' }],
    onChange: (value) => { filterState = value; render() }
  })
  const refreshed = h('p', { class: 'iks-muted mb-0 ms-auto', aria: { live: 'polite' } })

  async function toggle (input, store) {
    input.disabled = true
    try {
      await api.request('api/stores/' + encodeURIComponent(store.id), { method: 'PATCH', body: { enabled: input.checked } })
      toast(storeName(store.name, store.id) + (input.checked ? ' attivato' : ' disattivato'), { tone: 'success' })
      storesResource.load({ force: true })
    } catch (error) {
      input.checked = !input.checked
    } finally {
      input.disabled = false
    }
  }

  const table = dataTable({
    caption: 'Negozi IKEA',
    rowKey: (row) => row.id,
    empty: { icon: 'shop', title: 'Nessun negozio', text: "Lo scanner scarica l'elenco dei negozi da IKEA quando parte: usa \"Aggiorna elenco\" se non compare." },
    columns: [
      {
        key: 'name',
        label: 'Negozio',
        lead: true,
        render: (row) => h('div', { class: 'iks-watch-cell' },
          h('span', { class: 'iks-watch-name', text: storeName(row.name, row.id) }),
          h('span', { class: 'iks-offer-desc' }, 'n. ', h('span', { class: 'iks-mono', text: row.id })),
          row.in_catalogue === false ? toneBadge("Non più nell'elenco IKEA", 'warning', 'exclamation-triangle') : null)
      },
      { key: 'city', label: 'Città', render: (row) => row.city || null },
      { key: 'kind', label: 'Tipo', mobileHidden: true, render: (row) => storeKindLabel(row.kind) },
      {
        key: 'offers',
        label: 'Offerte disponibili',
        align: 'end',
        render: (row) => {
          const n = Number(row.offers_available) || 0
          return n ? internalLink(href('offers', { store: row.id }), fmtNumber(n), { title: 'Vedi le offerte di ' + storeName(row.name, row.id) }) : '0'
        }
      },
      { key: 'watches', label: 'Prodotti solo qui', align: 'end', mobileHidden: true, render: (row) => fmtNumber(row.watches || 0) },
      {
        key: 'enabled',
        label: 'Attivo',
        render: (row) => {
          const id = nextId('store-enabled')
          const input = h('input', { id, class: 'form-check-input', type: 'checkbox', role: 'switch', checked: Boolean(row.enabled), data: { action: 'toggle' } })
          input.addEventListener('change', () => toggle(input, row))
          return h('div', { class: 'form-check form-switch mb-0' }, input,
            h('label', { class: 'visually-hidden', for: id, text: (row.enabled ? 'Disattiva ' : 'Attiva ') + storeName(row.name, row.id) }))
        }
      }
    ]
  })

  function render () {
    const visible = rows.filter((row) => {
      if (filterState === 'enabled' && !row.enabled) return false
      if (filterState === 'disabled' && row.enabled) return false
      if (filterText) {
        const text = (String(row.name) + ' ' + String(row.city || '') + ' ' + String(row.id)).toLowerCase()
        if (!text.includes(filterText)) return false
      }
      return true
    })
    // the enabled stores first, then by name
    visible.sort((a, b) => Number(b.enabled) - Number(a.enabled) || storeName(a.name).localeCompare(storeName(b.name), 'it'))
    table.setRows(visible)
  }

  ctx.root.append(card('Negozi', null,
    h('div', { class: 'iks-toolbar', role: 'search', aria: { label: 'Filtri dei negozi' } }, search, stateField, refreshed),
    table.el))

  const storesResource = ctx.resource((signal) => api.get('api/stores', null, { signal }), {
    name: 'stores',
    primary: true,
    reloadOn: RELOAD_ON,
    minIntervalMs: 1500,
    onLoading: (loading) => { if (loading) table.setLoading() },
    onData: (data) => {
      rows = (data && data.items) || []
      const enabled = rows.filter((row) => row.enabled).length
      refreshed.replaceChildren(
        h('span', { text: plural(enabled, 'attivo', 'attivi') + ' su ' + plural(rows.length, 'negozio', 'negozi') }),
        data && data.refreshed_at ? h('span', null, ' · elenco aggiornato ', timeEl(data.refreshed_at)) : h('span', { text: ' · elenco mai scaricato' }))
      render()
    },
    onError: (error) => table.setError(error, () => storesResource.load({ force: true }))
  })

  return {
    show () {},
    dispose () { commandAbort.abort() }
  }
}
