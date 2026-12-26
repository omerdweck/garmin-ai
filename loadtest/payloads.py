"""
Garmin answers, made up but shaped and sized like the real ones.

Used twice: the fake Garmin serves them, and the seed pushes them through the
application's own mapping code. Both must agree on which workouts a member
has: the sync removes stored workouts that Garmin no longer lists, so every
function here depends only on the member and the date, never on when it runs.
"""

import json
import math
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache

# Four kinds of member, repeated: member 5 trains like member 1.
KINDS = 4
SPORTS = ["running", "cycling", "strength_training", "running"]


def wave(day: date, uid: int, low: float, high: float, period: float = 11.0) -> float:
    """A repeatable value between low and high, different per member and day."""
    x = math.sin(day.toordinal() * 2.399 + uid * 1.7) * 0.6 + math.sin(day.toordinal() / period + uid) * 0.4
    return low + (high - low) * (x + 1) / 2


def _ms(day: date, minutes: float) -> int:
    midnight = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return int((midnight + timedelta(minutes=minutes)).timestamp() * 1000)


def _gmt(day: date, minutes: float) -> str:
    return datetime.fromtimestamp(_ms(day, minutes) / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.0")


def daily_summary(uid: int, day: date) -> dict:
    steps = int(wave(day, uid, 3000, 15000))
    return {
        "calendarDate": day.isoformat(), "privacyProtected": False,
        "totalSteps": steps, "dailyStepGoal": 8000, "totalDistanceMeters": round(steps * 0.76),
        "totalKilocalories": int(wave(day, uid, 1900, 3200)), "activeKilocalories": int(wave(day, uid, 200, 1100)),
        "restingHeartRate": int(wave(day, uid, 46, 58)), "minHeartRate": int(wave(day, uid, 42, 50)),
        "maxHeartRate": int(wave(day, uid, 120, 182)), "floorsAscended": round(wave(day, uid, 0, 20), 1),
        "averageStressLevel": int(wave(day, uid, 18, 45)), "maxStressLevel": int(wave(day, uid, 70, 99)),
        "bodyBatteryHighestValue": int(wave(day, uid, 55, 100)), "bodyBatteryLowestValue": int(wave(day, uid, 5, 35)),
        "moderateIntensityMinutes": int(wave(day, uid, 0, 40)), "vigorousIntensityMinutes": int(wave(day, uid, 0, 45)),
        "intensityMinutesGoal": 150,
        **{f"otherDailyField{i}": i * 1.5 for i in range(60)},
    }


def sleep(uid: int, day: date) -> dict:
    total = int(wave(day, uid, 300, 510))
    start = -total + 400  # minutes after midnight; asleep before it on most nights
    share = {"deep": 0.18, "light": 0.55, "rem": 0.22, "awake": 0.05}
    return {
        "dailySleepDTO": {
            "calendarDate": day.isoformat(), "sleepTimeSeconds": total * 60,
            "deepSleepSeconds": int(total * 60 * share["deep"]), "lightSleepSeconds": int(total * 60 * share["light"]),
            "remSleepSeconds": int(total * 60 * share["rem"]), "awakeSleepSeconds": int(total * 60 * share["awake"]),
            "averageRespirationValue": 14.0, "lowestRespirationValue": 10.0, "avgSleepStress": 17.0,
            "averageSpO2Value": 95.0, "lowestSpO2Value": 88,
            "sleepStartTimestampLocal": _ms(day, start), "sleepEndTimestampLocal": _ms(day, 400),
            "sleepScores": {"overall": {"value": int(wave(day, uid, 55, 95)), "qualifierKey": "GOOD"}},
        },
        "restlessMomentsCount": int(wave(day, uid, 10, 60)), "bodyBatteryChange": int(wave(day, uid, 20, 75)),
        "avgOvernightHrv": round(wave(day, uid, 38, 72), 1),
        "sleepLevels": [
            {"startGMT": _gmt(day, start + i * total / 24), "endGMT": _gmt(day, start + (i + 1) * total / 24),
             "activityLevel": float([1, 0, 1, 2, 1, 3][i % 6])}
            for i in range(24)
        ],
        "sleepMovement": [
            {"startGMT": _gmt(day, start + i), "endGMT": _gmt(day, start + i + 1), "activityLevel": round(i % 7 * 0.61, 3)}
            for i in range(total)
        ],
        "sleepHeartRate": [{"value": 50 + i % 9, "startGMT": _ms(day, start + 2 * i)} for i in range(total // 2)],
        "sleepStress": [{"value": 10 + i % 20, "startGMT": _ms(day, start + 3 * i)} for i in range(total // 3)],
        "hrvData": [{"value": 40 + i % 30, "startGMT": _ms(day, start + 5 * i)} for i in range(total // 5)],
    }


def hrv(uid: int, day: date) -> dict:
    return {
        "hrvSummary": {"calendarDate": day.isoformat(), "lastNightAvg": int(wave(day, uid, 38, 72)), "status": "BALANCED"},
        "hrvReadings": [{"hrvValue": 40 + i % 30, "readingTimeGMT": _gmt(day, 5 * i)} for i in range(90)],
    }


def max_metrics(uid: int, day: date) -> list:
    if not trains_on(uid, day):
        return []
    return [{"generic": {"calendarDate": day.isoformat(), "vo2MaxPreciseValue": round(wave(day, uid, 44, 52, 60), 1), "fitnessAge": 27}}]


def training_status(uid: int, day: date) -> dict:
    acute = int(wave(day, uid, 250, 520))
    return {
        "mostRecentTrainingStatus": {"latestTrainingStatusData": {"1": {
            "timestamp": _ms(day, 600), "trainingStatusFeedbackPhrase": "PRODUCTIVE_1",
            "acuteTrainingLoadDTO": {"dailyTrainingLoadAcute": acute, "dailyTrainingLoadChronic": 390}}}},
        "mostRecentTrainingLoadBalance": {"metricsTrainingLoadBalanceDTOMap": {"1": {
            "timestamp": _ms(day, 600), "trainingBalanceFeedbackPhrase": "BALANCED"}}},
    }


def readiness(uid: int, day: date) -> list:
    return [{"timestamp": _gmt(day, 360), "score": int(wave(day, uid, 30, 95)), "level": "MODERATE", "recoveryTime": 600}]


def race_predictions(uid: int, start: date, end: date) -> list:
    out, day = [], start
    while day <= end:
        base = int(wave(day, uid, 1300, 1420, 60))
        out.append({"calendarDate": day.isoformat(), "time5K": base, "time10K": int(base * 2.09),
                    "timeHalfMarathon": int(base * 4.6), "timeMarathon": int(base * 9.7)})
        day += timedelta(days=1)
    return out


def personal_records(uid: int) -> list:
    return [
        {"typeId": t, "value": v, "activityId": uid * 1_000_000 + 1, "prStartTimeLocalFormatted": "2026-05-02T07:00:00.0"}
        for t, v in ((1, 238.0), (3, 1310.3), (4, 2745.0), (7, 21100.0))
    ]


# --- workouts -------------------------------------------------------------------


def trains_on(uid: int, day: date) -> bool:
    return (day.toordinal() + uid % KINDS) % 7 in (0, 2, 4, 5)


def activity_id(uid: int, day: date) -> int:
    return uid * 1_000_000 + day.toordinal()  # an ordinal is six digits until the year 2738


def activity(uid: int, day: date, start: datetime | None = None, id_offset: int = 0) -> dict:
    sport = SPORTS[(day.toordinal() + uid) % KINDS]
    minutes = wave(day, uid, 30, 90)
    speed = 8.2 if sport == "cycling" else 2.9
    meters = None if sport == "strength_training" else round(minutes * 60 * speed, 1)
    begins = start or datetime(day.year, day.month, day.day, 7, 0)
    return {
        "activityId": activity_id(uid, day) + id_offset, "activityName": f"Workout {day.isoformat()}",
        "startTimeLocal": begins.strftime("%Y-%m-%d %H:%M:%S"), "activityType": {"typeId": 1, "typeKey": sport},
        "duration": round(minutes * 60, 1), "movingDuration": round(minutes * 59, 1), "distance": meters,
        "calories": round(minutes * 11), "averageHR": round(wave(day, uid, 128, 158)), "maxHR": round(wave(day, uid, 160, 184)),
        "steps": int(minutes * 160), "elevationGain": round(wave(day, uid, 5, 240)), "elevationLoss": 60,
        "averageSpeed": speed, "maxSpeed": speed * 1.5, "aerobicTrainingEffect": 3.1, "anaerobicTrainingEffect": 0.8,
        "trainingEffectLabel": "TEMPO", "activityTrainingLoad": round(wave(day, uid, 40, 190), 1),
        **{f"otherActivityField{i}": f"value {i * 37}" for i in range(75)},
    }


def activities_between(uid: int, start: date, end: date) -> list:
    """Newest first, like Garmin."""
    out, day = [], end
    while day >= start:
        if trains_on(uid, day):
            out.append(activity(uid, day))
        day -= timedelta(days=1)
    return out


KEYS = ["sumDuration", "sumDistance", "directHeartRate", "directSpeed", "directElevation", "directRunCadence",
        "directPower", "directLatitude", "directLongitude"]


def activity_streams(points: int = 2000) -> dict:
    return {
        "metricDescriptors": [{"metricsIndex": i, "key": k} for i, k in enumerate(KEYS)],
        "activityDetailMetrics": [
            {"metrics": [i * 1.8, i * 5.2, 130 + i % 30, 2.9 + i % 5 * 0.1, 40 + i % 50, 82, 210 + i % 40,
                         32.08 + i * 0.00003, 34.78 + i * 0.00002]}
            for i in range(points)
        ],
        "geoPolylineDTO": {"polyline": [{"lat": 32.08 + i * 0.00002, "lon": 34.78 + i * 0.000015} for i in range(points)]},
    }


def activity_laps() -> dict:
    return {"lapDTOs": [
        {"lapIndex": i + 1, "distance": 1000.0, "duration": 345.0, "averageHR": 142 + i, "averageSpeed": 2.9, "elevationGain": 6}
        for i in range(10)
    ]}


def activity_zones() -> list:
    return [{"zoneNumber": z, "secsInZone": 600.0, "zoneLowBoundary": 90 + z * 18} for z in range(1, 6)]


def exercise_sets() -> dict:
    return {"exerciseSets": [
        {"setType": "ACTIVE", "repetitionCount": 10, "weight": 40000, "duration": 42.0,
         "exercises": [{"category": c, "name": None, "probability": 98.0}]}
        for c in ("BENCH_PRESS", "SQUAT", "ROW", "DEADLIFT", "SHOULDER_PRESS") for _ in range(4)
    ]}


# --- one day, minute by minute -----------------------------------------------------


def heart_rates(uid: int, day: date) -> dict:
    return {"restingHeartRate": 50,
            "heartRateValueDescriptors": [{"key": "timestamp", "index": 0}, {"key": "heartrate", "index": 1}],
            "heartRateValues": [[_ms(day, 2 * i - 120), 52 + (i * 7 + uid) % 60] for i in range(700)]}


def stress(uid: int, day: date) -> dict:
    return {"stressValueDescriptorsDTOList": [{"key": "timestamp", "index": 0}, {"key": "stressLevel", "index": 1}],
            "stressValuesArray": [[_ms(day, 3 * i - 120), 15 + (i * 5 + uid) % 50] for i in range(470)],
            "bodyBatteryValueDescriptorsDTOList": [{"key": "timestamp", "index": 0}, {"key": "bodyBatteryLevel", "index": 2}],
            "bodyBatteryValuesArray": [[_ms(day, 3 * i - 120), "MEASURED", 20 + i % 70, 2.0] for i in range(470)]}


def steps(uid: int, day: date) -> list:
    return [{"startGMT": _gmt(day, 15 * i - 120), "endGMT": _gmt(day, 15 * i - 105), "steps": (i * 53 + uid) % 400} for i in range(96)]


@lru_cache(maxsize=4096)
def as_json(name: str, uid: int, *args) -> bytes:
    """The fake server answers from here, so making the payload is not what gets measured."""
    return json.dumps(globals()[name](uid, *args)).encode()
