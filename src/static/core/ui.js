/*
 * Building blocks shared by the views: section cards, fact lists, the offer
 * cell / card, store names and the wait for a command run by the scanner.
 */
import * as api from './api.js'
import { availabilityBadge, conditionBadge, offerLink, priceBlock } from './badges.js'
import { h, icon, ikeaImage, timeEl } from './dom.js'
import { reasonLabel } from './labels.js'

let counter = 0

/** A unique DOM id. */
export function nextId (prefix) {
  counter += 1
  return 'iks-' + prefix + '-' + counter
}

/**
 * section.card with an h2 title. o: { class, actions: [nodes], subtitle,
 * titleTag ('h2'), id }.
 */
export function card (title, opts, ...body) {
  const o = opts || {}
  const titleId = nextId('card')
  return h('section', { id: o.id, class: ['card iks-card iks-section', o.class], aria: { labelledby: titleId } },
    h('div', { class: 'card-body' },
      h('div', { class: 'iks-card-head' },
        h(o.titleTag || 'h2', { id: titleId, class: 'iks-card-title mb-0', text: title }),
        o.actions && o.actions.length ? h('div', { class: 'iks-card-actions' }, ...o.actions) : null),
      o.subtitle ? h('p', { class: 'iks-card-subtitle', text: o.subtitle }) : null,
      ...body))
}

/** dl.iks-facts from [label, value] pairs (null values are skipped). */
export function facts (pairs, opts) {
  const o = opts || {}
  const items = []
  for (const pair of pairs) {
    if (!pair) continue
    const [label, value, key] = pair
    if (value === null || value === undefined) continue
    items.push(h('dt', { text: label }))
    items.push(h('dd', { data: key ? { field: key } : null }, value instanceof Node ? value : String(value)))
  }
  return h('dl', { class: ['iks-facts', o.class] }, ...items)
}

/** "1 offerta" / "3 offerte". */
export function plural (n, one, many) {
  const value = Number(n) || 0
  return value.toLocaleString('it-IT') + ' ' + (value === 1 ? one : many)
}

/** The store name of an offer or a store row ("IKEA " is dropped). */
export function storeName (name, id) {
  const text = String(name || '').replace(/^IKEA\s+/i, '').trim()
  return text || (id ? 'Negozio ' + id : '—')
}

function offerTitle (offer, opts) {
  const text = String(offer.title || '?')
  return opts && opts.link === false ? h('span', { text }) : offerLink(offer.id, text)
}

/** Thumbnail, name (link to the offer), description and badges: a table cell. */
export function offerCell (offer, opts) {
  const o = opts || {}
  const reason = reasonLabel(offer.reason_code, offer.reason)
  return h('div', { class: 'iks-offer-cell' },
    ikeaImage(offer.thumbnail_url || offer.image_url, offer.title, { size: 'sm' }),
    h('div', { class: 'iks-offer-text' },
      h('span', { class: 'iks-offer-title' }, offerTitle(offer, o)),
      offer.description ? h('span', { class: 'iks-offer-desc', text: offer.description }) : null,
      h('span', { class: 'iks-offer-meta' },
        conditionBadge(offer.condition),
        reason ? h('span', { class: 'iks-badge tone-secondary', title: 'Motivo dello sconto' }, icon('info-circle'), h('span', { text: reason })) : null,
        o.availability ? availabilityBadge(offer) : null)))
}

/** An offer as a card (grids): the whole card opens the offer. */
export function offerCard (offer) {
  return h('article', { class: 'iks-offer-card', data: { key: String(offer.id) } },
    ikeaImage(offer.thumbnail_url || offer.image_url, offer.title, { size: 'md' }),
    h('div', { class: 'iks-offer-text' },
      h('h3', { class: 'iks-offer-title h6 mb-0' }, offerTitle(offer)),
      offer.description ? h('p', { class: 'iks-offer-desc mb-0', text: offer.description }) : null),
    priceBlock(offer),
    h('div', { class: 'iks-offer-card-foot' },
      h('span', { class: 'iks-inline-icon' }, icon('shop'), h('span', { text: storeName(offer.store_name, offer.store_id) })),
      timeEl(offer.first_seen_at)))
}

/**
 * Wait for a command queued for the scanner (api/commands/{id}) to end:
 * resolves with the command (status done / failed / cancelled), or with the
 * last state seen after timeoutMs (still queued or running).
 */
export async function waitForCommand (id, opts) {
  const o = opts || {}
  const deadline = Date.now() + (o.timeoutMs || 60000)
  let delay = 800
  let command = null
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, delay))
    if (o.signal && o.signal.aborted) return command
    try {
      command = await api.get('api/commands/' + encodeURIComponent(id), null, { quiet: true, background: true, signal: o.signal })
    } catch (error) {
      if (error && (error.status === 401 || error.status === 403)) throw error
    }
    if (command && !['queued', 'running'].includes(command.status)) return command
    delay = Math.min(3000, Math.round(delay * 1.4))
  }
  return command
}

/** A small "x di y" progress bar (<progress>). */
export function progressBar (done, total, label) {
  const max = Math.max(1, Number(total) || 0)
  const value = Math.min(max, Math.max(0, Number(done) || 0))
  return h('progress', { class: 'iks-progress-bar', attrs: { max: String(max), value: String(value) }, aria: { label: label || 'Avanzamento' } })
}
