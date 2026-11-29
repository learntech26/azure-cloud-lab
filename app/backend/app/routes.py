import uuid
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import cache, cloud
from .auth import current_user
from .config import settings
from .db import get_db
from .models import Activity, CheckIn, Circle, Expense, Medication, Member, Task, VoiceNote
from .services import next_assignee, process_voice_note, record, require_member

router = APIRouter(prefix="/api")
AUDIO_TYPES = {"audio/mpeg", "audio/mp4", "audio/x-m4a", "audio/m4a", "audio/wav", "audio/x-wav",
               "audio/webm", "audio/ogg", "text/plain"}


# ---------------- circles + members ----------------
class CircleIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    care_recipient: str = Field(min_length=1, max_length=120)
    display_name: str = Field(min_length=1, max_length=80)
    email: str | None = Field(default=None, max_length=200)


class JoinIn(BaseModel):
    invite_code: str = Field(min_length=4, max_length=12)
    display_name: str = Field(min_length=1, max_length=80)
    email: str | None = Field(default=None, max_length=200)


def _member(m: Member) -> dict:
    return {"userId": m.user_id, "displayName": m.display_name, "role": m.role, "email": m.email}


@router.post("/circles", status_code=201)
def create_circle(body: CircleIn, user: str = Depends(current_user), db: Session = Depends(get_db)):
    c = Circle(id=str(uuid.uuid4()), name=body.name, care_recipient=body.care_recipient, created_by=user)
    db.add(c)
    db.add(Member(circle_id=c.id, user_id=user, display_name=body.display_name, email=body.email,
                  role="organizer"))
    db.commit()
    record(c.id, user, "circle_created")
    return {"id": c.id, "name": c.name, "careRecipient": c.care_recipient, "inviteCode": c.invite_code}


@router.get("/circles")
def my_circles(user: str = Depends(current_user), db: Session = Depends(get_db)):
    rows = db.execute(select(Circle, Member.role).join(Member, Member.circle_id == Circle.id)
                      .where(Member.user_id == user).order_by(Circle.created_at)).all()
    return [{"id": c.id, "name": c.name, "careRecipient": c.care_recipient, "role": role,
             "inviteCode": c.invite_code if role == "organizer" else None} for c, role in rows]


@router.post("/circles/join")
def join_circle(body: JoinIn, user: str = Depends(current_user), db: Session = Depends(get_db)):
    c = db.scalar(select(Circle).where(Circle.invite_code == body.invite_code.strip().upper()))
    if c is None:
        raise HTTPException(404, "invalid invite code")
    exists = db.scalar(select(Member).where(Member.circle_id == c.id, Member.user_id == user))
    if not exists:
        db.add(Member(circle_id=c.id, user_id=user, display_name=body.display_name, email=body.email))
        db.commit()
        record(c.id, user, "member_joined", {"name": body.display_name})
    return {"id": c.id, "name": c.name}


@router.get("/circles/{circle_id}")
def get_circle(circle_id: str, user: str = Depends(current_user), db: Session = Depends(get_db)):
    me = require_member(db, circle_id, user)
    c = db.get(Circle, circle_id)
    members = db.scalars(select(Member).where(Member.circle_id == circle_id).order_by(Member.joined_at))
    return {"id": c.id, "name": c.name, "careRecipient": c.care_recipient, "myRole": me.role,
            "inviteCode": c.invite_code if me.role == "organizer" else None,
            "members": [_member(m) for m in members]}


# ---------------- tasks ----------------
class TaskIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    kind: str = Field(default="other", pattern="^(appointment|errand|refill|visit|other)$")
    due_at: datetime | None = None
    assignee: str | None = Field(default="auto", description="user id, 'auto' for fair rotation, or null")


def _task(t: Task) -> dict:
    return {"id": t.id, "title": t.title, "kind": t.kind, "dueAt": t.due_at, "assignee": t.assignee_user_id,
            "status": t.status, "source": t.source, "completedAt": t.completed_at}


@router.get("/circles/{circle_id}/tasks")
def list_tasks(circle_id: str, include_done: bool = False, user: str = Depends(current_user),
               db: Session = Depends(get_db)):
    require_member(db, circle_id, user)
    q = select(Task).where(Task.circle_id == circle_id)
    if not include_done:
        q = q.where(Task.status == "open")
    return [_task(t) for t in db.scalars(q.order_by(Task.due_at.is_(None), Task.due_at, Task.created_at))]


@router.post("/circles/{circle_id}/tasks", status_code=201)
def create_task(circle_id: str, body: TaskIn, user: str = Depends(current_user), db: Session = Depends(get_db)):
    require_member(db, circle_id, user)
    assignee = body.assignee
    if assignee == "auto":
        assignee = next_assignee(db, circle_id)
    elif assignee:
        require_member(db, circle_id, assignee)
    t = Task(circle_id=circle_id, title=body.title, kind=body.kind, due_at=body.due_at,
             assignee_user_id=assignee, created_by=user)
    db.add(t)
    db.commit()
    record(circle_id, user, "task_created", {"title": t.title, "assignee": assignee})
    return _task(t)


@router.post("/tasks/{task_id}/complete")
def complete_task(task_id: str, user: str = Depends(current_user), db: Session = Depends(get_db)):
    t = db.get(Task, task_id)
    if t is None:
        raise HTTPException(404, "not found")
    require_member(db, t.circle_id, user)
    t.status, t.completed_at = "done", datetime.now(timezone.utc)
    db.commit()
    record(t.circle_id, user, "task_completed", {"title": t.title})
    return _task(t)


# ---------------- medications ----------------
class MedicationIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    dose: str | None = Field(default=None, max_length=120)
    schedule: str | None = Field(default=None, max_length=200)
    refill_due: date | None = None


@router.get("/circles/{circle_id}/medications")
def list_medications(circle_id: str, user: str = Depends(current_user), db: Session = Depends(get_db)):
    require_member(db, circle_id, user)
    rows = db.scalars(select(Medication).where(Medication.circle_id == circle_id, Medication.active.is_(True)))
    return [{"id": m.id, "name": m.name, "dose": m.dose, "schedule": m.schedule, "refillDue": m.refill_due}
            for m in rows]


@router.post("/circles/{circle_id}/medications", status_code=201)
def add_medication(circle_id: str, body: MedicationIn, user: str = Depends(current_user),
                   db: Session = Depends(get_db)):
    require_member(db, circle_id, user)
    m = Medication(circle_id=circle_id, **body.model_dump())
    db.add(m)
    db.commit()
    record(circle_id, user, "medication_added", {"name": m.name})
    return {"id": m.id}


# ---------------- daily check-ins ----------------
class CheckInIn(BaseModel):
    ok: bool = True
    note: str | None = Field(default=None, max_length=1000)


@router.post("/circles/{circle_id}/checkins", status_code=201)
def check_in(circle_id: str, body: CheckInIn, user: str = Depends(current_user), db: Session = Depends(get_db)):
    require_member(db, circle_id, user)
    db.add(CheckIn(circle_id=circle_id, user_id=user, day=date.today(), ok=body.ok, note=body.note))
    db.commit()
    record(circle_id, user, "checked_in", {"ok": body.ok})
    return {"day": date.today(), "ok": body.ok}


@router.get("/circles/{circle_id}/checkins")
def list_checkins(circle_id: str, days: int = 7, user: str = Depends(current_user), db: Session = Depends(get_db)):
    require_member(db, circle_id, user)
    rows = db.scalars(select(CheckIn).where(CheckIn.circle_id == circle_id,
                                            CheckIn.day >= date.today() - timedelta(days=days))
                      .order_by(CheckIn.created_at.desc()))
    return [{"day": c.day, "user": c.user_id, "ok": c.ok, "note": c.note, "at": c.created_at} for c in rows]


# ---------------- shared expenses ----------------
class ExpenseIn(BaseModel):
    amount: float = Field(gt=0, le=1_000_000)
    description: str = Field(min_length=1, max_length=300)
    spent_on: date = Field(default_factory=date.today)


@router.get("/circles/{circle_id}/expenses")
def list_expenses(circle_id: str, user: str = Depends(current_user), db: Session = Depends(get_db)):
    require_member(db, circle_id, user)
    rows = db.scalars(select(Expense).where(Expense.circle_id == circle_id).order_by(Expense.spent_on.desc()))
    return [{"id": e.id, "paidBy": e.paid_by, "amount": float(e.amount), "description": e.description,
             "spentOn": e.spent_on} for e in rows]


@router.post("/circles/{circle_id}/expenses", status_code=201)
def add_expense(circle_id: str, body: ExpenseIn, user: str = Depends(current_user), db: Session = Depends(get_db)):
    require_member(db, circle_id, user)
    e = Expense(circle_id=circle_id, paid_by=user, **body.model_dump())
    db.add(e)
    db.commit()
    record(circle_id, user, "expense_added", {"amount": body.amount})
    return {"id": e.id}


@router.get("/circles/{circle_id}/balances")
def balances(circle_id: str, user: str = Depends(current_user), db: Session = Depends(get_db)):
    """Equal split: positive balance = others owe you."""
    require_member(db, circle_id, user)
    members = db.scalars(select(Member).where(Member.circle_id == circle_id)).all()
    paid = dict(db.execute(select(Expense.paid_by, func.sum(Expense.amount))
                           .where(Expense.circle_id == circle_id).group_by(Expense.paid_by)).all())
    total = sum(float(v) for v in paid.values())
    share = total / len(members) if members else 0
    return {"total": round(total, 2), "sharePerMember": round(share, 2),
            "members": [{"userId": m.user_id, "displayName": m.display_name,
                         "paid": round(float(paid.get(m.user_id, 0)), 2),
                         "balance": round(float(paid.get(m.user_id, 0)) - share, 2)} for m in members]}


# ---------------- voice notes ----------------
@router.post("/circles/{circle_id}/voice-notes", status_code=201)
async def upload_voice_note(circle_id: str, file: UploadFile, background: BackgroundTasks,
                            user: str = Depends(current_user), db: Session = Depends(get_db)):
    require_member(db, circle_id, user)
    ctype = (file.content_type or "").split(";")[0]
    if ctype not in AUDIO_TYPES:
        raise HTTPException(415, f"unsupported type {ctype}")
    limit = settings.max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"file larger than {settings.max_upload_mb} MB")
    if not data:
        raise HTTPException(400, "empty file")
    note_id = str(uuid.uuid4())
    note = VoiceNote(id=note_id, circle_id=circle_id, uploaded_by=user, filename=(file.filename or "note")[:255],
                     content_type=ctype, storage_key=f"circles/{circle_id}/voice-notes/{note_id}")
    cloud.storage().put(note.storage_key, data, ctype)
    db.add(note)
    db.commit()
    if not cloud.queue().send({"voice_note_id": note_id}):
        background.add_task(process_voice_note, {"voice_note_id": note_id})
    return {"id": note_id, "status": note.status}


@router.get("/circles/{circle_id}/voice-notes")
def list_voice_notes(circle_id: str, user: str = Depends(current_user), db: Session = Depends(get_db)):
    require_member(db, circle_id, user)
    rows = db.scalars(select(VoiceNote).where(VoiceNote.circle_id == circle_id)
                      .order_by(VoiceNote.created_at.desc()).limit(50))
    return [{"id": n.id, "filename": n.filename, "status": n.status, "summary": n.summary,
             "actionItems": n.action_items, "error": n.error, "uploadedBy": n.uploaded_by,
             "createdAt": n.created_at} for n in rows]


# ---------------- load balance + activity ----------------
@router.get("/circles/{circle_id}/load")
def care_load(circle_id: str, user: str = Depends(current_user), db: Session = Depends(get_db)):
    """Who is carrying the load (tasks done in the last 30 days). Cached in Redis."""
    require_member(db, circle_id, user)
    key = f"load:{circle_id}"
    cached = cache.get_json(key)
    if cached:
        return {"members": cached, "cached": True}
    since = datetime.now(timezone.utc) - timedelta(days=30)
    done = dict(db.execute(select(Task.assignee_user_id, func.count())
                           .where(Task.circle_id == circle_id, Task.status == "done", Task.completed_at >= since)
                           .group_by(Task.assignee_user_id)).all())
    members = db.scalars(select(Member).where(Member.circle_id == circle_id)).all()
    result = [{"userId": m.user_id, "displayName": m.display_name, "tasksDone30d": done.get(m.user_id, 0)}
              for m in members]
    cache.set_json(key, result, ttl_seconds=120)
    return {"members": result, "cached": False}


@router.get("/circles/{circle_id}/activity")
def activity(circle_id: str, user: str = Depends(current_user), db: Session = Depends(get_db)):
    require_member(db, circle_id, user)
    if cloud.cosmos_enabled():
        return cloud.cosmos_list(circle_id)
    rows = db.scalars(select(Activity).where(Activity.circle_id == circle_id)
                      .order_by(Activity.ts.desc()).limit(50))
    return [{"userId": a.user_id, "event": a.event, "detail": a.detail, "ts": a.ts} for a in rows]
