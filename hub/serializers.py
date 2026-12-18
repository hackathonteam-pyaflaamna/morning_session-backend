from rest_framework import serializers

from .models import (
    AdvisorProfile,
    InternProfile,
    SessionDay,
    SessionSlot,
    User,
    Attendance,
    AuditEvent,
    ExtensionRequest,
    Habit,
    Holiday,
    HubSettings,
    Notification,
    PickerPick,
    PresentationEvaluation,
    PresentationRecord,
    RotationCycle,
    ScrumAllocation,
    ScrumTeam,
)


def can_view_intern(request, intern):
    if not request or not request.user.is_authenticated:
        return False

    user = request.user

    if user.role == User.Role.ADMIN or user.pk == intern.pk:
        return True

    if user.role == User.Role.ADVISOR:
        return InternProfile.objects.filter(
            user=intern,
            advisor__user=user,
        ).exists()

    return False


class CurrentUserSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source="full_name", read_only=True)
    active = serializers.BooleanField(source="is_active", read_only=True)
    advisor_id = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ("id", "name", "email", "role", "advisor_id", "active")

    def get_advisor_id(self, obj):
        profile = getattr(obj, "intern_profile", None)
        return str(profile.advisor_id) if profile and profile.advisor_id else None


class SessionSlotSerializer(serializers.ModelSerializer):
    intern_id = serializers.SerializerMethodField()
    intern_name = serializers.SerializerMethodField()
    advisor_id = serializers.SerializerMethodField()
    advisor_name = serializers.SerializerMethodField()
    assigned = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()

    class Meta:
        model = SessionSlot
        fields = (
            "id",
            "position",
            "type",
            "intern_id",
            "intern_name",
            "advisor_id",
            "advisor_name",
            "assigned",
            "status",
            "note",
        )

    def get_intern_id(self, obj):
        request = self.context.get("request")
        if obj.intern_id and can_view_intern(request, obj.intern):
            return str(obj.intern_id)
        return None

    def get_intern_name(self, obj):
        request = self.context.get("request")
        if obj.intern_id and can_view_intern(request, obj.intern):
            return obj.intern.full_name
        return None

    def get_advisor_id(self, obj):
        request = self.context.get("request")
        if not obj.intern_id or not can_view_intern(request, obj.intern):
            return None

        profile = getattr(obj.intern, "intern_profile", None)
        if profile and profile.advisor_id:
            return str(profile.advisor_id)
        return None

    def get_advisor_name(self, obj):
        request = self.context.get("request")
        if not obj.intern_id or not can_view_intern(request, obj.intern):
            return None

        profile = getattr(obj.intern, "intern_profile", None)
        if profile and profile.advisor_id:
            return profile.advisor.user.full_name
        return None

    def get_assigned(self, obj):
        return bool(obj.intern_id)

    def get_status(self, obj):
        return obj.get_status_display()


class SessionDaySerializer(serializers.ModelSerializer):
    day_type = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    slots = SessionSlotSerializer(many=True, read_only=True)

    class Meta:
        model = SessionDay
        fields = ("id", "date", "day_type", "status", "slots")

    def get_day_type(self, obj):
        return obj.get_day_type_display()

    def get_status(self, obj):
        if obj.status == SessionDay.Status.LOCKED:
            return "Locked"
        if obj.status == SessionDay.Status.COMPLETED:
            return "Completed"
        if obj.status == SessionDay.Status.LIVE:
            return "Live"

        total = obj.slots.count()
        open_slots = obj.slots.filter(intern__isnull=True).count()
        if total and open_slots == 0:
            return "Fully assigned"
        return "Planning"


class AdvisorReadSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="user_id", read_only=True)
    name = serializers.CharField(source="user.full_name", read_only=True)
    email = serializers.EmailField(source="user.email", read_only=True)
    intern_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = AdvisorProfile
        fields = ("id", "name", "email", "queue_order", "active", "intern_count")


class InternReadSerializer(serializers.ModelSerializer):
    id = serializers.UUIDField(source="user_id", read_only=True)
    name = serializers.CharField(source="user.full_name", read_only=True)
    email = serializers.EmailField(source="user.email", read_only=True)
    advisor_id = serializers.UUIDField(read_only=True, allow_null=True)
    advisor_name = serializers.SerializerMethodField()
    presented = serializers.IntegerField(read_only=True)
    extensions_used = serializers.IntegerField(read_only=True)

    class Meta:
        model = InternProfile
        fields = (
            "id",
            "name",
            "email",
            "advisor_id",
            "advisor_name",
            "rotation_order",
            "active",
            "presented",
            "extensions_used",
        )

    def get_advisor_name(self, obj):
        if obj.advisor_id:
            return obj.advisor.user.full_name
        return None

class ExtensionRequestSerializer(serializers.ModelSerializer):
    intern_id = serializers.UUIDField(read_only=True)
    intern_name = serializers.CharField(source="intern.full_name", read_only=True)
    date = serializers.DateField(source="session_day.date", read_only=True)
    session_date = serializers.DateField(write_only=True, required=False)
    status = serializers.SerializerMethodField()
    extensions_used = serializers.SerializerMethodField()

    class Meta:
        model = ExtensionRequest
        fields = (
            "id",
            "intern_id",
            "intern_name",
            "date",
            "session_date",
            "reason",
            "note",
            "status",
            "extensions_used",
            "decision_comment",
            "created_at",
            "decided_at",
        )
        read_only_fields = (
            "id",
            "intern_id",
            "intern_name",
            "date",
            "status",
            "extensions_used",
            "decision_comment",
            "created_at",
            "decided_at",
        )

    def get_status(self, obj):
        return obj.get_status_display()

    def get_extensions_used(self, obj):
        if not obj.cycle_id:
            return 0

        return ExtensionRequest.objects.filter(
            intern=obj.intern,
            cycle=obj.cycle,
            status=ExtensionRequest.Status.APPROVED,
        ).count()


class HolidaySerializer(serializers.ModelSerializer):
    class Meta:
        model = Holiday
        fields = ("id", "date", "name", "type")


class HubSettingsSerializer(serializers.ModelSerializer):
    class Meta:
        model = HubSettings
        fields = (
            "extension_limit",
            "notice_period_hours",
            "normal_slot_types",
            "random_slot_types",
            "working_days",
            "updated_at",
        )
        read_only_fields = ("updated_at",)

    def validate_working_days(self, value):
        if (
            not isinstance(value, list)
            or not value
            or any(not isinstance(day, int) or day < 0 or day > 6 for day in value)
        ):
            raise serializers.ValidationError(
                "Use a non-empty list of weekdays numbered 0 through 6."
            )
        if len(set(value)) != len(value):
            raise serializers.ValidationError("Weekdays must be unique.")
        return value

    def validate_normal_slot_types(self, value):
        return self._validate_slot_types(value)

    def validate_random_slot_types(self, value):
        return self._validate_slot_types(value)

    @staticmethod
    def _validate_slot_types(value):
        if (
            not isinstance(value, list)
            or not value
            or any(not isinstance(slot, str) or not slot.strip() for slot in value)
        ):
            raise serializers.ValidationError("Provide a non-empty list of slot names.")
        if len(set(value)) != len(value):
            raise serializers.ValidationError("Slot names must be unique.")
        return [slot.strip() for slot in value]


class RotationCycleSerializer(serializers.ModelSerializer):
    class Meta:
        model = RotationCycle
        fields = ("id", "name", "start_date", "end_date", "is_active", "created_at")
        read_only_fields = ("id", "created_at")


class NotificationSerializer(serializers.ModelSerializer):
    recipient_id = serializers.UUIDField(read_only=True)

    class Meta:
        model = Notification
        fields = (
            "id",
            "recipient_id",
            "title",
            "body",
            "read",
            "href",
            "created_at",
        )
        read_only_fields = fields


class AttendanceSerializer(serializers.ModelSerializer):
    intern_id = serializers.UUIDField(read_only=True)
    intern_name = serializers.CharField(source="intern.full_name", read_only=True)

    class Meta:
        model = Attendance
        fields = ("intern_id", "intern_name", "present")


class PickerPickSerializer(serializers.ModelSerializer):
    intern_id = serializers.UUIDField(read_only=True)
    intern_name = serializers.CharField(source="intern.full_name", read_only=True)
    slot_type = serializers.CharField(source="session_slot.type", read_only=True)

    class Meta:
        model = PickerPick
        fields = ("id", "slot_index", "slot_type", "intern_id", "intern_name", "picked_at")


class AuditEventSerializer(serializers.ModelSerializer):
    actor_id = serializers.UUIDField(read_only=True, allow_null=True)
    actor_name = serializers.SerializerMethodField()

    class Meta:
        model = AuditEvent
        fields = (
            "id",
            "actor_id",
            "actor_name",
            "action",
            "entity_type",
            "entity_id",
            "reason",
            "before",
            "after",
            "created_at",
        )

    def get_actor_name(self, obj):
        return obj.actor.full_name if obj.actor else None


class ScrumTeamMemberSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source="full_name", read_only=True)
    advisor_id = serializers.SerializerMethodField()
    active = serializers.BooleanField(source="is_active", read_only=True)

    class Meta:
        model = User
        fields = ("id", "name", "email", "advisor_id", "active")

    def get_advisor_id(self, obj):
        profile = getattr(obj, "intern_profile", None)
        return str(profile.advisor_id) if profile and profile.advisor_id else None


class ScrumTeamSerializer(serializers.ModelSerializer):
    advisor_id = serializers.UUIDField(read_only=True)
    advisor_name = serializers.SerializerMethodField()
    leader_id = serializers.UUIDField(read_only=True)
    leader_name = serializers.CharField(source="leader.full_name", read_only=True)
    members = ScrumTeamMemberSerializer(many=True, read_only=True)

    class Meta:
        model = ScrumTeam
        fields = ("id", "name", "advisor_id", "advisor_name", "leader_id", "leader_name", "members")

    def get_advisor_name(self, obj):
        if obj.advisor_id and obj.advisor.user_id:
            return obj.advisor.user.full_name
        return "Unassigned"


class ScrumAllocationSerializer(serializers.ModelSerializer):
    generated_by = serializers.SerializerMethodField()
    teams = ScrumTeamSerializer(many=True, read_only=True)
    unassigned_count = serializers.SerializerMethodField()
    unassigned_interns = serializers.SerializerMethodField()

    class Meta:
        model = ScrumAllocation
        fields = (
            "week_key",
            "week_number",
            "date_range",
            "generated_at",
            "generated_by",
            "total_students",
            "unassigned_count",
            "unassigned_interns",
            "teams",
        )

    def get_generated_by(self, obj):
        return obj.generated_by.full_name if obj.generated_by else None

    def _get_unassigned_profiles(self, obj):
        cached = getattr(obj, "_cached_unassigned_profiles", None)
        if cached is not None:
            return cached
        assigned_ids = {
            member.pk
            for team in obj.teams.all()
            for member in team.members.all()
        }
        profiles = list(
            InternProfile.objects.filter(
                active=True,
                user__is_active=True,
            )
            .exclude(user_id__in=assigned_ids)
            .select_related("user", "advisor__user")
            .order_by("advisor__queue_order", "rotation_order", "user__first_name")
        )
        obj._cached_unassigned_profiles = profiles
        return profiles

    def get_unassigned_count(self, obj):
        return len(self._get_unassigned_profiles(obj))

    def get_unassigned_interns(self, obj):
        return [
            {
                "id": str(profile.user_id),
                "name": profile.user.full_name,
                "email": profile.user.email,
                "advisor_id": str(profile.advisor_id) if profile.advisor_id else None,
                "advisor_name": (
                    profile.advisor.user.full_name if profile.advisor_id else None
                ),
            }
            for profile in self._get_unassigned_profiles(obj)
        ]


class PresentationEvaluationSerializer(serializers.ModelSerializer):
    evaluated_by = serializers.SerializerMethodField()

    class Meta:
        model = PresentationEvaluation
        fields = (
            "id",
            "stage",
            "result",
            "feedback",
            "scheduled_date",
            "evaluated_by",
            "evaluated_at",
        )

    def get_evaluated_by(self, obj):
        return obj.evaluated_by.full_name if obj.evaluated_by else None


class PresentationRecordSerializer(serializers.ModelSerializer):
    intern_id = serializers.UUIDField(read_only=True)
    intern_name = serializers.CharField(source="intern.full_name", read_only=True)
    intern_email = serializers.EmailField(source="intern.email", read_only=True)
    advisor_name = serializers.SerializerMethodField()
    history = PresentationEvaluationSerializer(many=True, read_only=True)

    class Meta:
        model = PresentationRecord
        fields = (
            "id",
            "intern_id",
            "intern_name",
            "intern_email",
            "advisor_name",
            "topic",
            "stage",
            "status",
            "scheduled_date",
            "retake_date",
            "feedback",
            "completed_at",
            "history",
            "updated_at",
        )

    def get_advisor_name(self, obj):
        profile = getattr(obj.intern, "intern_profile", None)
        if profile and profile.advisor_id:
            return profile.advisor.user.full_name
        return None


class HabitSerializer(serializers.ModelSerializer):
    intern_id = serializers.UUIDField(read_only=True)
    completed_dates = serializers.SerializerMethodField()

    class Meta:
        model = Habit
        fields = (
            "id",
            "intern_id",
            "month_key",
            "name",
            "description",
            "completed_dates",
            "created_at",
            "updated_at",
        )

    def get_completed_dates(self, obj):
        return [c.date.isoformat() for c in obj.completions.all()]