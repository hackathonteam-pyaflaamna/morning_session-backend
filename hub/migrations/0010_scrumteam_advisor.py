import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("hub", "0009_daily_attendance"),
    ]

    operations = [
        migrations.AddField(
            model_name="scrumteam",
            name="advisor",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="scrum_teams",
                to="hub.advisorprofile",
            ),
        ),
    ]
