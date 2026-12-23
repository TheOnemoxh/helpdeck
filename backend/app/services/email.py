from app.db.session import UnitOfWork
from app.services import jobs


def send_after_commit(
    uow: UnitOfWork, to: str, subject: str, body: str, *, reply_to: str | None = None
) -> None:
    args = (to, subject, body) if reply_to is None else (to, subject, body, reply_to)
    uow.after_commit(lambda: jobs.enqueue(jobs.SEND_EMAIL, *args))
