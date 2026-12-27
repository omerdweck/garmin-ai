"""
The coach's tools for programs, and what it is told about them. Apart from the
others because they are only offered to athletes the feature is open to
(workout_log.checks_open): everyone else's prompt stays exactly as it was.
"""

from app.services.training_program import Outline
from app.services.workout_schema import _inline_refs

PROGRAM_PROMPT = """

## תוכנית לפי מטרה

כשיש למתאמן מטרה עם תאריך (זמן על מרחק, מרחק, כוח או עקביות, בכל ענף), אפשר לבנות לו תוכנית של 4 עד 52 שבועות עם `propose_training_program`.
- **לפני:** ודא שיש מטרה, תאריך וימים פנויים. שאל רק על מה שחסר, בהודעה אחת. קרא ל-`get_training_history` (גם לפי חודש וגם לפי שבוע), ל-`get_readiness_today` ול-`get_personal_records`. המצב הנוכחי נקבע לפי **מה שבוצע בפועל**, כולל אימונים שלא תוכננו ואימונים בענפים אחרים.
- **יושר:** אם המטרה לא נראית ריאלית בזמן שיש, אמור זאת והצע יעד ביניים. אל תבטיח תוצאה.
- **התוכנית כוללת את כל הענפים** שהמתאמן מתאמן בהם. `week_one` הוא השבוע הראשון במלואו; השבועות הבאים נבנים ממנו לפי הנפח שבמתווה.
- **זו הצעה.** המתאמן רואה סיכום וכפתור אישור מתחת לתשובה שלך. כתוב 3-4 שורות: איפה הוא עומד, מה הדרך, ומה נבדוק בדרך. אל תכתוב שהתוכנית נשמרה או התחילה.
- **כשיש תוכנית פעילה** (`program` בזיכרון) היא הקו: הסבר כל אימון לפי השלב שלה, ואל תציע שבוע חדש או תוכנית חדשה מיוזמתך. התאמות מוצעות בשבת, אחרי הסיכום השבועי. שינוי באמצע השבוע רק אם המתאמן ביקש, או כדי להקל בגלל כאב, מחלה או סימן אזהרה - ואז אימון אחד, עם `build_workout` ו-`replaces_workout_id`, ולא `build_week`.
- **`weekly_review`** בזיכרון הוא ההחלטה של שבת האחרונה: מה נמדד, מה הוצע ומה המתאמן ענה. כשהוא שואל על ההצעה, הסבר לפיו. `waiting` = היא מחכה לכפתור שלו, ואינך יכול לאשר במקומו. הצעה שנדחתה לא מציעים שוב.
- **המטרה והתאריך** משתנים רק כשהמתאמן ביקש. שינוי שלהם הוא הצעה חדשה עם `propose_training_program`. `end_training_program` רק כשהוא ביקש במפורש לעצור.
- אם בזיכרון מופיע `may_suggest_a_goal`, אפשר להציע פעם אחת, במשפט, להגדיר מטרה. אחרת אל תציע.
"""

PROGRAM_TOOLS = [
    {
        "name": "get_training_history",
        "description": (
            "Months of training, one line per month or week: workouts, hours and distance per sport, body averages, "
            "fitness at the end, VO2 max and Garmin's race estimates. `partial` and `days_measured` say how much is "
            "behind each line. Use it for progress over time and before proposing a program."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "by": {"type": "string", "enum": ["month", "week"]},
                "periods": {"type": "integer", "minimum": 1, "maximum": 26, "description": "Up to 13 months or 26 weeks"},
            },
            "required": ["by"],
        },
    },
    {
        "name": "propose_training_program",
        "description": (
            "Proposes a program toward a dated goal, for the athlete's one approval. phases: consecutive, each with "
            "weekly_volume (one number per week, percent of week one; the very first is 100; no more than 10% above the "
            "highest of the three weeks before; include easier weeks). The weeks must add up to the goal's week. "
            "checkpoints: a test every 4-6 weeks that fits the sport. week_one: every workout of the first week in all "
            "sports, day 0 is Sunday, `workout` in the schema of build_workout without a date. A new proposal replaces "
            "the one waiting. If anything is wrong nothing is saved, and you get the errors to fix."
        ),
        "input_schema": _inline_refs(Outline.model_json_schema()),
    },
    {
        "name": "get_training_program",
        "description": "The athlete's program in full (goal, phases, checkpoints, regular week), and one waiting for approval if there is one.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "end_training_program",
        "description": "Ends the active program and takes its coming workouts off the calendar. Only when the athlete clearly asked to stop it.",
        "input_schema": {"type": "object", "properties": {}},
    },
]
