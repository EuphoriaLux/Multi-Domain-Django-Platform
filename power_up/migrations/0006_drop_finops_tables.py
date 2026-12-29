"""Drop the tables of the removed FinOps Hub.

The ``power_up.finops`` app left the codebase in the release before this one,
so no running code reads these tables. Dropping them is permanent: the Azure
price copies and the imported cost history can only come back from a database
backup. On a fresh database this clears the three tables that migrations 0002
and 0004 still create.
"""

from django.db import migrations

# Children before the tables their foreign keys point to.
FINOPS_TABLES = (
    "finops_hub_retailpricesnapshot",
    "finops_hub_retailpricerawpage",
    "finops_hub_retailpricesyncrun",
    "finops_hub_costrecord",
    "finops_hub_costexport",
    "finops_hub_costaggregation",
    "finops_hub_costanomaly",
    "finops_hub_costforecast",
    "finops_hub_reservationcost",
    "finops_hub_costbudget",
)


def delete_finops_content_types(apps, schema_editor):
    """Also removes the permissions of the old models."""
    ContentType = apps.get_model("contenttypes", "ContentType")
    ContentType.objects.using(schema_editor.connection.alias).filter(
        app_label="finops"
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("power_up", "0005_adopt_pixel_war_tables"),
        ("admin", "0003_logentry_add_action_flag_choices"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        *(
            migrations.RunSQL(f'DROP TABLE IF EXISTS "{table}"', migrations.RunSQL.noop)
            for table in FINOPS_TABLES
        ),
        migrations.RunPython(delete_finops_content_types, migrations.RunPython.noop),
    ]
