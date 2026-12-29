"""Reads queued documents in the background.

The web app runs one of these in a thread. For more throughput, set RUN_WORKER=false for the web
app and run this as its own process instead:  python -m app.worker

A hosted copy has neither. There, read_now() reads each document during the upload itself.
"""

import logging
import threading
from contextlib import suppress
from datetime import timedelta

from sqlalchemy import update

from app.config import get_settings
from app.db import new_session
from app.documents import claim_next, process
from app.models import Document, now

log = logging.getLogger(__name__)
wake = threading.Event()


# Longer than a hosted request can run, so whatever was reading it must have stopped.
ABANDONED = timedelta(minutes=10)


def recover(uploaded_before=None) -> None:
    """Puts back anything that was being read when the app last stopped."""
    query = update(Document).where(Document.status == "processing")
    if uploaded_before:
        query = query.where(Document.created_at < uploaded_before)
    with new_session() as session:
        session.execute(query.values(status="queued"))
        session.commit()


def new_work() -> None:
    """Call after queueing a document."""
    if get_settings().hosted:
        read_now()
    else:
        wake.set()


def read_now() -> None:
    recover(uploaded_before=now() - ABANDONED)
    drain()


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
    with suppress(KeyboardInterrupt):
        run(threading.Event())
