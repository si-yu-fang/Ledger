import test from 'node:test'
import assert from 'node:assert/strict'
import { settle, track, split, fillBlanks, checkReceipt, byCategory, wall, toUtc } from './web/core.js'

const F = { id: 'f', name: 'F' }
const Y = { id: 'y', name: 'Y' }
const Z = { id: 'z', name: 'Z' }
const spend = (paid_by, amount, extra = {}) => ({ paid_by, amount, rate: 1, owed_by: null, category: null, ...extra })

test('Baltic trip: Y pays F 883.32', () => {
  const s = settle([F, Y], [spend('f', 12635.65), spend('y', 10869.01)])
  assert.equal(s.total, 2350466)
  assert.deepEqual(s.rows.map(r => r.owes), [1175233, 1175233])
  assert.deepEqual(s.rows.map(r => r.net), [88332, -88332])
  assert.deepEqual(s.transfers, [{ from: 'Y', to: 'F', amount: 88332 }])
})

test('personal spending is not shared', () => {
  const s = settle([F, Y], [spend('y', 6000, { owed_by: 'y' }), spend('f', 100)])
  assert.deepEqual(s.transfers, [{ from: 'Y', to: 'F', amount: 5000 }])
})

test('paying for someone else is owed back in full', () => {
  const s = settle([F, Y], [spend('f', 6.4, { owed_by: 'y' })])
  assert.deepEqual(s.transfers, [{ from: 'Y', to: 'F', amount: 640 }])
})

test('three people and an uneven cent still balance', () => {
  const s = settle([F, Y, Z], [spend('f', 100), spend('y', 0.01)])
  assert.equal(s.rows.reduce((a, r) => a + r.net, 0), 0)
  assert.equal(s.rows.reduce((a, r) => a + r.owes, 0), 10001)
  const moved = { F: 0, Y: 0, Z: 0 }
  for (const t of s.transfers) { moved[t.from] += t.amount; moved[t.to] -= t.amount }
  for (const r of s.rows) assert.equal(r.net + moved[r.name], 0)
})

test('several people can pay one entry', () => {
  const s = settle([F, Y, Z], [spend('f', 10, { rate: 3.3333, payers: { f: 7.5, y: 2.5 } })])
  assert.deepEqual(s.rows.map(r => r.paid), [2500, 833, 0])
  assert.equal(s.total, 3333)
  assert.equal(s.rows.reduce((a, r) => a + r.net, 0), 0)
})

test('paid transfers stay put, and later entries only leave the difference', () => {
  const list = [spend('f', 90), spend('y', 30), spend('y', 6, { owed_by: 'z' })]
  const { rows } = settle([F, Y, Z], list)
  const plan = track(rows, [])
  assert.equal(plan.length, 2)
  const pay = (t, id) => ({ id, from: t.from, to: t.to, amount: t.amount })
  for (const t of plan) assert.deepEqual(track(rows, [pay(t, 'p')]).map(x => [x.from, x.to, x.amount, x.paid]),
    plan.map(x => [x.from, x.to, x.amount, x === t ? 'p' : undefined]))

  const first = settle([F, Y], [spend('f', 100)]).rows
  const paid = pay(track(first, [])[0], 'p1')
  const more = settle([F, Y], [spend('f', 100), spend('f', 20)]).rows
  assert.deepEqual(track(more, [paid]), [{ ...paid, paid: 'p1' }, { from: 'y', to: 'f', amount: 1000, paid: undefined }])
  const both = track(more, [paid, { id: 'p2', from: 'y', to: 'f', amount: 1000 }])
  assert.deepEqual(both.map(t => [t.amount, t.paid]), [[5000, 'p1'], [1000, 'p2']])
  const less = settle([F, Y], [spend('f', 60)]).rows
  assert.deepEqual(track(less, [paid])[1], { from: 'f', to: 'y', amount: 2000, paid: undefined })
})

test('empty payment amounts cover the rest', () => {
  assert.deepEqual(fillBlanks(1250, [null, 200]), { parts: [1050, 200], left: 0 })
  assert.deepEqual(fillBlanks(1001, [null, null]), { parts: [501, 500], left: 0 })
  assert.equal(fillBlanks(1000, [300, 200]).left, 500)
  assert.equal(fillBlanks(1000, [null, 1200]).left, -200)
})

test('split never loses a cent', () => {
  assert.deepEqual(split(100, [1, 1, 1]), [34, 33, 33])
  assert.deepEqual(split(5, [50, 50]), [3, 2])
})

test('category rules split an entry and totals match spending', () => {
  const cats = [{ name: 'Food' }, { name: 'Drinks' }, { name: 'Supermarket', split: { Food: 50, Drinks: 50 } }]
  const list = [
    spend('f', 100, { category: 'Supermarket' }),
    spend('f', 33.33, { category: 'Food' }),
    spend('y', 50, { owed_by: 'y', category: 'Shoes' }),
    spend('y', 9, { owed_by: 'f' })
  ]
  assert.deepEqual(Object.fromEntries(byCategory(list, cats)), { Food: 8333, Drinks: 5000, Shoes: 5000, Uncategorized: 900 })
  for (const r of settle([F, Y], list).rows) {
    assert.equal(byCategory(list, cats, r).reduce((a, [, c]) => a + c, 0), r.owes)
  }
})

test('time zones convert both ways', () => {
  assert.equal(toUtc('2025-09-05T10:00', 'Europe/Prague').toISOString(), '2025-09-05T08:00:00.000Z')
  assert.equal(wall(toUtc('2025-09-05T20:30', 'Europe/Prague'), 'Asia/Taipei'), '2025-09-06T02:30')
  assert.equal(toUtc('2026-01-01T00:30', 'Asia/Taipei').toISOString(), '2025-12-31T16:30:00.000Z')
})

test('the receipt is compared with the total', () => {
  const items = [{ name: 'A', amount: 0.1 }, { name: 'B', amount: 0.2 }]
  const check = (amount, receipt, currency = 'DKK') => checkReceipt({ amount, currency, receipt: receipt && { state: 'read', items, currency: 'DKK', ...receipt } })
  assert.equal(check(1, null), null)
  assert.deepEqual(check(0.3, { state: 'waiting' }), { state: 'waiting' })
  assert.deepEqual(check(0.3, {}), { state: 'match', found: 30, off: 0 })
  assert.deepEqual(check(1.3, {}), { state: 'off', found: 30, off: -100 })
  assert.equal(check(0.3, {}, 'EUR').state, 'currency')
  assert.equal(check(5, { items: [], amount: 5 }).state, 'total')
  assert.equal(check(5, { items: [], amount: 6 }).off, 100)
})
