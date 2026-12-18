import django.db.models.deletion
from django.db import migrations, models


def populate_attendance_date(apps, schema_editor):
    Attendance = apps.get_model("hub", "Attendance")
    for row in Attendance.objects.select_related("day").all():
        if row.day_id and row.date is None:
            row.date = row.day.date
            row.save(update_fields=("date",))


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("hub", "0008_monday_saturday_working_days"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="attendance",
            name="unique_attendance_per_intern_day",
        ),
        migrations.AddField(
            model_name="attendance",
            name="date",
            field=models.DateField(db_index=True, null=True),
        ),
        migrations.AlterField(
            model_name="attendance",
            name="day",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="attendance",
                to="hub.sessionday",
            ),
        ),
        migrations.RunPython(populate_attendance_date, noop_reverse),
        migrations.AlterField(
            model_name="attendance",
            name="date",
            field=models.DateField(db_index=True),
        ),
        migrations.AddConstraint(
            model_name="attendance",
            constraint=models.UniqueConstraint(
                fields=("date", "intern"),
                name="unique_attendance_per_intern_date",
            ),
        ),
    ]
