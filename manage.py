"""Operator CLI.

    python manage.py grant <email> <credits> [reason]   # e.g. after a payment
    python manage.py balance <email>
    python manage.py users
    python manage.py delete-account <email>             # erase a user's data on request
    python manage.py backup <file>                      # safe copy of the database
    python manage.py refresh-boards                     # e.g. from cron
    python manage.py health                             # failing job feeds
    python manage.py send-alerts [--now]                # due email alerts, e.g. from cron
    python manage.py test-email <address>               # check the SMTP settings
    python manage.py discover <slug> [<slug> ...] [--add "Company Name"]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from email.message import EmailMessage
from pathlib import Path

from config import ALERT_FROM, EMPLOYER_BOARDS_FILE, AppConfig
from core.alerts import EmailError, email_configured, send_due_alerts, send_email
from core.sources.employer_boards import EmployerBoardsSource, discover_boards, load_employers
from core.storage import Storage


def _when(ts) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "never"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    grant = sub.add_parser("grant", help="Add (or with a negative number, remove) credits")
    grant.add_argument("email")
    grant.add_argument("credits", type=int)
    grant.add_argument("reason", nargs="?", default="manual grant")
    balance = sub.add_parser("balance", help="Show a user's credits and history")
    balance.add_argument("email")
    sub.add_parser("users", help="List all accounts")
    delete = sub.add_parser("delete-account", help="Permanently erase a user and all their data")
    delete.add_argument("email")
    backup = sub.add_parser("backup", help="Copy the database while the app runs")
    backup.add_argument("file", type=Path)
    sub.add_parser("refresh-boards", help="Re-fetch every employer job board")
    sub.add_parser("health", help="Show each job feed's last success and failure")
    send = sub.add_parser("send-alerts", help="Email new matching openings to users whose alert is due")
    send.add_argument("--now", action="store_true", help="Ignore the schedule and process every alert")
    test = sub.add_parser("test-email", help="Send a test message to check the SMTP settings")
    test.add_argument("address")
    discover = sub.add_parser(
        "discover", help="Find which ATS (Greenhouse/Lever/Ashby/SmartRecruiters) hosts a company's jobs"
    )
    discover.add_argument("slugs", nargs="+", help="Board names to try, e.g. razorpay swiggy")
    discover.add_argument("--add", metavar="NAME", help="Append the first board found to employers.json under this name")
    args = parser.parse_args(argv)

    storage = Storage()
    if args.command == "grant":
        new_balance = storage.grant(args.email, args.credits, args.reason)
        print(f"{args.email}: {args.credits:+d} credits -> balance {new_balance}")
    elif args.command == "balance":
        print(f"{args.email}: {storage.credits(args.email)} credits")
        for row in storage.ledger(args.email):
            print(f"  {_when(row['created_at'])}  {row['delta']:+d}  {row['reason']}")
    elif args.command == "users":
        for row in storage.list_users():
            when = time.strftime("%Y-%m-%d", time.localtime(row["created_at"]))
            print(f"{row['email']:<40} {row['credits']:>6}  joined {when}")
    elif args.command == "delete-account":
        if not any(row["email"] == args.email.strip().lower() for row in storage.list_users()):
            print(f"No account for {args.email}.")
            return 1
        storage.delete_account(args.email)
        print(f"Deleted {args.email} and all their data.")
    elif args.command == "backup":
        if args.file.exists():
            print(f"{args.file} already exists; choose another name.")
            return 1
        storage.backup(args.file)
        print(f"Saved {args.file}.")
    elif args.command == "refresh-boards":
        counts = EmployerBoardsSource(AppConfig(), storage).refresh_all()
        failed = [name for name, n in counts.items() if n < 0]
        print(f"Refreshed {len(counts) - len(failed)} boards, {sum(n for n in counts.values() if n > 0)} jobs.")
        if failed:
            print("Failed: " + ", ".join(failed))
            return 1
    elif args.command == "health":
        rows = storage.source_health()
        if not rows:
            print("No feed has been fetched yet. Run: python manage.py refresh-boards")
        failing = 0
        for row in rows:
            ok = not row["consecutive_failures"]
            failing += not ok
            line = f"{'OK  ' if ok else 'FAIL'} {row['source']:<40} last ok {_when(row['last_ok_at'])}"
            if row["last_count"] is not None:
                line += f" ({row['last_count']} jobs)"
            if not ok:
                line += f" | {row['consecutive_failures']}x: {row['last_error']}"
            print(line)
        return 1 if failing else 0
    elif args.command == "send-alerts":
        if not email_configured():
            print("Email is not set up: add SMTP_HOST, SMTP_USER and SMTP_PASSWORD to .env.")
            return 1
        outcomes = send_due_alerts(storage, force=args.now)
        for email, outcome in outcomes.items():
            print(f"{email}: {outcome}")
        if not outcomes:
            print("No alert is due.")
        return 1 if any(o.startswith("failed") for o in outcomes.values()) else 0
    elif args.command == "test-email":
        message = EmailMessage()
        message["Subject"], message["From"], message["To"] = "Job alerts are working", ALERT_FROM, args.address
        message.set_content("Your job alert email settings work.")
        try:
            send_email(message)
        except EmailError as exc:
            print(exc)
            return 1
        print(f"Sent to {args.address}.")
    elif args.command == "discover":
        source = EmployerBoardsSource(AppConfig(), storage)
        first = None
        for slug in args.slugs:
            found = discover_boards(source, slug)
            if not found:
                print(f"{slug}: no public board on any supported ATS")
            for hit in found:
                print(f"{slug}: {hit['ats']} board with {hit['jobs']} open jobs")
                first = first or hit
        if args.add:
            if not first:
                print("Nothing to add.")
                return 1
            entries = json.loads(EMPLOYER_BOARDS_FILE.read_text(encoding="utf-8"))
            if any(e.get("ats") == first["ats"] and e.get("board") == first["board"] for e in entries):
                print(f"{args.add} is already listed.")
                return 0
            entries.append({"ats": first["ats"], "board": first["board"], "name": args.add})
            EMPLOYER_BOARDS_FILE.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
            print(f"Added {args.add} ({first['ats']}/{first['board']}). {len(load_employers())} employers configured.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
