"""
Per-account display settings. Measurements are stored and sent in their
canonical units (feet-inches and pounds, as ESPN gives them); the page
converts them for display when someone picks metric.
"""

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy.orm import Session

from accounts import StrictModel, current_user
from db import get_db
from models import User, UserSetting, utcnow

router = APIRouter(prefix="/api/settings", tags=["settings"])


class SettingsBody(StrictModel):
    units: str = Field(pattern="^(imperial|metric)$")


def _payload(row):
    return {"units": row.units if row else "imperial"}


@router.get("")
def my_settings(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return _payload(db.get(UserSetting, user.id))


@router.put("")
def save_settings(body: SettingsBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
    row = db.get(UserSetting, user.id)
    if row is None:
        row = UserSetting(user_id=user.id)
        db.add(row)
    row.units = body.units
    row.updated_at = utcnow()
    db.commit()
    return _payload(row)
