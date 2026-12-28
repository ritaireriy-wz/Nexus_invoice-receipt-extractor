"""Fills an empty installation with a made-up business, so there is something to look at.

    python -m app.seed        (stop the web app first)

It uploads sample documents through the same steps as a real upload, then approves the older ones.
"""

import argparse
import random
import sys
from datetime import timedelta

from sqlalchemy import func, select

from app import team
from app.auth import Member
from app.checks import run_checks
from app.db import new_session
from app.documents import (
    add_upload,
    approve,
    correct,
    suggested_original,
    usual_category,
    usual_name,
)
from app.models import Document, User
from app.reports import today
from app.worker import drain
from samples.generate import BUYER, draw, make_samples

PASSWORD = "sample-business"
PEOPLE = [
    ("Amani Otieno", "owner@example.com", "owner"),
    ("Neema Wanjiru", "bookkeeper@example.com", "bookkeeper"),
    ("Juma Kiprop", "staff@example.com", "staff"),
    ("Zawadi Mwangi", "accountant@example.com", "accountant"),
]


def seed(password: str, count: int = 56, waiting: int = 6) -> None:
    with new_session() as session:
        if session.scalar(select(func.count()).select_from(User)):
            sys.exit("There are already accounts here, so nothing was added.")
        name, email, _role = PEOPLE[0]
        business, owner = team.create_business(session, BUYER[0], BUYER[1], name, email, password)
        boss = Member(owner, business, "owner")
        members = [boss]
        for name, email, role in PEOPLE[1:]:
            team.add_person(session, boss, name, email, role)
            user = session.scalar(select(User).where(User.email == email))
            user.password_hash = owner.password_hash
            members.append(Member(user, business, role))
        session.commit()
        _owner, bookkeeper, staff, _accountant = members

        rng = random.Random(7)
        samples = make_samples(count, today() - timedelta(days=2))
        by_id, last_file = {}, None
        for sample in samples:
            last_file = draw(sample, rng)
            by_id[add_upload(session, staff, *last_file).id] = sample
        # Someone always photographs the same receipt twice.
        add_upload(session, staff, f"copy-of-{last_file[0]}", last_file[1])

    print(f"Reading {count + 1} documents. This takes a minute or two.")
    drain()

    with new_session() as session:
        bookkeeper.business = session.merge(bookkeeper.business)
        approved = 0
        for document_id in list(by_id)[: -waiting or None]:
            document, sample = session.get(Document, document_id), by_id[document_id]
            if document.status != "needs_review" or document.doc_type == "other":
                continue
            changes = {"category": sample.category, "supplier_name": sample.supplier_name}
            if document.doc_type == "credit_note":
                original = suggested_original(session, document)
                changes |= {"original_id": original.id} if original else {"original_not_held": True}
            correct(session, bookkeeper, document, changes)
            if not any(c.blocks for c in run_checks(session, document, bookkeeper.business)):
                approve(session, bookkeeper, document, True, rng.randint(25, 70))
                approved += 1
        for document in session.scalars(select(Document).where(Document.status == "needs_review")):
            document.supplier_name = usual_name(session, document)
            document.category = usual_category(session, document)
        session.commit()
        print(f"Approved {approved}. The rest are waiting for review.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--count", type=int, default=56)
    parser.add_argument("--waiting", type=int, default=6, help="how many to leave for review")
    options = parser.parse_args()
    seed(PASSWORD, options.count, options.waiting)
    print(f"\nSign in with any of these, password: {PASSWORD}")
    for _name, email, role in PEOPLE:
        print(f"  {email:<26} {role}")


if __name__ == "__main__":
    main()
