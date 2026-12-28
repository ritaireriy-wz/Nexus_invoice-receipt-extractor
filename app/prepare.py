"""Gets a hosted copy ready. Vercel runs this on every deployment, before the site goes live.

It creates the tables, and fills an empty database with the sample business when DEMO_PASSWORD
is set. A database that already has accounts is left alone.
"""

import os
import sys

from fastapi import HTTPException
from sqlalchemy import func, select

from app.config import get_settings
from app.db import new_session
from app.models import User
from app.seed import seed
from app.team import check_new_password

# Fewer than on a laptop, because every step crosses the network to the database.
DOCUMENTS = 40


def missing_password() -> str:
    """Vercel keeps separate settings for Production and Preview, so say which one this build is."""
    where = os.environ.get("VERCEL_ENV", "").title()
    state = "is empty" if "DEMO_PASSWORD" in os.environ else "isn't set"
    build = f" for {where}. This is a {where} build" if where else ""
    return f"DEMO_PASSWORD {state}{build}. Add the password for the demo accounts, then redeploy."


def main() -> None:
    settings = get_settings()
    if not settings.database_url:
        print("No database is connected yet. The site will show how to add one.")
        return
    with new_session() as session:
        if session.scalar(select(func.count()).select_from(User)):
            print("The database already has accounts, so nothing was added.")
            return
    if not settings.demo_password:
        if settings.allow_signup:
            return
        sys.exit(missing_password())
    try:
        check_new_password(settings.demo_password)
    except HTTPException as problem:
        sys.exit(f"DEMO_PASSWORD can't be used. {problem.detail}")
    seed(settings.demo_password, count=DOCUMENTS)


if __name__ == "__main__":
    main()
