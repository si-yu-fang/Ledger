import { cents, settle, track, byCategory, wall, toUtc, stamp, split, payersOf, fillBlanks, checkReceipt } from './core.js'

const app = document.getElementById('app')
const sheet = document.getElementById('sheet')
const toastBox = document.getElementById('toast')
const bar = document.getElementById('bar')
const dock = document.getElementById('dock')
const deviceTz = Intl.DateTimeFormat().resolvedOptions().timeZone
const zones = [...new Set([deviceTz, ...Intl.supportedValuesOf('timeZone')])].sort()
const currencies = Intl.supportedValuesOf('currency')
const starterCategories = () => [
  ...['Food', 'Drinks', 'Transport', 'Lodging', 'Sights', 'Shopping'].map(name => ({ name, split: null })),
  { name: 'Supermarket', split: { Food: 50, Drinks: 50 } }
]
const state = { me: null, readAt: null, admin: null, books: [], book: null, raw: '', scope: 'mine', order: localStorage.getItem('ledger-order') || 'time' }

function h(tag, props, ...kids) {
  const el = document.createElement(tag)
  el.append(...kids.flat(Infinity).filter(k => k !== null && k !== undefined && k !== false))
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v)
    else if (k === 'value' || k === 'checked' || k === 'disabled') el[k] = v
    else el.setAttribute(k, v === true ? '' : v)
  }
  return el
}

function ring() {
  const box = h('template')
  box.innerHTML = `<svg class="ring" aria-hidden="true">${'<rect width="100%" height="100%" rx="23" pathLength="100"/>'.repeat(4)}</svg>`
  return box.content
}

async function api(method, path, body) {
  const photo = body instanceof Blob
  let res
  try {
    res = await fetch('/api/ledger' + path, {
      method, headers: { 'Content-Type': photo ? body.type : 'application/json' }, body: method === 'GET' ? undefined : photo ? body : JSON.stringify(body || {})
    })
  } catch {
    throw new Error('No connection. Check your network and try again')
  }
  const raw = await res.text()
  let data = {}
  try { data = JSON.parse(raw) } catch {}
  if (res.status === 401 && state.me) {
    state.me = null
    sheet.close()
    render()
  }
  if (!res.ok) throw Object.assign(new Error(data.detail || 'The server did not respond. Try again'), { status: res.status })
  return { data, raw }
}

const num = n => n.toLocaleString('en', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const money = c => num(c / 100)
const signed = c => (c > 0 ? '+' : c < 0 ? '−' : '') + money(Math.abs(c))
const shortDay = t => new Date(t + 'Z').toLocaleDateString('en-GB', { timeZone: 'UTC', day: 'numeric', month: 'short' })
const field = (label, input) => h('label', null, h('span', null, label), input)
const newId = () => [...crypto.getRandomValues(new Uint8Array(16))].map(b => b.toString(16).padStart(2, '0')).join('')

function toast(message) {
  toastBox.textContent = message
  clearTimeout(toast.timer)
  toast.timer = setTimeout(() => { toastBox.textContent = '' }, 2500)
}

function choices(name, options, selected, onchange) {
  return h('div', { class: 'choices' }, options.map(([value, label]) => h('label', null,
    h('input', { type: 'radio', name, value, checked: value === selected, onchange: () => onchange(value) }), h('span', null, label))))
}

function currencySelect(value, first, props) {
  const top = [...new Set(first.filter(Boolean))]
  const option = c => h('option', { value: c }, c)
  return h('select', { ...props, value },
    h('optgroup', { label: 'Often used' }, top.map(option)),
    h('optgroup', { label: 'All' }, currencies.filter(c => !top.includes(c)).map(option)))
}

const zoneSelect = (value, props) => h('select', { ...props, value }, zones.map(z => h('option', { value: z }, z.replaceAll('_', ' '))))

function submitting(form, error, work) {
  form.addEventListener('submit', async e => {
    e.preventDefault()
    const button = form.querySelector('[type=submit]')
    if (button.disabled) return
    const label = button.textContent
    button.disabled = true
    button.textContent = button.dataset.busy || label
    error.textContent = ''
    try {
      await work()
    } catch (err) {
      error.textContent = err.message
    }
    button.disabled = false
    button.textContent = label
  })
  return form
}

const CODE_LIFE = 10 * 60 * 1000
const RESEND_AFTER = 30 * 1000
const pending = {
  read() {
    try {
      const kept = JSON.parse(localStorage.getItem('ledger-code'))
      return Date.now() - kept.at < CODE_LIFE ? kept : null
    } catch {
      return null
    }
  },
  save: (email, mailed) => localStorage.setItem('ledger-code', JSON.stringify({ email, mailed, at: Date.now() })),
  clear: () => localStorage.removeItem('ledger-code')
}

async function sendCode(address) {
  const email = address.trim().toLowerCase()
  const { data } = await api('POST', '/login', { email })
  pending.save(email, data.mailed)
}

function loginView() {
  const sent = pending.read()
  return h('main', { class: 'page login' }, h('h1', null, 'Who paid, and who was it for?'), sent ? codeForm(sent) : emailForm())
}

function showLogin(focus) {
  app.replaceChildren(loginView())
  app.querySelector(focus)?.focus()
}

function emailForm() {
  const error = h('p', { class: 'error', role: 'alert' })
  const email = h('input', { type: 'email', name: 'email', autocomplete: 'email', autocapitalize: 'none', spellcheck: 'false', required: true })
  return submitting(h('form', null,
    h('div', null, h('h2', null, 'Sign in'), h('p', { class: 'soft' }, 'We email you a 6-digit code. There is no password.')),
    field('Email', email), error,
    h('button', { class: 'primary', type: 'submit', 'data-busy': 'Sending…' }, 'Email me a code')), error, async () => {
    await sendCode(email.value)
    showLogin('[name=code]')
  })
}

function codeForm({ email, mailed, at }) {
  const error = h('p', { class: 'error', role: 'alert' })
  const boxes = Array.from({ length: 6 }, () => h('i'))
  const code = h('input', { name: 'code', inputmode: 'numeric', autocomplete: 'one-time-code', 'aria-label': '6-digit code', required: true, oninput: () => {
    draw(code.value.replace(/\D/g, '').slice(0, 6))
    if (code.value.length === 6) form.requestSubmit()
  } })
  const draw = digits => {
    code.value = digits
    boxes.forEach((box, i) => {
      box.textContent = digits[i] || ''
      box.classList.toggle('next', i === Math.min(digits.length, 5))
    })
  }
  const again = h('button', { class: 'link', type: 'button', onclick: async () => {
    again.disabled = true
    error.textContent = ''
    try {
      await sendCode(email)
      showLogin('[name=code]')
      toast('New code sent')
    } catch (e) {
      error.textContent = e.message
      again.disabled = false
    }
  } })
  const count = () => {
    const left = Math.ceil((at + RESEND_AFTER - Date.now()) / 1000)
    again.disabled = left > 0
    again.textContent = left > 0 ? `New code in ${left} s` : 'Send a new code'
    if (left > 0) setTimeout(count, 1000)
  }
  const form = submitting(h('form', null,
    h('div', null, h('h2', null, mailed ? 'Check your email' : 'Email is not set up yet'),
      h('p', { class: 'soft' }, mailed
        ? ['If ', h('b', null, email), ' can sign in here, a code is on its way. It works for 10 minutes. Look in your spam folder too.']
        : ['The server cannot send email yet, so the code for ', h('b', null, email), ' is only in the server log.'])),
    h('div', { class: 'code' }, code, h('div', { 'aria-hidden': 'true' }, boxes)), error,
    h('button', { class: 'primary', type: 'submit', 'data-busy': 'Signing in…' }, 'Sign in'),
    h('div', { class: 'between' }, again, h('button', { class: 'link', type: 'button', onclick: () => {
      pending.clear()
      showLogin('[name=email]')
    } }, 'Use another email'))), error, async () => {
    try {
      await api('POST', '/verify', { email, code: code.value })
    } catch (e) {
      draw('')
      code.focus()
      throw e
    }
    pending.clear()
    await start()
  })
  draw('')
  count()
  return form
}

function adminView(a) {
  const n = a.waiting
  const read = h('button', { type: 'button', class: 'plain', disabled: !n, onclick: async () => {
    read.disabled = true
    await api('POST', '/read-now').then(() => toast('Reading has started'), e => toast(e.message))
  } }, 'Read now')
  return h('section', { class: 'admin' }, h('h2', null, 'Admin'),
    h('div', { class: 'between' }, h('p', null, n ? `${n} ${n === 1 ? 'receipt is' : 'receipts are'} waiting to be read` : 'No receipts are waiting',
      h('span', { class: 'soft small' }, state.readAt ? `Read every night at ${state.readAt}` : 'Read as soon as they are added')), read),
    h('p', null, a.drive ? 'Photos go to your Google Drive' : 'Photos stay on this server', a.drive ? null : h('span', { class: 'soft small' }, 'Google Drive is not connected yet'),
      a.drive_failed ? h('span', { class: 'warn small' }, 'The last photo could not be sent. The server tries again every hour.') : null),
    h('p', null, a.mail ? 'Sign-in codes are sent by email' : 'Sign-in codes are not emailed yet', a.mail ? null : h('span', { class: 'soft small' }, 'They are only written in the server log'),
      a.backup_failed ? h('span', { class: 'warn small' }, 'The last backup email could not be sent. The server tries again every hour.') : null))
}

const signOut = () => h('button', { class: 'link', onclick: async () => {
  await api('POST', '/logout').catch(e => toast(e.message))
  await start()
} }, 'Sign out')

const topBar = (title, action) => h('header', { class: 'top' }, h('div', null, h('h1', null, title), action))

function booksView() {
  return h('div', null, topBar('Your Books', signOut()), h('main', { class: 'book', 'data-tab': 'books' },
    state.books.length
      ? h('div', { class: 'books' },
        h('div', { class: 'cols soft small', 'aria-hidden': true }, h('span', null, 'Book'), h('span', null, 'Start date')),
        h('ul', null, state.books.map(b => h('li', { class: 'cols' }, h('a', { href: '#' + b.id },
          h('strong', null, b.name),
          h('span', { class: 'soft small' }, `${b.mode === 'trip' ? 'Trip' : 'Daily'}, ${b.members} ${b.members === 1 ? 'person' : 'people'}`)),
        h('input', { type: 'date', value: b.start_date || '', 'aria-label': `Start date of ${b.name}`, onchange: async e => {
          try {
            await api('PUT', `/books/${b.id}/start`, { start_date: e.target.value })
            b.start_date = e.target.value
            if (state.book?.id === b.id) Object.assign(state, { book: null, raw: '' })
            toast('Start date saved')
          } catch (err) {
            e.target.value = b.start_date || ''
            toast(err.message)
          }
        } })))))
      : h('p', null, 'Start a book for a trip or for daily spending. Books shared with your email show up here too.'),
    h('button', { class: 'primary', onclick: () => { location.hash = 'new' } }, 'New book'),
    state.admin ? adminView(state.admin) : null,
    h('p', { class: 'soft small me' }, `Signed in as ${state.me}`)))
}

function setupView(book) {
  const draft = {
    mode: book?.mode || 'trip',
    members: book ? book.members.map(m => ({ ...m })) : [{ name: state.me.split('@')[0], email: state.me }],
    categories: structuredClone(book?.categories || starterCategories()),
    removed: []
  }
  const error = h('p', { class: 'error', role: 'alert' })
  const name = h('input', { value: book?.name || '', required: true, maxlength: 80 })
  const began = h('input', { type: 'date', value: book?.start_date || '' })
  const base = currencySelect(book?.currency || 'EUR', [book?.currency, 'EUR', 'TWD', 'DKK', 'PLN', 'CZK', 'HUF'], {})
  const target = currencySelect(book?.settle_currency || 'TWD', ['TWD', 'EUR', 'DKK'], { disabled: !!book })
  const tz = zoneSelect(book?.home_tz || deviceTz, {})
  const people = h('section')
  const cats = h('section')

  const drawPeople = () => {
    const n = draft.members.length
    people.replaceChildren(
      h('div', { class: 'between' }, h('h2', null, draft.mode === 'trip' ? 'Travellers' : 'People'),
        h('span', { class: 'num' }, draft.mode === 'trip' ? `${n} ${n === 1 ? 'traveller' : 'travellers'}` : String(n))),
      h('ul', { class: 'people' }, draft.members.map((m, i) => {
        const me = m.email === state.me && i === draft.members.findIndex(x => x.email === state.me)
        return h('li', null,
          h('input', { 'aria-label': `Name of person ${i + 1}`, placeholder: 'Name', value: m.name, required: true, maxlength: 40, oninput: e => { m.name = e.target.value } }),
          h('input', { 'aria-label': `Email of person ${i + 1}`, placeholder: 'Email (optional)', type: 'email', value: m.email || '', disabled: me, oninput: e => { m.email = e.target.value } }),
          me ? h('span', { class: 'soft small' }, 'You') : h('button', { type: 'button', class: 'remove', 'aria-label': `Remove ${m.name || 'person'}`, onclick: () => {
            if (m.id) draft.removed.push(m.id)
            draft.members.splice(i, 1)
            drawPeople()
          } }, '×'))
      })),
      h('div', null, h('button', { type: 'button', class: 'plain', onclick: () => {
        draft.members.push({ name: '', email: '' })
        drawPeople()
        people.querySelector('li:last-child input').focus()
      } }, 'Add one')),
      h('p', { class: 'soft small' }, 'Anyone with an email here can sign in and edit this book. Entries for Everyone are split equally between all people listed, including entries already saved.'))
  }

  const defaultShares = () => {
    const saved = draft.members.filter(m => m.id)
    if (saved.length < 2) return []
    const set = draft.categories.filter(c => c.shares)
    const pick = h('select', null, draft.categories.map(c => h('option', { value: c.name }, c.name)))
    const inputs = saved.map(m => [m, h('input', { class: 'num', type: 'number', inputmode: 'decimal', min: 0, max: 1000, step: 'any', value: 1 })])
    const save = () => {
      const shares = Object.fromEntries(inputs.map(([m, i]) => [m.id, Number(i.value)]).filter(([, v]) => v > 0))
      if (!Object.keys(shares).length) return toast('Give at least one person a share')
      draft.categories.find(c => c.name === pick.value).shares = shares
      drawCats()
    }
    return [h('h3', null, 'Default shares'),
      h('p', { class: 'soft small' }, 'Filled in when you pick the category. You can still change it in each entry.'),
      set.length ? h('ul', { class: 'rules' }, set.map(c => h('li', null,
        h('span', null, h('strong', null, c.name), ' ', saved.map(m => `${m.name} ${c.shares[m.id] || 0}`).join(', ')),
        h('button', { type: 'button', class: 'remove', 'aria-label': `Remove default shares of ${c.name}`, onclick: () => { c.shares = null; drawCats() } }, '×')))) : '',
      draft.categories.length ? h('details', null, h('summary', { class: 'link' }, 'Set default shares'),
        h('div', { class: 'people' }, field('Category', pick),
          h('div', { class: 'parts' }, inputs.map(([m, i]) => h('label', null, h('span', null, m.name), i))),
          h('div', null, h('button', { type: 'button', class: 'plain', onclick: save }, 'Set shares')))) : '']
  }

  const drawCats = () => {
    const plain = draft.categories.filter(c => !c.split)
    const rules = draft.categories.filter(c => c.split)
    const drop = c => {
      const used = rules.filter(r => r.split[c.name])
      if (!c.split && used.length) return toast(`Remove the ${used[0].name} rule first`)
      draft.categories = draft.categories.filter(x => x !== c)
      drawCats()
    }
    const taken = n => draft.categories.some(c => c.name.toLowerCase() === n.toLowerCase())
    const add = h('input', { 'aria-label': 'New category', placeholder: 'New category', maxlength: 40 })
    const addPlain = () => {
      const n = add.value.trim()
      if (!n) return add.focus()
      if (taken(n)) return toast(`${n} already exists`)
      draft.categories.push({ name: n, split: null })
      drawCats()
      cats.querySelector('[aria-label="New category"]').focus()
    }
    add.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); addPlain() } })

    const ruleName = h('input', { placeholder: 'Supermarket', maxlength: 40 })
    const sum = h('p', { class: 'num soft', 'aria-live': 'polite' }, 'Total 0%')
    const percents = plain.map(c => [c.name, h('input', { type: 'number', inputmode: 'decimal', min: 0, max: 100, step: 'any', placeholder: '0', oninput: () => {
      sum.textContent = `Total ${percents.reduce((a, [, i]) => a + Number(i.value), 0)}%`
    } })])
    const addRule = () => {
      const n = ruleName.value.trim()
      const parts = percents.map(([p, i]) => [p, Number(i.value)]).filter(([, v]) => v > 0)
      if (!n) return ruleName.focus()
      if (taken(n)) return toast(`${n} already exists`)
      if (Math.abs(parts.reduce((a, [, v]) => a + v, 0) - 100) > 0.001) return toast('Percentages must add up to 100')
      draft.categories.push({ name: n, split: Object.fromEntries(parts) })
      drawCats()
    }
    cats.replaceChildren(
      h('h2', null, 'Categories'),
      h('ul', { class: 'tags' }, plain.map(c => h('li', null, c.name,
        h('button', { type: 'button', class: 'remove', 'aria-label': `Remove ${c.name}`, onclick: () => drop(c) }, '×')))),
      h('div', { class: 'row' }, add, h('button', { type: 'button', class: 'plain', onclick: addPlain }, 'Add')),
      h('h3', null, 'Split rules'),
      rules.length ? h('ul', { class: 'rules' }, rules.map(c => h('li', null,
        h('span', null, h('strong', null, c.name), ' is ', Object.entries(c.split).map(([n, p]) => `${p}% ${n}`).join(', ')),
        h('button', { type: 'button', class: 'remove', 'aria-label': `Remove ${c.name}`, onclick: () => drop(c) }, '×')))) : '',
      h('details', null, h('summary', { class: 'link' }, 'Add a split rule'),
        h('div', { class: 'people' }, field('Rule name', ruleName),
          h('div', { class: 'percents' }, percents.map(([n, i]) => h('label', null, h('span', null, `${n} %`), i))),
          sum, h('div', null, h('button', { type: 'button', class: 'plain', onclick: addRule }, 'Add rule')))),
      ...defaultShares())
  }
  drawPeople()
  drawCats()

  const form = submitting(h('form', { class: 'setup' },
    h('div', null,
      book ? null : h('fieldset', null, h('legend', null, 'Type'),
        choices('mode', [['trip', 'Trip'], ['daily', 'Daily']], draft.mode, v => { draft.mode = v; drawPeople() })),
      field('Name', name),
      field('Start date (optional)', began),
      h('div', { class: 'two' }, field('Default currency', base), field('Settle in', target)),
      book ? h('p', { class: 'soft small' }, 'The settle currency is fixed once a book exists, because every saved rate converts to it.') : null,
      field('Home time zone', tz),
      people),
    cats, error,
    h('button', { class: 'primary', type: 'submit' }, book ? 'Save settings' : 'Create book')), error, async () => {
    const body = {
      mode: draft.mode, name: name.value, currency: base.value, settle_currency: target.value, home_tz: tz.value, start_date: began.value,
      members: draft.members, categories: draft.categories, removed: draft.removed
    }
    const { data } = await api(book ? 'PUT' : 'POST', book ? `/books/${book.id}` : '/books', body)
    toast(book ? 'Settings saved' : 'Book created')
    state.books = (await api('GET', '/me')).data.books
    state.raw = ''
    if (book) {
      await refresh()
      location.hash = `${book.id}/entries`
    } else location.hash = data.id
  })
  return form
}

const inkOf = (book, id) => `who ink${book.members.findIndex(m => m.id === id) % 10}`
const person = (book, id) => h('span', { class: inkOf(book, id) }, book.members.find(m => m.id === id)?.name || '?')

function entriesView(book) {
  if (!book.expenses.length) return h('section', { class: 'entries' }, h('h2', null, 'Nothing here yet'), h('p', null, 'Add the first thing someone paid for.'))
  const list = state.order === 'spending' ? [...book.expenses].sort((a, b) => cents(b) - cents(a)) : book.expenses
  const several = book.members.length > 1
  return h('section', { class: 'entries' },
    h('div', { class: 'list' }, h('div', { class: 'order', role: 'group', 'aria-label': 'Order by' }, h('span', { class: 'soft' }, 'Order by'),
      choices('order', [['time', 'Time'], ['spending', 'Spending']], state.order, v => {
        state.order = v
        localStorage.setItem('ledger-order', v)
        render()
      })),
    h('ul', null, list.map(e => h('li', null, h('button', { class: 'entry', onclick: () => openEntry(e) },
      h('strong', null, e.name),
      h('strong', { class: 'num' }, `${num(e.amount)} ${e.currency}`),
      h('span', { class: 'small soft' }, h('span', { class: 'date' }, shortDay(e.local_time)), ' ',
        several ? payersOf(e).map((id, i) => [i ? ', ' : null, person(book, id)]) : null, receiptMark(e)),
      e.currency === book.settle_currency ? null : h('span', { class: 'num small soft' }, `${money(cents(e))} ${book.settle_currency}`)))))))
}

function receiptMark(e) {
  const state = checkReceipt(e)?.state
  if (!state || state === 'match' || state === 'total') return null
  return h('span', { class: state === 'waiting' ? 'mark' : 'mark warn' }, state === 'waiting' ? 'Receipt waiting' : 'Check receipt')
}

function receiptView(book, e) {
  const { state: is, found, off } = checkReceipt(e)
  const r = e.receipt
  const unit = r.currency || e.currency
  const photo = h('img', { alt: 'Receipt', onerror: () => photo.replaceWith(h('p', { class: 'small warn' }, 'This photo is not available right now')) })
  const text = {
    waiting: () => state.readAt ? `The items are read tonight at ${state.readAt} and compared with your total.` : 'The items are being read and will show up here soon.',
    failed: () => 'This photo could not be read. Your total stays as it is.',
    match: () => `The items add up to ${money(found)} ${unit}, the same as your total.`,
    total: () => `The receipt says ${money(found)} ${unit}, the same as your total. No items could be read.`,
    currency: () => `The receipt is in ${r.currency}, but this entry is in ${e.currency}.`,
    off: () => `${r.items.length ? 'The items add up to' : 'The receipt says'} ${money(found)} ${unit}. That is ${money(Math.abs(off))} ${off > 0 ? 'more' : 'less'} than your total. Your total is the one that counts.`
  }[is]()
  return h('section', { class: 'receipt' }, h('h3', null, 'Receipt'),
    h('p', { class: ['failed', 'off', 'currency'].includes(is) ? 'small warn' : 'small soft' }, text),
    r.items.length ? h('ul', { class: 'num' }, [...r.items, r.card_fee ? { name: 'Card fee', amount: r.card_fee, fee: true } : null].filter(Boolean).map(i => h('li', { class: i.fee ? 'soft' : null },
      h('span', null, i.name), h('span', null, num(i.amount))))) : null,
    h('details', { ontoggle: event => { if (event.target.open && !photo.src) photo.src = `/api/ledger/books/${book.id}/expenses/${e.id}/photo` } },
      h('summary', { class: 'link' }, 'Show photo'), photo),
    r.link ? h('div', null, h('a', { class: 'link', href: r.link, target: '_blank', rel: 'noopener noreferrer' }, 'Open in Google Drive')) : null)
}

let marking = 0

function transferView(book, t) {
  const name = id => book.members.find(m => m.id === id).name
  const box = h('input', { type: 'checkbox', checked: !!t.paid, 'aria-label': `${name(t.from)} paid ${name(t.to)} ${money(t.amount)} ${book.settle_currency}`, onchange: async () => {
    const on = box.checked
    const used = n => book.payments.some(p => p.id === `${t.from}_${t.to}_${t.amount}_${n}`)
    let n = 0
    while (used(n)) n++
    const id = t.paid || `${t.from}_${t.to}_${t.amount}_${n}`
    marking++
    box.disabled = true
    row.classList.toggle('paid', on)
    row.classList.toggle('zap', on)
    try {
      await Promise.all([
        api(on ? 'PUT' : 'DELETE', `/books/${book.id}/payments/${id}`, { from: t.from, to: t.to, amount: t.amount }),
        new Promise(done => setTimeout(done, on ? 900 : 0))
      ])
    } catch (e) {
      toast(e.message)
      state.raw = ''
    }
    if (!--marking) await refresh().catch(e => toast(e.message))
  } })
  const row = h('li', { class: t.paid ? 'answer paid' : 'answer' }, h('div', { class: 'deal' },
    h('span', null, `${name(t.from)} pays `), h('i'), h('span', null, `${name(t.to)} `),
    h('div', { class: 'pay' }, h('span', { class: 'big' }, `${money(t.amount)} `, h('small', null, book.settle_currency)),
      h('label', { class: 'tick' }, box, h('span', null, 'Paid')))))
  return row
}

function settlementView(book, s) {
  const transfers = track(s.rows, book.payments)
  const unit = book.settle_currency
  const n = book.members.length
  const line = (id, value) => [person(book, id), h('span', null, value)]
  const uneven = s.rows.some(r => r.own)
  const extra = s.rows.filter(r => r.share > Math.min(...s.rows.map(x => x.share)))
  return h('div', { class: 'sums num' },
    h('h2', null, `Settle up in ${unit}`),
    h('ol', null,
      h('li', null, h('h3', null, '1. What each person paid'),
        h('div', { class: 'sum' }, s.rows.map(r => line(r.id, money(r.paid))),
          h('span', { class: 'total' }, 'Total'), h('span', { class: 'total' }, money(s.total)))),
      h('li', null, h('h3', null, `2. Shared costs, divided by ${n}`),
        h('p', null, `${money(s.shared)} ÷ ${n} = ${money(Math.min(...s.rows.map(r => r.share)))} each`),
        extra.length ? h('p', { class: 'small' }, `The uneven 0.01 goes to ${new Intl.ListFormat('en').format(extra.map(r => r.name))}.`) : null),
      uneven ? h('li', null, h('h3', null, '3. Add personal costs and set shares'),
        s.rows.map(r => h('div', { class: 'step' }, line(r.id, `${money(r.share)} + ${money(r.own)} = ${money(r.owes)}`)))) : null,
      h('li', null, h('h3', null, `${uneven ? 4 : 3}. Paid minus owed`),
        s.rows.map(r => h('div', { class: 'step' }, line(r.id, `${money(r.paid)} − ${money(r.owes)} = ${signed(r.net)}`))))),
    transfers.length
      ? h('ul', { class: 'flows' }, transfers.map(t => transferView(book, t)))
      : h('p', { class: 'answer' }, 'Nobody owes anything'))
}

function resultsView(book) {
  if (!book.expenses.length) return h('section', { class: 'results' }, h('h2', null, 'No results yet'), h('p', null, 'Totals and who pays whom show up after the first entry.'))
  const s = settle(book.members, book.expenses)
  const me = s.rows.find(r => r.id === book.members.find(m => m.email === state.me)?.id) || s.rows[0]
  const several = book.members.length > 1
  const mine = several && state.scope === 'mine'
  const cats = byCategory(book.expenses, book.categories, book.members, mine ? me : null)
  const total = mine ? me.owes : s.total
  return h('section', { class: 'results' },
    several ? settlementView(book, s) : null,
    h('div', null, h('h2', null, 'What you actually spent'),
      h('p', { class: 'big' }, `${money(me.owes)} `, h('small', null, book.settle_currency)),
      several ? h('p', { class: 'soft num' }, `${money(me.own)} personal and set shares + ${money(me.share)} share of shared costs`) : null),
    h('div', null, h('h2', null, 'Where it went'),
      several ? h('div', { class: 'cats' }, choices('scope', [['mine', 'You'], ['all', 'Everyone']], state.scope, v => { state.scope = v; render() })) : null,
      h('ul', { class: 'cats' }, cats.map(([name, c]) => {
        const bar = h('i')
        bar.style.width = `${(c / total) * 100}%`
        return h('li', null, h('div', { class: 'between' }, h('span', null, name),
          h('span', { class: 'num' }, `${money(c)} `, h('span', { class: 'soft' }, `${((c / total) * 100).toFixed(1)}%`))),
        h('div', { class: 'track' }, bar))
      }))),
    h('div', null, h('h2', null, 'Download'), h('p', { class: 'soft' }, 'Every entry in this book, with who paid, shares, rates and receipt items.'),
      h('div', { class: 'two saves' }, [['json', 'JSON'], ['csv', 'CSV']].map(([kind, label]) =>
        h('button', { class: 'plain', 'aria-label': `Download ${label}`, onclick: e => download(book, kind, e.target) }, label)))))
}

async function download(book, kind, button) {
  button.disabled = true
  try {
    const { data, raw } = await api('GET', `/books/${book.id}/export.${kind}`)
    const text = kind === 'csv' ? '\ufeff' + raw : JSON.stringify(data, null, 2)
    const file = new File([text], `${book.name.replace(/[\\/:*?"<>|]/g, ' ')} ${wall(new Date(), deviceTz).slice(0, 10)}.${kind}`, { type: kind === 'csv' ? 'text/csv' : 'application/json' })
    if (navigator.standalone && navigator.canShare?.({ files: [file] })) await navigator.share({ files: [file] })
    else {
      const url = URL.createObjectURL(file)
      h('a', { href: url, download: file.name }).click()
      setTimeout(() => URL.revokeObjectURL(url), 60000)
    }
  } catch (e) {
    if (e.name !== 'AbortError') toast(e.message)
  }
  button.disabled = false
}

async function shrink(file) {
  const url = URL.createObjectURL(file)
  try {
    const picture = new Image()
    picture.src = url
    await picture.decode()
    const scale = Math.min(1, 2200 / Math.max(picture.naturalWidth, picture.naturalHeight))
    const canvas = h('canvas')
    canvas.width = Math.round(picture.naturalWidth * scale)
    canvas.height = Math.round(picture.naturalHeight * scale)
    canvas.getContext('2d').drawImage(picture, 0, 0, canvas.width, canvas.height)
    const small = await new Promise(done => canvas.toBlob(done, 'image/jpeg', 0.85))
    canvas.width = canvas.height = 0
    if (!small) throw new Error()
    return small
  } catch {
    throw new Error('This file is not a photo the browser can open')
  } finally {
    URL.revokeObjectURL(url)
  }
}

function openEntry(entry) {
  const book = state.book
  const target = book.settle_currency
  const several = book.members.length > 1
  const solo = book.members[0].id
  const now = new Date()
  const d = entry ? { ...entry } : {
    id: newId(), name: '', currency: book.currency, category: null, rate: null, rate_source: null,
    paid_by: solo, shares: several ? undefined : null, reference: '',
    local_time: wall(now, deviceTz) + now.toISOString().slice(16, 23), local_tz: deviceTz
  }
  const error = h('p', { class: 'error', role: 'alert' })
  const amount = h('input', { class: 'num', type: 'number', inputmode: 'decimal', min: '0.01', step: '0.01', required: true, value: entry ? d.amount : '', 'aria-label': 'Amount', placeholder: '0.00' })
  const money3 = currencySelect(d.currency, [book.currency, target, ...book.expenses.map(e => e.currency)], { 'aria-label': 'Currency', onchange: () => { d.currency = money3.value; loadRate(); drawParts() } })
  const name = h('input', { value: d.name, required: true, maxlength: 120 })
  const reference = h('input', { value: d.reference, maxlength: 200, placeholder: 'Order number, card, note' })
  const time = h('input', { type: 'datetime-local', value: d.local_time.slice(0, 16), required: true, onchange: () => {
    const moved = time.value.slice(0, 10) !== d.local_time.slice(0, 10)
    d.local_time = time.value && time.value.slice(0, 16) + ':00.000'
    drawHome()
    if (moved && d.rate_source !== 'Manual') loadRate()
  } })
  const tz = zoneSelect(d.local_tz, { onchange: () => { d.local_tz = tz.value; drawHome() } })
  const home = h('p', { class: 'soft small num' })
  const rate = h('input', { class: 'num', type: 'number', inputmode: 'decimal', step: 'any', min: '0', value: d.rate ?? '', oninput: () => { d.rate_source = 'Manual'; drawRate() } })
  const note = h('p', { class: 'soft small num', 'aria-live': 'polite' })
  const refetch = h('button', { type: 'button', class: 'link', onclick: () => loadRate() }, 'Use the reference rate')
  const label = h('span')
  const rateBox = h('div', null, h('label', null, label, rate), note, refetch)
  let ask = 0

  const toCents = v => v === '' ? null : Math.round(Number(v) * 100)
  const paid = new Map(entry?.payers ? Object.entries(entry.payers).map(([id, v]) => [id, String(v)]) : entry || !several ? [[d.paid_by, '']] : [])
  const payers = () => book.members.filter(m => paid.has(m.id))
  const parts = () => fillBlanks(toCents(amount.value) || 0, payers().map(m => toCents(paid.get(m.id))))
  const partsBox = h('div', { class: 'parts' })
  const partsNote = h('p', { class: 'soft small num', 'aria-live': 'polite' })
  const drawParts = () => {
    const { parts: list, left } = parts()
    partsBox.querySelectorAll('input').forEach((input, i) => { input.placeholder = (list[i] / 100).toFixed(2) })
    partsNote.textContent = left > 0 ? `${money(left)} ${d.currency} still to assign` : left < 0 ? `${money(-left)} ${d.currency} too much`
      : 'Leave one empty and it covers the rest.'
  }
  const drawPayers = () => {
    partsBox.hidden = paid.size < 2
    partsBox.replaceChildren(...payers().map(m => h('label', null, h('span', { class: inkOf(book, m.id) }, m.name),
      h('input', { class: 'num', type: 'number', inputmode: 'decimal', min: '0.01', step: '0.01', value: paid.get(m.id), oninput: e => {
        paid.set(m.id, e.target.value)
        drawParts()
      } }))), partsNote)
    drawParts()
  }
  const payerPicks = () => h('div', { class: 'choices' }, book.members.map(m => h('label', null,
    h('input', { type: 'checkbox', name: 'paid', checked: paid.has(m.id), onchange: e => {
      if (e.target.checked) paid.set(m.id, '')
      else paid.delete(m.id)
      if (paid.size === 1) paid.set([...paid.keys()][0], '')
      drawPayers()
    } }), h('span', null, m.name))))

  const drawHome = () => {
    home.replaceChildren(...d.local_time ? [stamp(d.local_time, d.local_tz), h('br'), `${wall(toUtc(d.local_time, d.local_tz), book.home_tz).replace('T', ' ')} in ${book.home_tz.replaceAll('_', ' ')}`] : [])
  }
  const drawRate = message => {
    rateBox.hidden = d.currency === target
    rate.required = !rateBox.hidden
    label.textContent = `1 ${d.currency} in ${target}`
    refetch.hidden = d.rate_source !== 'Manual'
    const converted = Number(amount.value) * Number(rate.value)
    note.textContent = message || [converted ? `${num(converted)} ${target}` : '', d.rate_source].filter(Boolean).join(', ')
  }
  const loadRate = async () => {
    const turn = ++ask
    d.rate_source = null
    rate.value = ''
    if (d.currency === target || !d.local_time) return drawRate()
    drawRate('Looking up the rate')
    try {
      const { data } = await api('GET', `/rate?base=${d.currency}&quote=${target}&date=${d.local_time.slice(0, 10)}`)
      if (turn !== ask || d.rate_source === 'Manual') return
      rate.value = data.rate
      d.rate_source = `Frankfurter ${data.date}`
      drawRate()
    } catch (e) {
      if (turn === ask && d.rate_source !== 'Manual') drawRate(e.message)
    }
  }
  amount.addEventListener('input', () => { drawRate(); drawParts() })

  const scanNote = h('p', { class: 'small', role: 'status' })
  let scanned = null
  const fillIn = found => {
    const missing = []
    const was = scanned ? scanned.was : d.local_time
    if (scanned && name.value === scanned.shop) name.value = ''
    if (scanned && d.local_time === scanned.time) d.local_time = scanned.was
    if (scanned && amount.value === scanned.amount) amount.value = ''
    const typed = amount.value !== ''
    if (!typed) {
      if (found.amount) amount.value = found.amount
      else missing.push('amount')
      if (found.currency && currencies.includes(found.currency)) {
        if (![...money3.options].some(o => o.value === found.currency)) money3.append(h('option', { value: found.currency }, found.currency))
        money3.value = d.currency = found.currency
      } else missing.push('currency')
    }
    const shop = found.shop && !name.value ? found.shop : null
    if (shop) name.value = shop
    if (found.date) d.local_time = `${found.date}T${found.time ? found.time + ':00.000' : d.local_time.slice(11)}`
    else missing.push('date')
    time.value = d.local_time.slice(0, 16)
    drawHome()
    scanned = { shop, time: d.local_time, was, amount: typed ? null : amount.value }
    drawParts()
    loadRate()
    scanNote.textContent = [
      typed ? 'Your amount stays as you typed it.' : found.sure ? 'Filled in from the receipt. Check it before you save.' : found.amount ? 'Filled in, but the amount may be wrong. Compare it with the receipt.' : '',
      missing.length ? `Not found: ${missing.join(', ')}.` : ''].filter(Boolean).join(' ')
    scanNote.classList.toggle('warn', !typed && !found.sure || missing.length > 0)
  }
  const idle = state.readAt ? entry?.receipt ? 'Replace the receipt photo' : 'Add a receipt photo' : entry?.receipt ? 'Scan the receipt again' : 'Scan a receipt'
  let photo = null
  const camera = h('input', { type: 'file', accept: 'image/*', 'aria-label': idle, onchange: async () => {
    const [file] = camera.files
    camera.value = ''
    if (!file) return
    camera.disabled = true
    scanLabel.textContent = state.readAt ? 'Preparing the photo…' : 'Reading the receipt…'
    scanNote.textContent = ''
    scanNote.classList.remove('warn')
    try {
      photo = await shrink(file)
      if (state.readAt) scanNote.textContent = `Photo added. Enter your total and save. The items are read at ${state.readAt} and compared with it.`
      else if (entry) scanNote.textContent = 'Photo added. Save to read its items.'
      else {
        const { data } = await api('POST', '/receipt', photo)
        if (form.isConnected) fillIn(data)
      }
    } catch (e) {
      scanNote.textContent = e.message
      scanNote.classList.add('warn')
    }
    camera.disabled = false
    scanLabel.textContent = photo ? 'Use another photo' : idle
    scanButton.classList.toggle('has', !!(photo || entry?.receipt))
  } })
  const scanLabel = h('span', null, idle)
  const scanButton = h('label', { class: entry?.receipt ? 'plain has' : 'plain' }, ring(), camera, scanLabel)

  let chosen = !!entry
  const weights = new Map()
  const whoBox = h('div', { class: 'who-for' })
  const whoNote = h('p', { class: 'soft small num', 'aria-live': 'polite' })
  const drawShares = () => {
    const list = book.members.map(m => Number(weights.get(m.id)) || 0)
    const each = split(toCents(amount.value) || 0, list)
    whoNote.textContent = !list.some(Boolean) ? 'Give at least one person a share'
      : toCents(amount.value) ? book.members.map((m, i) => `${m.name} ${money(each[i])}`).join(', ') + ` ${d.currency}` : 'Use 1 and 1 for equal, 2 and 1 for double, 0 to leave someone out'
  }
  const setShares = shares => {
    d.shares = shares
    const ids = Object.keys(shares || {})
    const kind = shares === undefined ? undefined : !shares ? '' : ids.length === 1 && book.members.some(m => m.id === ids[0]) ? ids[0] : 'shares'
    drawWho(kind)
  }
  const readShares = () => { d.shares = Object.fromEntries(book.members.map(m => [m.id, Number(weights.get(m.id)) || 0]).filter(([, w]) => w > 0)) }
  const drawWho = kind => {
    if (kind === 'shares') for (const m of book.members) weights.set(m.id, String(d.shares ? d.shares[m.id] || 0 : 1))
    whoBox.replaceChildren(
      choices('owed', [['', 'Everyone'], ...book.members.map(m => [m.id, m.name]), ['shares', 'Set shares']], kind, v => {
        chosen = true
        if (v !== 'shares') return setShares(v ? { [v]: 1 } : null)
        d.shares = null
        drawWho('shares')
        readShares()
      }),
      ...kind === 'shares' ? [h('div', { class: 'parts' }, book.members.map(m => h('label', null, h('span', { class: inkOf(book, m.id) }, m.name),
        h('input', { class: 'num', type: 'number', inputmode: 'decimal', min: 0, max: 1000, step: 'any', value: weights.get(m.id), 'aria-label': `Shares of ${m.name}`, oninput: e => {
          chosen = true
          weights.set(m.id, e.target.value)
          readShares()
          drawShares()
        } }))), whoNote)] : [])
    drawShares()
  }
  const pickCategory = v => {
    d.category = v || null
    if (!chosen && several) setShares(book.categories.find(c => c.name === v)?.shares || undefined)
  }
  amount.addEventListener('input', drawShares)
  money3.addEventListener('change', drawShares)
  const names = book.categories.map(c => c.name)
  if (d.category && !names.includes(d.category)) names.push(d.category)
  const form = submitting(h('form', null,
    h('div', { class: 'between' }, h('h2', null, entry ? 'Edit entry' : 'New entry'),
      h('button', { type: 'button', class: 'link', onclick: () => sheet.close() }, 'Cancel')),
    h('div', { class: 'scan' }, scanButton, scanNote),
    h('div', { class: 'two amount' }, amount, money3),
    field('What was it?', name),
    several ? h('fieldset', null, h('legend', null, 'Who paid? Pick one or more'), payerPicks(), partsBox) : null,
    h('fieldset', null, h('legend', null, 'Category (optional)'),
      choices('category', [['', 'None'], ...names.map(n => [n, n])], d.category || '', pickCategory)),
    several ? h('fieldset', null, h('legend', null, 'Who was it for?'), whoBox) : null,
    field('Reference (optional)', reference),
    entry?.receipt ? receiptView(book, entry) : null,
    rateBox,
    h('div', null, h('div', { class: 'people' }, field('Time there', time), field('Time zone there', tz)), home),
    entry?.updated_at ? h('p', { class: 'soft small' }, `Last saved by ${book.members.find(m => m.email === entry.updated_by)?.name || entry.updated_by}, ${wall(new Date(entry.updated_at), deviceTz).replace('T', ' ')}`) : null,
    error,
    h('div', { class: 'save' },
      entry ? h('button', { type: 'button', class: 'link danger', onclick: async () => {
        if (!confirm(`Delete "${entry.name}" for everyone?`)) return
        try {
          await api('DELETE', `/books/${book.id}/expenses/${entry.id}`)
          sheet.close()
          toast('Entry deleted')
          await refresh()
        } catch (e) {
          error.textContent = e.message
        }
      } }, 'Delete entry') : null,
      h('button', { class: 'primary', type: 'submit' }, 'Save entry'))), error, async () => {
    if (!paid.size) throw new Error('Choose who paid')
    const who = payers().map(m => m.id)
    const { parts: list, left } = parts()
    if (who.length > 1 && left) throw new Error(`Payments must add up to ${money(toCents(amount.value))} ${d.currency}`)
    if (who.length > 1 && list.some(c => c <= 0)) throw new Error('Each person who paid needs an amount')
    if (d.shares === undefined || d.shares && !Object.keys(d.shares).length) throw new Error('Choose who it was for')
    await api('PUT', `/books/${book.id}/expenses/${d.id}`, {
      ...d, paid_by: who[0], payers: who.length > 1 ? Object.fromEntries(who.map((id, i) => [id, list[i] / 100])) : null, name: name.value, reference: reference.value, amount: Number(amount.value), rate: Number(rate.value), rate_source: d.rate_source
    })
    if (photo) {
      await api('PUT', `/books/${book.id}/expenses/${d.id}/photo`, photo).catch(e => {
        throw new Error(`The entry is saved, but its photo is not. ${e.message}`)
      })
    }
    sheet.close()
    toast('Entry saved')
    await refresh()
  })
  sheet.replaceChildren(form)
  drawHome()
  drawRate()
  drawPayers()
  setShares(d.shares)
  if (!entry) loadRate()
  sheet.showModal()
  amount.focus()
}

const stops = ['setup', 'entries', 'result']
const barLinks = [['books', 'All books'], ['setup', 'Settings'], ['entries', 'Entries', h('span', { class: 'wide' }, ' & Result')], ['result', 'Result']]
  .map(([to, ...label]) => h('a', { 'data-to': to }, h('span', null, label)))
bar.append(h('i'), ...barLinks)
document.getElementById('add').onclick = () => openEntry()

function slide(at) {
  if (at === bar.dataset.at) return
  bar.dataset.way = stops.indexOf(at) < stops.indexOf(bar.dataset.at) ? 'left' : 'right'
  bar.dataset.at = at
}

function drawBar(book, tab) {
  dock.hidden = !book
  if (!book) return
  for (const a of barLinks) {
    a.href = a.dataset.to === 'books' ? '#books' : `#${book.id}/${a.dataset.to}`
    a.setAttribute('aria-current', a.dataset.to === tab ? 'page' : 'false')
  }
  slide(tab)
}

function bookView(book, tab) {
  return h('div', null,
    topBar(book.name, signOut()),
    h('main', { class: 'book', 'data-tab': tab },
      tab === 'setup' ? setupView(book) : [entriesView(book), resultsView(book)]))
}

const route = () => {
  const [id, tab] = location.hash.slice(1).split('/')
  return { id, tab: ['result', 'setup'].includes(tab) ? tab : 'entries' }
}

function render() {
  const { id, tab } = route()
  drawBar(state.me && state.book?.id === id && state.book, tab)
  if (!state.me) return app.replaceChildren(loginView())
  if (id === 'new') return app.replaceChildren(h('div', null,
    topBar('New Book', h('a', { class: 'link', href: '#books' }, 'Cancel')), h('main', { class: 'book' }, setupView())))
  if (state.book?.id === id) {
    const scrolled = app.querySelector('.results')?.scrollTop
    app.replaceChildren(bookView(state.book, tab))
    if (scrolled) app.querySelector('.results').scrollTop = scrolled
    return
  }
  app.replaceChildren(booksView())
}

async function refresh() {
  const { id, tab } = route()
  const { data, raw } = await api('GET', `/books/${id}`)
  if (route().id !== id || raw === state.raw) return
  const first = state.book?.id !== id
  state.book = data
  state.raw = raw
  if (first || tab !== 'setup') render()
}

async function go() {
  const { id } = route()
  if (state.me && id && id !== 'new' && id !== 'books' && state.book?.id !== id) {
    try {
      await refresh()
      localStorage.setItem('ledger-last', id)
    } catch (e) {
      toast(e.message)
      if (e.status === 404) localStorage.removeItem('ledger-last')
      location.hash = 'books'
    }
    return
  }
  if (id === 'books' && state.me) {
    render()
    await api('GET', '/me').then(({ data }) => setMe(data), () => {})
    if (route().id !== 'books') return
  }
  render()
  scrollTo(0, 0)
}

const setMe = data => Object.assign(state, { books: data.books, readAt: data.read_at, admin: data.admin || null })

async function start() {
  try {
    const { data } = await api('GET', '/me')
    state.me = data.email
    setMe(data)
  } catch (e) {
    Object.assign(state, { me: null, book: null, raw: '' })
    if (e.status !== 401) {
      return app.replaceChildren(h('main', { class: 'page' }, h('h1', null, 'Cannot reach your books'), h('p', null, e.message),
        h('button', { class: 'primary', onclick: start }, 'Try again')))
    }
  }
  const last = localStorage.getItem('ledger-last')
  if (state.me && !location.hash && state.books.some(b => b.id === last)) history.replaceState(null, '', '#' + last)
  await go()
}

const poll = () => {
  if (!document.hidden && state.me && state.book?.id === route().id && !sheet.open && !marking) refresh().catch(() => {})
}
let pressed
sheet.addEventListener('pointerdown', e => { pressed = e.target })
sheet.addEventListener('click', e => { if (e.target === sheet && pressed === sheet) sheet.close() })
addEventListener('hashchange', go)
document.addEventListener('visibilitychange', poll)
setInterval(poll, 8000)
start()
