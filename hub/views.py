import math
import random
import re
import uuid
from datetime import date, datetime, time, timedelta

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q
from django.db.models.deletion import ProtectedError
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date

from rest_framework import status, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import (
    AdvisorProfile,
    Attendance,
    AuditEvent,
    ExtensionRequest,
    Habit,
    HabitCompletion,
    Holiday,
    HubSettings,
    InternProfile,
    Notification,
    PickerPick,
    PickerRun,
    PresentationEvaluation,
    PresentationRecord,
    RotationCycle,
    ScrumAllocation,
    ScrumTeam,
    SessionDay,
    SessionSlot,
    User,
)
from .permissions import IsAdmin, IsAdvisorOrAdmin
from .serializers import (
    AdvisorReadSerializer,
    AuditEventSerializer,
    CurrentUserSerializer,
    ExtensionRequestSerializer,
    HabitSerializer,
    HolidaySerializer,
    HubSettingsSerializer,
    InternReadSerializer,
    NotificationSerializer,
    PickerPickSerializer,
    PresentationRecordSerializer,
    RotationCycleSerializer,
    ScrumAllocationSerializer,
    SessionDaySerializer,
    SessionSlotSerializer,
)
from .services import (
    auto_fill_session_day,
    create_notice,
    create_session_day,
    cycle_presented_counts,
    generate_sessions,
    get_active_cycle,
    get_settings,
    record_audit,
    session_slots_for_day,
    user_can_manage_day,
    user_can_manage_intern,
)

def parse_day_type(value):
    value = str(value or "normal").strip().lower()

    if value in ("normal", "normal day"):
        return SessionDay.DayType.NORMAL
    if value in ("random", "random pick day"):
        return SessionDay.DayType.RANDOM
    if value in ("holiday", "holidays"):
        return SessionDay.DayType.HOLIDAY

    raise ValidationError({"day_type": "Use normal, random, or holiday."})


def parse_uuid(value, field="id"):
    """Parse a UUID value or raise a DRF ValidationError."""
    if isinstance(value, uuid.UUID):
        return value
    if value is None or value == "":
        raise ValidationError({field: "Provide a valid UUID."})
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise ValidationError({field: "Provide a valid UUID."})


def parse_positive_int(value, field):
    """Parse a positive integer (>= 1) or raise a DRF ValidationError."""
    if isinstance(value, bool):
        raise ValidationError({field: "Provide a positive integer."})
    try:
        parsed = int(value)
    except (ValueError, TypeError):
        raise ValidationError({field: "Provide a positive integer."})
    if parsed < 1:
        raise ValidationError({field: "Value must be at least 1."})
    return parsed


def parse_bool(value, field):
    """Validate a boolean value or raise a DRF ValidationError."""
    if not isinstance(value, bool):
        raise ValidationError({field: "Provide true or false."})
    return value


class StandardPagePagination(PageNumberPagination):
    """Paginate list endpoints unless callers explicitly pass all=true."""

    page_size = 10
    page_size_query_param = "page_size"
    max_page_size = 100

    def paginate_queryset(self, queryset, request, view=None):
        all_flag = str(request.query_params.get("all", "")).strip().lower()
        if all_flag in ("1", "true", "yes"):
            return None
        return super().paginate_queryset(queryset, request, view=view)


class CurrentUserView(APIView):
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        return Response(CurrentUserSerializer(request.user).data)


class SessionDayViewSet(viewsets.ModelViewSet):
    serializer_class = SessionDaySerializer
    permission_classes = (IsAuthenticated,)
    pagination_class = StandardPagePagination
    http_method_names = ("get", "post", "delete", "head", "options")

    def get_permissions(self):
        if self.action in ("create", "destroy"):
            return [IsAdvisorOrAdmin()]
        return super().get_permissions()

    def get_queryset(self):
        queryset = SessionDay.objects.prefetch_related(
            "slots__intern__intern_profile__advisor__user"
        )

        for parameter, lookup in (
            ("from", "date__gte"),
            ("to", "date__lte"),
        ):
            value = self.request.query_params.get(parameter)
            if value:
                parsed = parse_date(value)
                if not parsed:
                    raise ValidationError({parameter: "Use YYYY-MM-DD."})
                queryset = queryset.filter(**{lookup: parsed})

        day_type = self.request.query_params.get("day_type")
        if day_type:
            queryset = queryset.filter(day_type=parse_day_type(day_type))

        return queryset.order_by("date", "id")

    def create(self, request, *args, **kwargs):
        day_date = parse_date(str(request.data.get("date", "")))
        if not day_date:
            raise ValidationError({"date": "Use YYYY-MM-DD."})

        day_type = parse_day_type(request.data.get("day_type"))
        day, created = create_session_day(day_date, request.user, day_type)

        if not created:
            raise ValidationError({"date": "A session already exists on this date."})

        if parse_bool(request.data.get("auto_fill", False), "auto_fill") if "auto_fill" in request.data else False:
            auto_fill_session_day(day, request.user)
            day.refresh_from_db()

        data = self.get_serializer(day).data
        return Response(data, status=status.HTTP_201_CREATED)

    def destroy(self, request, *args, **kwargs):
        day = self.get_object()
        ensure_manager(request.user, day)
        if day.status in (SessionDay.Status.LOCKED, SessionDay.Status.COMPLETED):
            raise ValidationError("Locked or completed session days cannot be removed.")
        if day.day_type == SessionDay.DayType.HOLIDAY:
            raise ValidationError("Remove the holiday in Administration to delete this day.")

        with transaction.atomic():
            day = SessionDay.objects.select_for_update().get(pk=day.pk)
            if day.status in (SessionDay.Status.LOCKED, SessionDay.Status.COMPLETED):
                raise ValidationError("Locked or completed session days cannot be removed.")
            old_date = day.date
            day_id = day.pk
            cleared_count = day.slots.exclude(intern__isnull=True).count()
            assigned_interns = list(
                User.objects.filter(session_slots__day=day).distinct()
            )

            Attendance.objects.filter(day=day).update(day=None)
            PickerPick.objects.filter(day=day).delete()
            ExtensionRequest.objects.filter(session_day=day).delete()
            day.delete()

        for intern_user in assigned_interns:
            create_notice(
                intern_user,
                "Morning session removed",
                f"Scheduled session on {old_date} was cancelled",
                "/sessions",
            )

        record_audit(
            request.user,
            "session.deleted",
            "session_day",
            day_id,
            before={"date": old_date.isoformat(), "assigned_slots": cleared_count},
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class GenerateSessionsView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def post(self, request):
        start = parse_date(str(request.data.get("from", "")))
        end = parse_date(str(request.data.get("to", "")))

        if not start or not end:
            raise ValidationError(
                {"date_range": "Provide valid from and to dates in YYYY-MM-DD format."}
            )
        if end < start:
            raise ValidationError({"to": "End date must be on or after start date."})
        if (end - start).days > 366:
            raise ValidationError({"to": "Date ranges cannot exceed 366 days."})

        day_type = parse_day_type(request.data.get("day_type"))
        raw_auto_fill = request.data.get("auto_fill", True)
        auto_fill = parse_bool(raw_auto_fill, "auto_fill")
        created_days = generate_sessions(
            start,
            end,
            request.user,
            day_type,
            auto_fill=auto_fill,
        )

        return Response(
            {
                "created_count": len(created_days),
                "sessions": SessionDaySerializer(
                    created_days,
                    many=True,
                    context={"request": request},
                ).data,
            },
            status=status.HTTP_201_CREATED,
        )

def get_day_and_slot(session_id, slot_id):
    day = get_object_or_404(SessionDay, pk=session_id)
    slot = get_object_or_404(SessionSlot, day=day, pk=slot_id)
    return day, slot


def ensure_manager(user, day):
    if not user_can_manage_day(user, day):
        raise PermissionDenied("You cannot manage this session day.")


def ensure_day_editable(day, slot=None):
    if day.status == SessionDay.Status.LOCKED:
        raise ValidationError("This session day is locked.")
    if day.status == SessionDay.Status.COMPLETED and not (
        slot and slot.status == SessionSlot.Status.POSTPONED
    ):
        raise ValidationError("This session day is locked or completed.")
    if day.day_type == SessionDay.DayType.HOLIDAY:
        raise ValidationError("A holiday cannot have session assignments.")


class AssignSlotView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def post(self, request, session_id, slot_id):
        day, slot = get_day_and_slot(session_id, slot_id)
        ensure_manager(request.user, day)
        ensure_day_editable(day, slot)

        # The frontend sends intern_id: null to unassign a slot.
        if "intern_id" in request.data and request.data["intern_id"] is None:
            old_intern = slot.intern
            if old_intern and not user_can_manage_intern(request.user, old_intern):
                raise PermissionDenied(
                    'You can only unassign slots for students in your group.'
                )
            old_profile = (
                InternProfile.objects.filter(user=old_intern)
                .select_related("advisor")
                .first()
                if old_intern else None
            )

            slot.intern = None
            slot.status = SessionSlot.Status.OPEN
            slot.assigned_by = request.user
            slot.save(update_fields=("intern", "status", "assigned_by", "updated_at"))

            record_audit(
                request.user,
                "slot.unassigned",
                "session_slot",
                slot.pk,
                after={"intern_id": None, "status": slot.status},
                reason=request.data.get("reason", ""),
                advisor_scope=old_profile.advisor if old_profile else None,
            )
            if old_intern:
                create_notice(
                    old_intern,
                    "Your morning session assignment changed",
                    f"{day.date} · {slot.type} · Your slot was unassigned.",
                    "/sessions",
                )

            return Response(
                SessionSlotSerializer(slot, context={"request": request}).data
            )

        intern_id = request.data.get("intern_id")
        if not intern_id:
            raise ValidationError({"intern_id": "Choose an intern to assign."})

        intern = get_object_or_404(
            User,
            pk=parse_uuid(intern_id, "intern_id"),
            role=User.Role.INTERN,
            is_active=True,
        )
        profile = InternProfile.objects.filter(
            user=intern
        ).select_related("advisor").first()

        if not profile or not profile.active:
            raise ValidationError({"intern_id": "Choose an active intern."})
        if request.user.role == User.Role.ADVISOR and profile.advisor_id != request.user.pk:
            raise PermissionDenied("Advisors can only assign interns in their own group.")
        if slot.intern_id and not user_can_manage_intern(request.user, slot.intern):
            raise PermissionDenied("You cannot change this intern's assignment.")

        old_intern = slot.intern
        was_completed_day = day.status == SessionDay.Status.COMPLETED
        try:
            with transaction.atomic():
                slot = SessionSlot.objects.select_for_update().get(pk=slot.pk)
                slot.intern = intern
                slot.status = SessionSlot.Status.ASSIGNED
                slot.assigned_by = request.user
                slot.save(update_fields=("intern", "status", "assigned_by", "updated_at"))
                if was_completed_day:
                    day.status = SessionDay.Status.PLANNING
                    day.save(update_fields=("status", "updated_at"))
        except IntegrityError:
            raise ValidationError(
                {"intern_id": "This intern already has a slot on that day."}
            )

        if old_intern and old_intern.pk != intern.pk:
            create_notice(
                old_intern,
                "Your morning session assignment changed",
                f"{day.date} · {slot.type} · Your slot was reassigned.",
                "/sessions",
            )

        create_notice(
            intern,
            "You are scheduled for a morning session",
            f"{day.date} · {slot.type}",
            "/sessions",
        )
        record_audit(
            request.user,
            "slot.assigned",
            "session_slot",
            slot.pk,
            after={"intern_id": str(intern.pk), "status": slot.status},
            reason=request.data.get("reason", ""),
            advisor_scope=profile.advisor,
        )

        return Response(SessionSlotSerializer(
            slot,
            context={"request": request},
        ).data)

class AcknowledgeSlotView(APIView):
    permission_classes = (IsAuthenticated,)

    def post(self, request, session_id, slot_id):
        day, slot = get_day_and_slot(session_id, slot_id)

        if (
            request.user.role != User.Role.INTERN
            or slot.intern_id != request.user.pk
        ):
            raise PermissionDenied(
                "Only the assigned student can acknowledge this slot."
            )

        if slot.status != SessionSlot.Status.ASSIGNED:
            raise ValidationError("Only an assigned slot can be acknowledged.")

        slot.status = SessionSlot.Status.ACKNOWLEDGED
        slot.save(update_fields=("status", "updated_at"))

        record_audit(
            request.user,
            "slot.acknowledged",
            "session_slot",
            slot.pk,
            before={"status": "assigned"},
            after={"status": "acknowledged"},
        )

        return Response(
            SessionSlotSerializer(slot, context={"request": request}).data
        )


class CompleteSlotView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def post(self, request, session_id, slot_id):
        day, slot = get_day_and_slot(session_id, slot_id)
        ensure_manager(request.user, day)
        ensure_day_editable(day)

        if not slot.intern_id:
            raise ValidationError("Assign a student before completing the slot.")

        if not user_can_manage_intern(request.user, slot.intern):
            raise PermissionDenied(
                "You can only complete slots for students in your group."
            )

        new_status = str(request.data.get("status", "")).strip().lower()
        allowed_statuses = {
            "presented": SessionSlot.Status.PRESENTED,
            "missed": SessionSlot.Status.MISSED,
            "postponed": SessionSlot.Status.POSTPONED,
        }

        if new_status not in allowed_statuses:
            raise ValidationError({
                "status": "Use presented, missed, or postponed."
            })

        old_status = slot.status
        slot.status = allowed_statuses[new_status]
        slot.completed_by = request.user
        if "note" in request.data:
            slot.note = "" if request.data["note"] is None else str(request.data["note"])
        slot.save(update_fields=("status", "completed_by", "note", "updated_at"))

        finished_statuses = (
            SessionSlot.Status.PRESENTED,
            SessionSlot.Status.MISSED,
            SessionSlot.Status.POSTPONED,
        )
        if not day.slots.exclude(status__in=finished_statuses).exists():
            day.status = SessionDay.Status.COMPLETED
            day.save(update_fields=("status", "updated_at"))

        record_audit(
            request.user,
            "slot.completed",
            "session_slot",
            slot.pk,
            before={"status": old_status},
            after={"status": slot.status},
            reason=request.data.get("reason", ""),
        )

        return Response(
            SessionSlotSerializer(slot, context={"request": request}).data
        )

class AutoFillSessionView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def post(self, request, session_id):
        day = get_object_or_404(SessionDay, pk=session_id)
        ensure_manager(request.user, day)
        ensure_day_editable(day)

        if day.day_type == SessionDay.DayType.RANDOM:
            raise ValidationError(
                "Use the picker to fill a random-pick session."
            )

        with transaction.atomic():
            day = SessionDay.objects.select_for_update().get(pk=day.pk)
            ensure_day_editable(day)
            assigned_slots = auto_fill_session_day(day, request.user, advisor_user=request.user)

        record_audit(
            request.user,
            "session.auto_filled",
            "session_day",
            day.pk,
            after={"assigned_count": len(assigned_slots)},
            reason=request.data.get("reason", ""),
        )

        day.refresh_from_db()
        return Response({
            "session": SessionDaySerializer(
                day,
                context={"request": request},
            ).data,
            "assigned_count": len(assigned_slots),
        })


class AutoFillNextDayView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def post(self, request):
        today = timezone.localdate()

        with transaction.atomic():
            day_id = (
                SessionDay.objects.filter(
                    date__gte=today,
                    day_type=SessionDay.DayType.NORMAL,
                    slots__intern__isnull=True,
                )
                .exclude(status__in=(SessionDay.Status.LOCKED, SessionDay.Status.COMPLETED))
                .order_by("date")
                .values_list("pk", flat=True)
                .first()
            )
            day = (
                SessionDay.objects.select_for_update().filter(pk=day_id).first()
                if day_id
                else None
            )

            if day is None:
                working_days = set(get_settings().working_days)
                holiday_dates = set(
                    Holiday.objects.filter(date__gte=today).values_list("date", flat=True)
                )
                existing_dates = set(
                    SessionDay.objects.filter(date__gte=today).values_list("date", flat=True)
                )
                target_date = None
                for offset in range(60):
                    candidate = today + timedelta(days=offset)
                    if (
                        candidate.weekday() in working_days
                        and candidate not in holiday_dates
                        and candidate not in existing_dates
                    ):
                        target_date = candidate
                        break

                if target_date is None:
                    raise ValidationError("No available upcoming working days found.")

                day, _ = create_session_day(target_date, request.user, SessionDay.DayType.NORMAL)
                day = SessionDay.objects.select_for_update().get(pk=day.pk)

            ensure_manager(request.user, day)
            ensure_day_editable(day)
            assigned_slots = auto_fill_session_day(day, request.user)

        record_audit(
            request.user,
            "session.auto_filled",
            "session_day",
            day.pk,
            after={"assigned_count": len(assigned_slots), "mode": "next_day"},
            reason=request.data.get("reason", ""),
        )

        day.refresh_from_db()
        return Response({
            "session": SessionDaySerializer(
                day,
                context={"request": request},
            ).data,
            "assigned_count": len(assigned_slots),
        })


class RescheduleSessionView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def post(self, request, session_id):
        day = get_object_or_404(SessionDay, pk=session_id)
        ensure_manager(request.user, day)
        ensure_day_editable(day)

        new_date = parse_date(str(request.data.get("date", "")))
        if not new_date:
            raise ValidationError({"date": "Use YYYY-MM-DD."})
        if new_date < timezone.localdate():
            raise ValidationError({"date": "Choose today or a future date."})
        if new_date == day.date:
            raise ValidationError({"date": "Session is already scheduled on this date."})
        if Holiday.objects.filter(date=new_date).exists():
            raise ValidationError({"date": "Cannot reschedule onto a holiday."})
        if new_date.weekday() not in set(get_settings().working_days):
            raise ValidationError({"date": "Cannot reschedule onto a non-working day."})

        reason = str(request.data.get("reason") or "").strip()

        with transaction.atomic():
            day = SessionDay.objects.select_for_update().get(pk=day.pk)
            ensure_day_editable(day)
            if SessionDay.objects.filter(date=new_date).exclude(pk=day.pk).exists():
                raise ValidationError({"date": "A session is already scheduled on that date."})

            old_date = day.date
            assigned_interns = list(
                User.objects.filter(session_slots__day=day).distinct()
            )
            cleared_count = day.slots.exclude(intern__isnull=True).count()

            day.slots.update(
                intern=None,
                status=SessionSlot.Status.OPEN,
                assigned_by=None,
                completed_by=None,
                note="",
            )
            if day.day_type == SessionDay.DayType.RANDOM:
                PickerPick.objects.filter(day=day).delete()
                run = PickerRun.objects.filter(day=day).first()
                if run:
                    run.current_index = 0
                    clear_pending_spin(run)
                    run.save(update_fields=(
                        "current_index",
                        "pending_spin_id",
                        "pending_winner",
                        "pending_slot_index",
                        "pending_expires_at",
                    ))

            day.date = new_date
            day.status = SessionDay.Status.PLANNING
            day.save(update_fields=("date", "status", "updated_at"))

            Attendance.objects.filter(day=day).update(day=None)
            Attendance.objects.filter(date=new_date, day__isnull=True).update(day=day)

            for intern_user in assigned_interns:
                create_notice(
                    intern_user,
                    "Morning session rescheduled",
                    f"Moved from {old_date} to {new_date} · assigned slots were cleared",
                    "/sessions",
                )

        record_audit(
            request.user,
            "session.rescheduled",
            "session_day",
            day.pk,
            before={"date": old_date.isoformat(), "assigned_slots": cleared_count},
            after={"date": new_date.isoformat(), "assigned_slots": 0},
            reason=reason,
        )

        day.refresh_from_db()
        return Response(
            SessionDaySerializer(day, context={"request": request}).data
        )

class SwapAssignmentsView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def post(self, request, session_id):
        day = get_object_or_404(SessionDay, pk=session_id)
        ensure_manager(request.user, day)
        ensure_day_editable(day)

        with transaction.atomic():
            day = SessionDay.objects.select_for_update().get(pk=day.pk)
            ensure_day_editable(day)

            slot_a_id = parse_uuid(request.data.get("slot_a_id"), "slot_a_id")
            slot_b_id = parse_uuid(request.data.get("slot_b_id"), "slot_b_id")
            slot_a = get_object_or_404(
                SessionSlot,
                day=day,
                pk=slot_a_id,
            )
            slot_b = get_object_or_404(
                SessionSlot,
                day=day,
                pk=slot_b_id,
            )

            if slot_a.pk == slot_b.pk:
                raise ValidationError("Choose two different slots.")

            for slot in (slot_a, slot_b):
                if slot.intern_id and not user_can_manage_intern(
                    request.user, slot.intern
                ):
                    raise PermissionDenied(
                        "You can only change assignments in your own group."
                    )

            before = {
                "slot_a_intern_id": str(slot_a.intern_id) if slot_a.intern_id else None,
                "slot_b_intern_id": str(slot_b.intern_id) if slot_b.intern_id else None,
            }
            intern_a, intern_b = slot_a.intern, slot_b.intern

            # Clear both first so the one-student-per-day constraint is preserved.
            SessionSlot.objects.filter(
                pk__in=(slot_a.pk, slot_b.pk)
            ).update(intern=None, status=SessionSlot.Status.OPEN)

            slot_a.refresh_from_db()
            slot_b.refresh_from_db()

            slot_a.intern = intern_b
            slot_b.intern = intern_a
            slot_a.status = (
                SessionSlot.Status.ASSIGNED if intern_b else SessionSlot.Status.OPEN
            )
            slot_b.status = (
                SessionSlot.Status.ASSIGNED if intern_a else SessionSlot.Status.OPEN
            )
            slot_a.assigned_by = request.user
            slot_b.assigned_by = request.user
            slot_a.save(update_fields=("intern", "status", "assigned_by", "updated_at"))
            slot_b.save(update_fields=("intern", "status", "assigned_by", "updated_at"))

        for slot in (slot_a, slot_b):
            if slot.intern:
                create_notice(
                    slot.intern,
                    "Your morning session assignment changed",
                    f"{day.date} · {slot.type}",
                    "/sessions",
                )

        record_audit(
            request.user,
            "slot.assignments_swapped",
            "session_day",
            day.pk,
            before=before,
            after={
                "slot_a_intern_id": str(slot_a.intern_id) if slot_a.intern_id else None,
                "slot_b_intern_id": str(slot_b.intern_id) if slot_b.intern_id else None,
            },
            reason=request.data.get("reason", ""),
        )

        day.refresh_from_db()
        return Response(
            SessionDaySerializer(day, context={"request": request}).data
        )


class SessionLockView(APIView):
    permission_classes = (IsAdmin,)

    def post(self, request, session_id):
        return self.change_lock(request, session_id, lock=True)

    def change_lock(self, request, session_id, lock):
        day = get_object_or_404(SessionDay, pk=session_id)
        old_status = day.status

        with transaction.atomic():
            day = SessionDay.objects.select_for_update().get(pk=day.pk)
            day.status = (
                SessionDay.Status.LOCKED if lock else SessionDay.Status.PLANNING
            )
            day.locked_by = request.user if lock else None
            day.save(update_fields=("status", "locked_by", "updated_at"))

        record_audit(
            request.user,
            "session.locked" if lock else "session.unlocked",
            "session_day",
            day.pk,
            before={"status": old_status},
            after={"status": day.status},
            reason=request.data.get("reason", ""),
        )

        return Response(
            SessionDaySerializer(day, context={"request": request}).data
        )


class SessionUnlockView(SessionLockView):
    def post(self, request, session_id):
        return self.change_lock(request, session_id, lock=False)

class ExtensionRequestViewSet(viewsets.ModelViewSet):
    serializer_class = ExtensionRequestSerializer
    permission_classes = (IsAuthenticated,)
    http_method_names = ("get", "post", "head", "options")

    def get_queryset(self):
        queryset = ExtensionRequest.objects.select_related(
            "intern",
            "session_day",
            "cycle",
            "decided_by",
        )

        if self.request.user.role == User.Role.INTERN:
            queryset = queryset.filter(intern=self.request.user)
        elif self.request.user.role == User.Role.ADVISOR:
            queryset = queryset.filter(
                intern__intern_profile__advisor__user=self.request.user
            )

        status_filter = self.request.query_params.get("status")
        if status_filter:
            queryset = queryset.filter(status=status_filter.lower())

        return queryset

    def create(self, request, *args, **kwargs):
        if request.user.role != User.Role.INTERN:
            raise PermissionDenied("Only a student can request an extension.")

        requested_date = parse_date(
            str(request.data.get("session_date") or request.data.get("date") or "")
        )
        if not requested_date:
            raise ValidationError({
                "session_date": "Provide a date in YYYY-MM-DD format."
            })

        day = get_object_or_404(SessionDay, date=requested_date)
        if not day.slots.filter(intern=request.user).exists():
            raise ValidationError({
                "session_date": "You are not assigned to this session day."
            })

        settings = get_settings()
        cycle = day.cycle or get_active_cycle()
        approved_count = ExtensionRequest.objects.filter(
            intern=request.user,
            cycle=cycle,
            status=ExtensionRequest.Status.APPROVED,
        ).count()

        if approved_count >= settings.extension_limit:
            raise ValidationError("You reached the extension limit for this cycle.")

        session_start = timezone.make_aware(
            datetime.combine(day.date, time(9, 30))
        )
        if session_start - timezone.now() < timedelta(
            hours=settings.notice_period_hours
        ):
            raise ValidationError({
                "session_date": (
                    f"Requests require at least "
                    f"{settings.notice_period_hours} hours notice."
                )
            })

        if ExtensionRequest.objects.filter(
            intern=request.user,
            session_day=day,
            status=ExtensionRequest.Status.PENDING,
        ).exists():
            raise ValidationError({
                "session_date": "You already have a pending extension request for this session day."
            })

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            extension = ExtensionRequest.objects.create(
                intern=request.user,
                session_day=day,
                cycle=cycle,
                reason=serializer.validated_data["reason"],
                note=serializer.validated_data.get("note", ""),
            )
        except IntegrityError:
            raise ValidationError({
                "session_date": "You already have a pending extension request for this session day."
            })

        profile = InternProfile.objects.filter(
            user=request.user
        ).select_related("advisor__user").first()
        advisor_user = (
            profile.advisor.user
            if profile and profile.advisor_id
            else None
        )

        create_notice(
            advisor_user,
            "A student requested an extension",
            f"{request.user.full_name} · {day.date} · {extension.reason}",
            "/requests",
        )
        record_audit(
            request.user,
            "extension.created",
            "extension_request",
            extension.pk,
            after={"date": day.date.isoformat(), "reason": extension.reason},
        )

        return Response(
            self.get_serializer(extension).data,
            status=status.HTTP_201_CREATED,
        )

def can_manage_extension(user, extension):
    if user.role == User.Role.ADMIN:
        return True

    if user.role == User.Role.ADVISOR:
        return user_can_manage_intern(user, extension.intern)

    return False


class ExtensionDecisionView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def post(self, request, pk):
        extension = get_object_or_404(
            ExtensionRequest.objects.select_related(
                "intern",
                "session_day",
                "cycle",
            ),
            pk=pk,
        )

        if not can_manage_extension(request.user, extension):
            raise PermissionDenied("You cannot decide this student's request.")

        if extension.status != ExtensionRequest.Status.PENDING:
            raise ValidationError("This request has already been decided.")

        decision = str(request.data.get("decision", "")).strip().lower()
        if decision not in ("approve", "approved", "reject", "rejected"):
            raise ValidationError({"decision": "Use approve or reject."})

        old_status = extension.status
        replacement = None

        with transaction.atomic():
            extension = ExtensionRequest.objects.select_for_update().get(
                pk=extension.pk
            )

            if decision in ("approve", "approved"):
                day = SessionDay.objects.select_for_update().get(
                    pk=extension.session_day_id
                )
                if day.status == SessionDay.Status.LOCKED:
                    raise ValidationError(
                        "Unlock the session day before approving this request."
                    )

                extension.status = ExtensionRequest.Status.APPROVED
                profile = InternProfile.objects.filter(
                    user=extension.intern
                ).select_related("advisor").first()

                if profile:
                    group_orders = InternProfile.objects.filter(
                        advisor=profile.advisor
                    ).values_list("rotation_order", flat=True)
                    profile.rotation_order = max(group_orders, default=0) + 1
                    profile.save(update_fields=("rotation_order",))

                slot = SessionSlot.objects.select_for_update().filter(
                    day=day,
                    intern=extension.intern,
                ).first()

                if slot:
                    slot.intern = None
                    slot.status = SessionSlot.Status.OPEN
                    slot.save(update_fields=("intern", "status", "updated_at"))

                    candidates = InternProfile.objects.filter(
                        active=True,
                        user__is_active=True,
                        advisor=profile.advisor if profile else None,
                    ).exclude(
                        user=extension.intern,
                    ).exclude(
                        user__session_slots__day=day,
                    ).select_related("user")

                    counts = cycle_presented_counts(extension.cycle)
                    replacement = min(
                        candidates,
                        key=lambda candidate: (
                            counts.get(candidate.user_id, 0),
                            candidate.rotation_order,
                        ),
                        default=None,
                    )

                    if replacement:
                        slot.intern = replacement.user
                        slot.status = SessionSlot.Status.ASSIGNED
                        slot.assigned_by = request.user
                        slot.save(
                            update_fields=(
                                "intern",
                                "status",
                                "assigned_by",
                                "updated_at",
                            )
                        )

            else:
                extension.status = ExtensionRequest.Status.REJECTED

            comment = request.data.get("comment", "")
            extension.decision_comment = "" if comment is None else str(comment)
            extension.decided_by = request.user
            extension.decided_at = timezone.now()
            extension.save(update_fields=(
                "status",
                "decision_comment",
                "decided_by",
                "decided_at",
                "updated_at",
            ))

        if replacement:
            create_notice(
                replacement.user,
                "You are scheduled for a morning session",
                f"{extension.session_day.date} · {slot.type}",
                "/sessions",
            )

        create_notice(
            extension.intern,
            f"Your extension request was {extension.get_status_display().lower()}",
            f"{extension.session_day.date} · "
            f"{extension.decision_comment or extension.reason}",
            "/requests",
        )
        record_audit(
            request.user,
            f"extension.{extension.status}",
            "extension_request",
            extension.pk,
            before={"status": old_status},
            after={"status": extension.status},
            reason=extension.decision_comment,
        )

        return Response(
            ExtensionRequestSerializer(
                extension,
                context={"request": request},
            ).data
        )

def get_picker_day(request):
    raw_date = request.query_params.get("date") or request.data.get("date")
    day_date = parse_date(str(raw_date)) if raw_date else timezone.localdate()

    if not day_date:
        raise ValidationError({"date": "Use YYYY-MM-DD."})

    return get_object_or_404(SessionDay, date=day_date)


def ensure_random_day(day):
    if day.day_type != SessionDay.DayType.RANDOM:
        raise ValidationError("The requested day is not a random-pick day.")


def ensure_picker_manager(user, day):
    if (
        user.role not in (User.Role.ADMIN, User.Role.ADVISOR)
        or not user_can_manage_day(user, day)
    ):
        raise PermissionDenied("Only an admin or advisor can run the picker.")

    if day.status in (SessionDay.Status.LOCKED, SessionDay.Status.COMPLETED):
        raise ValidationError("This session day is locked or completed.")


class PickerStateView(APIView):
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        day = get_picker_day(request)
        ensure_random_day(day)

        run, _ = PickerRun.objects.get_or_create(day=day)
        present_by_id = dict(
            Attendance.objects.filter(Q(day=day) | Q(date=day.date)).values_list("intern_id", "present")
        )
        profiles = InternProfile.objects.filter(
            active=True,
            user__is_active=True,
            advisor__active=True,
        ).select_related("user")

        if request.user.role == User.Role.ADVISOR:
            profiles = profiles.filter(advisor__user=request.user)

        attendance = []
        for profile in profiles:
            can_see_identity = (
                request.user.role in (User.Role.ADMIN, User.Role.ADVISOR)
                or profile.user_id == request.user.pk
            )
            attendance.append({
                "intern_id": str(profile.user_id) if can_see_identity else None,
                "intern_name": profile.user.full_name if can_see_identity else "Intern",
                "present": present_by_id.get(profile.user_id, False),
            })

        slots = list(day.slots.order_by("position"))
        current_slot = (
            slots[run.current_index]
            if run.current_index < len(slots)
            else None
        )
        pending_live = bool(
            run.pending_spin_id
            and run.pending_expires_at
            and run.pending_expires_at > timezone.now()
        )

        return Response({
            "date": day.date,
            "session_id": str(day.pk),
            "current_slot": current_slot.type if current_slot else None,
            "current_slot_index": run.current_index,
            "picked": PickerPickSerializer(
                day.picker_picks.select_related("intern", "session_slot"),
                many=True,
            ).data,
            "spinning": pending_live,
            "pending_winner_id": (
                str(run.pending_winner_id)
                if pending_live and run.pending_winner_id else None
            ),
            "pending_winner_name": (
                run.pending_winner.full_name
                if pending_live and run.pending_winner_id else None
            ),
            "run_by": run.run_by.full_name if run.run_by_id else None,
            "present": sum(row["present"] for row in attendance),
            "attendance": attendance,
        })


def _parse_optional_attendance_date(raw_value):
    if not raw_value:
        return timezone.localdate()
    parsed = parse_date(str(raw_value))
    if not parsed:
        raise ValidationError({"date": "Use YYYY-MM-DD."})
    return parsed


def _active_intern_profiles_for_user(user):
    profiles = (
        InternProfile.objects.filter(
            active=True,
            user__is_active=True,
            advisor__active=True,
        )
        .select_related("user", "advisor__user")
        .order_by("rotation_order", "user__first_name", "user__last_name", "user_id")
    )
    if user.role == User.Role.ADVISOR:
        profiles = profiles.filter(advisor__user=user)
    return profiles


def _save_attendance_for_date(user, day_date, present_ids_raw, day=None):
    if not isinstance(present_ids_raw, list):
        raise ValidationError({"present_ids": "Provide an array of student IDs."})

    profiles = list(_active_intern_profiles_for_user(user))
    allowed_ids = {str(profile.user_id) for profile in profiles}
    if any(str(student_id) not in allowed_ids for student_id in present_ids_raw):
        raise PermissionDenied("You can only edit attendance for your own group.")

    present_ids = {str(student_id) for student_id in present_ids_raw}
    resolved_day = day if day is not None else SessionDay.objects.filter(date=day_date).first()
    with transaction.atomic():
        for profile in profiles:
            Attendance.objects.update_or_create(
                date=day_date,
                intern=profile.user,
                defaults={
                    "day": resolved_day,
                    "present": str(profile.user_id) in present_ids,
                    "marked_by": user,
                },
            )
    return present_ids


def _build_attendance_payload(user, day_date):
    profiles = list(_active_intern_profiles_for_user(user))
    day = SessionDay.objects.filter(date=day_date).first()
    att_filter = Q(date=day_date) | Q(day=day) if day else Q(date=day_date)
    records_by_intern = {
        row.intern_id: row
        for row in Attendance.objects.filter(att_filter).select_related("marked_by")
    }
    attendance_rows = []
    present_count = 0
    for profile in profiles:
        rec = records_by_intern.get(profile.user_id)
        is_present = bool(rec and rec.present)
        if is_present:
            present_count += 1
        attendance_rows.append({
            "intern_id": str(profile.user_id),
            "intern_name": profile.user.full_name,
            "intern_email": profile.user.email,
            "advisor_id": str(profile.advisor_id) if profile.advisor_id else None,
            "advisor_name": profile.advisor.user.full_name if profile.advisor_id else None,
            "present": is_present,
            "marked_by": rec.marked_by.full_name if rec and rec.marked_by_id else None,
            "updated_at": rec.updated_at if rec else None,
        })

    return {
        "date": day_date.isoformat(),
        "session_id": str(day.pk) if day else None,
        "day_type": day.get_day_type_display() if day else None,
        "present_count": present_count,
        "total_count": len(attendance_rows),
        "attendance": attendance_rows,
    }


class DailyAttendanceView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def get(self, request):
        day_date = _parse_optional_attendance_date(request.query_params.get("date"))
        return Response(_build_attendance_payload(request.user, day_date))

    def put(self, request):
        day_date = _parse_optional_attendance_date(
            request.data.get("date") or request.query_params.get("date")
        )
        present_ids = _save_attendance_for_date(
            request.user,
            day_date,
            request.data.get("present_ids"),
        )
        record_audit(
            request.user,
            "attendance.updated",
            "attendance",
            day_date.isoformat(),
            after={"date": day_date.isoformat(), "present_count": len(present_ids)},
        )
        return Response(_build_attendance_payload(request.user, day_date))


class PickerAttendanceView(APIView):
    permission_classes = (IsAuthenticated,)

    def put(self, request):
        day = get_picker_day(request)
        ensure_random_day(day)
        ensure_picker_manager(request.user, day)

        present_ids = _save_attendance_for_date(
            request.user,
            day.date,
            request.data.get("present_ids"),
            day=day,
        )

        record_audit(
            request.user,
            "picker.attendance_updated",
            "session_day",
            day.pk,
            after={"present_count": len(present_ids)},
        )

        rows = Attendance.objects.filter(Q(day=day) | Q(date=day.date)).select_related("intern")
        if request.user.role == User.Role.ADVISOR:
            rows = rows.filter(intern__intern_profile__advisor__user=request.user)

        return Response([
            {
                "intern_id": str(row.intern_id),
                "intern_name": row.intern.full_name,
                "present": row.present,
            }
            for row in rows
        ])

def clear_pending_spin(run):
    run.pending_spin_id = None
    run.pending_winner = None
    run.pending_slot_index = None
    run.pending_expires_at = None


class PickerSpinView(APIView):
    permission_classes = (IsAuthenticated,)

    def post(self, request):
        day = get_picker_day(request)
        ensure_random_day(day)
        ensure_picker_manager(request.user, day)

        spin_id = uuid.uuid4()
        expires_at = timezone.now() + timedelta(seconds=90)
        only_unpresented = bool(request.data.get("only_unpresented", False))

        with transaction.atomic():
            day = SessionDay.objects.select_for_update().get(pk=day.pk)
            ensure_picker_manager(request.user, day)

            run, _ = PickerRun.objects.get_or_create(day=day)
            run = PickerRun.objects.select_for_update().get(day=day.pk)

            if (
                run.pending_spin_id
                and run.pending_expires_at
                and run.pending_expires_at > timezone.now()
            ):
                return Response(
                    {"detail": "A spin is already waiting for confirmation."},
                    status=409,
                )

            clear_pending_spin(run)

            if run.current_index >= day.slots.count():
                raise ValidationError("All picker slots have been confirmed.")

            present_ids = set(
                Attendance.objects.filter(Q(day=day) | Q(date=day.date), present=True)
                .values_list("intern_id", flat=True)
            )
            unavailable_ids = set(day.picker_picks.values_list("intern_id", flat=True))
            unavailable_ids.update(
                day.slots.exclude(intern__isnull=True)
                .values_list("intern_id", flat=True)
            )

            candidates = InternProfile.objects.filter(
                active=True,
                user__is_active=True,
                advisor__active=True,
                user_id__in=present_ids,
            ).exclude(
                user_id__in=unavailable_ids
            ).select_related("user", "advisor")

            if request.user.role == User.Role.ADVISOR:
                candidates = candidates.filter(advisor__user=request.user)

            candidates = list(candidates)

            if only_unpresented and day.cycle_id:
                counts = cycle_presented_counts(day.cycle)
                candidates = [
                    profile for profile in candidates
                    if counts.get(profile.user_id, 0) == 0
                ]

            if not candidates:
                raise ValidationError(
                    "There are no eligible present students. Check attendance."
                )

            winner = random.choice(candidates).user
            slot = day.slots.order_by("position")[run.current_index]

            run.pending_spin_id = spin_id
            run.pending_winner = winner
            run.pending_slot_index = run.current_index
            run.pending_expires_at = expires_at
            run.run_by = request.user
            run.save(update_fields=(
                "pending_spin_id",
                "pending_winner",
                "pending_slot_index",
                "pending_expires_at",
                "run_by",
                "updated_at",
            ))

        record_audit(
            request.user,
            "picker.spin_started",
            "session_day",
            day.pk,
            after={"slot_index": run.current_index, "spin_id": str(spin_id)},
        )

        return Response({
            "spin_id": str(spin_id),
            "winner_id": str(winner.pk),
            "winner_name": winner.full_name,
            "slot_index": run.current_index,
            "slot_type": slot.type,
            "expires_at": expires_at,
        }, status=status.HTTP_201_CREATED)


class PickerConfirmView(APIView):
    permission_classes = (IsAuthenticated,)

    def post(self, request):
        day = get_picker_day(request)
        ensure_random_day(day)
        ensure_picker_manager(request.user, day)

        incoming_spin_id = request.data.get("spin_id")

        with transaction.atomic():
            day = SessionDay.objects.select_for_update().get(pk=day.pk)
            ensure_picker_manager(request.user, day)

            run = get_object_or_404(
                PickerRun.objects.select_for_update(),
                day=day,
            )

            if (
                not run.pending_spin_id
                or str(run.pending_spin_id) != str(incoming_spin_id)
            ):
                raise ValidationError(
                    {"spin_id": "There is no matching result to confirm."}
                )

            if (
                request.user.role == User.Role.ADVISOR
                and run.run_by_id != request.user.pk
            ):
                raise PermissionDenied("Only the advisor who spun can confirm it.")

            if (
                not run.pending_expires_at
                or run.pending_expires_at <= timezone.now()
            ):
                raise ValidationError("The spin expired. Spin again.")

            if (
                run.pending_slot_index != run.current_index
                or not run.pending_winner_id
            ):
                raise ValidationError("Picker state changed. Refresh and spin again.")

            slot = get_object_or_404(
                SessionSlot.objects.select_for_update(),
                day=day,
                position=run.current_index + 1,
            )
            winner = run.pending_winner

            if not Attendance.objects.filter(
                Q(day=day) | Q(date=day.date),
                intern=winner,
                present=True,
            ).exists():
                raise ValidationError("The selected student is no longer marked present.")

            try:
                slot.intern = winner
                slot.status = SessionSlot.Status.ASSIGNED
                slot.assigned_by = run.run_by or request.user
                slot.save(update_fields=("intern", "status", "assigned_by", "updated_at"))

                pick = PickerPick.objects.create(
                    day=day,
                    session_slot=slot,
                    slot_index=run.current_index,
                    intern=winner,
                    picked_by=run.run_by or request.user,
                )
            except IntegrityError:
                raise ValidationError("The winner is no longer eligible for this day.")

            run.current_index += 1
            clear_pending_spin(run)
            run.save(update_fields=(
                "current_index",
                "pending_spin_id",
                "pending_winner",
                "pending_slot_index",
                "pending_expires_at",
                "updated_at",
            ))

        create_notice(
            winner,
            "You were picked for the morning session",
            f"{day.date} · {slot.type}",
            "/picker",
        )
        record_audit(
            request.user,
            "picker.pick_confirmed",
            "picker_pick",
            pick.pk,
            after={"intern_id": str(winner.pk), "slot_type": slot.type},
        )

        return Response({
            "pick": PickerPickSerializer(pick).data,
            "state": {
                "current_slot_index": run.current_index,
                "complete": run.current_index >= day.slots.count(),
            },
        }, status=status.HTTP_201_CREATED)

class PickerUndoView(APIView):
    permission_classes = (IsAuthenticated,)

    def post(self, request):
        day = get_picker_day(request)
        ensure_random_day(day)
        ensure_picker_manager(request.user, day)

        reason = str(request.data.get("reason", "")).strip()
        if not reason:
            raise ValidationError({"reason": "Enter a reason for the undo."})

        with transaction.atomic():
            day = SessionDay.objects.select_for_update().get(pk=day.pk)
            ensure_picker_manager(request.user, day)

            run = get_object_or_404(
                PickerRun.objects.select_for_update(),
                day=day,
            )

            # If a spin is pending, cancel it without removing a confirmed result.
            if run.pending_spin_id:
                if (
                    request.user.role == User.Role.ADVISOR
                    and run.run_by_id != request.user.pk
                ):
                    raise PermissionDenied("Only the advisor who spun can cancel it.")

                clear_pending_spin(run)
                run.save(update_fields=(
                    "pending_spin_id",
                    "pending_winner",
                    "pending_slot_index",
                    "pending_expires_at",
                    "updated_at",
                ))
                record_audit(
                    request.user,
                    "picker.spin_cancelled",
                    "session_day",
                    day.pk,
                    reason=reason,
                )
                return Response({
                    "undone_pending_spin": True,
                    "current_slot_index": run.current_index,
                })

            if run.current_index == 0:
                raise ValidationError("There is no confirmed pick to undo.")

            pick = get_object_or_404(
                PickerPick.objects.select_for_update().select_related(
                    "intern",
                    "session_slot",
                ),
                day=day,
                slot_index=run.current_index - 1,
            )

            if (
                request.user.role == User.Role.ADVISOR
                and pick.picked_by_id != request.user.pk
                and not user_can_manage_intern(request.user, pick.intern)
            ):
                raise PermissionDenied("You cannot undo this advisor's pick.")

            slot = pick.session_slot
            terminal_statuses = (
                SessionSlot.Status.PRESENTED,
                SessionSlot.Status.MISSED,
                SessionSlot.Status.POSTPONED,
            )
            if slot.intern_id != pick.intern_id or slot.status in terminal_statuses:
                raise ValidationError(
                    "This slot has changed or been completed; it cannot be undone."
                )

            intern = pick.intern
            pick_id = pick.pk

            slot.intern = None
            slot.status = SessionSlot.Status.OPEN
            slot.assigned_by = None
            slot.save(update_fields=("intern", "status", "assigned_by", "updated_at"))

            pick.delete()
            run.current_index -= 1
            run.save(update_fields=("current_index", "updated_at"))

        create_notice(
            intern,
            "A picker result was undone",
            f"{day.date} · {slot.type} · {reason}",
            "/picker",
        )
        record_audit(
            request.user,
            "picker.pick_undone",
            "picker_pick",
            pick_id,
            before={"intern_id": str(intern.pk), "slot_type": slot.type},
            reason=reason,
        )

        return Response({
            "undone_pick_id": str(pick_id),
            "current_slot_index": run.current_index,
        })

class NotificationListView(APIView):
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        notifications = Notification.objects.filter(
            recipient=request.user
        )

        unread_only = request.query_params.get("unread")
        if unread_only in ("1", "true", "yes"):
            notifications = notifications.filter(read=False)

        return Response(
            NotificationSerializer(notifications, many=True).data
        )


class NotificationReadView(APIView):
    permission_classes = (IsAuthenticated,)

    def patch(self, request, pk):
        notification = get_object_or_404(
            Notification,
            pk=pk,
            recipient=request.user,
        )

        read_value = request.data.get("read", True)
        if not isinstance(read_value, bool):
            raise ValidationError({"read": "Provide true or false."})

        notification.read = read_value
        notification.save(update_fields=("read",))

        return Response(NotificationSerializer(notification).data)


class NotificationReadAllView(APIView):
    permission_classes = (IsAuthenticated,)

    def post(self, request):
        updated_count = Notification.objects.filter(
            recipient=request.user,
            read=False,
        ).update(read=True)

        return Response({"updated_count": updated_count})

class HolidayViewSet(viewsets.ModelViewSet):
    queryset = Holiday.objects.all()
    serializer_class = HolidaySerializer
    permission_classes = (IsAdmin,)
    http_method_names = ("get", "post", "patch", "delete", "head", "options")

    def get_permissions(self):
        if self.action in ("list", "retrieve"):
            return [IsAuthenticated()]
        return [IsAdmin()]

    def perform_create(self, serializer):
        day_date = serializer.validated_data["date"]
        day = SessionDay.objects.filter(date=day_date).first()

        if day and day.slots.exclude(intern__isnull=True).exists():
            raise ValidationError(
                {"date": "Unassign the students before making this date a holiday."}
            )

        holiday = serializer.save(created_by=self.request.user)

        if day:
            day.day_type = SessionDay.DayType.HOLIDAY
            day.status = SessionDay.Status.LOCKED
            day.save(update_fields=("day_type", "status", "updated_at"))
            day.slots.all().delete()

        record_audit(
            self.request.user,
            "holiday.created",
            "holiday",
            holiday.pk,
            after={"date": holiday.date.isoformat(), "name": holiday.name},
        )

    def perform_update(self, serializer):
        old_holiday = self.get_object()
        before = {
            "date": old_holiday.date.isoformat(),
            "name": old_holiday.name,
        }
        holiday = serializer.save()

        record_audit(
            self.request.user,
            "holiday.updated",
            "holiday",
            holiday.pk,
            before=before,
            after={
                "date": holiday.date.isoformat(),
                "name": holiday.name,
            },
        )

    def perform_destroy(self, instance):
        before = {
            "date": instance.date.isoformat(),
            "name": instance.name,
        }
        day = SessionDay.objects.filter(
            date=instance.date,
            day_type=SessionDay.DayType.HOLIDAY,
        ).first()

        holiday_id = instance.pk
        instance.delete()

        if day:
            day.day_type = SessionDay.DayType.NORMAL
            day.status = SessionDay.Status.PLANNING
            day.save(update_fields=("day_type", "status", "updated_at"))
            SessionSlot.objects.bulk_create(session_slots_for_day(day))

        record_audit(
            self.request.user,
            "holiday.deleted",
            "holiday",
            holiday_id,
            before=before,
        )


class SettingsView(APIView):
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        return Response(HubSettingsSerializer(get_settings()).data)

    def patch(self, request):
        if request.user.role != User.Role.ADMIN:
            raise PermissionDenied("Only an admin can change hub settings.")

        settings_object = get_settings()
        before = HubSettingsSerializer(settings_object).data
        serializer = HubSettingsSerializer(
            settings_object,
            data=request.data,
            partial=True,
        )
        serializer.is_valid(raise_exception=True)
        serializer.save(updated_by=request.user)

        record_audit(
            request.user,
            "settings.updated",
            "hub_settings",
            "1",
            before=before,
            after=serializer.data,
        )

        return Response(serializer.data)

def _delete_user_account(user):
    """Remove protected child references and delete a user account cleanly."""
    with transaction.atomic():
        ExtensionRequest.objects.filter(intern=user).delete()
        PickerPick.objects.filter(intern=user).delete()
        for team in ScrumTeam.objects.filter(leader=user).prefetch_related("members"):
            replacement = team.members.exclude(pk=user.pk).first()
            if replacement:
                team.leader = replacement
                team.save(update_fields=("leader",))
            else:
                team.delete()
        user.delete()


class AdvisorViewSet(viewsets.ModelViewSet):
    serializer_class = AdvisorReadSerializer
    permission_classes = (IsAuthenticated,)
    http_method_names = ("get", "post", "patch", "delete", "head", "options")

    def get_queryset(self):
        queryset = AdvisorProfile.objects.select_related("user").annotate(
            intern_count=Count(
                "interns",
                filter=Q(interns__active=True),
            )
        )

        if self.request.user.role == User.Role.ADMIN:
            return queryset.order_by("queue_order")
        if self.request.user.role == User.Role.ADVISOR:
            return queryset.filter(user=self.request.user)

        raise PermissionDenied("Only advisors and admins can view advisors.")

    def create(self, request, *args, **kwargs):
        if request.user.role != User.Role.ADMIN:
            raise PermissionDenied("Only an admin can add advisors.")

        name = str(request.data.get("name", "")).strip()
        email = str(request.data.get("email", "")).strip().lower()
        password = request.data.get("password")

        if not name or not email or not password:
            raise ValidationError({"detail": "Name, email, and password are required."})

        try:
            validate_password(password)
        except DjangoValidationError as error:
            raise ValidationError({"password": error.messages})

        if User.objects.filter(email=email).exists():
            raise ValidationError({"email": "That email is already in use."})

        first_name, _, last_name = name.partition(" ")
        with transaction.atomic():
            queue_order = (
                AdvisorProfile.objects.aggregate(value=Max("queue_order"))["value"] or 0
            ) + 1

            user = User.objects.create_user(
                email=email,
                password=password,
                first_name=first_name,
                last_name=last_name,
                role=User.Role.ADVISOR,
            )
            profile = AdvisorProfile.objects.create(
                user=user,
                queue_order=queue_order,
            )

        record_audit(
            request.user,
            "advisor.created",
            "advisor",
            profile.pk,
            after={"email": email, "queue_order": profile.queue_order},
        )

        profile = self.get_queryset().get(pk=profile.pk)
        return Response(
            AdvisorReadSerializer(profile).data,
            status=status.HTTP_201_CREATED,
        )

    def partial_update(self, request, *args, **kwargs):
        profile = self.get_object()
        if request.user.role != User.Role.ADMIN:
            raise PermissionDenied("Only an admin can edit advisors.")

        if "queue_order" in request.data:
            raise ValidationError("Use the advisor order endpoint to reorder.")

        before = {
            "name": profile.user.full_name,
            "email": profile.user.email,
            "active": profile.active,
            "queue_order": profile.queue_order,
        }

        if "name" in request.data:
            first_name, _, last_name = str(request.data["name"]).strip().partition(" ")
            profile.user.first_name = first_name
            profile.user.last_name = last_name

        if "email" in request.data:
            email = str(request.data["email"]).strip().lower()
            if User.objects.exclude(pk=profile.user_id).filter(email=email).exists():
                raise ValidationError({"email": "That email is already in use."})
            profile.user.email = email

        if request.data.get("password"):
            try:
                validate_password(request.data["password"], user=profile.user)
            except DjangoValidationError as error:
                raise ValidationError({"password": error.messages})
            profile.user.set_password(request.data["password"])

        if "active" in request.data:
            profile.active = parse_bool(request.data["active"], "active")
            profile.user.is_active = profile.active

        profile.user.save()
        profile.save()

        record_audit(
            request.user,
            "advisor.updated",
            "advisor",
            profile.pk,
            before=before,
            after={
                "name": profile.user.full_name,
                "email": profile.user.email,
                "active": profile.active,
                "queue_order": profile.queue_order,
            },
        )

        profile = self.get_queryset().get(pk=profile.pk)
        return Response(AdvisorReadSerializer(profile).data)

    def destroy(self, request, *args, **kwargs):
        profile = self.get_object()
        if request.user.role != User.Role.ADMIN:
            raise PermissionDenied("Only an admin can delete advisors.")
        if profile.user_id == request.user.pk:
            raise ValidationError("You cannot delete your own account.")

        advisor_id = profile.pk
        before = {
            "name": profile.user.full_name,
            "email": profile.user.email,
            "queue_order": profile.queue_order,
        }
        try:
            _delete_user_account(profile.user)
        except ProtectedError:
            raise ValidationError(
                "Cannot delete this advisor because related records are protected."
            )

        record_audit(
            request.user,
            "advisor.deleted",
            "advisor",
            advisor_id,
            before=before,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class AdvisorOrderView(APIView):
    permission_classes = (IsAdmin,)

    def patch(self, request):
        ordered_ids = request.data.get("ordered_ids")
        if not isinstance(ordered_ids, list):
            raise ValidationError({"ordered_ids": "Provide an ordered list of advisor IDs."})

        parsed_ids = [parse_uuid(advisor_id, "ordered_ids") for advisor_id in ordered_ids]
        profiles = list(AdvisorProfile.objects.filter(user_id__in=parsed_ids))
        if len(profiles) != len(parsed_ids) or len(profiles) != AdvisorProfile.objects.count():
            raise ValidationError({"ordered_ids": "Include every advisor exactly once."})

        profile_by_id = {str(profile.user_id): profile for profile in profiles}
        if len(profile_by_id) != len(parsed_ids):
            raise ValidationError({"ordered_ids": "Advisor IDs must be unique."})

        with transaction.atomic():
            maximum = AdvisorProfile.objects.aggregate(value=Max("queue_order"))["value"] or 0
            offset = maximum + len(parsed_ids) + 1

            # Move out of the way first because queue_order is unique.
            for index, profile in enumerate(profiles, start=1):
                profile.queue_order = offset + index
                profile.save(update_fields=("queue_order",))

            for index, advisor_id in enumerate(parsed_ids, start=1):
                profile = profile_by_id[str(advisor_id)]
                profile.queue_order = index
                profile.save(update_fields=("queue_order",))

        record_audit(
            request.user,
            "advisor.queue_reordered",
            "advisor_queue",
            "all",
            after={"ordered_ids": [str(uid) for uid in parsed_ids]},
        )

        ordered = AdvisorProfile.objects.select_related("user").annotate(
            intern_count=Count("interns", filter=Q(interns__active=True))
        ).order_by("queue_order")

        return Response(AdvisorReadSerializer(ordered, many=True).data)


class InternViewSet(viewsets.ModelViewSet):
    serializer_class = InternReadSerializer
    permission_classes = (IsAuthenticated,)
    pagination_class = StandardPagePagination
    http_method_names = ("get", "post", "patch", "delete", "head", "options")

    def get_queryset(self):
        queryset = InternProfile.objects.select_related(
            "user",
            "advisor__user",
        ).annotate(
            presented=Count(
                "user__session_slots",
                filter=Q(
                    user__session_slots__day__cycle__is_active=True,
                    user__session_slots__status=SessionSlot.Status.PRESENTED,
                ),
                distinct=True,
            ),
            extensions_used=Count(
                "user__extension_requests",
                filter=Q(
                    user__extension_requests__cycle__is_active=True,
                    user__extension_requests__status=ExtensionRequest.Status.APPROVED,
                ),
                distinct=True,
            ),
        )

        if self.request.user.role == User.Role.ADMIN:
            return queryset.order_by("rotation_order", "user__first_name", "user__last_name", "user_id")
        if self.request.user.role == User.Role.ADVISOR:
            return queryset.filter(advisor__user=self.request.user).order_by(
                "rotation_order", "user__first_name", "user__last_name", "user_id"
            )
        return queryset.filter(user=self.request.user).order_by("user_id")

    def create(self, request, *args, **kwargs):
        if request.user.role not in (User.Role.ADMIN, User.Role.ADVISOR):
            raise PermissionDenied("Only advisors and admins can add students.")

        data = dict(request.data) if isinstance(request.data, dict) else request.data
        if request.user.role == User.Role.ADVISOR:
            requested_advisor_id = data.get("advisor_id") if isinstance(data, dict) else None
            if requested_advisor_id and str(requested_advisor_id) != str(request.user.pk):
                raise PermissionDenied(
                    "Advisors can only add interns to their own group."
                )
            if isinstance(data, dict):
                data["advisor_id"] = str(request.user.pk)

        profile = self._create_student(data)
        profile = self.get_queryset().get(pk=profile.pk)

        record_audit(
            request.user,
            "intern.created",
            "intern",
            profile.pk,
            after={
                "email": profile.user.email,
                "advisor_id": str(profile.advisor_id) if profile.advisor_id else None,
            },
        )

        return Response(
            InternReadSerializer(profile).data,
            status=status.HTTP_201_CREATED,
        )

    def _create_student(self, data):
        if not isinstance(data, dict):
            raise ValidationError({"detail": "Each student record must be a JSON object."})

        name = str(data.get("name", "")).strip()
        email = str(data.get("email", "")).strip().lower()
        password = data.get("password")

        if not name or not email or not password:
            raise ValidationError({
                "detail": "Name, email, and password are required."
            })

        try:
            validate_password(password)
        except DjangoValidationError as error:
            raise ValidationError({"password": error.messages})

        if User.objects.filter(email=email).exists():
            raise ValidationError({"email": "That email is already in use."})

        advisor_id = data.get("advisor_id")
        advisor = (
            get_object_or_404(AdvisorProfile, user_id=parse_uuid(advisor_id, "advisor_id"))
            if advisor_id else None
        )
        if advisor and not advisor.active:
            raise ValidationError({"advisor_id": "Choose an active advisor."})

        active = parse_bool(data["active"], "active") if "active" in data else True
        rotation_order = (
            parse_positive_int(data["rotation_order"], "rotation_order")
            if data.get("rotation_order") is not None else None
        )

        first_name, _, last_name = name.partition(" ")

        with transaction.atomic():
            last_order = InternProfile.objects.filter(
                advisor=advisor
            ).aggregate(value=Max("rotation_order"))["value"] or 0

            user = User.objects.create_user(
                email=email,
                password=password,
                first_name=first_name,
                last_name=last_name,
                role=User.Role.INTERN,
                is_active=active,
            )
            profile = InternProfile.objects.create(
                user=user,
                advisor=advisor,
                rotation_order=rotation_order if rotation_order is not None else last_order + 1,
                active=active,
            )

        return profile

    def partial_update(self, request, *args, **kwargs):
        if request.user.role not in (User.Role.ADMIN, User.Role.ADVISOR):
            raise PermissionDenied("Only advisors and admins can edit student records.")

        profile = self.get_object()
        if not user_can_manage_intern(request.user, profile.user):
            raise PermissionDenied("You can only edit students in your own group.")

        if (
            request.user.role == User.Role.ADVISOR
            and "advisor_id" in request.data
            and str(request.data.get("advisor_id") or "") != str(request.user.pk)
        ):
            raise PermissionDenied("Advisors cannot move interns to another group.")

        before = {
            "advisor_id": str(profile.advisor_id) if profile.advisor_id else None,
            "active": profile.active,
            "rotation_order": profile.rotation_order,
        }

        if "name" in request.data:
            first_name, _, last_name = str(request.data["name"]).strip().partition(" ")
            profile.user.first_name = first_name
            profile.user.last_name = last_name

        if "email" in request.data:
            email = str(request.data["email"]).strip().lower()
            if User.objects.exclude(pk=profile.user_id).filter(email=email).exists():
                raise ValidationError({"email": "That email is already in use."})
            profile.user.email = email

        if request.data.get("password"):
            try:
                validate_password(request.data["password"], user=profile.user)
            except DjangoValidationError as error:
                raise ValidationError({"password": error.messages})
            profile.user.set_password(request.data["password"])

        if request.user.role == User.Role.ADMIN and "advisor_id" in request.data:
            advisor_id = request.data["advisor_id"]
            profile.advisor = (
                get_object_or_404(AdvisorProfile, user_id=parse_uuid(advisor_id, "advisor_id"))
                if advisor_id else None
            )

        if "active" in request.data:
            profile.active = parse_bool(request.data["active"], "active")
        if "rotation_order" in request.data:
            profile.rotation_order = parse_positive_int(
                request.data["rotation_order"],
                "rotation_order",
            )

        profile.user.is_active = profile.active
        profile.user.save()
        profile.save()

        record_audit(
            request.user,
            "intern.updated",
            "intern",
            profile.pk,
            before=before,
            after={
                "advisor_id": str(profile.advisor_id) if profile.advisor_id else None,
                "active": profile.active,
                "rotation_order": profile.rotation_order,
            },
        )

        profile = self.get_queryset().get(pk=profile.pk)
        return Response(InternReadSerializer(profile).data)

    def destroy(self, request, *args, **kwargs):
        if request.user.role not in (User.Role.ADMIN, User.Role.ADVISOR):
            raise PermissionDenied("Only advisors and admins can delete student records.")

        profile = self.get_object()
        if not user_can_manage_intern(request.user, profile.user):
            raise PermissionDenied("You can only delete students in your own group.")

        intern_id = profile.pk
        advisor_scope = profile.advisor
        before = {
            "name": profile.user.full_name,
            "email": profile.user.email,
            "advisor_id": str(profile.advisor_id) if profile.advisor_id else None,
        }
        try:
            _delete_user_account(profile.user)
        except ProtectedError:
            raise ValidationError(
                "Cannot delete this student because related records are protected."
            )

        record_audit(
            request.user,
            "intern.deleted",
            "intern",
            intern_id,
            before=before,
            advisor_scope=advisor_scope,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

class ImportInternsView(APIView):
    permission_classes = (IsAdmin,)

    def post(self, request):
        rows = request.data.get("interns")
        if not isinstance(rows, list) or not rows:
            raise ValidationError({
                "interns": "Provide a non-empty list of student records."
            })

        created = []
        errors = []

        with transaction.atomic():
            for row_number, row in enumerate(rows, start=1):
                try:
                    created.append(InternViewSet()._create_student(row))
                except ValidationError as error:
                    errors.append({
                        "row": row_number,
                        "error": error.detail,
                    })
                except Http404:
                    errors.append({
                        "row": row_number,
                        "error": "The specified advisor does not exist.",
                    })

            if errors:
                transaction.set_rollback(True)
                return Response(
                    {"errors": errors},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        record_audit(
            request.user,
            "interns.imported",
            "intern_import",
            "bulk",
            after={"count": len(created)},
        )

        # Add the counts required by InternReadSerializer.
        created_ids = [profile.pk for profile in created]
        profiles = InternProfile.objects.select_related(
            "user",
            "advisor__user",
        ).annotate(
            presented=Count(
                "user__session_slots",
                filter=Q(
                    user__session_slots__day__cycle__is_active=True,
                    user__session_slots__status=SessionSlot.Status.PRESENTED,
                ),
                distinct=True,
            ),
            extensions_used=Count(
                "user__extension_requests",
                filter=Q(
                    user__extension_requests__cycle__is_active=True,
                    user__extension_requests__status=ExtensionRequest.Status.APPROVED,
                ),
                distinct=True,
            ),
        ).filter(pk__in=created_ids)

        return Response(
            {
                "created_count": len(created),
                "interns": InternReadSerializer(profiles, many=True).data,
            },
            status=status.HTTP_201_CREATED,
        )

class AuditLogView(APIView):
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        if request.user.role == User.Role.INTERN:
            raise PermissionDenied(
                "Audit history is available to advisors and admins."
            )

        events = AuditEvent.objects.select_related(
            "actor",
            "advisor_scope__user",
        )

        if request.user.role == User.Role.ADVISOR:
            events = events.filter(
                Q(advisor_scope__user=request.user)
                | Q(advisor_scope__isnull=True)
            )

        for parameter, lookup in (
            ("from", "created_at__date__gte"),
            ("to", "created_at__date__lte"),
        ):
            value = request.query_params.get(parameter)
            if value:
                day = parse_date(value)
                if not day:
                    raise ValidationError({parameter: "Use YYYY-MM-DD."})
                events = events.filter(**{lookup: day})

        actor_id = request.query_params.get("actor_id")
        if actor_id:
            events = events.filter(actor_id=parse_uuid(actor_id, "actor_id"))

        return Response(
            AuditEventSerializer(events[:500], many=True).data
        )


class AnalyticsView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def get(self, request):
        cycle_id = request.query_params.get("cycle_id")
        cycle = (
            get_object_or_404(RotationCycle, pk=parse_uuid(cycle_id, "cycle_id"))
            if cycle_id else get_active_cycle()
        )

        slots = SessionSlot.objects.filter(day__cycle=cycle)

        for parameter, lookup in (
            ("from", "day__date__gte"),
            ("to", "day__date__lte"),
        ):
            value = request.query_params.get(parameter)
            if value:
                day = parse_date(value)
                if not day:
                    raise ValidationError({parameter: "Use YYYY-MM-DD."})
                slots = slots.filter(**{lookup: day})

        interns = InternProfile.objects.filter(active=True)
        advisors = AdvisorProfile.objects.filter(active=True)

        if request.user.role == User.Role.ADVISOR:
            interns = interns.filter(advisor__user=request.user)
            advisors = advisors.filter(user=request.user)
            slots = slots.filter(
                intern__intern_profile__advisor__user=request.user
            )

        group_rows = []
        for advisor in advisors.select_related("user"):
            group_slots = slots.filter(intern__intern_profile__advisor=advisor)
            group_rows.append({
                "advisor_id": str(advisor.user_id),
                "advisor_name": advisor.user.full_name,
                "presented": group_slots.filter(
                    status=SessionSlot.Status.PRESENTED
                ).count(),
                "total": group_slots.count(),
                "missed": group_slots.filter(
                    status=SessionSlot.Status.MISSED
                ).count(),
            })

        counts = list(
            slots.values("intern_id")
            .annotate(
                presented_count=Count(
                    "id",
                    filter=Q(status=SessionSlot.Status.PRESENTED),
                )
            )
            .values_list("presented_count", flat=True)
        )

        if counts:
            average = sum(counts) / len(counts)
            spread = max(counts) - min(counts)
            fairness_score = max(
                0,
                min(100, round(100 - (spread / max(average, 1)) * 25)),
            )
        else:
            fairness_score = 100

        return Response({
            "cycle": RotationCycleSerializer(cycle).data,
            "summary": {
                "interns_in_rotation": interns.count(),
                "presented": slots.filter(
                    status=SessionSlot.Status.PRESENTED
                ).count(),
                "total_slots": slots.count(),
                "missed_sessions": slots.filter(
                    status=SessionSlot.Status.MISSED
                ).count(),
                "fairness_score": fairness_score,
            },
            "participation_by_advisor": group_rows,
        })
WEEK_KEY_RE = re.compile(r"^(\d{4})-W(\d{2})$")
MONTH_KEY_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
MAX_HABITS_PER_MONTH = 10

ALLOWED_PRESENTATION_RESULTS = {
    PresentationRecord.Stage.INTERNAL: (
        PresentationRecord.Status.SELECTED_FOR_MOCK,
        PresentationRecord.Status.NEEDS_IMPROVEMENT,
    ),
    PresentationRecord.Stage.MOCK: (
        PresentationRecord.Status.READY_FOR_TECHSPARK,
        PresentationRecord.Status.NEEDS_IMPROVEMENT,
    ),
    PresentationRecord.Stage.TECHSPARK: (
        PresentationRecord.Status.COMPLETED,
    ),
}


def parse_week_key(raw_value=None):
    """Parse an ISO week key (YYYY-Www), defaulting to the current ISO week."""
    if not raw_value:
        iso_year, iso_week, _ = timezone.localdate().isocalendar()
        week_key = f"{iso_year}-W{iso_week:02d}"
    else:
        week_key = str(raw_value).strip().upper()

    match = WEEK_KEY_RE.match(week_key)
    if not match:
        raise ValidationError({"week_key": "Use YYYY-Www format (e.g. 2026-W51)."})

    year = int(match.group(1))
    week_number = int(match.group(2))
    try:
        week_start = date.fromisocalendar(year, week_number, 1)
        week_end = date.fromisocalendar(year, week_number, 7)
    except ValueError:
        raise ValidationError({"week_key": "Invalid ISO calendar week."})

    date_range = (
        f"{week_start.strftime('%b')} {week_start.day} – "
        f"{week_end.strftime('%b')} {week_end.day}, {week_end.year}"
    )
    return week_key, week_number, date_range


def parse_month_key(raw_value, field="month_key"):
    """Validate a YYYY-MM month string."""
    value = str(raw_value or "").strip()
    if not MONTH_KEY_RE.match(value):
        raise ValidationError({field: "Use YYYY-MM format."})
    return value


def parse_optional_date(raw_value, field="date"):
    """Parse an optional YYYY-MM-DD date; treat blank/None as None."""
    if raw_value in (None, ""):
        return None
    parsed = parse_date(str(raw_value).strip())
    if not parsed:
        raise ValidationError({field: "Use YYYY-MM-DD."})
    return parsed


def _fetch_scrum_allocation(week_key=None, pk=None):
    qs = ScrumAllocation.objects.select_related("generated_by").prefetch_related(
        "teams__advisor__user",
        "teams__leader",
        "teams__members__intern_profile",
    )
    if pk is not None:
        return qs.get(pk=pk)
    return qs.filter(week_key=week_key).first()


def _build_advisor_grouped_scrum_teams(allocation):
    profiles = list(
        InternProfile.objects.filter(
            active=True,
            user__is_active=True,
        )
        .select_related("user", "advisor__user")
        .order_by("advisor__queue_order", "rotation_order", "user__first_name")
    )
    total = len(profiles)
    if total == 0:
        raise ValidationError({
            "detail": "No active interns available to generate teams."
        })

    grouped = {}
    group_order = []
    for profile in profiles:
        adv_key = profile.advisor_id if profile.advisor_id else "__none__"
        if adv_key not in grouped:
            grouped[adv_key] = (profile.advisor, [])
            group_order.append(adv_key)
        grouped[adv_key][1].append(profile.user)

    # Sort advisor groups by queue_order, keeping unassigned interns last
    group_order.sort(
        key=lambda k: (
            1 if k == "__none__" else 0,
            grouped[k][0].queue_order if grouped[k][0] else 9999,
        )
    )

    team_position = 1
    for adv_key in group_order:
        advisor_profile, users = grouped[adv_key]
        random.shuffle(users)
        group_total = len(users)
        group_teams = max(1, math.ceil(group_total / 6))
        base_size = group_total // group_teams
        extra_count = group_total % group_teams

        cursor = 0
        for idx in range(group_teams):
            size = base_size + (1 if idx < extra_count else 0)
            members = users[cursor : cursor + size]
            cursor += size
            leader = random.choice(members)

            team = ScrumTeam.objects.create(
                allocation=allocation,
                advisor=advisor_profile,
                position=team_position,
                name=f"Team {team_position:02d}",
                leader=leader,
            )
            team.members.set(members)
            team_position += 1

    return total, team_position - 1


class ScrumTeamsView(APIView):
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        week_key, _, _ = parse_week_key(request.query_params.get("week"))
        allocation = _fetch_scrum_allocation(week_key=week_key)
        if not allocation:
            return Response(None)
        return Response(ScrumAllocationSerializer(allocation).data)


class ScrumGenerateView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def post(self, request):
        raw_week = request.data.get("week_key") or request.data.get("weekKey")
        week_key, week_number, date_range = parse_week_key(raw_week)
        regenerate = parse_bool(request.data.get("regenerate", False), "regenerate")

        try:
            with transaction.atomic():
                existing = ScrumAllocation.objects.filter(week_key=week_key).first()
                if existing:
                    if not regenerate:
                        raise ValidationError({
                            "week_key": f"Teams have already been generated for Week {week_number}."
                        })
                    existing.delete()

                allocation = ScrumAllocation.objects.create(
                    week_key=week_key,
                    week_number=week_number,
                    date_range=date_range,
                    total_students=0,
                    generated_by=request.user,
                )
                total, team_count = _build_advisor_grouped_scrum_teams(allocation)
                allocation.total_students = total
                allocation.save(update_fields=("total_students",))
        except IntegrityError:
            raise ValidationError({
                "week_key": f"Teams have already been generated for Week {week_number}."
            })

        record_audit(
            request.user,
            "scrum.regenerated" if regenerate else "scrum.generated",
            "scrum_allocation",
            allocation.pk,
            after={
                "week_key": week_key,
                "total_students": total,
                "team_count": team_count,
            },
        )

        allocation = _fetch_scrum_allocation(pk=allocation.pk)
        return Response(
            ScrumAllocationSerializer(allocation).data,
            status=status.HTTP_201_CREATED,
        )


class ScrumAssignNewView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def post(self, request):
        raw_week = request.data.get("week_key") or request.data.get("weekKey")
        week_key, week_number, _ = parse_week_key(raw_week)

        with transaction.atomic():
            allocation = (
                ScrumAllocation.objects.select_for_update()
                .filter(week_key=week_key)
                .first()
            )
            if not allocation:
                raise ValidationError({
                    "week_key": f"No Scrum teams have been generated for Week {week_number} yet."
                })

            assigned_ids = set(
                ScrumTeam.objects.filter(allocation=allocation).values_list(
                    "members__id", flat=True
                )
            )
            assigned_ids.discard(None)

            unassigned_profiles = list(
                InternProfile.objects.filter(
                    active=True,
                    user__is_active=True,
                )
                .exclude(user_id__in=assigned_ids)
                .select_related("user", "advisor__user")
                .order_by("advisor__queue_order", "rotation_order", "user__first_name")
            )
            if not unassigned_profiles:
                raise ValidationError({
                    "detail": "All active interns are already assigned to Scrum teams for this week."
                })

            teams = list(
                ScrumTeam.objects.filter(allocation=allocation)
                .annotate(member_count=Count("members"))
                .prefetch_related("members__intern_profile")
                .order_by("position")
            )
            next_position = max((t.position for t in teams), default=0) + 1

            added_count = 0
            for profile in unassigned_profiles:
                matching = [
                    t for t in teams if t.advisor_id == profile.advisor_id
                ]
                if not matching:
                    # Legacy allocations created before ScrumTeam.advisor existed have advisor_id=None.
                    matching = [
                        t
                        for t in teams
                        if t.advisor_id is None
                        and any(
                            getattr(m, "intern_profile", None)
                            and m.intern_profile.advisor_id == profile.advisor_id
                            for m in t.members.all()
                        )
                    ]
                if not matching:
                    legacy_pool = [t for t in teams if t.advisor_id is None]
                    if legacy_pool and all(t.advisor_id is None for t in teams):
                        matching = legacy_pool

                if matching:
                    # Pick the team under the same advisor with room / fewest members.
                    target_team = min(
                        matching,
                        key=lambda t: (t.member_count, t.position),
                    )
                    target_team.members.add(profile.user)
                    target_team.member_count += 1
                else:
                    target_team = ScrumTeam.objects.create(
                        allocation=allocation,
                        advisor=profile.advisor,
                        position=next_position,
                        name=f"Team {next_position:02d}",
                        leader=profile.user,
                    )
                    target_team.members.add(profile.user)
                    target_team.member_count = 1
                    teams.append(target_team)
                    next_position += 1

                added_count += 1
                create_notice(
                    profile.user,
                    f"Added to Morning Scrum {target_team.name}",
                    f"Week {allocation.week_number} · {allocation.date_range}",
                    "/scrum",
                )

            total_members = (
                User.objects.filter(scrum_teams__allocation=allocation)
                .distinct()
                .count()
            )
            allocation.total_students = total_members
            allocation.save(update_fields=("total_students",))

        record_audit(
            request.user,
            "scrum.interns_assigned",
            "scrum_allocation",
            allocation.pk,
            after={"week_key": week_key, "added_count": added_count},
        )

        allocation = _fetch_scrum_allocation(pk=allocation.pk)
        return Response(ScrumAllocationSerializer(allocation).data)


class ScrumTeamUpdateView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def patch(self, request, team_id):
        team = get_object_or_404(
            ScrumTeam.objects.select_related("allocation", "advisor__user").prefetch_related(
                "members__intern_profile"
            ),
            pk=team_id,
        )
        if request.user.role == User.Role.ADVISOR:
            is_advisor_team = team.advisor_id == request.user.pk or any(
                getattr(m, "intern_profile", None)
                and m.intern_profile.advisor_id == request.user.pk
                for m in team.members.all()
            )
            if not is_advisor_team:
                raise PermissionDenied("You can only edit Scrum teams in your own advisor group.")

        with transaction.atomic():
            team = ScrumTeam.objects.select_for_update().get(pk=team.pk)
            allocation = ScrumAllocation.objects.select_for_update().get(pk=team.allocation_id)

            if "name" in request.data:
                clean_name = str(request.data.get("name") or "").strip()
                if not clean_name:
                    raise ValidationError({"name": "Provide a team name."})
                team.name = clean_name[:40]

            raw_members = request.data.get("member_ids") or request.data.get("memberIds")
            if raw_members is not None:
                if not isinstance(raw_members, list) or len(raw_members) == 0:
                    raise ValidationError({"member_ids": "Select at least one team member."})
                member_uuids = [parse_uuid(uid, "member_ids") for uid in raw_members]
                members_qs = InternProfile.objects.filter(
                    user_id__in=member_uuids,
                    active=True,
                    user__is_active=True,
                ).select_related("user")
                if request.user.role == User.Role.ADVISOR:
                    members_qs = members_qs.filter(advisor__user=request.user)
                elif team.advisor_id:
                    invalid_other_advisor = members_qs.exclude(advisor_id=team.advisor_id).exists()
                    if invalid_other_advisor:
                        raise ValidationError({
                            "member_ids": "All members in this Scrum team must belong to the same advisor."
                        })
                profiles = list(members_qs)
                if len(profiles) != len(set(member_uuids)):
                    raise ValidationError({"member_ids": "One or more selected interns are invalid for this team."})
                selected_users = [p.user for p in profiles]
                moved_ids = {u.pk for u in selected_users}
                # Remove selected interns from any other team in the same week before assigning here.
                for other_team in ScrumTeam.objects.filter(allocation=allocation).exclude(pk=team.pk):
                    other_team.members.remove(*selected_users)
                    if other_team.leader_id in moved_ids:
                        replacement = other_team.members.first()
                        if replacement:
                            other_team.leader = replacement
                            other_team.save(update_fields=("leader",))
                team.members.set(selected_users)
            else:
                selected_users = list(team.members.all())

            raw_leader = request.data.get("leader_id") or request.data.get("leaderId")
            if raw_leader is not None:
                leader_uuid = parse_uuid(raw_leader, "leader_id")
                if not any(u.pk == leader_uuid for u in selected_users):
                    raise ValidationError({"leader_id": "Scrum leader must be a member of the team."})
                team.leader_id = leader_uuid
            elif team.leader_id not in {u.pk for u in selected_users} and selected_users:
                team.leader = selected_users[0]

            team.save()
            allocation.total_students = (
                User.objects.filter(scrum_teams__allocation=allocation).distinct().count()
            )
            allocation.save(update_fields=("total_students",))

        record_audit(
            request.user,
            "scrum.team_updated",
            "scrum_team",
            team.pk,
            after={"name": team.name, "leader_id": str(team.leader_id)},
        )
        refreshed = _fetch_scrum_allocation(pk=allocation.pk)
        return Response(ScrumAllocationSerializer(refreshed).data)


class PresentationViewSet(viewsets.ModelViewSet):
    serializer_class = PresentationRecordSerializer
    permission_classes = (IsAuthenticated,)
    http_method_names = ("get", "post", "delete", "head", "options")

    def get_queryset(self):
        queryset = PresentationRecord.objects.select_related(
            "intern__intern_profile__advisor__user",
        ).prefetch_related("history__evaluated_by")

        if self.request.user.role == User.Role.ADMIN:
            return queryset
        if self.request.user.role == User.Role.ADVISOR:
            return queryset.filter(
                intern__intern_profile__advisor__user=self.request.user
            )
        return queryset.filter(intern=self.request.user)

    def create(self, request, *args, **kwargs):
        if request.user.role not in (User.Role.ADMIN, User.Role.ADVISOR):
            raise PermissionDenied(
                "Only advisors and administrators can manage presentations."
            )

        intern_id = request.data.get("intern_id") or request.data.get("internId")
        if not intern_id:
            raise ValidationError({"intern_id": "Choose an intern to add."})

        intern = get_object_or_404(
            User,
            pk=parse_uuid(intern_id, "intern_id"),
            role=User.Role.INTERN,
            is_active=True,
        )
        profile = InternProfile.objects.filter(user=intern).first()
        if not profile or not profile.active:
            raise ValidationError({"intern_id": "Choose an active intern."})
        if not user_can_manage_intern(request.user, intern):
            raise PermissionDenied(
                "You can only add students in your own advisor group."
            )

        if PresentationRecord.objects.filter(intern=intern).exists():
            raise ValidationError({
                "intern_id": f"{intern.full_name} is already in the presentation pipeline."
            })

        raw_topic = request.data.get("topic")
        topic = str(raw_topic).strip() if raw_topic is not None else ""
        if not topic:
            topic = "Technical Presentation"

        raw_date = request.data.get("scheduled_date")
        if raw_date is None:
            raw_date = request.data.get("scheduledDate")
        scheduled_date = parse_optional_date(raw_date, "scheduled_date")

        record = PresentationRecord.objects.create(
            intern=intern,
            topic=topic,
            stage=PresentationRecord.Stage.INTERNAL,
            status=(
                PresentationRecord.Status.SCHEDULED
                if scheduled_date
                else PresentationRecord.Status.NOT_STARTED
            ),
            scheduled_date=scheduled_date,
            created_by=request.user,
        )

        if scheduled_date:
            create_notice(
                intern,
                "Your presentation is scheduled",
                f"{record.stage} · {scheduled_date} · {record.topic}",
                "/presentation",
            )

        record_audit(
            request.user,
            "presentation.created",
            "presentation_record",
            record.pk,
            after={
                "intern_id": str(intern.pk),
                "stage": record.stage,
                "status": record.status,
            },
        )

        record = self.get_queryset().get(pk=record.pk)
        return Response(
            PresentationRecordSerializer(record).data,
            status=status.HTTP_201_CREATED,
        )

    def destroy(self, request, *args, **kwargs):
        if request.user.role not in (User.Role.ADMIN, User.Role.ADVISOR):
            raise PermissionDenied(
                "Only advisors and administrators can manage presentations."
            )
        record = self.get_object()
        if not user_can_manage_intern(request.user, record.intern):
            raise PermissionDenied(
                "You can only remove students in your own advisor group."
            )

        record_id = record.pk
        before = {
            "intern_id": str(record.intern_id),
            "stage": record.stage,
            "status": record.status,
        }
        record.delete()

        record_audit(
            request.user,
            "presentation.deleted",
            "presentation_record",
            record_id,
            before=before,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class PresentationScheduleView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def post(self, request, pk):
        record = get_object_or_404(
            PresentationRecord.objects.select_related("intern"),
            pk=pk,
        )
        if not user_can_manage_intern(request.user, record.intern):
            raise PermissionDenied(
                "You can only schedule students in your own advisor group."
            )

        if record.status == PresentationRecord.Status.COMPLETED:
            raise ValidationError("Completed presentations cannot be rescheduled.")

        scheduled_date = parse_optional_date(request.data.get("date"), "date")
        if not scheduled_date:
            raise ValidationError({"date": "Please choose a presentation date."})

        raw_retake = request.data.get("is_retake")
        if raw_retake is None:
            raw_retake = request.data.get("isRetake", False)
        is_retake = parse_bool(raw_retake, "is_retake")

        if (
            record.stage == PresentationRecord.Stage.TECHSPARK
            and scheduled_date.weekday() != 2
        ):
            raise ValidationError({
                "date": "TechSpark presentations can only be scheduled on a Wednesday."
            })

        if not is_retake and record.scheduled_date == scheduled_date:
            raise ValidationError({
                "date": "This intern is already scheduled on that date."
            })

        before = {
            "status": record.status,
            "scheduled_date": record.scheduled_date.isoformat() if record.scheduled_date else None,
            "retake_date": record.retake_date.isoformat() if record.retake_date else None,
        }

        if is_retake:
            record.status = PresentationRecord.Status.RETAKE_SCHEDULED
            record.retake_date = scheduled_date
        else:
            record.status = PresentationRecord.Status.SCHEDULED
            record.scheduled_date = scheduled_date
            record.retake_date = None
        record.save(
            update_fields=("status", "scheduled_date", "retake_date", "updated_at")
        )

        create_notice(
            record.intern,
            "Your presentation schedule updated",
            f"{record.stage} · {scheduled_date} ({record.status})",
            "/presentation",
        )
        record_audit(
            request.user,
            "presentation.scheduled",
            "presentation_record",
            record.pk,
            before=before,
            after={
                "status": record.status,
                "scheduled_date": record.scheduled_date.isoformat() if record.scheduled_date else None,
                "retake_date": record.retake_date.isoformat() if record.retake_date else None,
            },
        )

        record = (
            PresentationRecord.objects.select_related(
                "intern__intern_profile__advisor__user"
            )
            .prefetch_related("history__evaluated_by")
            .get(pk=record.pk)
        )
        return Response(PresentationRecordSerializer(record).data)


class PresentationEvaluateView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def post(self, request, pk):
        record = get_object_or_404(
            PresentationRecord.objects.select_related("intern"),
            pk=pk,
        )
        if not user_can_manage_intern(request.user, record.intern):
            raise PermissionDenied(
                "You can only evaluate students in your own advisor group."
            )

        if record.status == PresentationRecord.Status.COMPLETED:
            raise ValidationError("Completed presentations cannot be re-evaluated.")

        result = str(request.data.get("result", "")).strip()
        allowed = ALLOWED_PRESENTATION_RESULTS.get(record.stage, ())
        if result not in allowed:
            raise ValidationError({
                "result": f"Invalid transition '{result}' for {record.stage}."
            })

        raw_feedback = request.data.get("feedback", "")
        feedback = "" if raw_feedback is None else str(raw_feedback).strip()

        raw_next_date = request.data.get("next_date")
        if raw_next_date is None:
            raw_next_date = request.data.get("nextDate")
        next_date = parse_optional_date(raw_next_date, "next_date")

        if (
            result == PresentationRecord.Status.READY_FOR_TECHSPARK
            and next_date
            and next_date.weekday() != 2
        ):
            raise ValidationError({
                "next_date": "TechSpark presentations can only be scheduled on a Wednesday."
            })

        before = {"stage": record.stage, "status": record.status}

        with transaction.atomic():
            record = PresentationRecord.objects.select_for_update().get(pk=record.pk)
            eval_stage = record.stage
            eval_scheduled_date = record.retake_date or record.scheduled_date

            PresentationEvaluation.objects.create(
                presentation=record,
                stage=eval_stage,
                result=result,
                feedback=feedback,
                scheduled_date=eval_scheduled_date,
                evaluated_by=request.user,
            )

            if result == PresentationRecord.Status.SELECTED_FOR_MOCK:
                record.stage = PresentationRecord.Stage.MOCK
                record.status = (
                    PresentationRecord.Status.SCHEDULED
                    if next_date
                    else PresentationRecord.Status.NOT_STARTED
                )
                record.scheduled_date = next_date
                record.retake_date = None
            elif result == PresentationRecord.Status.READY_FOR_TECHSPARK:
                record.stage = PresentationRecord.Stage.TECHSPARK
                record.status = (
                    PresentationRecord.Status.SCHEDULED
                    if next_date
                    else PresentationRecord.Status.READY_FOR_TECHSPARK
                )
                record.scheduled_date = next_date
                record.retake_date = None
            elif result == PresentationRecord.Status.NEEDS_IMPROVEMENT:
                record.status = (
                    PresentationRecord.Status.RETAKE_SCHEDULED
                    if next_date
                    else PresentationRecord.Status.NEEDS_IMPROVEMENT
                )
                record.retake_date = next_date
            elif result == PresentationRecord.Status.COMPLETED:
                record.stage = PresentationRecord.Stage.TECHSPARK
                record.status = PresentationRecord.Status.COMPLETED
                record.completed_at = timezone.now()

            if feedback:
                record.feedback = feedback
            record.save()

        create_notice(
            record.intern,
            f"Presentation evaluation: {result}",
            feedback or f"{record.stage} · {record.status}",
            "/presentation",
        )
        record_audit(
            request.user,
            "presentation.evaluated",
            "presentation_record",
            record.pk,
            before=before,
            after={"stage": record.stage, "status": record.status, "result": result},
        )

        record = (
            PresentationRecord.objects.select_related(
                "intern__intern_profile__advisor__user"
            )
            .prefetch_related("history__evaluated_by")
            .get(pk=record.pk)
        )
        return Response(PresentationRecordSerializer(record).data)


class HabitViewSet(viewsets.ModelViewSet):
    serializer_class = HabitSerializer
    permission_classes = (IsAuthenticated,)
    http_method_names = ("get", "post", "patch", "delete", "head", "options")

    def _ensure_intern(self):
        if self.request.user.role != User.Role.INTERN:
            raise PermissionDenied(
                "Personal habits are only accessible to logged-in interns."
            )

    def get_queryset(self):
        self._ensure_intern()
        queryset = Habit.objects.filter(intern=self.request.user).prefetch_related(
            "completions"
        )
        month = self.request.query_params.get("month")
        if month:
            queryset = queryset.filter(month_key=parse_month_key(month, "month"))
        return queryset

    def create(self, request, *args, **kwargs):
        self._ensure_intern()
        raw_month = request.data.get("month_key") or request.data.get("monthKey")
        month_key = parse_month_key(raw_month, "month_key")

        name = str(request.data.get("name", "")).strip()
        if not name:
            raise ValidationError({"name": "Please enter a habit name."})
        if len(name) > 80:
            raise ValidationError({"name": "Habit name cannot exceed 80 characters."})

        raw_desc = request.data.get("description", "")
        description = "" if raw_desc is None else str(raw_desc).strip()
        if len(description) > 140:
            raise ValidationError({
                "description": "Description cannot exceed 140 characters."
            })

        with transaction.atomic():
            existing_count = Habit.objects.filter(
                intern=request.user,
                month_key=month_key,
            ).count()
            if existing_count >= MAX_HABITS_PER_MONTH:
                raise ValidationError({
                    "detail": (
                        f"Monthly limit of {MAX_HABITS_PER_MONTH} habits "
                        "reached for this month."
                    )
                })

            habit = Habit.objects.create(
                intern=request.user,
                month_key=month_key,
                name=name,
                description=description,
            )

        habit = self.get_queryset().get(pk=habit.pk)
        return Response(
            HabitSerializer(habit).data,
            status=status.HTTP_201_CREATED,
        )

    def partial_update(self, request, *args, **kwargs):
        habit = self.get_object()

        if "name" in request.data:
            name = str(request.data.get("name") or "").strip()
            if not name:
                raise ValidationError({"name": "Please enter a habit name."})
            if len(name) > 80:
                raise ValidationError({"name": "Habit name cannot exceed 80 characters."})
            habit.name = name

        if "description" in request.data:
            raw_desc = request.data["description"]
            description = "" if raw_desc is None else str(raw_desc).strip()
            if len(description) > 140:
                raise ValidationError({
                    "description": "Description cannot exceed 140 characters."
                })
            habit.description = description

        habit.save()
        habit = self.get_queryset().get(pk=habit.pk)
        return Response(HabitSerializer(habit).data)


class HabitToggleView(APIView):
    permission_classes = (IsAuthenticated,)

    def post(self, request, pk):
        if request.user.role != User.Role.INTERN:
            raise PermissionDenied(
                "Personal habits are only accessible to logged-in interns."
            )

        habit = get_object_or_404(Habit, pk=pk, intern=request.user)
        raw_date = request.data.get("date_key") or request.data.get("dateKey")
        parsed_date = parse_optional_date(raw_date, "date_key")
        if not parsed_date:
            raise ValidationError({"date_key": "Invalid date."})

        if parsed_date > timezone.localdate():
            raise ValidationError({
                "date_key": "Future dates cannot be marked as completed."
            })

        if parsed_date.strftime("%Y-%m") != habit.month_key:
            raise ValidationError({
                "date_key": "Date does not belong to this habit month."
            })

        with transaction.atomic():
            existing = HabitCompletion.objects.filter(
                habit=habit,
                date=parsed_date,
            ).first()
            if existing:
                existing.delete()
            else:
                HabitCompletion.objects.create(habit=habit, date=parsed_date)
            habit.save(update_fields=("updated_at",))

        habit = Habit.objects.prefetch_related("completions").get(pk=habit.pk)
        return Response(HabitSerializer(habit).data)


def _resolve_requeue_attendance_date(user, target_slots, requested_date=None):
    allowed_ids = _active_intern_profiles_for_user(user).values_list("user_id", flat=True)
    if requested_date and Attendance.objects.filter(date=requested_date, intern_id__in=allowed_ids).exists():
        return requested_date
    today = timezone.localdate()
    if Attendance.objects.filter(date=today, intern_id__in=allowed_ids).exists():
        return today
    for slot in target_slots:
        slot_date = parse_date(slot["date"])
        if slot_date and Attendance.objects.filter(date=slot_date, intern_id__in=allowed_ids).exists():
            return slot_date
    return requested_date or today


def _get_requeue_data(user, attendance_date=None):
    """Build Postponed & Needs Improvement queue items (or present fallback) scoped by role."""
    postponed_qs = SessionSlot.objects.filter(
        status=SessionSlot.Status.POSTPONED,
    ).select_related("day", "intern__intern_profile__advisor__user").order_by(
        "day__date", "position"
    )

    needs_imp_qs = PresentationRecord.objects.filter(
        status=PresentationRecord.Status.NEEDS_IMPROVEMENT,
    ).select_related("intern__intern_profile__advisor__user").order_by("-updated_at")

    if user.role == User.Role.ADVISOR:
        postponed_qs = postponed_qs.filter(
            Q(intern__intern_profile__advisor__user=user) | Q(intern__isnull=True)
        )
        needs_imp_qs = needs_imp_qs.filter(
            intern__intern_profile__advisor__user=user
        )

    candidates_by_id = {}

    def ensure_candidate(intern):
        if not intern or not intern.is_active:
            return None
        profile = getattr(intern, "intern_profile", None)
        if not profile or not profile.active:
            return None
        key = str(intern.pk)
        if key not in candidates_by_id:
            candidates_by_id[key] = {
                "intern_id": key,
                "intern_name": intern.full_name,
                "intern_email": intern.email,
                "advisor_id": str(profile.advisor_id) if profile.advisor_id else None,
                "advisor_name": (
                    profile.advisor.user.full_name if profile.advisor_id else None
                ),
                "sources": [],
            }
        return candidates_by_id[key]

    postponed_slots = []
    for slot in postponed_qs:
        profile = (
            getattr(slot.intern, "intern_profile", None) if slot.intern_id else None
        )
        postponed_slots.append({
            "slot_id": str(slot.pk),
            "session_id": str(slot.day_id),
            "date": slot.day.date.isoformat(),
            "position": slot.position,
            "type": slot.type,
            "day_status": slot.day.status,
            "intern_id": str(slot.intern_id) if slot.intern_id else None,
            "intern_name": slot.intern.full_name if slot.intern_id else None,
            "advisor_name": (
                profile.advisor.user.full_name
                if profile and profile.advisor_id
                else None
            ),
            "note": slot.note,
        })
        candidate = ensure_candidate(slot.intern)
        if candidate:
            candidate["sources"].append({
                "kind": "postponed",
                "label": f"Postponed · {slot.day.date.isoformat()} ({slot.type})",
                "slot_id": str(slot.pk),
                "session_id": str(slot.day_id),
                "date": slot.day.date.isoformat(),
            })

    needs_improvement = []
    for rec in needs_imp_qs:
        profile = getattr(rec.intern, "intern_profile", None)
        needs_improvement.append({
            "id": str(rec.pk),
            "intern_id": str(rec.intern_id),
            "intern_name": rec.intern.full_name,
            "intern_email": rec.intern.email,
            "advisor_name": (
                profile.advisor.user.full_name
                if profile and profile.advisor_id
                else None
            ),
            "stage": rec.stage,
            "topic": rec.topic,
            "feedback": rec.feedback,
            "updated_at": rec.updated_at,
        })
        candidate = ensure_candidate(rec.intern)
        if candidate:
            candidate["sources"].append({
                "kind": "needs_improvement",
                "label": f"Needs Improvement · {rec.stage}",
                "presentation_id": str(rec.pk),
                "stage": rec.stage,
            })

    target_qs = (
        SessionSlot.objects.filter(
            Q(status=SessionSlot.Status.POSTPONED) | Q(intern__isnull=True)
        )
        .exclude(day__status=SessionDay.Status.LOCKED)
        .exclude(day__day_type=SessionDay.DayType.HOLIDAY)
        .select_related("day", "intern__intern_profile")
        .order_by("day__date", "position")
    )
    if user.role == User.Role.ADVISOR:
        target_qs = target_qs.filter(
            Q(intern__isnull=True) | Q(intern__intern_profile__advisor__user=user)
        )

    target_slots = [
        {
            "slot_id": str(s.pk),
            "session_id": str(s.day_id),
            "date": s.day.date.isoformat(),
            "day_type": s.day.get_day_type_display(),
            "position": s.position,
            "type": s.type,
            "status": s.get_status_display(),
            "intern_id": str(s.intern_id) if s.intern_id else None,
            "intern_name": s.intern.full_name if s.intern_id else None,
        }
        for s in target_qs
        if s.day.status != SessionDay.Status.COMPLETED
        or s.status == SessionSlot.Status.POSTPONED
    ]

    requeue_candidates = list(candidates_by_id.values())
    resolved_att_date = _resolve_requeue_attendance_date(user, target_slots, attendance_date)
    present_user_ids = set(
        Attendance.objects.filter(date=resolved_att_date, present=True)
        .values_list("intern_id", flat=True)
    )
    present_candidates = [
        {
            "intern_id": str(profile.user_id),
            "intern_name": profile.user.full_name,
            "intern_email": profile.user.email,
            "advisor_id": str(profile.advisor_id) if profile.advisor_id else None,
            "advisor_name": (
                profile.advisor.user.full_name if profile.advisor_id else None
            ),
            "sources": [
                {
                    "kind": "present",
                    "label": f"Present · {resolved_att_date.isoformat()}",
                    "date": resolved_att_date.isoformat(),
                }
            ],
        }
        for profile in _active_intern_profiles_for_user(user)
        if profile.user_id in present_user_ids
    ]

    pool_mode = "requeue" if requeue_candidates else "present"
    candidates = requeue_candidates if requeue_candidates else present_candidates

    return {
        "candidates": candidates,
        "requeue_candidates": requeue_candidates,
        "present_candidates": present_candidates,
        "pool_mode": pool_mode,
        "attendance_date": resolved_att_date.isoformat(),
        "postponed_slots": postponed_slots,
        "needs_improvement": needs_improvement,
        "target_slots": target_slots,
    }


class RequeueListView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def get(self, request):
        raw_date = request.query_params.get("date")
        parsed_date = _parse_optional_attendance_date(raw_date) if raw_date else None
        return Response(_get_requeue_data(request.user, attendance_date=parsed_date))


class RequeuePickView(APIView):
    permission_classes = (IsAdvisorOrAdmin,)

    def post(self, request):
        session_id = parse_uuid(
            request.data.get("session_id") or request.data.get("sessionId"),
            "session_id",
        )
        slot_id = parse_uuid(
            request.data.get("slot_id") or request.data.get("slotId"),
            "slot_id",
        )
        day, slot = get_day_and_slot(session_id, slot_id)
        ensure_manager(request.user, day)
        ensure_day_editable(day, slot)

        if slot.status not in (
            SessionSlot.Status.OPEN,
            SessionSlot.Status.POSTPONED,
        ) and slot.intern_id is not None:
            raise ValidationError(
                "Pick into a postponed slot or an unassigned open slot."
            )

        if slot.intern_id and not user_can_manage_intern(request.user, slot.intern):
            raise PermissionDenied(
                "You can only reassign postponed slots in your own group."
            )

        queue_data = _get_requeue_data(request.user, attendance_date=day.date)
        requeue_ids = {
            uuid.UUID(item["intern_id"]) for item in queue_data["requeue_candidates"]
        }
        present_ids = {
            uuid.UUID(item["intern_id"]) for item in queue_data["present_candidates"]
        }
        has_postponed = bool(queue_data["postponed_slots"])
        eligible_ids = (
            requeue_ids
            if (requeue_ids and has_postponed)
            else (requeue_ids | present_ids)
        )
        if not eligible_ids:
            raise ValidationError(
                "No postponed students found and no interns are marked present. Mark attendance first."
            )

        raw_intern_id = request.data.get("intern_id") or request.data.get("internId")
        if raw_intern_id:
            intern_uuid = parse_uuid(raw_intern_id, "intern_id")
            intern = get_object_or_404(
                User,
                pk=intern_uuid,
                role=User.Role.INTERN,
                is_active=True,
            )
            if not user_can_manage_intern(request.user, intern):
                raise PermissionDenied(
                    "Advisors can only pick interns in their own group."
                )
            if intern_uuid not in eligible_ids:
                raise ValidationError({
                    "intern_id": "Choose an intern from the postponed/needs-improvement queue or present list."
                })
        else:
            assigned_on_day = set(
                day.slots.exclude(intern__isnull=True)
                .exclude(pk=slot.pk)
                .values_list("intern_id", flat=True)
            )
            primary_pool = requeue_ids if requeue_ids else present_ids
            pool_ids = [uid for uid in primary_pool if uid not in assigned_on_day]
            if not pool_ids and not has_postponed and present_ids:
                pool_ids = [uid for uid in present_ids if uid not in assigned_on_day]
            if not pool_ids:
                raise ValidationError(
                    "All eligible interns already have a slot on this day."
                )
            chosen_id = random.choice(pool_ids)
            intern = get_object_or_404(User, pk=chosen_id)

        old_intern = slot.intern
        was_completed_day = day.status == SessionDay.Status.COMPLETED
        try:
            with transaction.atomic():
                slot = SessionSlot.objects.select_for_update().get(pk=slot.pk)
                slot.intern = intern
                slot.status = SessionSlot.Status.ASSIGNED
                slot.assigned_by = request.user
                slot.save(update_fields=("intern", "status", "assigned_by", "updated_at"))
                if was_completed_day:
                    day.status = SessionDay.Status.PLANNING
                    day.save(update_fields=("status", "updated_at"))
        except IntegrityError:
            raise ValidationError(
                {"intern_id": "This intern already has a slot on that day."}
            )

        if old_intern and old_intern.pk != intern.pk:
            create_notice(
                old_intern,
                "Your postponed slot was reassigned",
                f"{day.date} · {slot.type}",
                "/sessions",
            )
        create_notice(
            intern,
            "You were picked for a postponed morning session slot",
            f"{day.date} · {slot.type}",
            "/sessions",
        )
        record_audit(
            request.user,
            "requeue.picked",
            "session_slot",
            slot.pk,
            after={
                "intern_id": str(intern.pk),
                "mode": "manual" if raw_intern_id else "random",
            },
            reason=request.data.get("reason", ""),
        )

        return Response({
            "slot": SessionSlotSerializer(slot, context={"request": request}).data,
            "picked_intern_id": str(intern.pk),
            "picked_intern_name": intern.full_name,
        })
