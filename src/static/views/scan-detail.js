/*
 * Scan drawer (?scan=<id> on any route): the counters of a scan run and
 * the result of every product search in it.
 */
import * as api from '../core/api.js'
import { resultStatusBadge, scanStatusBadge, scanTriggerLabel, watchLink } from '../core/badges.js'
import { emptyState, errorState, h, loadStylesheet, timeEl } from '../core/dom.js'
import { fmtNumber, fmtSeconds } from '../core/format.js'
import { matchModeMeta } from '../core/labels.js'
import { dataTable } from '../core/table.js'
import { facts, nextId, plural } from '../core/ui.js'
import { cancelScan } from './scans.js'

function section (title, ...children) {
  const id = nextId('sd-section')
  return h('section', { class: 'iks-drawer-section', aria: { labelledby: id } },
    h('h3', { id, class: 'iks-drawer-section-title', text: title }),
    ...children)
}

export default function createOverlay (ctx) {
  loadStylesheet('static/views/scans.css')
  const drawer = ctx.drawer
  drawer.el.classList.add('iks-drawer-wide')
  let currentId = null
  let rendered = ''

  function render (scan) {
    drawer.setTitle('Scansione #' + scan.id)
    const results = Array.isArray(scan.results) ? scan.results : []
    const table = dataTable({
      caption: 'Risultati per prodotto',
      rowKey: (row) => row.id,
      empty: { icon: 'search', title: scan.status === 'queued' ? 'La scansione è ancora in coda' : 'Nessun risultato registrato' },
      columns: [
        { key: 'query', label: 'Prodotto', render: (row) => h('div', { class: 'd-flex flex-column' }, row.watch_id ? watchLink(row.watch_id, row.query) : h('span', { text: row.query }), h('span', { class: 'iks-offer-desc', text: matchModeMeta(row.match_mode).label + ' · ' + plural((row.store_ids || []).length, 'negozio', 'negozi') })) },
        { key: 'status', label: 'Esito', render: (row) => h('div', { class: 'd-flex flex-column gap-1 align-items-start' }, resultStatusBadge(row.status), row.error ? h('span', { class: 'text-danger-emphasis small', text: row.error }) : null) },
        { key: 'items', label: 'Risultati', align: 'end', render: (row) => fmtNumber(row.items) + (row.total !== null && row.total !== undefined && Number(row.total) !== Number(row.items) ? ' di ' + fmtNumber(row.total) : '') },
        { key: 'matches', label: 'Corrispondenze', align: 'end', render: (row) => fmtNumber(row.matches) },
        { key: 'new', label: 'Nuove', align: 'end', render: (row) => (Number(row.new_matches) ? h('strong', { text: fmtNumber(row.new_matches) }) : '0') },
        { key: 'pages', label: 'Pagine', align: 'end', mobileHidden: true, render: (row) => fmtNumber(row.pages) },
        { key: 'duration', label: 'Durata', align: 'end', mobileHidden: true, render: (row) => (row.duration_ms === null || row.duration_ms === undefined ? null : fmtSeconds(Number(row.duration_ms) / 1000)) }
      ]
    })
    table.setRows(results)
    drawer.setBody(
      section('Riepilogo', facts([
        ['Stato', scanStatusBadge(scan.status), 'status'],
        ['Avviata', h('span', null, scanTriggerLabel(scan.trigger), scan.requested_by && scan.trigger === 'manual' ? h('span', { class: 'iks-muted', text: ' da ' + scan.requested_by }) : null)],
        ['Richiesta', timeEl(scan.requested_at)],
        scan.started_at ? ['Inizio', timeEl(scan.started_at)] : null,
        scan.finished_at ? ['Fine', timeEl(scan.finished_at)] : null,
        scan.duration_seconds !== null && scan.duration_seconds !== undefined ? ['Durata', fmtSeconds(scan.duration_seconds)] : null,
        ['Prodotti cercati', Array.isArray(scan.watch_ids) ? plural(scan.watch_ids.length, 'prodotto scelto', 'prodotti scelti') + ' (' + fmtNumber(scan.watches) + ' cercati)' : fmtNumber(scan.watches)],
        ['Richieste a IKEA', fmtNumber(scan.requests)],
        ['Offerte lette', fmtNumber(scan.items)],
        ['Nuove offerte', fmtNumber(scan.new_offers), 'new_offers'],
        ['Cali di prezzo', fmtNumber(scan.price_drops)],
        ['Non più disponibili', fmtNumber(scan.gone_offers)],
        ['Notifiche', fmtNumber(scan.notifications_sent) + ' inviate' + (Number(scan.notifications_failed) ? ', ' + fmtNumber(scan.notifications_failed) + ' non inviate' : '')],
        ['Errori', fmtNumber(scan.errors)],
        scan.error ? ['Errore', h('span', { class: 'text-danger-emphasis', text: scan.error })] : null,
        scan.version ? ['Versione dello scanner', scan.version] : null
      ])),
      section('Risultati per prodotto', table.el))
    if (scan.status === 'queued') {
      const cancel = h('button', { type: 'button', class: 'btn btn-outline-danger', data: { action: 'cancel' }, text: 'Annulla la scansione' })
      cancel.addEventListener('click', async () => {
        if (await cancelScan(cancel, scan)) resource.load({ force: true })
      })
      drawer.setFooter(cancel)
    } else {
      drawer.setFooter()
    }
  }

  const resource = ctx.resource(async (signal) => {
    const id = currentId
    if (!id) return null
    try {
      return { id, data: await api.get('api/scans/' + encodeURIComponent(id), null, { signal, quiet: true }) }
    } catch (error) {
      if (error && error.status === 404) return { id, notFound: true }
      throw error
    }
  }, {
    name: 'scan-detail',
    primary: true,
    coalesceMs: 800,
    reloadOn: (event) => Boolean(currentId && event && ['scan_started', 'scan_finished', 'scan_cancelled'].includes(event.type) &&
      String((event.payload || {}).run_id) === currentId),
    onData: (result) => {
      if (!result || result.id !== currentId) return
      if (result.notFound) {
        rendered = ''
        drawer.setBody(emptyState({ icon: 'question-circle', title: 'Scansione non trovata', text: 'Potrebbe essere stata eliminata dalla pulizia automatica.' }))
        drawer.setFooter()
        return
      }
      const key = JSON.stringify(result.data)
      if (key === rendered) return
      rendered = key
      render(result.data)
    },
    onError: (error) => {
      rendered = ''
      drawer.setBody(errorState(error, () => resource.load({ force: true })))
      drawer.setFooter()
    }
  })

  // a running scan: its results grow, reload every few seconds
  ctx.every(4000, () => {
    if (currentId && rendered && rendered.includes('"status":"running"')) resource.load()
  })

  return {
    open (id) {
      currentId = String(id)
      rendered = ''
      drawer.setTitle('Scansione #' + currentId)
      drawer.setBody(h('div', { aria: { hidden: 'true' } }, ...[60, 90, 80].map(() => h('span', { class: 'iks-skeleton d-block mb-2' }))))
      drawer.setFooter()
      resource.load({ force: true })
    },
    close () {
      currentId = null
      rendered = ''
    }
  }
}
