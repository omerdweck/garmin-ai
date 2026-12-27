"""
Import all models here, so that `SQLModel.metadata` "knows about" every
table as soon as someone does `import app.models` - even if nothing in
this file directly uses these classes. Alembic's autogenerate (see
backend/alembic/env.py) relies on this to diff the real DB against the
full set of models, not just whichever one happens to get imported first.
"""

from app.models.activity_hour import ActivityHour  # noqa: F401
from app.models.incident import Incident  # noqa: F401
from app.models.feedback import Feedback  # noqa: F401
from app.models.server_sample import ServerSample  # noqa: F401
from app.models.achievement import Achievement  # noqa: F401
from app.models.activity import Activity  # noqa: F401
from app.models.athlete_profile import AthleteProfile, CoachNote  # noqa: F401
from app.models.audit_event import AuditEvent  # noqa: F401
from app.models.calorie_entry import CalorieBurnOverride, CalorieEntry  # noqa: F401
from app.models.chat_message import ChatMessage  # noqa: F401
from app.models.coach_event import CoachEvent  # noqa: F401
from app.models.daily_metric import DailyMetric  # noqa: F401
from app.models.garmin_account import GarminAccount  # noqa: F401
from app.models.garmin_handoff import GarminTokenHandoff  # noqa: F401
from app.models.goal_race import GoalRace  # noqa: F401
from app.models.history_import import HistoryImport  # noqa: F401
from app.models.join_request import JoinRequest  # noqa: F401
from app.models.meal_plan import MealOption, MealPlan  # noqa: F401
from app.models.metric_alert import MetricAlert, MetricBaseline  # noqa: F401
from app.models.notification import Notification  # noqa: F401
from app.models.passkey import Passkey  # noqa: F401
from app.models.personal_record import PersonalRecord  # noqa: F401
from app.models.plan_session import PlanSession  # noqa: F401
from app.models.push_subscription import PushSubscription  # noqa: F401
from app.models.training_plan import TrainingPlan  # noqa: F401
from app.models.training_program import TrainingProgram  # noqa: F401
from app.models.program_review import ProgramReview  # noqa: F401
from app.models.usage_event import UsageEvent  # noqa: F401
from app.models.user import User  # noqa: F401
from app.models.user_avatar import UserAvatar  # noqa: F401
from app.models.web_auth import AuthToken, WebSession, WebSignup  # noqa: F401
from app.models.widget_key import WidgetKey  # noqa: F401
from app.models.workout import StoredWorkout  # noqa: F401
from app.models.workout_change import WorkoutChange  # noqa: F401
from app.models.workout_result import WorkoutResult  # noqa: F401
