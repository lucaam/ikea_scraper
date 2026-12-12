/*
 * DOM helpers: the only way the console builds markup.
 *
 * Text goes into the DOM as Text nodes / textContent only (never as HTML),
 * links to database values go through externalLink() (http/https only), and
 * h() refuses event-handler attributes, style, srcdoc and any href/src that
 * is not one of the console's own relative paths. Trusted Types are enforced
 * by the CSP ("require-trusted-types-for 'script'; trusted-types 'none'"),
 * so a string-to-HTML sink would throw anyway.
 */
import { fmtAgo, fmtDate } from './format.js'
import { toast } from './toast.js'

const SAFE_URL_PREFIXES = ['#/', 'static/', 'api/', 'login', 'logout']
const URL_ATTRS = new Set(['href', 'src', 'action', 'formaction', 'xlink:href', 'poster', 'data'])
const FORBIDDEN_ATTRS = new Set(['style', 'srcdoc'])
const MAX_URL_LENGTH = 2048

// Every CSP / Trusted Types violation is logged as a console error, so the
// browser tests (which fail on console errors) catch it.
document.addEventListener('securitypolicyviolation', (event) => {
  console.error('CSP violation', event.violatedDirective, event.blockedURI)
})

function checkAttribute (name, value) {
  const key = String(name).toLowerCase()
  if (key.startsWith('on')) throw new TypeError('Event-handler attributes are not allowed: ' + name)
  if (FORBIDDEN_ATTRS.has(key)) throw new TypeError('Attribute not allowed: ' + name)
  if (URL_ATTRS.has(key)) {
    const text = String(value)
    if (!SAFE_URL_PREFIXES.some((prefix) => text.startsWith(prefix))) {
      throw new TypeError('Only relative console URLs are allowed in ' + name + ': ' + text)
    }
  }
}

function setAttr (node, name, value) {
  if (value === null || value === undefined || value === false) return
  checkAttribute(name, value)
  node.setAttribute(name, value === true ? '' : String(value))
}

function appendChildren (node, children) {
  for (const child of children) {
    if (child === null || child === undefined || child === false) continue
    if (Array.isArray(child)) appendChildren(node, child)
    else if (child instanceof Node) node.append(child)
    else node.append(document.createTextNode(String(child)))
  }
}

/**
 * Create an element.
 * props: id, class (string | array), text, title, type, value, name, role,
 * hidden, disabled, checked, tabIndex, placeholder, href / src / for (same
 * policy as attrs), attrs, aria (aria-*), data (data-*), on ({ event:
 * listener }). Unknown props throw TypeError; so do attributes starting with
 * "on", style, srcdoc, and href/src values that do not start with '#/',
 * 'static/', 'api/', 'login' or 'logout'.
 * children: Node | string | number | null | undefined | false | array.
 */
export function h (tag, props, ...children) {
  const node = document.createElement(tag)
  const p = props || {}
  for (const [key, value] of Object.entries(p)) {
    if (value === undefined || value === null) continue
    switch (key) {
      case 'id': node.id = String(value); break
      case 'class': {
        const names = (Array.isArray(value) ? value : [value]).flatMap((item) => (item ? String(item).split(/\s+/) : [])).filter(Boolean)
        if (names.length) node.classList.add(...names)
        break
      }
      case 'text': node.textContent = String(value); break
      case 'title': node.title = String(value); break
      case 'type': node.setAttribute('type', String(value)); break
      case 'value': break // set after the children (select options)
      case 'name': node.setAttribute('name', String(value)); break
      case 'role': node.setAttribute('role', String(value)); break
      case 'placeholder': node.setAttribute('placeholder', String(value)); break
      case 'hidden': node.hidden = Boolean(value); break
      case 'disabled': node.disabled = Boolean(value); break
      case 'checked': break // set after the children
      case 'href':
      case 'src':
      case 'for':
        setAttr(node, key, value)
        break
      case 'tabIndex': node.tabIndex = Number(value); break
      case 'attrs':
        for (const [name, attr] of Object.entries(value)) setAttr(node, name, attr)
        break
      case 'aria':
        for (const [name, attr] of Object.entries(value)) setAttr(node, 'aria-' + name, attr)
        break
      case 'data':
        for (const [name, attr] of Object.entries(value)) setAttr(node, 'data-' + name, attr)
        break
      case 'on':
        for (const [event, listener] of Object.entries(value)) {
          if (typeof listener === 'function') node.addEventListener(event, listener)
        }
        break
      default:
        throw new TypeError('Unknown h() prop: ' + key)
    }
  }
  appendChildren(node, children)
  if (p.value !== undefined && p.value !== null) node.value = String(p.value)
  if (p.checked !== undefined && p.checked !== null) node.checked = Boolean(p.checked)
  return node
}

/** <i class="bi bi-NAME" aria-hidden="true"> (NAME without the "bi-" prefix). */
export function icon (name, opts) {
  const o = opts || {}
  return h('i', { class: ['bi', 'bi-' + String(name).replace(/^bi-/, ''), o.class], aria: { hidden: 'true' } })
}

/** A URL from the database: http(s) only, no credentials, at most 2048 chars. */
export function safeUrl (raw) {
  if (typeof raw !== 'string' || !raw || raw.length > MAX_URL_LENGTH) return null
  let url
  try {
    url = new URL(raw)
  } catch (e) {
    return null
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return null
  if (url.username || url.password) return null
  return url
}

function truncate (text, max) {
  return text.length > max ? text.slice(0, Math.max(1, max - 1)) + '…' : text
}

/**
 * An external link (new tab, no referrer) for a URL from the database;
 * anything else is shown as plain text.
 */
export function externalLink (raw, opts) {
  const o = opts || {}
  const max = o.maxLength || 48
  const url = safeUrl(raw)
  if (!url) {
    const span = h('span', { class: ['text-break', o.class], text: raw === null || raw === undefined || raw === '' ? '—' : String(raw) })
    if (o.pii) pii(span)
    return span
  }
  const rest = url.pathname === '/' && !url.search && !url.hash ? '' : url.pathname + url.search + url.hash
  const a = h('a', {
    class: ['iks-external', o.class],
    title: url.href,
    attrs: { target: '_blank', rel: 'noopener noreferrer nofollow', referrerpolicy: 'no-referrer' }
  },
  h('span', { class: 'iks-external-text', text: truncate(url.hostname + rest, max) }),
  icon('box-arrow-up-right', { class: 'iks-external-icon' }),
  h('span', { class: 'visually-hidden', text: ' (si apre in una nuova scheda)' }))
  a.href = url.href
  if (o.pii) pii(a)
  return a
}

const IKEA_IMAGE_ORIGIN = 'https://www.ikea.com'

/** A product image URL from the database: https://www.ikea.com/ only, else null. */
export function ikeaImageUrl (raw) {
  const url = safeUrl(raw)
  if (!url || url.origin !== IKEA_IMAGE_ORIGIN || url.protocol !== 'https:') return null
  return url
}

/**
 * A product image from https://www.ikea.com (the only external origin the
 * CSP allows for images): lazy, no referrer, and a placeholder icon when the
 * URL is not an IKEA one or the image does not load.
 * o: { class, size ('sm' | 'md' | 'lg'), alt }.
 */
export function ikeaImage (raw, alt, opts) {
  const o = opts || {}
  const frame = h('span', { class: ['iks-thumb', 'iks-thumb-' + (o.size || 'sm'), o.class] })
  const placeholder = () => {
    frame.classList.add('iks-thumb-empty')
    frame.replaceChildren(icon('image', { class: 'iks-thumb-icon' }), h('span', { class: 'visually-hidden', text: alt ? 'Immagine non disponibile: ' + alt : 'Immagine non disponibile' }))
  }
  const url = ikeaImageUrl(raw)
  if (!url) {
    placeholder()
    return frame
  }
  const img = document.createElement('img')
  img.alt = alt ? String(alt) : ''
  img.loading = o.eager ? 'eager' : 'lazy'
  img.decoding = 'async'
  img.referrerPolicy = 'no-referrer'
  img.addEventListener('error', placeholder, { once: true })
  img.src = url.href
  frame.append(img)
  return frame
}

/** A link inside the console: href must start with '#/'. */
export function internalLink (href, text, opts) {
  if (typeof href !== 'string' || !href.startsWith('#/')) {
    throw new TypeError('internalLink() needs a "#/..." href, got ' + href)
  }
  const o = opts || {}
  return h('a', { class: o.class, title: o.title, attrs: { href }, aria: o.aria }, text)
}

/** <time datetime title data-ago> with the relative time (refreshed every 15 s). */
export function timeEl (iso, opts) {
  const o = opts || {}
  const relative = o.relative !== false
  const prefix = o.prefix || ''
  if (!iso) return h('time', { text: '—' })
  const node = h('time', {
    title: fmtDate(iso),
    text: prefix + (relative ? fmtAgo(iso) : fmtDate(iso)),
    attrs: { datetime: iso }
  })
  if (relative) {
    node.dataset.ago = iso
    if (prefix) node.dataset.prefix = prefix
  }
  return node
}

export function refreshRelativeTimes (root) {
  for (const node of (root || document).querySelectorAll('time[data-ago]')) {
    node.textContent = (node.dataset.prefix || '') + fmtAgo(node.dataset.ago)
  }
}

/** A small "copy to clipboard" button (toast "Copiato"). */
export function copyButton (value, label = 'Copia') {
  const button = h('button', {
    type: 'button',
    class: 'btn btn-sm btn-outline-secondary iks-copy',
    title: label,
    aria: { label },
    on: {
      click: async () => {
        if (!navigator.clipboard || typeof navigator.clipboard.writeText !== 'function') {
          toast('Copia non disponibile in questo browser', { tone: 'warning' })
          return
        }
        try {
          await navigator.clipboard.writeText(String(value ?? ''))
          toast('Copiato', { tone: 'success' })
        } catch (e) {
          toast('Copia non riuscita', { tone: 'warning' })
        }
      }
    }
  }, icon('clipboard'))
  return button
}

/** Empty state: muted icon, title, optional text and action. */
export function emptyState (o) {
  return h('div', { class: 'iks-empty' },
    icon(o.icon || 'inbox', { class: 'iks-empty-icon' }),
    h('p', { class: 'iks-empty-title', text: o.title }),
    o.text ? h('p', { class: 'iks-empty-text', text: o.text }) : null,
    o.action || null)
}

/** Error state: an alert with the error text and a "Riprova" button. */
export function errorState (err, onRetry) {
  const text = (err && (err.detail || err.message)) || 'Errore imprevisto'
  return h('div', { class: 'alert alert-danger iks-error-state', role: 'alert' },
    h('div', { class: 'd-flex align-items-start gap-2' },
      icon('exclamation-triangle'),
      h('div', { class: 'flex-grow-1' },
        h('p', { class: 'mb-2', text: 'Impossibile caricare i dati: ' + text }),
        onRetry ? h('button', { type: 'button', class: 'btn btn-sm btn-outline-danger', on: { click: onRetry } }, icon('arrow-clockwise'), ' Riprova') : null)))
}

/** Placeholder table rows while the first load runs. */
export function skeletonRows (cols, rows = 5) {
  const result = []
  for (let r = 0; r < rows; r++) {
    const tr = h('tr', { class: 'iks-skeleton-row', aria: { hidden: 'true' } })
    for (let c = 0; c < cols; c++) tr.append(h('td', null, h('span', { class: 'iks-skeleton' })))
    result.push(tr)
  }
  return result
}

/** Mark personal data (blurred in privacy mode). */
export function pii (node) {
  node.classList.add('iks-pii')
  return node
}

export function clear (node) {
  node.replaceChildren()
}

export function debounce (fn, ms) {
  let timer = null
  const wrapped = function (...args) {
    clearTimeout(timer)
    timer = setTimeout(() => {
      timer = null
      fn.apply(this, args)
    }, ms)
  }
  wrapped.cancel = () => {
    clearTimeout(timer)
    timer = null
  }
  return wrapped
}

const stylesheets = new Set()

/** Add <link rel="stylesheet"> once per URL ('static/...' only). */
export function loadStylesheet (relativeUrl) {
  const url = String(relativeUrl)
  if (!url.startsWith('static/')) throw new TypeError('loadStylesheet() needs a "static/..." URL')
  if (stylesheets.has(url)) return
  stylesheets.add(url)
  const link = document.createElement('link')
  link.rel = 'stylesheet'
  link.href = url
  document.head.append(link)
}

/** Read text to screen readers (#announcer). */
export function announce (text) {
  const node = document.getElementById('announcer')
  if (!node) return
  node.textContent = ''
  setTimeout(() => { node.textContent = String(text) }, 50)
}

/** Empty #announcer if it still reads `text` (an announcement now outdated). */
export function clearAnnouncement (text) {
  const node = document.getElementById('announcer')
  if (!node) return
  setTimeout(() => { if (node.textContent === String(text)) node.textContent = '' }, 100)
}
