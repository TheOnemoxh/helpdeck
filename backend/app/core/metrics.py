"""Business metrics, next to the HTTP ones in the middleware, exposed on /metrics."""

from prometheus_client import Counter

LOGIN_FAILURES = Counter("helpdeck_login_failures_total", "Failed password logins")
SLA_BREACHES = Counter("helpdeck_sla_breaches_total", "Tickets flagged as SLA breached")
WEBHOOK_ATTEMPTS = Counter(
    "helpdeck_webhook_attempts_total", "Webhook delivery attempts by outcome", ["outcome"]
)
TICKETS_CREATED = Counter("helpdeck_tickets_created_total", "Tickets created", ["channel"])
DEMO_SANDBOXES = Counter("helpdeck_demo_sandboxes_total", "Demo sandboxes created")
