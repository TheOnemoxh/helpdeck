# 2. Celery with an outbox for side effects

## Context

E-mails and webhook calls are slow and can fail. Doing them inside the request makes the API slow and couples success to third parties. Doing them before the transaction commits can notify about changes that were rolled back.

## Decision

- Celery with Redis as the broker runs e-mail, webhook and SLA work. Celery is the most common choice in Python job listings, has retries and scheduling (Beat) built in, and is well understood in operations.
- Request handlers never import Celery. They register jobs on the unit of work, which dispatches them only after a successful commit.
- Webhook deliveries are first written as rows (an outbox) in the same transaction as the change. The worker locks the row, attempts the call, and records the outcome. A periodic task re-enqueues deliveries whose job was lost.

## Consequences

- Delivery is at least once. Receivers deduplicate with the `Helpdeck-Delivery` header.
- Tasks run async database code inside `asyncio.run` with a non-pooled engine, which keeps one code path for the API and the worker.
