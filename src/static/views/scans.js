/*
 * Scansioni (#/scans): every scan run (scheduled, at startup, requested
 * from the console), newest first, with filters and pages. A queued scan
 * can be cancelled; a row opens the scan drawer (?scan=<id>).
 */
import { runAction } from '../core/actions.js'
import * as api from '../core/api.js'
import { scanLink, scanStatusBadge, scanTriggerLabel } from '../core/badges.js'
import { confirmDialog } from '../core/dialog.js'
import { h, icon, loadStylesheet, timeEl } from '../core/dom.js'
import { selectField } from '../core/filters.js'
import { fmtNumber, fmtSeconds } from '../core/format.js'
import { SCAN_STATUS, SCAN_TRIGGER } from '../core/labels.js'
import { pageSizeSelect, pager } from '../core/pager.js'
import { setQuery } from '../core/router.js'
import { dataTable } from '../core/table.js'
import { getPref, setPref } from '../core/theme.js'
import { card } from '../core/ui.js'

loadStylesheet('static/views/scans.css')

const PAGE_SIZES = [25, 50, 100]
const RELOAD_ON = ['scan_queued', 'scan_started', 'scan_finished', 'scan_cancelled', 'history_pruned']

function pageSize () {
  const value = Number(getPref('page-size', '25'))
  return PAGE_SIZES.includes(value) ? value : 25
}

function readFilters (route) {
  const status = route.query.get('status') || ''
  const trigger = route.query.get('trigger') || ''
  return {
    status: Object.prototype.hasOwnProperty.call(SCAN_STATUS, status) && status !== 'unknown' ? status : '',
    trigger: Object.prototype.hasOwnProperty.call(SCAN_TRIGGER, trigger) ? trigger : '',
    offset: Math.max(0, Number(route.query.get('offset')) || 0)
  }
}

function count (value, opts) {
  const n = Number(value) || 0
  if (!n) return h('span', { class: 'iks-muted', text: '0' })
  return h('span', { class: ['iks-number', opts && opts.tone ? 'text-' + opts.tone + '-emphasis fw-semibold' : null], text: fmtNumber(n) })
}

export async function cancelScan (button, scan) {
  const ok = await confirmDialog({
    title: 'Annullare la scansione #' + scan.id + '?',
    message: 'La scansione è ancora in coda: non verrà eseguita.',
    confirmLabel: 'Annulla la scansione',
    tone: 'danger'
  })
  if (!ok) return null
  return runAction(button, () => api.post('api/scans/' + encodeURIComponent(scan.id) + '/cancel', {}), {
    success: (res) => (res && res.ok === false ? null : 'Scansione #' + scan.id + ' annullata')
  })
}

export default function createView (ctx) {
  let filters = readFilters(ctx.route())
  let limit = pageSize()

  const scanBtn = h('button', { type: 'button', class: 'btn btn-primary btn-sm', data: { action: 'scan-now' } }, icon('arrow-repeat'), h('span', { class: 'ms-1', text: 'Scansiona ora' }))
  scanBtn.addEventListener('click', async () => {
    const result = await runAction(scanBtn, () => api.post('api/scans', { watch_ids: null }), {
      success: (res) => res && res.created === false ? 'Una scansione è già in coda' : 'Scansione richiesta'
    })
    if (result) scans.load({ force: true })
  })
  ctx.header({ title: 'Scansioni', description: 'Ogni ricerca delle offerte, con i suoi risultati.', actions: [scanBtn] })

  const statusField = selectField({
    label: 'Stato',
    allLabel: 'Tutti',
    options: Object.entries(SCAN_STATUS).filter(([key]) => key !== 'unknown').map(([value, meta]) => ({ value, label: meta.label })),
    value: filters.status,
    onChange: (value) => setQuery({ status: value || null, offset: null })
  })
  const triggerField = selectField({
    label: 'Avviata',
    allLabel: 'In ogni modo',
    options: Object.entries(SCAN_TRIGGER).map(([value, meta]) => ({ value, label: meta.label })),
    value: filters.trigger,
    onChange: (value) => setQuery({ trigger: value || null, offset: null })
  })

  const table = dataTable({
    caption: 'Scansioni',
    rowKey: (row) => row.id,
    empty: { icon: 'radar', title: 'Nessuna scansione', text: 'Le scansioni compaiono qui appena lo scanner ne esegue una.' },
    columns: [
      { key: 'id', label: 'N.', render: (row) => scanLink(row.id) },
      { key: 'trigger', label: 'Avviata', render: (row) => scanTriggerLabel(row.trigger) },
      { key: 'status', label: 'Stato', render: (row) => scanStatusBadge(row.status) },
      { key: 'started', label: 'Inizio', render: (row) => timeEl(row.started_at || row.requested_at) },
      { key: 'duration', label: 'Durata', align: 'end', render: (row) => (row.duration_seconds === null || row.duration_seconds === undefined ? null : fmtSeconds(row.duration_seconds)) },
      { key: 'watches', label: 'Prodotti', align: 'end', mobileHidden: true, render: (row) => count(row.watches) },
      { key: 'requests', label: 'Richieste', align: 'end', mobileHidden: true, render: (row) => count(row.requests) },
      { key: 'new_offers', label: 'Nuove offerte', align: 'end', render: (row) => count(row.new_offers, { tone: 'primary' }) },
      { key: 'price_drops', label: 'Cali di prezzo', align: 'end', mobileHidden: true, render: (row) => count(row.price_drops) },
      {
        key: 'notifications',
        label: 'Notifiche',
        align: 'end',
        render: (row) => h('span', { class: 'iks-number' }, fmtNumber(row.notifications_sent || 0),
          Number(row.notifications_failed) ? h('span', { class: 'text-danger-emphasis', text: ' (' + fmtNumber(row.notifications_failed) + ' non inviate)' }) : null)
      },
      { key: 'errors', label: 'Errori', align: 'end', render: (row) => count(row.errors, { tone: 'danger' }) },
      {
        key: 'actions',
        label: '',
        render: (row) => {
          if (row.status !== 'queued') return h('span')
          const btn = h('button', { type: 'button', class: 'btn btn-sm btn-outline-danger', data: { action: 'cancel' }, aria: { label: 'Annulla la scansione ' + row.id } }, icon('x-circle'), h('span', { class: 'ms-1', text: 'Annulla' }))
          btn.addEventListener('click', async () => {
            if (await cancelScan(btn, row)) scans.load({ force: true })
          })
          return btn
        }
      }
    ]
  })

  const paging = pager({ label: 'Pagine delle scansioni', onChange: (offset) => setQuery({ offset: offset || null }, { replace: false }) })
  const sizeSelect = pageSizeSelect({
    value: limit,
    options: PAGE_SIZES,
    onChange: (value) => {
      setPref('page-size', value)
      limit = value
      setQuery({ offset: null })
      scans.load({ force: true })
    }
  })

  ctx.root.append(card('Storico delle scansioni', null,
    h('div', { class: 'iks-toolbar', role: 'search', aria: { label: 'Filtri delle scansioni' } }, statusField, triggerField),
    table.el,
    h('div', { class: 'iks-list-footer' }, paging.el, sizeSelect)))

  const scans = ctx.resource((signal) => api.get('api/scans', {
    status: filters.status || null, trigger: filters.trigger || null, limit, offset: filters.offset
  }, { signal }), {
    name: 'scans',
    primary: true,
    reloadOn: RELOAD_ON,
    minIntervalMs: 1500,
    onLoading: (loading) => { if (loading) table.setLoading() },
    onData: (data) => {
      const items = (data && data.items) || []
      table.setRows(items)
      paging.update({ total: data.total, offset: data.offset ?? filters.offset, limit: data.limit || limit })
      const running = items.filter((scan) => scan.status === 'queued' || scan.status === 'running').length
      ctx.setNavBadge('scans', running || null, 'primary')
    },
    onError: (error) => table.setError(error, () => scans.load({ force: true }))
  })

  return {
    show (route) {
      const next = readFilters(route)
      const changed = JSON.stringify(next) !== JSON.stringify(filters)
      filters = next
      statusField.setValue(filters.status)
      triggerField.setValue(filters.trigger)
      if (changed) scans.load({ force: true })
    }
  }
}
