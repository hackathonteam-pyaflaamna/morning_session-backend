from django.db import migrations


def set_monday_to_saturday(apps, schema_editor):
    HubSettings = apps.get_model("hub", "HubSettings")
    for settings in HubSettings.objects.filter(pk=1):
        if not settings.working_days or settings.working_days == [0, 1, 2, 3, 4]:
            settings.working_days = [0, 1, 2, 3, 4, 5]
            settings.save(update_fields=("working_days",))


def revert_monday_to_friday(apps, schema_editor):
    HubSettings = apps.get_model("hub", "HubSettings")
    for settings in HubSettings.objects.filter(pk=1):
        if settings.working_days == [0, 1, 2, 3, 4, 5]:
            settings.working_days = [0, 1, 2, 3, 4]
            settings.save(update_fields=("working_days",))


class Migration(migrations.Migration):
    dependencies = [
        ("hub", "0007_habit_presentationrecord_presentationevaluation_and_more"),
    ]

    operations = [
        migrations.RunPython(set_monday_to_saturday, revert_monday_to_friday),
    ]
