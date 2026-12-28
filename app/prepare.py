"""Gets a hosted copy ready. Vercel runs this on every deployment, before the site goes live.

It creates the tables, and fills an empty database with the sample business when DEMO_PASSWORD
is set. A database that already has accounts is left alone.
"""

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
        sys.exit("Set DEMO_PASSWORD to choose the password for the demo accounts, then redeploy.")
    try:
        check_new_password(settings.demo_password)
    except HTTPException as problem:
        sys.exit(f"DEMO_PASSWORD can't be used. {problem.detail}")
    seed(settings.demo_password, count=DOCUMENTS)


if __name__ == "__main__":
    main()
