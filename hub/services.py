from datetime import timedelta

from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from .models import (
    AdvisorProfile,
    AuditEvent,
    HubSettings,
    InternProfile,
    Notification,
    RotationCycle,
    SessionDay,
    SessionSlot,
    User,
)


def get_settings():
    settings, _ = HubSettings.objects.get_or_create(pk=1)
    return settings


def get_active_cycle():
    cycle = RotationCycle.objects.filter(is_active=True).first()
    if cycle:
        return cycle

    return RotationCycle.objects.create(
        name="Cycle 01",
        start_date=timezone.localdate(),
        is_active=True,
    )


def advisor_for_user(user):
    if not user or user.role != User.Role.ADVISOR:
        return None
    return AdvisorProfile.objects.filter(user=user).first()


def user_can_manage_intern(user, intern):
    if not user.is_authenticated:
        return False
    if user.role == User.Role.ADMIN:
        return True
    if user.role == User.Role.ADVISOR:
        return InternProfile.objects.filter(
            user=intern,
            advisor__user=user,
        ).exists()
    return False


def user_can_manage_day(user, day):
    if not user.is_authenticated:
        return False
    if user.role == User.Role.ADMIN:
        return True
    if user.role != User.Role.ADVISOR:
        return False

    # Advisors can manage shared session days for their active group.
    return InternProfile.objects.filter(
        advisor__user=user,
        active=True,
    ).exists()


def session_slots_for_day(day):
    settings = get_settings()
    if day.day_type == SessionDay.DayType.RANDOM:
        slot_names = settings.random_slot_types
    else:
        slot_names = settings.normal_slot_types

    return [
        SessionSlot(day=day, position=index, type=name)
        for index, name in enumerate(slot_names, start=1)
    ]


def create_session_day(day_date, actor, day_type=SessionDay.DayType.NORMAL):
    from .models import Holiday

    if Holiday.objects.filter(date=day_date).exists():
        day_type = SessionDay.DayType.HOLIDAY

    cycle = get_active_cycle()
    day, created = SessionDay.objects.get_or_create(
        date=day_date,
        defaults={
            "day_type": day_type,
            "cycle": cycle,
            "created_by": actor,
        },
    )

    if created and day.day_type != SessionDay.DayType.HOLIDAY:
        SessionSlot.objects.bulk_create(session_slots_for_day(day))

    return day, created


def generate_sessions(
    start_date,
    end_date,
    actor,
    day_type=SessionDay.DayType.NORMAL,
    auto_fill=True,
):
    working_days = set(get_settings().working_days)
    created_days = []
    current = start_date

    while current <= end_date:
        if current.weekday() in working_days:
            day, created = create_session_day(current, actor, day_type)
            if created:
                if auto_fill and day.day_type == SessionDay.DayType.NORMAL:
                    auto_fill_session_day(day, actor)
                created_days.append(day)
        current += timedelta(days=1)

    return created_days


def cycle_opportunity_counts(cycle):
    return dict(
        SessionSlot.objects.filter(
            day__cycle=cycle,
            status__in=(
                SessionSlot.Status.ASSIGNED,
                SessionSlot.Status.ACKNOWLEDGED,
                SessionSlot.Status.PRESENTED,
            ),
        )
        .exclude(intern__isnull=True)
        .values("intern_id")
        .annotate(total=Count("id"))
        .values_list("intern_id", "total")
    )


def auto_fill_session_day(day, actor, advisor_user=None):
    """Fill open slots on a normal day by equal opportunity, advisor queue, and intern rotation."""
    if day.day_type != SessionDay.DayType.NORMAL or day.status in (
        SessionDay.Status.LOCKED,
        SessionDay.Status.COMPLETED,
    ):
        return []

    assigned_slots = []
    with transaction.atomic():
        day = SessionDay.objects.select_for_update().get(pk=day.pk)
        cycle = day.cycle or get_active_cycle()
        opportunity_counts = cycle_opportunity_counts(cycle)

        assigned_ids = set(
            day.slots.exclude(intern__isnull=True).values_list("intern_id", flat=True)
        )

        candidates = InternProfile.objects.filter(
            active=True,
            user__is_active=True,
            advisor__active=True,
        ).select_related("user", "advisor")

        if advisor_user and getattr(advisor_user, "role", None) == User.Role.ADVISOR:
            candidates = candidates.filter(advisor__user=advisor_user)

        ordered_candidates = sorted(
            (profile for profile in candidates if profile.user_id not in assigned_ids),
            key=lambda profile: (
                opportunity_counts.get(profile.user_id, 0),
                profile.advisor.queue_order,
                profile.rotation_order,
                str(profile.user_id),
            ),
        )

        open_slots = list(
            day.slots.select_for_update()
            .filter(intern__isnull=True)
            .order_by("position")
        )

        for slot, profile in zip(open_slots, ordered_candidates):
            slot.intern = profile.user
            slot.status = SessionSlot.Status.ASSIGNED
            slot.assigned_by = actor
            slot.save(update_fields=("intern", "status", "assigned_by", "updated_at"))
            assigned_slots.append(slot)

            create_notice(
                profile.user,
                "You are scheduled for a morning session",
                f"{day.date} · {slot.type}",
                "/sessions",
            )

    return assigned_slots


def cycle_presented_counts(cycle):
    return dict(
        SessionSlot.objects.filter(
            day__cycle=cycle,
            status=SessionSlot.Status.PRESENTED,
        )
        .values("intern_id")
        .annotate(total=Count("id"))
        .values_list("intern_id", "total")
    )

def record_audit(
    actor,
    action,
    entity_type,
    entity_id="",
    before=None,
    after=None,
    reason="",
    advisor_scope=None,
):
    if advisor_scope is None and actor and actor.role == User.Role.ADVISOR:
        advisor_scope = advisor_for_user(actor)

    if advisor_scope is None and entity_id:
        if entity_type == "session_slot":
            profile = InternProfile.objects.filter(
                user__session_slots__pk=entity_id
            ).select_related("advisor").first()
            advisor_scope = profile.advisor if profile else None

        elif entity_type == "intern":
            profile = InternProfile.objects.filter(
                user_id=entity_id
            ).select_related("advisor").first()
            advisor_scope = profile.advisor if profile else None

        elif entity_type == "extension_request":
            from .models import ExtensionRequest

            extension = ExtensionRequest.objects.filter(
                pk=entity_id
            ).select_related("intern").first()
            profile = (
                InternProfile.objects.filter(user=extension.intern)
                .select_related("advisor")
                .first()
                if extension else None
            )
            advisor_scope = profile.advisor if profile else None

        elif entity_type == "picker_pick":
            from .models import PickerPick

            pick = PickerPick.objects.filter(
                pk=entity_id
            ).select_related("intern").first()
            profile = (
                InternProfile.objects.filter(user=pick.intern)
                .select_related("advisor")
                .first()
                if pick else None
            )
            advisor_scope = profile.advisor if profile else None

        elif entity_type == "advisor":
            advisor_scope = AdvisorProfile.objects.filter(
                user_id=entity_id
            ).first()

        elif entity_type == "presentation_record":
            from .models import PresentationRecord

            record = PresentationRecord.objects.filter(
                pk=entity_id
            ).select_related("intern").first()
            profile = (
                InternProfile.objects.filter(user=record.intern)
                .select_related("advisor")
                .first()
                if record else None
            )
            advisor_scope = profile.advisor if profile else None

    return AuditEvent.objects.create(
        actor=actor if getattr(actor, "is_authenticated", False) else None,
        advisor_scope=advisor_scope,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id or ""),
        reason=reason or "",
        before=before or {},
        after=after or {},
    )


def create_notice(recipient, title, body, href=""):
    if not recipient:
        return None

    return Notification.objects.create(
        recipient=recipient,
        title=title,
        body=body,
        href=href,
    )