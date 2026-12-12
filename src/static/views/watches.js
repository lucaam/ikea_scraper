/*
 * Prodotti (#/watches): the products the scanner looks for. Add, edit,
 * enable / disable, delete (confirmed), "Scansiona ora" for one product and
 * links to its offers and its drawer (?watch=<id>).
 */
import { runAction } from '../core/actions.js'
import * as api from '../core/api.js'
import { matchModeBadge, resultStatusBadge, watchLink } from '../core/badges.js'
import { confirmDialog } from '../core/dialog.js'
import { h, icon, internalLink, loadStylesheet, timeEl } from '../core/dom.js'
import { searchField, selectField } from '../core/filters.js'
import { fmtNumber, fmtPrice } from '../core/format.js'
import { menuButton } from '../core/menu.js'
import { href, openOverlay } from '../core/router.js'
import { dataTable } from '../core/table.js'
import { toast } from '../core/toast.js'
import { card, nextId, plural, storeName } from '../core/ui.js'
import { editWatch } from './watch-form.js'

loadStylesheet('static/views/watches.css')

const RELOAD_ON = ['watch_created', 'watch_updated', 'watch_deleted', 'scan_finished', 'offer_new', 'offer_gone', 'offer_back', 'stores_refreshed', 'store_updated']

/** "Tutti i negozi attivi" or the chosen store names. */
export function storesText (watch, storesById) {
  if (!Array.isArray(watch.store_ids)) return 'Tutti i negozi attivi'
  const names = watch.store_ids.map((id) => {
    const store = storesById.get(String(id))
    return store ? storeName(store.name, id) : 'Negozio ' + id
  })
  if (names.length <= 2) return names.join(', ')
  return names.slice(0, 2).join(', ') + ' e altri ' + (names.length - 2)
}

export async function scanWatch (button, watch) {
  return runAction(button, () => api.post('api/scans', { watch_ids: [watch.id] }), {
    busyText: 'Richiesta della scansione in corso',
    success: (res) => res && res.created === false
      ? 'Una scansione di "' + watch.query + '" è già in coda'
      : 'Scansione di "' + watch.query + '" richiesta'
  })
}

export async function deleteWatch (watch) {
  const ok = await confirmDialog({
    title: 'Eliminare "' + watch.query + '"?',
    message: 'Il prodotto non verrà più cercato. Le offerte già trovate restano nell\'elenco delle offerte.',
    confirmLabel: 'Elimina',
    tone: 'danger'
  })
  if (!ok) return false
  try {
    await api.del('api/watches/' + encodeURIComponent(watch.id))
    toast('"' + watch.query + '" eliminato', { tone: 'success' })
    return true
  } catch (error) {
    return false
  }
}

export default function createView (ctx) {
  let stores = []
  let storesById = new Map()
  let rows = []
  let filterText = ''
  let filterState = ''

  const addBtn = h('button', { type: 'button', class: 'btn btn-primary btn-sm', data: { action: 'add-watch' } }, icon('plus-lg'), h('span', { class: 'ms-1', text: 'Aggiungi un prodotto' }))
  addBtn.addEventListener('click', async () => {
    const saved = await editWatch({ watch: null, stores })
    if (saved) {
      toast('Prodotto aggiunto: verrà cercato alla prossima scansione', { tone: 'success' })
      watches.load({ force: true })
    }
  })
  ctx.header({ title: 'Prodotti', description: 'I prodotti che lo scanner cerca tra le offerte dei negozi attivi.', actions: [addBtn] })

  const search = searchField({ label: 'Cerca', placeholder: 'Nome del prodotto', onInput: (value) => { filterText = value.toLowerCase(); render() } })
  search.classList.add('iks-field-grow')
  const stateField = selectField({
    label: 'Stato',
    allLabel: 'Tutti',
    options: [{ value: 'enabled', label: 'Attivi' }, { value: 'disabled', label: 'Disattivati' }],
    onChange: (value) => { filterState = value; render() }
  })
  const summary = h('p', { class: 'iks-muted mb-0 ms-auto', aria: { live: 'polite' } })

  async function toggle (input, watch) {
    input.disabled = true
    try {
      await api.request('api/watches/' + encodeURIComponent(watch.id), { method: 'PATCH', body: { enabled: input.checked } })
      toast('"' + watch.query + '" ' + (input.checked ? 'attivato' : 'disattivato'), { tone: 'success' })
      watches.load({ force: true })
    } catch (error) {
      input.checked = !input.checked
    } finally {
      input.disabled = false
    }
  }

  const table = dataTable({
    caption: 'Prodotti monitorati',
    rowKey: (row) => row.id,
    empty: {
      icon: 'bookmark-star',
      title: 'Nessun prodotto',
      text: 'Aggiungi il nome di un prodotto IKEA: lo scanner ti avvisa quando compare tra le offerte dei negozi attivi.'
    },
    columns: [
      {
        key: 'query',
        label: 'Prodotto',
        lead: true,
        render: (row) => h('div', { class: 'iks-watch-cell' },
          watchLink(row.id, row.query, 'iks-watch-name'),
          row.note ? h('span', { class: 'iks-offer-desc', text: row.note }) : null)
      },
      { key: 'mode', label: 'Modalità', mobileHidden: true, render: (row) => matchModeBadge(row.match_mode) },
      { key: 'max_price', label: 'Prezzo massimo', render: (row) => (row.max_price === null || row.max_price === undefined ? 'nessuno' : fmtPrice(row.max_price)) },
      { key: 'stores', label: 'Negozi', render: (row) => storesText(row, storesById) },
      {
        key: 'offers',
        label: 'Offerte disponibili',
        align: 'end',
        render: (row) => {
          const n = Number(row.stats && row.stats.offers_available) || 0
          return n ? internalLink(href('offers', { watch: row.id }), fmtNumber(n), { title: 'Vedi le offerte di ' + row.query }) : '0'
        }
      },
      {
        key: 'last_scan',
        label: 'Ultima ricerca',
        render: (row) => row.last_scan_at
          ? h('span', { class: 'd-inline-flex flex-column gap-1 align-items-start' }, resultStatusBadge(row.last_scan_status), timeEl(row.last_scan_at))
          : h('span', { class: 'iks-muted', text: 'mai' })
      },
      {
        key: 'enabled',
        label: 'Attivo',
        render: (row) => {
          const id = nextId('watch-enabled')
          const input = h('input', { id, class: 'form-check-input', type: 'checkbox', role: 'switch', checked: Boolean(row.enabled), data: { action: 'toggle' } })
          input.addEventListener('change', () => toggle(input, row))
          return h('div', { class: 'form-check form-switch mb-0' }, input,
            h('label', { class: 'visually-hidden', for: id, text: (row.enabled ? 'Disattiva ' : 'Attiva ') + row.query }))
        }
      },
      {
        key: 'actions',
        label: '',
        render: (row) => {
          const scanBtn = h('button', { type: 'button', class: 'btn btn-sm btn-outline-primary', title: 'Scansiona ora', aria: { label: 'Scansiona ora ' + row.query }, data: { action: 'scan' }, disabled: !row.enabled }, icon('arrow-repeat'))
          scanBtn.addEventListener('click', () => scanWatch(scanBtn, row))
          const menu = menuButton({
            ariaLabel: 'Azioni per ' + row.query,
            icon: 'three-dots',
            items: [
              { label: 'Modifica', icon: 'pencil', onSelect: () => edit(row) },
              { label: 'Dettagli', icon: 'info-circle', onSelect: () => openOverlay('watch', row.id) },
              { label: 'Vedi le offerte', icon: 'tags', onSelect: () => { location.hash = href('offers', { watch: row.id, status: 'all' }) } },
              { label: 'Elimina', icon: 'trash', danger: true, onSelect: async () => { if (await deleteWatch(row)) watches.load({ force: true }) } }
            ]
          })
          return h('div', { class: 'iks-row-actions' }, scanBtn, menu)
        }
      }
    ]
  })

  async function edit (watch) {
    const saved = await editWatch({ watch, stores })
    if (saved) {
      toast('Prodotto salvato', { tone: 'success' })
      watches.load({ force: true })
    }
  }

  function render () {
    const visible = rows.filter((row) => {
      if (filterState === 'enabled' && !row.enabled) return false
      if (filterState === 'disabled' && row.enabled) return false
      if (filterText && !String(row.query).toLowerCase().includes(filterText) && !String(row.note || '').toLowerCase().includes(filterText)) return false
      return true
    })
    table.setRows(visible)
    const enabled = rows.filter((row) => row.enabled).length
    summary.textContent = plural(rows.length, 'prodotto', 'prodotti') + ', ' + plural(enabled, 'attivo', 'attivi')
  }

  ctx.root.append(card('Prodotti monitorati', null,
    h('div', { class: 'iks-toolbar', role: 'search', aria: { label: 'Filtri dei prodotti' } }, search, stateField, summary),
    table.el,
    h('p', { class: 'iks-help mt-3' }, icon('lightbulb', { class: 'me-1' }),
      'Le offerte sono cercate con la ricerca del sito IKEA: "Nome esatto" tiene solo i prodotti con quel nome, "Tutte le parole" anche quelli che le contengono nella descrizione.')))

  const watches = ctx.resource((signal) => api.get('api/watches', null, { signal }), {
    name: 'watches',
    primary: true,
    reloadOn: RELOAD_ON,
    minIntervalMs: 1500,
    onLoading: (loading) => { if (loading) table.setLoading() },
    onData: (data) => {
      rows = (data && data.items) || []
      render()
      ctx.setNavBadge('watches', null)
    },
    onError: (error) => table.setError(error, () => watches.load({ force: true }))
  })

  ctx.resource((signal) => api.get('api/stores', null, { signal }), {
    name: 'stores',
    reloadOn: ['stores_refreshed', 'store_updated'],
    onData: (data) => {
      stores = (data && data.items) || []
      storesById = new Map(stores.map((store) => [String(store.id), store]))
      if (rows.length) render()
    }
  })

  return {
    show () {}
  }
}

