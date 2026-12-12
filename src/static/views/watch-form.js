/*
 * The product dialog (add / edit a watched product), shared by Prodotti and
 * the product drawer. Not a view: views/watches.js and views/watch-detail.js
 * import it.
 */
import * as api from '../core/api.js'
import { formDialog } from '../core/dialog.js'
import { h, icon } from '../core/dom.js'
import { MATCH_MODE } from '../core/labels.js'
import { nextId, storeName } from '../core/ui.js'

function field (label, control, help, extra) {
  const id = control.id || nextId('wf')
  control.id = id
  const helpId = help ? id + '-help' : null
  if (helpId) control.setAttribute('aria-describedby', helpId)
  return h('div', { class: ['mb-3', extra && extra.class] },
    h('label', { class: 'form-label', for: id, text: label }),
    control,
    help ? h('p', { id: helpId, class: 'iks-help', text: help }) : null)
}

function radioGroup (name, legend, options, value) {
  const id = nextId('wf-' + name)
  return h('fieldset', { class: 'mb-3', id },
    h('legend', { class: 'form-label fs-6', text: legend }),
    ...options.map((option) => {
      const inputId = id + '-' + option.value
      const helpId = option.help ? inputId + '-help' : null
      return h('div', { class: 'form-check' },
        h('input', { id: inputId, class: 'form-check-input', type: 'radio', name, value: option.value, checked: option.value === value, attrs: helpId ? { 'aria-describedby': helpId } : null }),
        h('label', { class: 'form-check-label', for: inputId }, option.icon ? icon(option.icon, { class: 'me-1' }) : null, option.label),
        option.help ? h('p', { id: helpId, class: 'iks-help mt-0', text: option.help }) : null)
    }))
}

/**
 * Open the dialog. o: { watch (null: a new product), stores (api/stores
 * items) }. Resolves with the saved watch, or null when cancelled.
 */
export async function editWatch (o) {
  const watch = o.watch || null
  const stores = Array.isArray(o.stores) ? [...o.stores] : []
  stores.sort((a, b) => Number(b.enabled) - Number(a.enabled) || storeName(a.name).localeCompare(storeName(b.name), 'it'))
  let saved = null

  const query = h('input', {
    class: 'form-control',
    type: 'text',
    name: 'query',
    value: watch ? watch.query : '',
    placeholder: 'Per esempio BILLY o divano letto',
    attrs: { required: true, minlength: 2, maxlength: 100, autocomplete: 'off', spellcheck: 'false' }
  })
  const mode = radioGroup('match_mode', 'Come riconoscere il prodotto', Object.entries(MATCH_MODE).map(([value, meta]) => ({
    value, label: meta.label, help: meta.description, icon: meta.icon
  })), watch ? watch.match_mode : 'words')
  const maxPrice = h('input', {
    class: 'form-control',
    type: 'number',
    name: 'max_price',
    value: watch && watch.max_price !== null && watch.max_price !== undefined ? String(watch.max_price) : '',
    placeholder: 'Nessun limite',
    attrs: { min: '0.01', max: '999999', step: '0.01', inputmode: 'decimal' }
  })
  const allStores = watch ? watch.store_ids === null || watch.store_ids === undefined : true
  const selected = new Set(watch && Array.isArray(watch.store_ids) ? watch.store_ids.map(String) : [])
  const scope = radioGroup('store_scope', 'Negozi', [
    { value: 'all', label: 'Tutti i negozi attivi', help: 'Segue i negozi attivati nella sezione Negozi.' },
    { value: 'some', label: 'Solo i negozi scelti' }
  ], allStores ? 'all' : 'some')
  const pickerId = nextId('wf-stores')
  const picker = h('div', { id: pickerId, class: 'iks-store-picker', role: 'group', aria: { label: 'Negozi scelti' } },
    ...(stores.length
      ? stores.map((store) => {
        const inputId = pickerId + '-' + store.id
        return h('div', { class: 'form-check' },
          h('input', { id: inputId, class: 'form-check-input', type: 'checkbox', name: 'store_ids', value: String(store.id), checked: selected.has(String(store.id)) }),
          h('label', { class: 'form-check-label', for: inputId }, storeName(store.name, store.id),
            store.enabled ? null : h('span', { class: 'iks-muted small', text: ' (non attivo)' })))
      })
      : [h('p', { class: 'iks-muted mb-0', text: 'Nessun negozio: lo scanner scarica l\'elenco da IKEA al primo avvio.' })]))
  const pickerError = h('p', { class: 'iks-form-error', role: 'alert', hidden: true, text: 'Scegli almeno un negozio.' })
  const enabled = h('input', { class: 'form-check-input', type: 'checkbox', role: 'switch', name: 'enabled', checked: watch ? Boolean(watch.enabled) : true })
  const enabledId = nextId('wf-enabled')
  enabled.id = enabledId
  const note = h('textarea', { class: 'form-control', name: 'note', attrs: { rows: '2', maxlength: '500' } })
  note.value = watch && watch.note ? watch.note : ''

  function syncPicker () {
    const some = scope.querySelector('input[value=some]').checked
    picker.setAttribute('aria-disabled', some ? 'false' : 'true')
    for (const input of picker.querySelectorAll('input')) input.disabled = !some
    if (!some) pickerError.hidden = true
  }
  scope.addEventListener('change', syncPicker)
  syncPicker()

  const body = h('div', { class: 'iks-watch-form' },
    field('Nome del prodotto', query, 'Quello che cerchi sul sito IKEA: il nome del prodotto (BILLY, KALLAX) o qualche parola.'),
    mode,
    field('Prezzo massimo (€)', maxPrice, 'Facoltativo: le offerte più care vengono ignorate.'),
    scope, picker, pickerError,
    h('div', { class: 'form-check form-switch my-3' },
      enabled, h('label', { class: 'form-check-label', for: enabledId, text: 'Prodotto attivo (incluso nelle scansioni)' })),
    field('Nota', note, 'Facoltativa, visibile solo nella console.'))

  const ok = await formDialog({
    title: watch ? 'Modifica il prodotto' : 'Aggiungi un prodotto',
    body,
    submitLabel: watch ? 'Salva' : 'Aggiungi',
    onSubmit: async (form) => {
      const data = new FormData(form)
      const some = data.get('store_scope') === 'some'
      const storeIds = some ? data.getAll('store_ids').map(String) : null
      if (some && !storeIds.length) {
        pickerError.hidden = false
        return 'Scegli almeno un negozio, oppure "Tutti i negozi attivi".'
      }
      const priceText = String(data.get('max_price') || '').trim().replace(',', '.')
      const payload = {
        query: String(data.get('query') || '').trim(),
        match_mode: String(data.get('match_mode') || 'words'),
        max_price: priceText ? Number(priceText) : null,
        store_ids: storeIds,
        enabled: enabled.checked,
        note: String(data.get('note') || '').trim() || null
      }
      if (payload.max_price !== null && !(payload.max_price > 0)) return 'Il prezzo massimo deve essere maggiore di zero.'
      try {
        const result = watch
          ? await api.request('api/watches/' + encodeURIComponent(watch.id), { method: 'PATCH', body: payload, quiet: true })
          : await api.post('api/watches', payload, { quiet: true })
        saved = (result && result.watch) || result || true
        return true
      } catch (error) {
        return (error && error.detail) || 'Salvataggio non riuscito'
      }
    }
  })
  return ok ? saved : null
}
