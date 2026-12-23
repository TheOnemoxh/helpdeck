export type Role = 'owner' | 'admin' | 'agent' | 'viewer'
export type Plan = 'free' | 'pro' | 'business'
export type TicketStatus = 'open' | 'pending' | 'resolved' | 'closed'
export type TicketPriority = 'low' | 'normal' | 'high' | 'urgent'

export interface TokenPair {
  access_token: string
  refresh_token: string
  token_type: string
  expires_in: number
}

export interface TenantSummary {
  id: string
  name: string
  slug: string
  plan: Plan
  role: Role
}

export interface User {
  id: string
  email: string
  name: string
  email_verified: boolean
  has_password: boolean
  is_demo: boolean
}

export interface Me {
  user: User
  tenant: TenantSummary
  permissions: string[]
  tenants: TenantSummary[]
}

export interface Ticket {
  id: string
  number: number
  subject: string
  description: string
  requester_email: string
  status: TicketStatus
  priority: TicketPriority
  assignee_id: string | null
  sla_due_at: string | null
  first_response_at: string | null
  sla_breached: boolean
  resolved_at: string | null
  created_at: string
  updated_at: string
}

export interface Page<T> {
  items: T[]
  next_cursor: string | null
}

export interface Comment {
  id: string
  author_id: string | null
  author_type: 'agent' | 'integration' | 'requester'
  body: string
  internal: boolean
  created_at: string
}

export interface TicketStats {
  open: number
  pending: number
  resolved: number
  closed: number
  breached_open: number
  unassigned_open: number
  by_priority: Record<TicketPriority, number>
  avg_first_response_minutes: number | null
  avg_window_days: number
}

export interface Member {
  user_id: string
  name: string
  email: string
  role: Role
  joined_at: string
}

export interface Invitation {
  id: string
  email: string
  role: Role
  expires_at: string
  accepted_at: string | null
  created_at: string
  invite_url?: string | null
}

export interface SlaPolicy {
  priority: TicketPriority
  first_response_minutes: number
}

export interface ApiKey {
  id: string
  name: string
  prefix: string
  role: Role
  last_used_at: string | null
  revoked_at: string | null
  created_at: string
  key?: string
}

export interface Webhook {
  id: string
  url: string
  events: string[]
  active: boolean
  created_at: string
  secret?: string
}

export interface Delivery {
  id: string
  event: string
  status: 'pending' | 'succeeded' | 'failed'
  attempts: number
  response_status: number | null
  last_error: string | null
  created_at: string
}

export interface AuditEvent {
  id: string
  actor_user_id: string | null
  actor_api_key_id: string | null
  action: string
  target_type: string | null
  target_id: string | null
  data: Record<string, unknown>
  created_at: string
}

export interface PlanInfo {
  plan: Plan
  price_usd: number
  seats: number
  tickets_per_month: number | null
  webhooks: number
  api_keys: number
}

export interface Billing {
  plan: Plan
  subscription_status: string | null
  current_period_end: string | null
  seats_used: number
  tickets_this_month: number
  plans: PlanInfo[]
  billing_enabled: boolean
  demo_mode: boolean
}

export interface WorkspaceInfo {
  id: string
  name: string
  slug: string
  plan: Plan
  subscription_status: string | null
  current_period_end: string | null
  created_at: string
  inbound_address: string | null
  demo_expires_at: string | null
}
