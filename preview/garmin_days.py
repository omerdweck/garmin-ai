"""Runs against production: prints the owner's last days and gender as JSON. Reads only."""

import json
import sys
import time
from datetime import timedelta

from sqlmodel import Session, select

from app.core import clock
from app.core import garmin_client as gc
from app.db.session import engine
from app.models.garmin_account import GarminAccount
from app.services import garmin_throttle, gender, health_day
from app.services.garmin_session import open_garmin

user_id = int(sys.argv[1])
out = {"gender": None, "days": {}}
with Session(engine) as db:
    token = db.exec(
        select(GarminAccount.encrypted_token).where(
            GarminAccount.user_id == user_id, GarminAccount.disconnected_at == None  # noqa: E711
        )
    ).first()
try:
    if token and not garmin_throttle.is_throttled():
        garmin = open_garmin(user_id, token)
        out["gender"] = gender.from_garmin(gc.get_profile_settings(garmin))
        for back in range(health_day.MAX_OFFSET + 1):
            iso = (clock.today() - timedelta(days=back)).isoformat()
            out["days"][iso] = health_day.parse_day(
                gc.get_day_heart_rate(garmin, iso), gc.get_day_stress(garmin, iso), gc.get_day_steps(garmin, iso),
                gc.get_day_totals(garmin, iso), gc.get_day_sleep(garmin, iso),
            )
            time.sleep(1)
except (gc.GarminRateLimitError, gc.GarminAuthError, gc.GarminRequestError) as exc:
    # Whatever was read so far is still useful; stop asking.
    print("Garmin stopped answering:", type(exc).__name__, file=sys.stderr)
json.dump(out, sys.stdout)
