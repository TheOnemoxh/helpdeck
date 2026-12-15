import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { Ticket } from '../lib/types'
import { SlaBar } from './SlaBar'

const start = Date.UTC(2026, 0, 1, 12, 0)
const base: Ticket = {
  id: '1', number: 1, subject: 's', description: '', requester_email: 'a@b.com', status: 'open',
  priority: 'urgent', assignee_id: null, first_response_at: null, sla_breached: false, resolved_at: null,
  created_at: new Date(start).toISOString(), updated_at: new Date(start).toISOString(),
  sla_due_at: new Date(start + 3_600_000).toISOString(),
}

describe('SlaBar', () => {
  it('exposes progress to assistive technology', () => {
    render(<SlaBar ticket={base} now={start + 30 * 60_000} />)
    const meter = screen.getByRole('meter', { name: 'First-response SLA used' })
    expect(meter).toHaveAttribute('aria-valuenow', '50')
    expect(screen.getByText('30 min left')).toBeInTheDocument()
  })

  it('shows overdue tickets in the breach colour', () => {
    render(<SlaBar ticket={base} now={start + 2 * 3_600_000} />)
    expect(screen.getByText('Overdue by 1 h')).toHaveClass('text-breach')
  })
})
