"""Reads queued documents in the background.

The web app runs one of these in a thread. For more throughput, set RUN_WORKER=false for the web
app and run this as its own process instead:  python -m app.worker
"""

import logging
import threading

from sqlalchemy import update

from app.db import new_session
from app.documents import claim_next, process
from app.models import Document

log = logging.getLogger(__name__)
wake = threading.Event()


def recover() -> None:
    """Puts back anything that was being read when the app last stopped."""
    with new_session() as session:
        session.execute(
            update(Document).where(Document.status == "processing").values(status="queued")
        )
        session.commit()


def drain(extractor=None) -> int:
    """Processes everything waiting and returns how many attempts were made."""
    done = 0
    with new_session() as session:
        while document := claim_next(session):
            process(session, document, extractor)
            done += 1
    return done


def run(stop: threading.Event) -> None:
    recover()
    while not stop.is_set():
        try:
            drain()
        except Exception:
            log.exception("The worker hit a problem and will try again")
        wake.wait(timeout=3)
        wake.clear()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        run(threading.Event())
    except KeyboardInterrupt:
        pass
