from django.contrib import admin

# Register your models here.
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.forms import UserChangeForm, UserCreationForm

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


class CustomUserCreationForm(UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("email", "first_name", "last_name", "role")


class CustomUserChangeForm(UserChangeForm):
    class Meta:
        model = User
        fields = "__all__"


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    form = CustomUserChangeForm
    add_form = CustomUserCreationForm
    ordering = ("email",)
    list_display = ("email", "first_name", "last_name", "role", "is_staff", "is_active")
    list_filter = ("role", "is_staff", "is_active")
    search_fields = ("email", "first_name", "last_name")
    filter_horizontal = ("groups", "user_permissions")

    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Personal info", {"fields": ("first_name", "last_name")}),
        ("Access", {"fields": ("role", "is_active", "is_staff", "is_superuser", "groups", "user_permissions")}),
        ("Important dates", {"fields": ("last_login", "date_joined")}),
    )

    add_fieldsets = (
        (None, {
            "classes": ("wide",),
            "fields": ("email", "first_name", "last_name", "role", "password1", "password2"),
        }),
    )


admin.site.register([
    AdvisorProfile,
    InternProfile,
    RotationCycle,
    SessionDay,
    SessionSlot,
    Holiday,
    HubSettings,
    Attendance,
    PickerRun,
    PickerPick,
    ExtensionRequest,
    Notification,
    AuditEvent,
    ScrumAllocation,
    ScrumTeam,
    PresentationRecord,
    PresentationEvaluation,
    Habit,
    HabitCompletion,
])
