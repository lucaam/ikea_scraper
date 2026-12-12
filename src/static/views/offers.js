/*
 * Offerte (#/offers): every offer the scanner recorded for the watched
 * products, with filters (status, store, product, text, since), sorting,
 * pages and CSV / JSON export.
 *
 * The filters live in the route query (status, store, watch, q, since,
 * sort, order, offset), so a link (Panoramica, a product) opens a filtered
 * list and the browser history works. GET api/offers is the primary
 * resource; api/stores and api/watches fill the filter selects.
 */
import { downloadUrl, get } from '../core/api.js'
import { availabilityBadge, discountBadge, priceBlock } from '../core/badges.js'
import { h, icon, loadStylesheet, timeEl } from '../core/dom.js'
import { searchField, selectField } from '../core/filters.js'
import { fmtDate } from '../core/format.js'
import { OFFER_STATUS } from '../core/labels.js'
import { pageSizeSelect, pager } from '../core/pager.js'
import { setQuery } from '../core/router.js'
import { dataTable } from '../core/table.js'
import { getPref, setPref } from '../core/theme.js'
import { card, offerCell, storeName } from '../core/ui.js'

loadStylesheet('static/views/offers.css')

const PAGE_SIZES = [25, 50, 100]
const SORTS = Object.freeze({
  first_seen: 'Più recenti',
  price: 'Prezzo',
  discount: 'Sconto',
  last_seen: 'Visto di recente',
  title: 'Nome',
  store: 'Negozio'
})
const RELOAD_ON = ['offer_new', 'offer_gone', 'offer_back', 'offer_price_drop', 'scan_finished', 'history_pruned', 'watch_deleted']

function pageSize () {
  const value = Number(getPref('page-size', '25'))
  return PAGE_SIZES.includes(value) ? value : 25
}

function readFilters (route) {
  const q = route.query
  const status = q.get('status')
  const sort = q.get('sort')
  const order = q.get('order')
  return {
    status: Object.prototype.hasOwnProperty.call(OFFER_STATUS, status) ? status : 'available',
    store: (q.get('store') || '').split(',').map((s) => s.trim()).filter((s) => /^[0-9A-Za-z]{1,16}$/.test(s)),
    watch: /^\d{1,19}$/.test(q.get('watch') || '') ? q.get('watch') : '',
    q: String(q.get('q') || '').trim().slice(0, 100),
    since: q.get('since') && !Number.isNaN(Date.parse(q.get('since'))) ? q.get('since') : '',
    sort: Object.prototype.hasOwnProperty.call(SORTS, sort) ? sort : 'first_seen',
    order: order === 'asc' ? 'asc' : order === 'desc' ? 'desc' : (sort === 'price' || sort === 'title' || sort === 'store' ? 'asc' : 'desc'),
    offset: Math.max(0, Number(q.get('offset')) || 0)
  }
}

function apiQuery (f, extra) {
  return {
    status: f.status,
    store: f.store.length ? f.store : null,
    watch: f.watch || null,
    q: f.q || null,
    since: f.since || null,
    sort: f.sort,
    order: f.order,
    ...(extra || {})
  }
}

export default function createView (ctx) {
  let filters = readFilters(ctx.route())
  let limit = pageSize()

  // ----------------------------------------------------------------- header
  const exportCsv = h('a', { class: 'btn btn-sm btn-outline-secondary', href: 'api/offers/export', attrs: { download: '' }, data: { export: 'csv' } }, icon('filetype-csv'), h('span', { class: 'ms-1', text: 'CSV' }))
  const exportJson = h('a', { class: 'btn btn-sm btn-outline-secondary', href: 'api/offers/export', attrs: { download: '' }, data: { export: 'json' } }, icon('filetype-json'), h('span', { class: 'ms-1', text: 'JSON' }))
  ctx.header({
    title: 'Offerte',
    description: "Le offerte dell'angolo Seconda vita che corrispondono ai prodotti monitorati.",
    actions: [h('div', { class: 'btn-group', role: 'group', aria: { label: 'Esporta le offerte filtrate' } }, exportCsv, exportJson)]
  })

  function updateExportLinks () {
    exportCsv.setAttribute('href', downloadUrl('api/offers/export', apiQuery(filters, { format: 'csv' })))
    exportJson.setAttribute('href', downloadUrl('api/offers/export', apiQuery(filters, { format: 'json' })))
  }

  // ---------------------------------------------------------------- filters
  const statusField = selectField({
    label: 'Stato',
    allLabel: OFFER_STATUS.available,
    options: [{ value: 'gone', label: OFFER_STATUS.gone }, { value: 'all', label: OFFER_STATUS.all }],
    value: filters.status === 'available' ? '' : filters.status,
    onChange: (value) => setQuery({ status: value || null, offset: null })
  })
  const storeField = selectField({
    label: 'Negozio',
    allLabel: 'Tutti i negozi',
    value: filters.store.join(','),
    onChange: (value) => setQuery({ store: value || null, offset: null })
  })
  const watchField = selectField({
    label: 'Prodotto monitorato',
    allLabel: 'Tutti i prodotti',
    value: filters.watch,
    onChange: (value) => setQuery({ watch: value || null, offset: null })
  })
  const searchBox = searchField({
    label: 'Cerca',
    placeholder: 'Nome, descrizione o codice',
    value: filters.q,
    maxLength: 100,
    onInput: (value) => setQuery({ q: value || null, offset: null })
  })
  searchBox.classList.add('iks-field-grow')
  const sortField = selectField({
    label: 'Ordina per',
    allLabel: SORTS.first_seen,
    options: Object.entries(SORTS).filter(([key]) => key !== 'first_seen').map(([value, label]) => ({ value, label })),
    value: filters.sort === 'first_seen' ? '' : filters.sort,
    onChange: (value) => setQuery({ sort: value || null, order: null, offset: null })
  })
  const sinceChip = h('div', { class: 'iks-since-chip', hidden: true })

  function renderSince () {
    if (!filters.since) {
      sinceChip.hidden = true
      sinceChip.replaceChildren()
      return
    }
    const clear = h('button', { type: 'button', class: 'btn-close btn-close-sm', aria: { label: 'Togli il filtro per data' } })
    clear.addEventListener('click', () => setQuery({ since: null, offset: null }))
    sinceChip.hidden = false
    sinceChip.replaceChildren(icon('clock'), h('span', { text: 'Viste per la prima volta dal ' + fmtDate(filters.since) }), clear)
  }

  const toolbar = h('div', { class: 'iks-toolbar', role: 'search', aria: { label: 'Filtri delle offerte' } },
    statusField, storeField, watchField, searchBox, sortField)

  // ------------------------------------------------------------------ table
  const table = dataTable({
    caption: 'Offerte',
    rowKey: (row) => row.id,
    sort: { key: filters.sort, order: filters.order },
    onSort: (key, order) => setQuery({ sort: key, order, offset: null }),
    empty: { icon: 'tags', title: 'Nessuna offerta', text: 'Nessuna offerta corrisponde ai filtri scelti.' },
    columns: [
      { key: 'offer', label: 'Offerta', sort: 'title', lead: true, render: (row) => offerCell(row) },
      { key: 'store', label: 'Negozio', sort: 'store', render: (row) => storeName(row.store_name, row.store_id) },
      { key: 'price', label: 'Prezzo', sort: 'price', render: (row) => priceBlock(row, { discount: false }) },
      { key: 'discount', label: 'Sconto', sort: 'discount', render: (row) => discountBadge(row.discount_percent) },
      { key: 'first_seen', label: 'Vista per la prima volta', sort: 'first_seen', class: 'iks-nowrap', render: (row) => timeEl(row.first_seen_at) },
      { key: 'status', label: 'Stato', render: (row) => h('span', { class: 'd-inline-flex flex-column gap-1' }, availabilityBadge(row), row.gone_at ? timeEl(row.gone_at, { prefix: 'dal ' }) : null) }
    ]
  })

  const paging = pager({ label: 'Pagine delle offerte', onChange: (offset) => setQuery({ offset: offset || null }, { replace: false }) })
  const sizeSelect = pageSizeSelect({
    value: limit,
    options: PAGE_SIZES,
    onChange: (value) => {
      setPref('page-size', value)
      limit = value
      setQuery({ offset: null })
      offers.load({ force: true })
    }
  })

  ctx.root.append(card('Elenco delle offerte', { class: 'iks-offers-card' },
    toolbar, sinceChip, table.el, h('div', { class: 'iks-list-footer' }, paging.el, sizeSelect)))

  // -------------------------------------------------------------- resources
  const offers = ctx.resource((signal) => get('api/offers', apiQuery(filters, { limit, offset: filters.offset }), { signal }), {
    name: 'offers',
    primary: true,
    reloadOn: RELOAD_ON,
    minIntervalMs: 2000,
    onLoading: (loading) => { if (loading) table.setLoading() },
    onData: (data) => {
      table.setRows(data.items || [])
      paging.update({ total: data.total, offset: data.offset ?? filters.offset, limit: data.limit || limit })
    },
    onError: (error) => table.setError(error, () => offers.load({ force: true }))
  })

  ctx.resource((signal) => get('api/stores', null, { signal }), {
    name: 'stores',
    reloadOn: ['stores_refreshed', 'store_updated'],
    onData: (data) => {
      const items = (data && data.items) || []
      storeField.setOptions(items.map((store) => ({ value: store.id, label: storeName(store.name, store.id) + (store.enabled ? '' : ' (non attivo)') })))
    }
  })

  ctx.resource((signal) => get('api/watches', null, { signal }), {
    name: 'watches',
    reloadOn: ['watch_created', 'watch_updated', 'watch_deleted'],
    onData: (data) => {
      const items = (data && data.items) || []
      watchField.setOptions(items.map((watch) => ({ value: String(watch.id), label: watch.query + (watch.enabled ? '' : ' (disattivato)') })))
    }
  })

  function syncControls () {
    statusField.setValue(filters.status === 'available' ? '' : filters.status)
    storeField.setValue(filters.store.join(','))
    watchField.setValue(filters.watch)
    searchBox.setValue(filters.q)
    sortField.setValue(filters.sort === 'first_seen' ? '' : filters.sort)
    table.setSort({ key: filters.sort, order: filters.order })
    renderSince()
    updateExportLinks()
  }
  syncControls()

  return {
    show (route) {
      const next = readFilters(route)
      const changed = JSON.stringify(next) !== JSON.stringify(filters)
      filters = next
      syncControls()
      if (changed) offers.load({ force: true })
    }
  }
}
