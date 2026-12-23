"""Runs in the preview: keeps what garmin_days.py printed."""

import json
import sys
from datetime import date

from sqlmodel import Session

from app.db.session import engine
from app.models.user import User
from app.services import health_day

user_id = int(sys.argv[1])
data = json.load(sys.stdin)
for iso, parsed in data["days"].items():
    health_day._redis().set(health_day._key(user_id, date.fromisoformat(iso)), json.dumps(parsed), ex=14 * 86400)
if data["gender"]:
    with Session(engine) as db:
        user = db.get(User, user_id)
        user.gender_garmin = data["gender"]
        db.add(user)
        db.commit()
print("days kept:", len(data["days"]))
