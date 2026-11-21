"""Manage the one HR account on the server (SOW-02 §2.1).

  docker compose exec backend python -m scripts.create_hr --email hr@corp.com
  ... --reset-password      (prompts for a new password)
  ... --replace --email x   (swap the email of the existing account)
"""
import argparse
import getpass
import sys

from sqlalchemy import select

from app.db import Base, SessionLocal, engine
from app.entities import User
from app.security import hash_password


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--email")
    ap.add_argument("--replace", action="store_true")
    ap.add_argument("--reset-password", action="store_true")
    a = ap.parse_args()
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        users = db.scalars(select(User)).all()
        if a.reset_password:
            if not users:
                sys.exit("no HR account yet")
            users[0].password_hash = hash_password(getpass.getpass("New password: "))
        elif users and not a.replace:
            sys.exit(f"an HR account already exists ({users[0].email}); use --replace or --reset-password")
        elif users and a.replace:
            users[0].email = a.email.lower()
        else:
            if not a.email:
                sys.exit("--email is required")
            db.add(User(email=a.email.lower(), name="HR", password_hash=hash_password(getpass.getpass("Password: "))))
        db.commit()
        print("ok")


if __name__ == "__main__":
    main()
