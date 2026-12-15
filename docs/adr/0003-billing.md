# 3. Stripe-hosted checkout, webhook-driven plan state

## Context

Plans limit seats, monthly tickets, webhooks and API keys. Payment details must never touch our servers.

## Decision

Use Stripe Checkout and the Customer Portal (test mode for the demo). The plan stored on the tenant changes only in response to verified Stripe webhooks, never from the browser's redirect. Each event id is inserted into `stripe_events` with `ON CONFLICT DO NOTHING`, so retried events are processed once. The payment provider sits behind a small `PaymentGateway` protocol so tests use a fake.

## Consequences

- After paying, the plan updates a moment later, when the webhook arrives. The UI says so.
- Limits are checked where resources are created and answer `402 Payment Required` with a clear message.
