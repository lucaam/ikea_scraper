/*
 * Offer drawer (?offer=<id> on any route): photo, prices and their history,
 * the products it matches, the notifications sent for it and the link to
 * the offer on ikea.com.
 */
import { get } from '../core/api.js'
import {
  availabilityBadge, chatIdLabel, conditionBadge, notificationKindBadge, notificationStatusBadge, priceBlock, toneBadge, watchLink
} from '../core/badges.js'
import { createChart } from '../core/charts.js'
import { emptyState, errorState, externalLink, h, icon, ikeaImage, loadStylesheet, timeEl } from '../core/dom.js'
import { fmtDate, fmtPrice } from '../core/format.js'
import { reasonLabel } from '../core/labels.js'
import { facts, nextId, storeName } from '../core/ui.js'

const RELOAD_ON = ['offer_gone', 'offer_back', 'offer_price_drop', 'notification_sent', 'notification_failed', 'scan_finished']

function section (title, ...children) {
  const id = nextId('od-section')
  return h('section', { class: 'iks-drawer-section', aria: { labelledby: id } },
    h('h3', { id, class: 'iks-drawer-section-title', text: title }),
    ...children)
}

function skeleton () {
  return h('div', { class: 'iks-rd-loading', aria: { hidden: 'true' } },
    ...[60, 90, 80, 70].map((width) => h('span', { class: ['iks-skeleton', 'd-block', 'mb-2', 'iks-skeleton-w' + width] })))
}

export default function createOverlay (ctx) {
  loadStylesheet('static/views/offers.css')
  const drawer = ctx.drawer
  drawer.el.classList.add('iks-offer-drawer')

  let currentId = null
  let rendered = ''
  let chart = null

  function destroyChart () {
    if (chart) chart.destroy()
    chart = null
  }

  function priceChart (prices, currency) {
    const host = h('div', { class: 'iks-price-chart' })
    destroyChart()
    chart = createChart(host, {
      height: 160,
      label: 'Andamento del prezzo',
      isEmpty: () => prices.length < 2,
      emptyText: 'Il prezzo non è mai cambiato',
      table: () => ({ columns: ['Data', 'Prezzo'], rows: prices.map((p) => [fmtDate(p.seen_at), fmtPrice(p.price, currency)]) }),
      build: (theme) => ({
        type: 'line',
        data: {
          labels: prices.map((p) => fmtDate(p.seen_at)),
          datasets: [{ label: 'Prezzo', data: prices.map((p) => p.price), borderColor: theme.series.price, backgroundColor: theme.series.price, stepped: true, pointRadius: 3 }]
        },
        options: {
          plugins: { legend: { display: false } },
          scales: { x: { display: false }, y: { ticks: { callback: (value) => fmtPrice(value, currency) } } }
        }
      })
    })
    return host
  }

  function render (offer) {
    const reason = reasonLabel(offer.reason_code, offer.reason)
    drawer.setTitle(String(offer.title || 'Offerta'))
    const hero = h('div', { class: 'iks-offer-hero' },
      h('div', { class: 'iks-offer-gallery' }, ikeaImage(offer.image_url, offer.title, { size: 'lg', eager: true })),
      h('div', { class: 'iks-offer-hero-text' },
        h('p', { class: 'iks-offer-hero-title', text: offer.title || '?' }),
        offer.description ? h('p', { class: 'iks-offer-desc mb-0', text: offer.description }) : null,
        priceBlock(offer, { large: true }),
        h('div', { class: 'iks-offer-badges' },
          availabilityBadge(offer),
          conditionBadge(offer.condition),
          reason ? toneBadge(reason, 'secondary', 'info-circle') : null,
          offer.in_box === true ? toneBadge('Nella confezione', 'secondary', 'box-seam') : null),
        offer.additional_info ? h('p', { class: 'mb-0' }, h('strong', { text: 'Note del negozio: ' }), h('span', { text: offer.additional_info })) : null,
        offer.url ? h('p', { class: 'mb-0' }, externalLink(offer.url, { maxLength: 40 })) : null))

    const info = facts([
      ['Negozio', storeName(offer.store_name, offer.store_id), 'store'],
      ['Codice IKEA', h('span', { class: 'iks-mono', text: String(offer.ikea_id || '—') })],
      ['Vista per la prima volta', timeEl(offer.first_seen_at), 'first_seen'],
      ['Vista l\'ultima volta', timeEl(offer.last_seen_at)],
      offer.gone_at ? ['Non più disponibile dal', timeEl(offer.gone_at), 'gone_at'] : null
    ])

    const prices = Array.isArray(offer.prices) ? offer.prices : []
    const priceList = prices.length
      ? h('ul', { class: 'iks-price-history' }, ...[...prices].reverse().map((p) => h('li', null,
        h('span', { text: fmtDate(p.seen_at) }), h('strong', { text: fmtPrice(p.price, offer.currency) }))))
      : h('p', { class: 'iks-muted mb-0', text: 'Nessun prezzo registrato.' })

    const matches = Array.isArray(offer.matches) ? offer.matches : []
    const matchList = matches.length
      ? h('ul', { class: 'iks-match-list' }, ...matches.map((m) => h('li', null,
        watchLink(m.watch_id, m.query),
        m.active ? toneBadge('Corrisponde', 'success', 'check2') : toneBadge('Non più', 'secondary', 'dash'),
        m.notified_at ? h('span', { class: 'iks-muted small' }, 'notificata ', timeEl(m.notified_at)) : h('span', { class: 'iks-muted small', text: 'non notificata' }))))
      : h('p', { class: 'iks-muted mb-0', text: 'Nessun prodotto monitorato.' })

    const notifications = Array.isArray(offer.notifications) ? offer.notifications : []
    const notificationList = notifications.length
      ? h('ul', { class: 'iks-match-list' }, ...notifications.map((n) => h('li', null,
        notificationKindBadge(n.kind), notificationStatusBadge(n.status), chatIdLabel(n.chat_id),
        n.price !== null && n.price !== undefined ? h('span', { class: 'iks-number', text: fmtPrice(n.price, offer.currency) }) : null,
        timeEl(n.created_at),
        n.error ? h('span', { class: 'text-danger-emphasis small w-100', text: n.error }) : null)))
      : h('p', { class: 'iks-muted mb-0', text: 'Nessuna notifica per questa offerta.' })

    drawer.setBody(hero,
      section('Dettagli', info),
      section('Prezzo nel tempo', prices.length > 1 ? priceChart(prices, offer.currency) : null, priceList),
      section('Prodotti monitorati', matchList),
      section('Notifiche', notificationList))
    const footer = []
    if (offer.url) {
      const link = externalLink(offer.url, { class: 'btn btn-primary', maxLength: 30 })
      if (link.tagName === 'A') {
        link.replaceChildren(icon('box-arrow-up-right'), h('span', { class: 'ms-1', text: 'Apri su IKEA' }), h('span', { class: 'visually-hidden', text: ' (si apre in una nuova scheda)' }))
        footer.push(link)
      }
    }
    drawer.setFooter(...footer)
  }

  const resource = ctx.resource(async (signal) => {
    const id = currentId
    if (!id) return null
    try {
      return { id, data: await get('api/offers/' + encodeURIComponent(id), null, { signal, quiet: true }) }
    } catch (error) {
      if (error && error.status === 404) return { id, notFound: true }
      throw error
    }
  }, {
    name: 'offer-detail',
    primary: true,
    coalesceMs: 800,
    reloadOn: (event) => {
      if (!currentId || !event || !RELOAD_ON.includes(event.type)) return false
      const payload = event.payload || {}
      return event.type === 'scan_finished' || String(payload.offer_id) === currentId
    },
    onData: (result) => {
      if (!result || result.id !== currentId) return
      if (result.notFound) {
        rendered = ''
        destroyChart()
        drawer.setTitle('Offerta #' + currentId)
        drawer.setBody(emptyState({ icon: 'question-circle', title: 'Offerta non trovata', text: 'Potrebbe essere stata eliminata dalla pulizia automatica.' }))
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
      destroyChart()
      drawer.setBody(errorState(error, () => resource.load({ force: true })))
      drawer.setFooter()
    }
  })

  return {
    open (id) {
      currentId = String(id)
      rendered = ''
      destroyChart()
      drawer.setTitle('Offerta #' + currentId)
      drawer.setBody(skeleton())
      drawer.setFooter()
      resource.load({ force: true })
    },
    close () {
      currentId = null
      rendered = ''
      destroyChart()
    },
    dispose () {
      destroyChart()
    }
  }
}
