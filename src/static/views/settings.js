/*
 * Impostazioni (#/settings): the settings an administrator changes at
 * runtime (api/settings). Each one shows whether it is the default (from
 * the deployment) or set in the console, and can go back to the default.
 * Switches save at once; the scan interval (minutes here, seconds in the
 * API) has its own "Salva".
 */
import { runAction } from '../core/actions.js'
import * as api from '../core/api.js'
import { toneBadge } from '../core/badges.js'
import { errorState, h, icon, timeEl } from '../core/dom.js'
import { fmtEvery } from '../core/format.js'
import { APP_SETTINGS, SETTING_SOURCE } from '../core/labels.js'
import { card, nextId } from '../core/ui.js'

const ORDER = ['scan_interval_seconds', 'scans_paused', 'notify_new_offers', 'notify_price_drops', 'send_photos']
const GROUPS = [
  { title: 'Scansioni', keys: ['scan_interval_seconds', 'scans_paused'] },
  { title: 'Notifiche Telegram', keys: ['notify_new_offers', 'notify_price_drops', 'send_photos'] }
]

function sourceBadge (item) {
  return item.source === 'console'
    ? toneBadge(SETTING_SOURCE.console, 'primary', 'pencil-square')
    : toneBadge(SETTING_SOURCE.default, 'secondary', 'gear')
}

function defaultText (key, item) {
  const meta = APP_SETTINGS[key]
  if (!meta) return String(item.default)
  if (meta.unit === 'minutes') return fmtEvery(item.default)
  return item.default ? 'attivo' : 'disattivato'
}

export default function createView (ctx) {
  ctx.header({ title: 'Impostazioni', description: 'Come lavora lo scanner. Le modifiche valgono dalla prossima scansione.' })

  const groupBodies = new Map(GROUPS.map((group) => [group.title, h('div', { class: 'iks-settings-rows' })]))
  const errorBox = h('div', { hidden: true })
  ctx.root.append(errorBox, ...GROUPS.map((group) => card(group.title, null, groupBodies.get(group.title))))

  async function save (key, value, button) {
    return runAction(button || null, () => api.put('api/settings', { [key]: value }), {
      success: () => (value === null ? 'Impostazione riportata al valore predefinito' : 'Impostazione salvata')
    })
  }

  function meta (item, key) {
    return h('div', { class: 'iks-settings-meta' },
      sourceBadge(item),
      item.source === 'console'
        ? h('span', { class: 'iks-muted small' }, 'modificata ', timeEl(item.updated_at), item.updated_by ? ' da ' + item.updated_by : '', ' · predefinito: ' + defaultText(key, item))
        : null)
  }

  function resetButton (key, item) {
    if (item.source !== 'console') return null
    const btn = h('button', { type: 'button', class: 'btn btn-sm btn-link p-0', data: { action: 'reset', setting: key } }, icon('arrow-counterclockwise'), h('span', { class: 'ms-1', text: 'Usa il valore predefinito' }))
    btn.addEventListener('click', async () => {
      if (await save(key, null, btn)) settings.load({ force: true })
    })
    return btn
  }

  function intervalRow (key, item) {
    const info = APP_SETTINGS[key]
    const id = nextId('setting-' + key)
    const helpId = id + '-help'
    const minMinutes = Math.ceil((Number(item.minimum) || 60) / 60)
    const maxMinutes = Math.floor((Number(item.maximum) || 86400) / 60)
    const input = h('input', {
      id,
      class: 'form-control form-control-sm iks-interval-input',
      type: 'number',
      name: key,
      value: String(Math.round(Number(item.value) / 60)),
      attrs: { min: String(minMinutes), max: String(maxMinutes), step: '1', required: true, inputmode: 'numeric', 'aria-describedby': helpId }
    })
    const submit = h('button', { type: 'submit', class: 'btn btn-sm btn-primary', data: { action: 'save', setting: key }, text: 'Salva' })
    const error = h('p', { class: 'iks-form-error mb-0', role: 'alert', hidden: true })
    const form = h('form', { class: 'iks-inline-form', attrs: { novalidate: true } },
      h('div', { class: 'input-group input-group-sm iks-interval-group' }, input, h('span', { class: 'input-group-text', text: 'minuti' })),
      submit)
    form.addEventListener('submit', async (event) => {
      event.preventDefault()
      error.hidden = true
      const minutes = Number(input.value)
      if (!input.checkValidity() || !Number.isInteger(minutes)) {
        input.classList.add('is-invalid')
        input.setAttribute('aria-invalid', 'true')
        error.textContent = 'Scegli un numero intero di minuti tra ' + minMinutes + ' e ' + maxMinutes + '.'
        error.hidden = false
        input.focus()
        return
      }
      input.classList.remove('is-invalid')
      input.removeAttribute('aria-invalid')
      if (await save(key, minutes * 60, submit)) settings.load({ force: true })
    })
    return h('div', { class: 'iks-check-row', data: { setting: key } },
      h('div', { class: 'iks-check-row-text' },
        h('label', { class: 'iks-check-row-label', for: id, text: info.label }),
        h('p', { id: helpId, class: 'iks-help', text: info.help + ' Attuale: ' + fmtEvery(item.value) + '.' }),
        meta(item, key), resetButton(key, item)),
      h('div', { class: 'iks-settings-control' }, form, error))
  }

  function switchRow (key, item) {
    const info = APP_SETTINGS[key] || { label: key, help: '' }
    const id = nextId('setting-' + key)
    const helpId = id + '-help'
    const input = h('input', { id, class: 'form-check-input', type: 'checkbox', role: 'switch', checked: Boolean(item.value), data: { setting: key }, attrs: { 'aria-describedby': helpId } })
    input.addEventListener('change', async () => {
      input.disabled = true
      const ok = await save(key, input.checked, null)
      input.disabled = false
      if (!ok) input.checked = !input.checked
      settings.load({ force: true })
    })
    return h('div', { class: 'iks-check-row', data: { setting: key } },
      h('div', { class: 'iks-check-row-text' },
        h('label', { class: 'iks-check-row-label', for: id, text: info.label }),
        h('p', { id: helpId, class: 'iks-help', text: info.help }),
        meta(item, key), resetButton(key, item)),
      h('div', { class: 'form-check form-switch iks-settings-control mb-0' }, input))
  }

  function render (data) {
    const values = (data && data.settings) || {}
    for (const group of GROUPS) {
      const body = groupBodies.get(group.title)
      const rows = []
      for (const key of group.keys) {
        const item = values[key]
        if (!item) continue
        rows.push(item.type === 'int' || APP_SETTINGS[key]?.unit === 'minutes' ? intervalRow(key, item) : switchRow(key, item))
      }
      body.replaceChildren(...rows)
    }
    // settings added by a newer server, not known here: shown read-only
    const unknown = Object.keys(values).filter((key) => !ORDER.includes(key))
    if (unknown.length) {
      const last = groupBodies.get(GROUPS[GROUPS.length - 1].title)
      for (const key of unknown) {
        last.append(h('div', { class: 'iks-check-row' }, h('span', { text: key }), h('span', { class: 'iks-mono', text: String(values[key].value) })))
      }
    }
  }

  const settings = ctx.resource((signal) => api.get('api/settings', null, { signal }), {
    name: 'settings',
    primary: true,
    reloadOn: ['settings_updated'],
    onData: (data) => {
      errorBox.hidden = true
      // keep the focus on the control the user just used
      const active = document.activeElement
      const focusKey = active && active.closest ? (active.closest('[data-setting]') || {}).dataset?.setting : null
      const focusIsInput = active && active.tagName === 'INPUT'
      render(data)
      if (focusKey) {
        const row = ctx.root.querySelector('.iks-check-row[data-setting="' + focusKey + '"]')
        const target = row && (focusIsInput ? row.querySelector('input') : row.querySelector('button, input'))
        if (target) target.focus()
      }
    },
    onError: (error) => {
      errorBox.hidden = false
      errorBox.replaceChildren(errorState(error, () => settings.load({ force: true })))
    }
  })

  return { show () {} }
}
