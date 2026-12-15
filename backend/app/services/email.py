from app.db.session import UnitOfWork
from app.services import jobs


def send_after_commit(uow: UnitOfWork, to: str, subject: str, body: str) -> None:
    uow.after_commit(lambda: jobs.enqueue(jobs.SEND_EMAIL, to, subject, body))
