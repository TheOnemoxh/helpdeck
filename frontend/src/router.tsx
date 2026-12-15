import { createBrowserRouter } from 'react-router'
import { Layout } from './components/Layout'
import { AcceptInvitePage } from './pages/AcceptInvite'
import { AuditPage } from './pages/Audit'
import { BillingPage } from './pages/Billing'
import { GithubCallbackPage } from './pages/GithubCallback'
import { LoginPage, RegisterPage } from './pages/Auth'
import { OverviewPage } from './pages/Overview'
import { SettingsPage } from './pages/Settings'
import { TeamPage } from './pages/Team'
import { TicketDetailPage } from './pages/TicketDetail'
import { TicketsPage } from './pages/Tickets'

export const router = createBrowserRouter([
  { path: '/login', element: <LoginPage /> },
  { path: '/register', element: <RegisterPage /> },
  { path: '/invite', element: <AcceptInvitePage /> },
  { path: '/auth/github/callback', element: <GithubCallbackPage /> },
  {
    element: <Layout />,
    children: [
      { index: true, element: <OverviewPage /> },
      { path: 'tickets', element: <TicketsPage /> },
      { path: 'tickets/:number', element: <TicketDetailPage /> },
      { path: 'team', element: <TeamPage /> },
      { path: 'settings', element: <SettingsPage /> },
      { path: 'billing', element: <BillingPage /> },
      { path: 'audit', element: <AuditPage /> },
    ],
  },
])
