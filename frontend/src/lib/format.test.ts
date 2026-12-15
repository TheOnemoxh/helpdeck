import { describe, expect, it } from 'vitest'
import { formatDuration, slaInfo, timeAgo } from './format'

const MIN = 60_000
const start = Date.UTC(2026, 0, 1, 12, 0)
const iso = (ms: number) => new Date(ms).toISOString()
const ticket = (overrides: Partial<Parameters<typeof slaInfo>[0]> = {}) => ({
  created_at: iso(start),
  sla_due_at: iso(start + 60 * MIN),
  first_response_at: null,
  sla_breached: false,
  ...overrides,
})

describe('slaInfo', () => {
  it('is on track early in the window', () => {
    const info = slaInfo(ticket(), start + 15 * MIN)
    expect(info.state).toBe('on-track')
    expect(info.used).toBeCloseTo(0.25)
    expect(info.label).toBe('45 min left')
  })

  it('turns at-risk after three quarters of the window', () => {
    expect(slaInfo(ticket(), start + 50 * MIN).state).toBe('at-risk')
  })

  it('is breached once the deadline passes', () => {
    const info = slaInfo(ticket(), start + 90 * MIN)
    expect(info).toMatchObject({ state: 'breached', used: 1, label: 'Overdue by 30 min' })
  })

  it('trusts the server breach flag even before the client clock passes due', () => {
    expect(slaInfo(ticket({ sla_breached: true }), start + 10 * MIN).state).toBe('breached')
  })

  it('reports answered tickets as met or late', () => {
    expect(slaInfo(ticket({ first_response_at: iso(start + 20 * MIN) }), start + 500 * MIN)).toMatchObject({
      state: 'met',
      label: 'Answered in 20 min',
    })
    expect(slaInfo(ticket({ first_response_at: iso(start + 61 * MIN) })).state).toBe('breached')
  })

  it('handles tickets without a target', () => {
    expect(slaInfo(ticket({ sla_due_at: null })).state).toBe('none')
  })
})

describe('formatDuration', () => {
  it.each([
    [45, '45 min'],
    [90, '1.5 h'],
    [60 * 24 * 3, '3 d'],
  ])('%d minutes reads as %s', (minutes, expected) => {
    expect(formatDuration(minutes)).toBe(expected)
  })
})

describe('timeAgo', () => {
  it('never shows past events in the future when clocks drift', () => {
    expect(timeAgo(iso(start + 2000), start)).toBe('just now')
  })

  it('uses the largest sensible unit', () => {
    expect(timeAgo(iso(start - 5 * MIN), start)).toBe('5 minutes ago')
    expect(timeAgo(iso(start - 26 * 60 * MIN), start)).toBe('yesterday')
  })
})
