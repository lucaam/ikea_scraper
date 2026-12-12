/*
 * Badges, pills and small labelled values. Colour is never the only
 * signal: every badge has an icon and a text.
 */
import { h, icon, internalLink, pii } from './dom.js'
import { fmtAgo, fmtNumber, fmtPrice } from './format.js'
import {
  AUTH_METHOD, ROLE, SCANNER_ACTIVITY, commandStatusMeta, conditionMeta, matchModeMeta, notificationKindMeta,
  notificationStatusMeta, resultStatusMeta, scanStatusMeta, scanTriggerMeta, scannerStateMeta
} from './labels.js'
import { openOverlay, overlayHref } from './router.js'

/** span.iks-badge.tone-<tone> with an optional icon. */
export function toneBadge (text, tone, iconName) {
  return h('span', { class: ['iks-badge', 'tone-' + (tone || 'secondary')] },
    iconName ? icon(iconName) : null,
    h('span', { text }))
}

export function scanStatusBadge (status) {
  const meta = scanStatusMeta(status)
  const badge = toneBadge(meta.label, meta.tone, meta.icon)
  badge.dataset.status = String(status || 'unknown')
  return badge
}

export function scanTriggerLabel (trigger) {
  const meta = scanTriggerMeta(trigger)
  return h('span', { class: 'iks-inline-icon' }, icon(meta.icon), h('span', { text: meta.label }))
}

export function resultStatusBadge (status) {
  const meta = resultStatusMeta(status)
  const badge = toneBadge(meta.label, meta.tone, meta.icon)
  if (meta.hint) badge.title = meta.hint
  badge.dataset.status = String(status || 'unknown')
  return badge
}

export function commandStatusBadge (status) {
  const meta = commandStatusMeta(status)
  return toneBadge(meta.label, meta.tone, meta.icon)
}

export function matchModeBadge (mode) {
  const meta = matchModeMeta(mode)
  const badge = toneBadge(meta.label, 'secondary', meta.icon)
  if (meta.description) badge.title = meta.description
  return badge
}

export function notificationKindBadge (kind) {
  const meta = notificationKindMeta(kind)
  return toneBadge(meta.label, meta.tone, meta.icon)
}

export function notificationStatusBadge (status) {
  const meta = notificationStatusMeta(status)
  const badge = toneBadge(meta.label, meta.tone, meta.icon)
  badge.dataset.status = String(status || '')
  return badge
}

export function conditionBadge (code) {
  const meta = conditionMeta(code)
  return meta ? toneBadge(meta.label, meta.tone, 'patch-check') : null
}

/** The yellow "-45 %" badge (null without a discount). */
export function discountBadge (percent) {
  const value = Number(percent)
  if (!Number.isFinite(value) || value <= 0) return null
  return h('span', { class: 'iks-discount', title: 'Sconto rispetto al prezzo pieno' },
    h('span', { class: 'visually-hidden', text: 'sconto ' }), '−' + fmtNumber(value) + ' %')
}

export function availabilityBadge (offer) {
  if (offer && offer.available) return toneBadge('Disponibile', 'success', 'bag-check')
  return toneBadge('Non più disponibile', 'secondary', 'bag-x')
}

/** Current price, the full price struck through, and the discount badge. */
export function priceBlock (offer, o) {
  const opts = o || {}
  const original = Number(offer && offer.original_price)
  const price = Number(offer && offer.price)
  const showOriginal = Number.isFinite(original) && Number.isFinite(price) && original > price
  return h('span', { class: ['iks-price', opts.large ? 'iks-price-lg' : null] },
    h('span', { class: 'iks-price-now', text: fmtPrice(offer && offer.price, offer && offer.currency) }),
    showOriginal
      ? h('s', { class: 'iks-price-was', title: 'Prezzo pieno' },
        h('span', { class: 'visually-hidden', text: 'invece di ' }), fmtPrice(original, offer.currency))
      : null,
    opts.discount === false ? null : discountBadge(offer && offer.discount_percent))
}

function overlayLink (kind, id, content, cls) {
  const link = internalLink(overlayHref(kind, id), content, { class: cls })
  // The href is computed now; on click use the route of that moment.
  link.addEventListener('click', (event) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    event.preventDefault()
    openOverlay(kind, id)
  })
  return link
}

export function offerLink (id, text, cls) {
  return overlayLink('offer', String(id), text || '#' + id, cls)
}

export function watchLink (id, text, cls) {
  return overlayLink('watch', String(id), text || '#' + id, cls)
}

export function scanLink (id, text, cls) {
  return overlayLink('scan', String(id), text || '#' + id, cls || 'iks-mono')
}

/** A Telegram chat id (personal data: blurred in privacy mode). */
export function chatIdLabel (chatId, label) {
  return pii(h('span', { class: 'iks-chat' },
    icon(String(chatId || '').startsWith('@') ? 'megaphone' : 'telegram', { class: 'me-1' }),
    label ? h('span', { class: 'me-1', text: label }) : null,
    h('span', { class: label ? 'iks-mono text-body-secondary' : 'iks-mono', text: String(chatId ?? '—') })))
}

/** The scanner pill (also used by the top bar). */
export function scannerPill (scanner) {
  const state = scanner && scanner.state ? scanner.state : 'never'
  const meta = scannerStateMeta(state)
  const last = scanner && scanner.heartbeat_at ? 'ultimo segnale ' + fmtAgo(scanner.heartbeat_at) : 'nessun segnale'
  const activity = scanner && state === 'online' && scanner.activity ? SCANNER_ACTIVITY[scanner.activity] : null
  return h('span', { class: ['iks-pill', 'tone-' + meta.tone], title: last, data: { state } },
    h('span', { class: 'iks-pill-dot', aria: { hidden: 'true' } }),
    icon(scanner && scanner.activity === 'scanning' && state === 'online' ? 'arrow-repeat' : meta.icon,
      { class: scanner && scanner.activity === 'scanning' && state === 'online' ? 'iks-spin' : null }),
    h('span', { class: 'iks-pill-text', text: activity === 'scansione in corso' ? 'Scansione in corso' : meta.label }),
    h('span', { class: 'visually-hidden', text: ', ' + last }))
}

export function roleBadge (role) {
  const label = Object.prototype.hasOwnProperty.call(ROLE, role) ? ROLE[role] : String(role || '—')
  return toneBadge(label, role === 'admin' ? 'primary' : 'secondary', role === 'admin' ? 'shield-lock' : 'person')
}

export function authBadge (method) {
  const label = Object.prototype.hasOwnProperty.call(AUTH_METHOD, method) ? AUTH_METHOD[method] : String(method || '—')
  return toneBadge(label, method === 'oauth' ? 'info' : 'secondary', method === 'oauth' ? 'person-badge' : 'key')
}

/** "Attivo" / "Disattivato". */
export function enabledBadge (enabled) {
  return enabled ? toneBadge('Attivo', 'success', 'toggle-on') : toneBadge('Disattivato', 'secondary', 'toggle-off')
}
