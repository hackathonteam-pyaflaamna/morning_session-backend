import uuid
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models
from django.core.validators import MinValueValidator
from django.db.models import Q
from django.utils import timezone


class UserManager(BaseUserManager):
    use_in_migrations = True

    def _create_user(self, email, password, **extra_fields):
        if not email:
            raise ValueError("An email address is required.")

        email = self.normalize_email(email).lower()
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra_fields)

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("role", User.Role.ADMIN)

        if extra_fields.get("is_staff") is not True:
            raise ValueError("A superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("A superuser must have is_superuser=True.")

        return self._create_user(email, password, **extra_fields)


class User(AbstractUser):
    class Role(models.TextChoices):
        ADMIN = "ADMIN", "Admin"
        ADVISOR = "ADVISOR", "Advisor"
        INTERN = "INTERN", "Student / Intern"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    username = None
    email = models.EmailField(unique=True)
    role = models.CharField(
        max_length=12,
        choices=Role.choices,
        default=Role.INTERN,
    )

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    objects = UserManager()

    @property
    def full_name(self):
        name = " ".join(part for part in (self.first_name, self.last_name) if part)
        return name or self.email

    def __str__(self):
        return self.full_name

class AdvisorProfile(models.Model):
    user = models.OneToOneField(
        User,
        primary_key=True,
        related_name="advisor_profile",
        on_delete=models.CASCADE,
    )
    queue_order = models.PositiveIntegerField(
        default=1,
        validators=[MinValueValidator(1)],
        unique=True,
    )
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Advisor: {self.user.full_name}"


class InternProfile(models.Model):
    user = models.OneToOneField(
        User,
        primary_key=True,
        related_name="intern_profile",
        on_delete=models.CASCADE,
    )
    advisor = models.ForeignKey(
        AdvisorProfile,
        related_name="interns",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    rotation_order = models.PositiveIntegerField(
        default=1,
        validators=[MinValueValidator(1)],
    )
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("rotation_order", "user__last_name", "user__first_name")

    def __str__(self):
        return f"Student: {self.user.full_name}"


class RotationCycle(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    name = models.CharField(max_length=100)
    start_date = models.DateField(default=timezone.localdate)
    end_date = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-start_date", "-created_at")
        constraints = [
            models.UniqueConstraint(
                fields=("is_active",),
                condition=Q(is_active=True),
                name="one_active_rotation_cycle",
            )
        ]

    def __str__(self):
        return self.name

class SessionDay(models.Model):
    class DayType(models.TextChoices):
        NORMAL = "normal", "Normal day"
        RANDOM = "random", "Random pick day"
        HOLIDAY = "holiday", "Holiday"

    class Status(models.TextChoices):
        PLANNING = "planning", "Planning"
        LIVE = "live", "Live"
        LOCKED = "locked", "Locked"
        COMPLETED = "completed", "Completed"

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    date = models.DateField(unique=True)
    day_type = models.CharField(
        max_length=12,
        choices=DayType.choices,
        default=DayType.NORMAL,
    )
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.PLANNING,
    )
    cycle = models.ForeignKey(
        RotationCycle,
        related_name="session_days",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    created_by = models.ForeignKey(
        User,
        related_name="created_session_days",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    locked_by = models.ForeignKey(
        User,
        related_name="locked_session_days",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("date",)

    def __str__(self):
        return f"{self.date} ({self.get_day_type_display()})"


class SessionSlot(models.Model):
    class Status(models.TextChoices):
        OPEN = "open", "Unassigned"
        ASSIGNED = "assigned", "Assigned"
        ACKNOWLEDGED = "acknowledged", "Acknowledged"
        PRESENTED = "presented", "Presented"
        MISSED = "missed", "Missed"
        POSTPONED = "postponed", "Postponed"

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    day = models.ForeignKey(
        SessionDay,
        related_name="slots",
        on_delete=models.CASCADE,
    )
    position = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1)],
    )
    type = models.CharField(max_length=80)
    intern = models.ForeignKey(
        User,
        related_name="session_slots",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.OPEN,
    )
    assigned_by = models.ForeignKey(
        User,
        related_name="assignments_made",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    completed_by = models.ForeignKey(
        User,
        related_name="slot_completions",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    note = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("position",)
        constraints = [
            models.UniqueConstraint(
                fields=("day", "position"),
                name="unique_slot_position_per_day",
            ),
            models.UniqueConstraint(
                fields=("day", "intern"),
                condition=Q(intern__isnull=False),
                name="unique_intern_per_session_day",
            ),
        ]

    def __str__(self):
        return f"{self.day.date}: {self.type}"



NORMAL_SLOT_TYPES = [
    "Host",
    "International News",
    "National News",
    "Tech News",
    "Quote 1",
    "Quote 2",
    "Topic Presentation",
    "Word of the Day",
    "Self Intro",
]

RANDOM_SLOT_TYPES = [
    "Host",
    "Quote 1",
    "Quote 2",
    "Quote 3",
    "Quote 4",
    "Quote 5",
]


class Holiday(models.Model):
    class Kind(models.TextChoices):
        NATIONAL = "national", "National"
        FESTIVAL = "festival", "Festival"
        COMPANY = "company", "Company"

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    date = models.DateField(unique=True)
    name = models.CharField(max_length=120)
    type = models.CharField(
        max_length=12,
        choices=Kind.choices,
        default=Kind.COMPANY,
    )
    created_by = models.ForeignKey(
        User,
        related_name="created_holidays",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("date",)

    def __str__(self):
        return f"{self.date}: {self.name}"


class HubSettings(models.Model):
    """One set of session rules for the entire organization."""

    id = models.PositiveSmallIntegerField(
        primary_key=True,
        default=1,
        editable=False,
    )
    extension_limit = models.PositiveSmallIntegerField(default=2)
    notice_period_hours = models.PositiveSmallIntegerField(default=24)
    normal_slot_types = models.JSONField(default=list)
    random_slot_types = models.JSONField(default=list)
    working_days = models.JSONField(default=list)
    updated_by = models.ForeignKey(
        User,
        related_name="settings_updates",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        if not self.normal_slot_types:
            self.normal_slot_types = NORMAL_SLOT_TYPES.copy()
        if not self.random_slot_types:
            self.random_slot_types = RANDOM_SLOT_TYPES.copy()
        if not self.working_days:
            self.working_days = [0, 1, 2, 3, 4]

        self.pk = 1
        super().save(*args, **kwargs)

class Attendance(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    day = models.ForeignKey(
        SessionDay,
        related_name="attendance",
        on_delete=models.CASCADE,
    )
    intern = models.ForeignKey(
        User,
        related_name="attendance_records",
        on_delete=models.CASCADE,
    )
    present = models.BooleanField(default=False)
    marked_by = models.ForeignKey(
        User,
        related_name="attendance_marked",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("intern__last_name", "intern__first_name")
        constraints = [
            models.UniqueConstraint(
                fields=("day", "intern"),
                name="unique_attendance_per_intern_day",
            )
        ]


class PickerRun(models.Model):
    # One shared picker state per random-pick session day.
    day = models.OneToOneField(
        SessionDay,
        primary_key=True,
        related_name="picker_run",
        on_delete=models.CASCADE,
    )
    current_index = models.PositiveSmallIntegerField(default=0)
    pending_spin_id = models.UUIDField(null=True, blank=True)
    pending_winner = models.ForeignKey(
        User,
        related_name="pending_picker_wins",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    pending_slot_index = models.PositiveSmallIntegerField(null=True, blank=True)
    pending_expires_at = models.DateTimeField(null=True, blank=True)
    run_by = models.ForeignKey(
        User,
        related_name="picker_runs",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    updated_at = models.DateTimeField(auto_now=True)


class PickerPick(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    day = models.ForeignKey(
        SessionDay,
        related_name="picker_picks",
        on_delete=models.CASCADE,
    )
    session_slot = models.OneToOneField(
        SessionSlot,
        related_name="picker_pick",
        on_delete=models.CASCADE,
    )
    slot_index = models.PositiveSmallIntegerField()
    intern = models.ForeignKey(
        User,
        related_name="picker_picks",
        on_delete=models.PROTECT,
    )
    picked_by = models.ForeignKey(
        User,
        related_name="picks_confirmed",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    picked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("slot_index",)
        constraints = [
            models.UniqueConstraint(
                fields=("day", "slot_index"),
                name="unique_picker_slot_per_day",
            ),
            models.UniqueConstraint(
                fields=("day", "intern"),
                name="unique_picker_intern_per_day",
            ),
        ]

class ExtensionRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    intern = models.ForeignKey(
        User, related_name="extension_requests", on_delete=models.PROTECT
    )
    session_day = models.ForeignKey(
        SessionDay, related_name="extension_requests", on_delete=models.PROTECT
    )
    cycle = models.ForeignKey(
        RotationCycle,
        related_name="extension_requests",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    reason = models.CharField(max_length=160)
    note = models.TextField(blank=True)
    status = models.CharField(
        max_length=12,
        choices=Status.choices,
        default=Status.PENDING,
    )
    decision_comment = models.TextField(blank=True)
    decided_by = models.ForeignKey(
        User,
        related_name="extension_decisions",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at",)



class ScrumAllocation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    week_key = models.CharField(max_length=12, unique=True)
    week_number = models.PositiveSmallIntegerField()
    date_range = models.CharField(max_length=80)
    total_students = models.PositiveSmallIntegerField(default=0)
    generated_by = models.ForeignKey(
        User,
        related_name="scrum_allocations_generated",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    generated_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-week_key",)

    def __str__(self):
        return f"{self.week_key} ({self.total_students} students)"


class ScrumTeam(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    allocation = models.ForeignKey(
        ScrumAllocation,
        related_name="teams",
        on_delete=models.CASCADE,
    )
    position = models.PositiveSmallIntegerField(default=1)
    name = models.CharField(max_length=40)
    leader = models.ForeignKey(
        User,
        related_name="led_scrum_teams",
        on_delete=models.PROTECT,
    )
    members = models.ManyToManyField(
        User,
        related_name="scrum_teams",
    )

    class Meta:
        ordering = ("position", "name")

    def __str__(self):
        return f"{self.allocation.week_key} - {self.name}"


class PresentationRecord(models.Model):
    class Stage(models.TextChoices):
        INTERNAL = "Internal Presentation", "Internal Presentation"
        MOCK = "Mock Presentation", "Mock Presentation"
        TECHSPARK = "TechSpark", "TechSpark"

    class Status(models.TextChoices):
        NOT_STARTED = "Not Started", "Not Started"
        SCHEDULED = "Scheduled", "Scheduled"
        SELECTED_FOR_MOCK = "Selected for Mock", "Selected for Mock"
        NEEDS_IMPROVEMENT = "Needs Improvement", "Needs Improvement"
        RETAKE_SCHEDULED = "Retake Scheduled", "Retake Scheduled"
        READY_FOR_TECHSPARK = "Ready for TechSpark", "Ready for TechSpark"
        COMPLETED = "Completed", "Completed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    intern = models.OneToOneField(
        User,
        related_name="presentation_record",
        on_delete=models.CASCADE,
    )
    topic = models.CharField(
        max_length=160,
        default="Technical Presentation",
        blank=True,
    )
    stage = models.CharField(
        max_length=32,
        choices=Stage.choices,
        default=Stage.INTERNAL,
    )
    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.NOT_STARTED,
    )
    scheduled_date = models.DateField(null=True, blank=True)
    retake_date = models.DateField(null=True, blank=True)
    feedback = models.TextField(blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        User,
        related_name="presentations_created",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-updated_at",)

    def __str__(self):
        return f"{self.intern.full_name} ({self.stage}: {self.status})"


class PresentationEvaluation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    presentation = models.ForeignKey(
        PresentationRecord,
        related_name="history",
        on_delete=models.CASCADE,
    )
    stage = models.CharField(max_length=32, choices=PresentationRecord.Stage.choices)
    result = models.CharField(max_length=32, choices=PresentationRecord.Status.choices)
    feedback = models.TextField(blank=True)
    scheduled_date = models.DateField(null=True, blank=True)
    evaluated_by = models.ForeignKey(
        User,
        related_name="presentation_evaluations",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    evaluated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("evaluated_at",)


class Habit(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    intern = models.ForeignKey(
        User,
        related_name="habits",
        on_delete=models.CASCADE,
    )
    month_key = models.CharField(max_length=7)
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=140, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("created_at",)

    def __str__(self):
        return f"{self.intern.full_name} ({self.month_key}): {self.name}"


class HabitCompletion(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    habit = models.ForeignKey(
        Habit,
        related_name="completions",
        on_delete=models.CASCADE,
    )
    date = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("date",)
        constraints = [
            models.UniqueConstraint(
                fields=("habit", "date"),
                name="unique_habit_completion_per_day",
            )
        ]
        constraints = [
            models.UniqueConstraint(
                fields=("intern", "session_day"),
                condition=Q(status="pending"),
                name="one_pending_extension_per_day",
            )
        ]


class Notification(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    recipient = models.ForeignKey(
        User, related_name="notifications", on_delete=models.CASCADE
    )
    title = models.CharField(max_length=160)
    body = models.TextField()
    href = models.CharField(max_length=240, blank=True)
    read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at",)

class ScrumAllocation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    week_key = models.CharField(max_length=12, unique=True)
    week_number = models.PositiveSmallIntegerField()
    date_range = models.CharField(max_length=80)
    total_students = models.PositiveSmallIntegerField(default=0)
    generated_by = models.ForeignKey(
        User,
        related_name="scrum_allocations_generated",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    generated_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-week_key",)

    def __str__(self):
        return f"{self.week_key} ({self.total_students} students)"


class ScrumTeam(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    allocation = models.ForeignKey(
        ScrumAllocation,
        related_name="teams",
        on_delete=models.CASCADE,
    )
    position = models.PositiveSmallIntegerField(default=1)
    name = models.CharField(max_length=40)
    leader = models.ForeignKey(
        User,
        related_name="led_scrum_teams",
        on_delete=models.PROTECT,
    )
    members = models.ManyToManyField(
        User,
        related_name="scrum_teams",
    )

    class Meta:
        ordering = ("position", "name")

    def __str__(self):
        return f"{self.allocation.week_key} - {self.name}"


class PresentationRecord(models.Model):
    class Stage(models.TextChoices):
        INTERNAL = "Internal Presentation", "Internal Presentation"
        MOCK = "Mock Presentation", "Mock Presentation"
        TECHSPARK = "TechSpark", "TechSpark"

    class Status(models.TextChoices):
        NOT_STARTED = "Not Started", "Not Started"
        SCHEDULED = "Scheduled", "Scheduled"
        SELECTED_FOR_MOCK = "Selected for Mock", "Selected for Mock"
        NEEDS_IMPROVEMENT = "Needs Improvement", "Needs Improvement"
        RETAKE_SCHEDULED = "Retake Scheduled", "Retake Scheduled"
        READY_FOR_TECHSPARK = "Ready for TechSpark", "Ready for TechSpark"
        COMPLETED = "Completed", "Completed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    intern = models.OneToOneField(
        User,
        related_name="presentation_record",
        on_delete=models.CASCADE,
    )
    topic = models.CharField(
        max_length=160,
        default="Technical Presentation",
        blank=True,
    )
    stage = models.CharField(
        max_length=32,
        choices=Stage.choices,
        default=Stage.INTERNAL,
    )
    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.NOT_STARTED,
    )
    scheduled_date = models.DateField(null=True, blank=True)
    retake_date = models.DateField(null=True, blank=True)
    feedback = models.TextField(blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        User,
        related_name="presentations_created",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-updated_at",)

    def __str__(self):
        return f"{self.intern.full_name} ({self.stage}: {self.status})"


class PresentationEvaluation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    presentation = models.ForeignKey(
        PresentationRecord,
        related_name="history",
        on_delete=models.CASCADE,
    )
    stage = models.CharField(max_length=32, choices=PresentationRecord.Stage.choices)
    result = models.CharField(max_length=32, choices=PresentationRecord.Status.choices)
    feedback = models.TextField(blank=True)
    scheduled_date = models.DateField(null=True, blank=True)
    evaluated_by = models.ForeignKey(
        User,
        related_name="presentation_evaluations",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    evaluated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("evaluated_at",)


class Habit(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    intern = models.ForeignKey(
        User,
        related_name="habits",
        on_delete=models.CASCADE,
    )
    month_key = models.CharField(max_length=7)
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=140, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("created_at",)

    def __str__(self):
        return f"{self.intern.full_name} ({self.month_key}): {self.name}"


class HabitCompletion(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    habit = models.ForeignKey(
        Habit,
        related_name="completions",
        on_delete=models.CASCADE,
    )
    date = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("date",)
        constraints = [
            models.UniqueConstraint(
                fields=("habit", "date"),
                name="unique_habit_completion_per_day",
            )
        ]


class AuditEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    actor = models.ForeignKey(
        User,
        related_name="audit_events",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    advisor_scope = models.ForeignKey(
        AdvisorProfile,
        related_name="audit_events",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    action = models.CharField(max_length=80)
    entity_type = models.CharField(max_length=80)
    entity_id = models.CharField(max_length=80, blank=True)
    reason = models.TextField(blank=True)
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at",)


class ScrumAllocation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    week_key = models.CharField(max_length=12, unique=True)
    week_number = models.PositiveSmallIntegerField()
    date_range = models.CharField(max_length=80)
    total_students = models.PositiveSmallIntegerField(default=0)
    generated_by = models.ForeignKey(
        User,
        related_name="scrum_allocations_generated",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    generated_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-week_key",)

    def __str__(self):
        return f"{self.week_key} ({self.total_students} students)"


class ScrumTeam(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    allocation = models.ForeignKey(
        ScrumAllocation,
        related_name="teams",
        on_delete=models.CASCADE,
    )
    position = models.PositiveSmallIntegerField(default=1)
    name = models.CharField(max_length=40)
    leader = models.ForeignKey(
        User,
        related_name="led_scrum_teams",
        on_delete=models.PROTECT,
    )
    members = models.ManyToManyField(
        User,
        related_name="scrum_teams",
    )

    class Meta:
        ordering = ("position", "name")

    def __str__(self):
        return f"{self.allocation.week_key} - {self.name}"


class PresentationRecord(models.Model):
    class Stage(models.TextChoices):
        INTERNAL = "Internal Presentation", "Internal Presentation"
        MOCK = "Mock Presentation", "Mock Presentation"
        TECHSPARK = "TechSpark", "TechSpark"

    class Status(models.TextChoices):
        NOT_STARTED = "Not Started", "Not Started"
        SCHEDULED = "Scheduled", "Scheduled"
        SELECTED_FOR_MOCK = "Selected for Mock", "Selected for Mock"
        NEEDS_IMPROVEMENT = "Needs Improvement", "Needs Improvement"
        RETAKE_SCHEDULED = "Retake Scheduled", "Retake Scheduled"
        READY_FOR_TECHSPARK = "Ready for TechSpark", "Ready for TechSpark"
        COMPLETED = "Completed", "Completed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    intern = models.OneToOneField(
        User,
        related_name="presentation_record",
        on_delete=models.CASCADE,
    )
    topic = models.CharField(
        max_length=160,
        default="Technical Presentation",
        blank=True,
    )
    stage = models.CharField(
        max_length=32,
        choices=Stage.choices,
        default=Stage.INTERNAL,
    )
    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.NOT_STARTED,
    )
    scheduled_date = models.DateField(null=True, blank=True)
    retake_date = models.DateField(null=True, blank=True)
    feedback = models.TextField(blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        User,
        related_name="presentations_created",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-updated_at",)

    def __str__(self):
        return f"{self.intern.full_name} ({self.stage}: {self.status})"


class PresentationEvaluation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    presentation = models.ForeignKey(
        PresentationRecord,
        related_name="history",
        on_delete=models.CASCADE,
    )
    stage = models.CharField(max_length=32, choices=PresentationRecord.Stage.choices)
    result = models.CharField(max_length=32, choices=PresentationRecord.Status.choices)
    feedback = models.TextField(blank=True)
    scheduled_date = models.DateField(null=True, blank=True)
    evaluated_by = models.ForeignKey(
        User,
        related_name="presentation_evaluations",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    evaluated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ("evaluated_at",)


class Habit(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    intern = models.ForeignKey(
        User,
        related_name="habits",
        on_delete=models.CASCADE,
    )
    month_key = models.CharField(max_length=7)
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=140, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("created_at",)

    def __str__(self):
        return f"{self.intern.full_name} ({self.month_key}): {self.name}"


class HabitCompletion(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    habit = models.ForeignKey(
        Habit,
        related_name="completions",
        on_delete=models.CASCADE,
    )
    date = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("date",)
        constraints = [
            models.UniqueConstraint(
                fields=("habit", "date"),
                name="unique_habit_completion_per_day",
            )
        ]