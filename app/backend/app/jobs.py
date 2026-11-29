"""Scheduled jobs, run as Kubernetes CronJobs:
  python -m app.jobs checkin-escalation   (e.g. daily 18:00) - nobody checked in today → email everyone
  python -m app.jobs refill-reminders     (e.g. daily 09:00) - refills due within 3 days
"""
import logging
import sys
from datetime import date, timedelta

from sqlalchemy import select

from . import cloud
from .db import init_db, session_scope
from .models import CheckIn, Circle, Medication, Member
from .observability import setup_logging

log = logging.getLogger(__name__)


def _emails(db, circle_id: str) -> list[str]:
    return [m.email for m in db.scalars(select(Member).where(Member.circle_id == circle_id)) if m.email]


def checkin_escalation() -> None:
    today = date.today()
    with session_scope() as db:
        for c in db.scalars(select(Circle)):
            checked = db.scalar(select(CheckIn.id).where(CheckIn.circle_id == c.id, CheckIn.day == today).limit(1))
            if checked:
                continue
            cloud.send_email(_emails(db, c.id), f"CareCircle: no check-in for {c.care_recipient} today",
                             f"Nobody in '{c.name}' has checked in on {c.care_recipient} today. "
                             "Can someone call or visit?")
            log.info("escalated missing check-in", extra={"circle_id": c.id})


def refill_reminders() -> None:
    soon = date.today() + timedelta(days=3)
    with session_scope() as db:
        meds = db.scalars(select(Medication).where(Medication.active.is_(True), Medication.refill_due.is_not(None),
                                                   Medication.refill_due <= soon))
        for m in meds:
            cloud.send_email(_emails(db, m.circle_id), f"CareCircle: refill due for {m.name}",
                             f"The refill for {m.name} is due on {m.refill_due.isoformat()}.")


JOBS = {"checkin-escalation": checkin_escalation, "refill-reminders": refill_reminders}

if __name__ == "__main__":
    setup_logging()
    init_db()
    name = sys.argv[1] if len(sys.argv) > 1 else ""
    if name not in JOBS:
        sys.exit(f"usage: python -m app.jobs [{'|'.join(JOBS)}]")
    JOBS[name]()
