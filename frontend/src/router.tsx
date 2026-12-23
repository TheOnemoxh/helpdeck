import { createBrowserRouter } from 'react-router'
import { Layout } from './components/Layout'
import { AcceptInvitePage } from './pages/AcceptInvite'
import { AccountPage } from './pages/Account'
import { ForgotPasswordPage, ResetPasswordPage, VerifyEmailPage } from './pages/AccountLinks'
import { NotFoundPage, RouteErrorPage } from './pages/NotFound'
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
  {
    // Any page that throws while rendering shows a message instead of a blank screen.
    errorElement: <RouteErrorPage />,
    children: [
      { path: '/login', element: <LoginPage /> },
      { path: '/register', element: <RegisterPage /> },
      { path: '/forgot-password', element: <ForgotPasswordPage /> },
      { path: '/reset-password', element: <ResetPasswordPage /> },
      { path: '/verify-email', element: <VerifyEmailPage /> },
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
          { path: 'account', element: <AccountPage /> },
        ],
      },
      { path: '*', element: <NotFoundPage /> },
    ],
  },
])
