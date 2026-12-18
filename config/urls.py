from django.contrib import admin
from django.urls import include, path
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import (
    TokenBlacklistView,
    TokenObtainPairView,
    TokenRefreshView,
)

from hub.views import (
    AcknowledgeSlotView,
    AdvisorOrderView,
    AdvisorViewSet,
    AnalyticsView,
    AssignSlotView,
    AuditLogView,
    AutoFillNextDayView,
    AutoFillSessionView,
    CompleteSlotView,
    CurrentUserView,
    DailyAttendanceView,
    ExtensionDecisionView,
    ExtensionRequestViewSet,
    GenerateSessionsView,
    HabitToggleView,
    HabitViewSet,
    HolidayViewSet,
    ImportInternsView,
    InternViewSet,
    SessionLockView,
    NotificationListView,
    NotificationReadAllView,
    NotificationReadView,
    PickerAttendanceView,
    PickerConfirmView,
    PickerSpinView,
    PickerStateView,
    PickerUndoView,
    PresentationEvaluateView,
    PresentationScheduleView,
    PresentationViewSet,
    RequeueListView,
    RequeuePickView,
    RescheduleSessionView,
    ScrumAssignNewView,
    ScrumGenerateView,
    ScrumTeamUpdateView,
    ScrumTeamsView,
    SessionDayViewSet,
    SessionUnlockView,
    SettingsView,
    SwapAssignmentsView,
)


router = DefaultRouter()
router.register("sessions", SessionDayViewSet, basename="session")
router.register("extensions", ExtensionRequestViewSet, basename="extension")
router.register("advisors", AdvisorViewSet, basename="advisor")
router.register("interns", InternViewSet, basename="intern")
router.register("holidays", HolidayViewSet, basename="holiday")
router.register("presentations", PresentationViewSet, basename="presentation")
router.register("habits", HabitViewSet, basename="habit")


urlpatterns = [
    path("admin/", admin.site.urls),

    path("api/auth/token/", TokenObtainPairView.as_view(), name="token"),
    path("api/auth/token/refresh/", TokenRefreshView.as_view(), name="token_refresh"),
    path("api/auth/logout/", TokenBlacklistView.as_view(), name="logout"),
    path("api/auth/me/", CurrentUserView.as_view(), name="current_user"),

    path("api/sessions/generate/", GenerateSessionsView.as_view(), name="generate_sessions"),
    path("api/sessions/auto-fill-next/", AutoFillNextDayView.as_view(), name="auto_fill_next"),
    path("api/advisors/order/", AdvisorOrderView.as_view(), name="advisor_order"),
    path("api/interns/import/", ImportInternsView.as_view(), name="import_interns"),
    path("api/extensions/<uuid:pk>/decision/", ExtensionDecisionView.as_view(), name="extension_decision"),

    path(
        "api/sessions/<uuid:session_id>/slots/<uuid:slot_id>/assign/",
        AssignSlotView.as_view(),
        name="assign_slot",
    ),
    path(
        "api/sessions/<uuid:session_id>/slots/<uuid:slot_id>/acknowledge/",
        AcknowledgeSlotView.as_view(),
        name="acknowledge_slot",
    ),
    path(
        "api/sessions/<uuid:session_id>/slots/<uuid:slot_id>/complete/",
        CompleteSlotView.as_view(),
        name="complete_slot",
    ),
    path("api/sessions/<uuid:session_id>/auto-fill/", AutoFillSessionView.as_view(), name="auto_fill"),
    path("api/sessions/<uuid:session_id>/reschedule/", RescheduleSessionView.as_view(), name="reschedule_session"),
    path("api/sessions/<uuid:session_id>/swap/", SwapAssignmentsView.as_view(), name="swap"),
    path("api/sessions/<uuid:session_id>/lock/", SessionLockView.as_view(), name="lock"),
    path("api/sessions/<uuid:session_id>/unlock/", SessionUnlockView.as_view(), name="unlock"),

    path("api/picker/state/", PickerStateView.as_view(), name="picker_state"),
    path("api/picker/attendance/", PickerAttendanceView.as_view(), name="picker_attendance"),
    path("api/picker/spin/", PickerSpinView.as_view(), name="picker_spin"),
    path("api/picker/confirm/", PickerConfirmView.as_view(), name="picker_confirm"),
    path("api/picker/undo/", PickerUndoView.as_view(), name="picker_undo"),
    path("api/attendance/", DailyAttendanceView.as_view(), name="daily_attendance"),

    path("api/notifications/read-all/", NotificationReadAllView.as_view(), name="notifications_read_all"),
    path("api/notifications/<uuid:pk>/", NotificationReadView.as_view(), name="notification_read"),
    path("api/notifications/", NotificationListView.as_view(), name="notifications"),

    path("api/settings/", SettingsView.as_view(), name="settings"),
    path("api/audit-log/", AuditLogView.as_view(), name="audit_log"),
    path("api/analytics/", AnalyticsView.as_view(), name="analytics"),

    path("api/scrum/teams/", ScrumTeamsView.as_view(), name="scrum_teams"),
    path("api/scrum/teams/generate/", ScrumGenerateView.as_view(), name="scrum_generate"),
    path("api/scrum/teams/assign-new/", ScrumAssignNewView.as_view(), name="scrum_assign_new"),
    path("api/scrum/teams/<uuid:team_id>/", ScrumTeamUpdateView.as_view(), name="scrum_team_update"),

    path(
        "api/presentations/<uuid:pk>/schedule/",
        PresentationScheduleView.as_view(),
        name="presentation_schedule",
    ),
    path(
        "api/presentations/<uuid:pk>/evaluate/",
        PresentationEvaluateView.as_view(),
        name="presentation_evaluate",
    ),

    path("api/habits/<uuid:pk>/toggle/", HabitToggleView.as_view(), name="habit_toggle"),

    path("api/requeue/", RequeueListView.as_view(), name="requeue_list"),
    path("api/requeue/pick/", RequeuePickView.as_view(), name="requeue_pick"),

    path("api/", include(router.urls)),
]