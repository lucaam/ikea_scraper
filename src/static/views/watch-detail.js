/*
 * Product drawer (?watch=<id> on any route): the criteria of a watched
 * product, its offers (available first) and its latest search results,
 * with "Modifica", "Scansiona ora" and "Elimina".
 */
import * as api from '../core/api.js'
import { enabledBadge, matchModeBadge, resultStatusBadge, scanLink } from '../core/badges.js'
import { emptyState, errorState, h, icon, internalLink, loadStylesheet, timeEl } from '../core/dom.js'
import { fmtNumber, fmtPrice } from '../core/format.js'
import { href } from '../core/router.js'
import { facts, nextId, offerCard, plural, storeName } from '../core/ui.js'
import { editWatch } from './watch-form.js'
import { deleteWatch, scanWatch } from './watches.js'

function section (title, ...children) {
  const id = nextId('wd-section')
  return h('section', { class: 'iks-drawer-section', aria: { labelledby: id } },
    h('h3', { id, class: 'iks-drawer-section-title', text: title }),
    ...children)
}

export default function createOverlay (ctx) {
  loadStylesheet('static/views/watches.css')
  const drawer = ctx.drawer
  let currentId = null
  let rendered = ''
  let stores = []

  function storeList (watch) {
    if (!Array.isArray(watch.store_ids)) return 'Tutti i negozi attivi'
    const byId = new Map(stores.map((store) => [String(store.id), store]))
    return watch.store_ids.map((id) => {
      const store = byId.get(String(id))
      return store ? storeName(store.name, id) : 'Negozio ' + id
    }).join(', ')
  }

  function render (data) {
    const watch = data.watch
    const stats = watch.stats || {}
    drawer.setTitle(watch.query)
    const offers = Array.isArray(data.offers) ? data.offers : []
    const available = offers.filter((offer) => offer.available)
    const results = Array.isArray(data.results) ? data.results : []
    drawer.setBody(
      section('Criteri', facts([
        ['Stato', enabledBadge(watch.enabled)],
        ['Modalità', matchModeBadge(watch.match_mode)],
        ['Prezzo massimo', watch.max_price === null || watch.max_price === undefined ? 'nessuno' : fmtPrice(watch.max_price)],
        ['Negozi', storeList(watch)],
        watch.note ? ['Nota', watch.note] : null,
        ['Aggiunto', h('span', null, timeEl(watch.created_at), watch.created_by ? ' da ' + watch.created_by : '')],
        ['Ultima ricerca', watch.last_scan_at ? h('span', { class: 'iks-inline-icon' }, resultStatusBadge(watch.last_scan_status), timeEl(watch.last_scan_at)) : 'mai'],
        ['Ultima offerta trovata', watch.last_match_at ? timeEl(watch.last_match_at) : 'mai']
      ])),
      section('Offerte disponibili (' + fmtNumber(stats.offers_available ?? available.length) + ')',
        available.length
          ? h('div', { class: 'iks-offer-grid' }, ...available.slice(0, 12).map(offerCard))
          : emptyState({ icon: 'tags', title: 'Nessuna offerta disponibile', text: 'Lo scanner ti avvisa appena ne compare una.' }),
        offers.length
          ? h('p', { class: 'mt-2 mb-0' }, internalLink(href('offers', { watch: watch.id, status: 'all' }), 'Tutte le offerte di questo prodotto (' + plural(offers.length, 'offerta', 'offerte') + ')'))
          : null),
      section('Ultime ricerche', results.length
        ? h('ul', { class: 'iks-results-list' }, ...results.map((result) => h('li', null,
          resultStatusBadge(result.status),
          timeEl(result.created_at),
          h('span', { class: 'iks-muted small', text: plural(result.items, 'risultato', 'risultati') + ', ' + plural(result.matches, 'corrispondenza', 'corrispondenze') + (result.new_matches ? ', ' + plural(result.new_matches, 'nuova', 'nuove') : '') }),
          result.run_id ? scanLink(result.run_id, 'scansione #' + result.run_id) : null,
          result.error ? h('span', { class: 'text-danger-emphasis small w-100', text: result.error }) : null)))
        : h('p', { class: 'iks-muted mb-0', text: 'Non ancora cercato.' })))

    const editBtn = h('button', { type: 'button', class: 'btn btn-outline-primary', data: { action: 'edit' } }, icon('pencil'), h('span', { class: 'ms-1', text: 'Modifica' }))
    editBtn.addEventListener('click', async () => {
      const saved = await editWatch({ watch, stores })
      if (saved) resource.load({ force: true })
    })
    const scanBtn = h('button', { type: 'button', class: 'btn btn-primary', disabled: !watch.enabled, data: { action: 'scan' } }, icon('arrow-repeat'), h('span', { class: 'ms-1', text: 'Scansiona ora' }))
    scanBtn.addEventListener('click', () => scanWatch(scanBtn, watch))
    const deleteBtn = h('button', { type: 'button', class: 'btn btn-outline-danger me-auto', data: { action: 'delete' } }, icon('trash'), h('span', { class: 'ms-1', text: 'Elimina' }))
    deleteBtn.addEventListener('click', async () => {
      if (await deleteWatch(watch)) ctx.close()
    })
    drawer.setFooter(deleteBtn, editBtn, scanBtn)
  }

  const resource = ctx.resource(async (signal) => {
    const id = currentId
    if (!id) return null
    const [detail, storeData] = await Promise.all([
      api.get('api/watches/' + encodeURIComponent(id), null, { signal, quiet: true }).catch((error) => {
        if (error && error.status === 404) return null
        throw error
      }),
      api.get('api/stores', null, { signal, quiet: true }).catch(() => null)
    ])
    return { id, data: detail, stores: storeData }
  }, {
    name: 'watch-detail',
    primary: true,
    coalesceMs: 800,
    reloadOn: (event) => {
      if (!currentId || !event) return false
      const payload = event.payload || {}
      if (['watch_updated', 'watch_deleted'].includes(event.type)) return String(payload.watch_id) === currentId
      return ['scan_finished', 'offer_new', 'offer_gone', 'offer_back'].includes(event.type)
    },
    onData: (result) => {
      if (!result || result.id !== currentId) return
      if (result.stores && Array.isArray(result.stores.items)) stores = result.stores.items
      if (!result.data) {
        rendered = ''
        drawer.setTitle('Prodotto #' + currentId)
        drawer.setBody(emptyState({ icon: 'question-circle', title: 'Prodotto non trovato', text: 'Potrebbe essere stato eliminato.' }))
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

  return {
    open (id) {
      currentId = String(id)
      rendered = ''
      drawer.setTitle('Prodotto #' + currentId)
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

