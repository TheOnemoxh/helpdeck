import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import { post } from '../lib/api'
import { useMembers } from '../lib/hooks'
import type { Ticket, TicketPriority } from '../lib/types'
import { Button, ErrorText, Field, Input, Select, Textarea } from './ui'

const empty = { subject: '', description: '', requester_email: '', priority: 'normal' as TicketPriority, assignee_id: '' }

export function NewTicketDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  const [form, setForm] = useState(empty)
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const { data: members } = useMembers()

  useEffect(() => {
    const dialog = ref.current
    if (!dialog) return
    if (open && !dialog.open) dialog.showModal()
    if (!open && dialog.open) dialog.close()
  }, [open])

  const create = useMutation({
    mutationFn: () => post<Ticket>('/tickets', { ...form, assignee_id: form.assignee_id || null }),
    onSuccess: async (ticket) => {
      await queryClient.invalidateQueries({ queryKey: ['tickets'] })
      setForm(empty)
      onClose()
      navigate(`/tickets/${ticket.number}`)
    },
  })

  return (
    <dialog
      ref={ref}
      onClose={onClose}
      className="m-auto w-full max-w-lg rounded-lg border border-line bg-surface p-0 text-ink shadow-xl backdrop:bg-ink/40"
    >
      <form
        method="dialog"
        className="space-y-4 p-6"
        onSubmit={(e) => {
          e.preventDefault()
          create.mutate()
        }}
      >
        <h2 className="text-lg font-bold">New ticket</h2>
        <Field label="Subject">
          <Input required minLength={3} value={form.subject} onChange={(e) => setForm({ ...form, subject: e.target.value })} />
        </Field>
        <Field label="Customer email">
          <Input type="email" required value={form.requester_email} onChange={(e) => setForm({ ...form, requester_email: e.target.value })} />
        </Field>
        <div className="grid grid-cols-2 gap-4">
          <Field label="Priority">
            <Select value={form.priority} onChange={(e) => setForm({ ...form, priority: e.target.value as TicketPriority })}>
              <option value="low">Low</option>
              <option value="normal">Normal</option>
              <option value="high">High</option>
              <option value="urgent">Urgent</option>
            </Select>
          </Field>
          <Field label="Assignee">
            <Select value={form.assignee_id} onChange={(e) => setForm({ ...form, assignee_id: e.target.value })}>
              <option value="">Unassigned</option>
              {members
                ?.filter((m) => m.role !== 'viewer')
                .map((m) => (
                  <option key={m.user_id} value={m.user_id}>
                    {m.name}
                  </option>
                ))}
            </Select>
          </Field>
        </div>
        <Field label="Description">
          <Textarea value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
        </Field>
        <ErrorText error={create.error} />
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" disabled={create.isPending}>
            Create ticket
          </Button>
        </div>
      </form>
    </dialog>
  )
}
