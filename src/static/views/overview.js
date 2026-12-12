/*
 * Panoramica: "is the scanner working, and what did it find?"
 *
 * Data: GET api/overview?tz=<browser time zone> (one primary resource,
 * reloaded by live events at most every 3 s and every 60 s while visible),
 * plus the store key 'scanner' (pushed by the WebSocket: the scanner card
 * changes at once).
 */
import { runAction } from '../core/actions.js'
import * as api from '../core/api.js'
import { scanLink, scanStatusBadge, scannerPill } from '../core/badges.js'
import { createChart } from '../core/charts.js'
import { emptyState, errorState, h, icon, internalLink, loadStylesheet, timeEl } from '../core/dom.js'
import { fmtEvery, fmtNumber } from '../core/format.js'
import { SCANNER_ACTIVITY, WARNING } from '../core/labels.js'
import { href } from '../core/router.js'
import * as store from '../core/state.js'
import { card, offerCard, plural, progressBar } from '../core/ui.js'

loadStylesheet('static/views/overview.css')

const RELOAD_ON = ['scan_finished', 'scan_started', 'scan_queued', 'scan_cancelled', 'offer_new', 'offer_gone',
  'offer_back', 'offer_price_drop', 'notification_sent', 'notification_failed', 'watch_created', 'watch_updated',
  'watch_deleted', 'store_updated', 'stores_refreshed', 'settings_updated', 'recipient_created', 'recipient_deleted',
  'recipient_updated', 'history_pruned']
const ROLLING_MS = 60000

/** The browser's IANA time zone ("Europe/Rome"), or null. */
export function browserTimeZone () {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || null
  } catch {
    return null
  }
}

const KPIS = [
  { key: 'watches_enabled', label: 'Prodotti monitorati', icon: 'bookmark-star', view: 'watches', sub: (c) => 'su ' + plural(c.watches, 'prodotto', 'prodotti') },
  { key: 'offers_available', label: 'Offerte disponibili', icon: 'tags', view: 'offers', sub: (c) => plural(c.offers_gone_7d, 'non più disponibile', 'non più disponibili') + ' in 7 giorni' },
  { key: 'offers_new_24h', label: 'Nuove nelle ultime 24 h', icon: 'stars', view: 'offers', query: () => ({ since: new Date(Date.now() - 86400000).toISOString(), status: 'all' }), sub: () => 'offerte viste per la prima volta' },
  { key: 'notifications_sent_24h', label: 'Notifiche 24 h', icon: 'send-check', view: 'notifications', sub: (c) => Number(c.notifications_failed_24h) ? plural(c.notifications_failed_24h, 'non inviata', 'non inviate') : 'nessun invio fallito' },
  { key: 'stores_enabled', label: 'Negozi attivi', icon: 'shop', view: 'stores', sub: (c) => 'su ' + plural(c.stores, 'negozio', 'negozi') }
]

function skeleton () {
  return h('span', { class: 'iks-skeleton iks-overview-skeleton', aria: { hidden: 'true' } })
}

export default function createView (ctx) {
  ctx.root.classList.add('iks-overview')

  // ---------------------------------------------------------------- header
  const scanBtn = h('button', { type: 'button', class: 'btn btn-primary btn-sm', data: { action: 'scan-now' } },
    icon('arrow-repeat'), h('span', { class: 'ms-1', text: 'Scansiona ora' }))
  scanBtn.addEventListener('click', async () => {
    const result = await runAction(scanBtn, () => api.post('api/scans', { watch_ids: null }), {
      busyText: 'Richiesta della scansione in corso',
      success: (res) => res && res.created === false ? 'Una scansione è già in coda' : 'Scansione richiesta: lo scanner la avvia a breve'
    })
    if (result) overview.load({ force: true })
  })
  ctx.header({ title: 'Panoramica', description: "Lo stato dello scanner e le offerte dell'angolo Seconda vita trovate per i tuoi prodotti.", actions: [scanBtn] })

  // -------------------------------------------------------------- warnings
  const warningsBox = h('section', { class: 'iks-section iks-overview-warnings', hidden: true, aria: { labelledby: 'overview-warnings-title' } },
    h('h2', { id: 'overview-warnings-title', class: 'iks-section-title', text: 'Da sistemare' }))
  const warningList = h('ul', { class: 'iks-warning-list' })
  warningsBox.append(warningList)

  function renderWarnings (warnings) {
    const list = Array.isArray(warnings) ? warnings : []
    warningsBox.hidden = !list.length
    warningList.replaceChildren(...list.map((warning) => {
      const meta = Object.prototype.hasOwnProperty.call(WARNING, warning.code) ? WARNING[warning.code] : null
      return h('li', { class: 'iks-warning-item', data: { code: String(warning.code || '') } },
        icon(meta ? meta.icon : 'exclamation-triangle', { class: 'iks-warning-icon' }),
        h('span', { class: 'iks-warning-text', text: warning.text || warning.code }),
        meta ? internalLink(href(meta.view), meta.action, { class: 'btn btn-sm btn-outline-primary' }) : null)
    }))
  }

  // ------------------------------------------------------------------ KPIs
  const kpiValues = new Map()
  const kpiSubs = new Map()
  const kpiRow = h('div', { class: 'iks-kpi-row' }, ...KPIS.map((kpi) => {
    const value = h('p', { class: 'iks-kpi-value', data: { field: kpi.key } }, skeleton())
    const sub = h('p', { class: 'iks-kpi-sub' })
    kpiValues.set(kpi.key, value)
    kpiSubs.set(kpi.key, sub)
    const link = internalLink(href(kpi.view), [h('span', { text: kpi.label }), icon('chevron-right', { class: 'iks-kpi-chevron' })], { class: 'stretched-link iks-kpi-label' })
    link.dataset.kpiLink = kpi.key
    return h('div', { class: 'card iks-card iks-kpi-card', role: 'group', aria: { label: kpi.label }, data: { kpi: kpi.key } },
      h('div', { class: 'card-body iks-kpi' },
        h('div', { class: 'iks-kpi-head' }, icon(kpi.icon, { class: 'iks-kpi-icon' }), link),
        value, sub))
  }))
  const kpis = h('section', { class: 'iks-section', aria: { labelledby: 'overview-kpi-title' } },
    h('h2', { id: 'overview-kpi-title', class: 'visually-hidden', text: 'In breve' }), kpiRow)

  function renderKpis (counts) {
    for (const kpi of KPIS) {
      kpiValues.get(kpi.key).textContent = fmtNumber(counts[kpi.key])
      kpiSubs.get(kpi.key).textContent = kpi.sub(counts)
      if (kpi.query) {
        const link = kpiRow.querySelector('[data-kpi-link="' + kpi.key + '"]')
        if (link) link.setAttribute('href', href(kpi.view, kpi.query()))
      }
    }
  }

  // ---------------------------------------------------------- scanner card
  const scannerBody = h('div', { class: 'iks-scanner-body' }, skeleton())
  const scannerCard = card('Scanner', { class: 'iks-scanner-card h-100' }, scannerBody)
  let lastData = null

  function renderScanner () {
    const scanner = store.get('scanner') || (lastData && lastData.scanner)
    if (!scanner) {
      scannerBody.replaceChildren(skeleton())
      return
    }
    const rows = []
    rows.push(h('div', { class: 'iks-scanner-main' }, scannerPill(scanner),
      scanner.version ? h('span', { class: 'iks-muted small', text: 'versione ' + scanner.version }) : null))
    const online = scanner.state === 'online' || scanner.state === 'stale'
    if (online && scanner.activity === 'scanning') {
      const progress = scanner.progress || {}
      const total = Number(progress.total) || 0
      rows.push(h('div', { class: 'iks-scanner-progress', data: { field: 'progress' } },
        h('p', { class: 'mb-1' },
          scanner.current_watch ? ['Sta cercando ', h('strong', { text: scanner.current_watch.query })] : 'Scansione in corso',
          total ? ' (' + fmtNumber(progress.done) + ' di ' + fmtNumber(total) + ')' : null),
        total ? progressBar(progress.done, total, 'Prodotti cercati') : null,
        scanner.current_run_id ? h('p', { class: 'small mt-1 mb-0' }, scanLink(scanner.current_run_id, 'Vedi la scansione #' + scanner.current_run_id, '')) : null))
    } else if (online) {
      rows.push(h('p', { class: 'mb-1', data: { field: 'activity' }, text: 'Stato: ' + (SCANNER_ACTIVITY[scanner.activity] || 'in attesa') }))
    }
    const list = []
    if (scanner.scans_paused) {
      list.push(['Prossima scansione', h('span', { class: 'iks-badge tone-warning' }, icon('pause-circle'), h('span', { text: 'Scansioni pianificate sospese' }))])
    } else if (scanner.next_scan_at) {
      list.push(['Prossima scansione', timeEl(scanner.next_scan_at)])
    }
    if (scanner.scan_interval_seconds) list.push(['Frequenza', fmtEvery(scanner.scan_interval_seconds)])
    const last = (lastData && lastData.last_scan) || null
    if (last) {
      list.push(['Ultima scansione', h('span', { class: 'iks-inline-icon flex-wrap' }, scanStatusBadge(last.status), scanLink(last.id, '#' + last.id), timeEl(last.finished_at || last.started_at))])
    } else if (scanner.last_scan) {
      list.push(['Ultima scansione', h('span', { class: 'iks-inline-icon flex-wrap' }, scanStatusBadge(scanner.last_scan.status), timeEl(scanner.last_scan.finished_at))])
    } else {
      list.push(['Ultima scansione', 'nessuna'])
    }
    const active = lastData && Array.isArray(lastData.active_scans) ? lastData.active_scans.filter((scan) => scan.status === 'queued') : []
    if (active.length) list.push(['In coda', plural(active.length, 'scansione', 'scansioni')])
    if (scanner.heartbeat_at) list.push(['Ultimo segnale', timeEl(scanner.heartbeat_at)])
    if (scanner.last_error) list.push(['Ultimo errore', h('span', { class: 'text-danger-emphasis', text: scanner.last_error })])
    const dl = h('dl', { class: 'iks-facts iks-scanner-facts' })
    for (const [label, value] of list) {
      dl.append(h('dt', { text: label }), h('dd', null, value instanceof Node ? value : String(value)))
    }
    rows.push(dl)
    scannerBody.replaceChildren(...rows)
  }

  // ----------------------------------------------------------------- chart
  const chartHost = h('div', { class: 'iks-overview-chart' })
  const chartCard = card('Ultimi 30 giorni', { class: 'h-100', subtitle: 'Offerte nuove e non più disponibili, notifiche inviate, per giorno.' }, chartHost)
  let chart = null
  let series = null

  function dayLabel (day) {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(day || ''))
    return match ? match[3] + '/' + match[2] : String(day || '')
  }

  function ensureChart () {
    if (chart) return
    chart = createChart(chartHost, {
      height: 240,
      label: () => 'Grafico degli ultimi 30 giorni: offerte nuove, offerte non più disponibili e notifiche inviate per giorno',
      isEmpty: () => !series || !series.days || !series.days.length,
      emptyText: 'Nessun dato negli ultimi 30 giorni',
      table: () => ({
        columns: ['Giorno', 'Nuove offerte', 'Non più disponibili', 'Notifiche'],
        rows: series && series.days ? series.days.map((day, i) => [dayLabel(day), series.new_offers[i], series.gone_offers[i], series.notifications[i]]) : []
      }),
      build: (theme) => ({
        type: 'bar',
        data: {
          labels: series.days.map(dayLabel),
          datasets: [
            { type: 'bar', label: 'Nuove offerte', data: series.new_offers, backgroundColor: theme.series.new, borderRadius: 3, stack: 'offers' },
            { type: 'bar', label: 'Non più disponibili', data: series.gone_offers, backgroundColor: theme.series.gone, borderRadius: 3, stack: 'gone' },
            { type: 'line', label: 'Notifiche', data: series.notifications, borderColor: theme.series.notifications, backgroundColor: theme.series.notifications, pointRadius: 2, tension: 0.25 }
          ]
        },
        options: {
          interaction: { mode: 'index', intersect: false },
          plugins: { legend: { position: 'bottom', labels: { boxWidth: 12 } } },
          scales: {
            x: { grid: { display: false }, ticks: { maxRotation: 0, autoSkip: true, maxTicksLimit: 10 } },
            y: { beginAtZero: true, ticks: { precision: 0 } }
          }
        }
      })
    })
  }

  // --------------------------------------------------------- recent offers
  const recentGrid = h('div', { class: 'iks-offer-grid' })
  const recentCard = card('Offerte più recenti', {
    actions: [internalLink(href('offers'), 'Tutte le offerte', { class: 'btn btn-sm btn-outline-secondary' })]
  }, recentGrid)

  function renderRecent (offers) {
    const list = Array.isArray(offers) ? offers : []
    if (!list.length) {
      recentGrid.replaceChildren(emptyState({
        icon: 'tags',
        title: 'Ancora nessuna offerta',
        text: 'Le offerte compaiono qui quando lo scanner trova un prodotto monitorato in uno dei negozi attivi.',
        action: internalLink(href('watches'), 'Gestisci i prodotti', { class: 'btn btn-sm btn-outline-primary' })
      }))
      recentGrid.classList.remove('iks-offer-grid')
      return
    }
    recentGrid.classList.add('iks-offer-grid')
    recentGrid.replaceChildren(...list.map(offerCard))
  }

  const errorBox = h('div', { hidden: true })
  ctx.root.append(errorBox, warningsBox, kpis,
    h('div', { class: 'row g-3 iks-section' },
      h('div', { class: 'col-12 col-xl-5' }, scannerCard),
      h('div', { class: 'col-12 col-xl-7' }, chartCard)),
    recentCard)

  const overview = ctx.resource((signal) => api.get('api/overview', { tz: browserTimeZone() }, { signal }), {
    name: 'overview',
    primary: true,
    reloadOn: RELOAD_ON,
    minIntervalMs: 3000,
    onData (data) {
      lastData = data
      errorBox.hidden = true
      if (data.scanner && !store.get('scanner')) store.set('scanner', data.scanner)
      renderWarnings(data.warnings)
      renderKpis(data.counts || {})
      renderScanner()
      series = data.series || null
      ensureChart()
      chart.update()
      renderRecent(data.recent_offers)
    },
    onError (error) {
      errorBox.hidden = false
      errorBox.replaceChildren(errorState(error, () => overview.load({ force: true })))
    }
  })

  ctx.onScanner(() => renderScanner())
  ctx.every(ROLLING_MS, () => overview.load())

  return {
    show () {},
    dispose () {
      if (chart) chart.destroy()
    }
  }
}
