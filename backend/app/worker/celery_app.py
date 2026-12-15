from celery import Celery

from app.core.config import get_settings

settings = get_settings()

celery_app = Celery(
    "helpdeck", broker=settings.redis_url, backend=None, include=["app.worker.tasks"]
)
celery_app.conf.update(
    task_acks_late=True,  # a crashed worker does not lose the job
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    task_default_queue="helpdeck",
    broker_connection_retry_on_startup=True,
    timezone="UTC",
    beat_schedule={
        "check-sla-every-minute": {"task": "helpdeck.check_sla", "schedule": 60.0},
        "retry-stuck-webhooks": {"task": "helpdeck.retry_pending_webhooks", "schedule": 300.0},
    },
)
