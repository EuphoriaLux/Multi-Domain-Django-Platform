"""Several coaches per coaching offer (Tom, 2026-11-30).

Production already runs 0309, whose code reads ``coachingoffer.coach_id``.
So the column is kept (renamed in Django only, to ``legacy_coach``, and made
nullable) instead of dropped: a rollback re-swap must still find it. Each
offer's coach is copied into the new ``coaches`` table. A later migration
drops the column.
"""

import django.db.models.deletion
from django.db import migrations, models


def copy_coach_to_coaches(apps, schema_editor):
    CoachingOffer = apps.get_model("crush_lu", "CoachingOffer")
    for offer in CoachingOffer.objects.exclude(legacy_coach__isnull=True):
        offer.coaches.add(offer.legacy_coach_id)


class Migration(migrations.Migration):

    dependencies = [
        ("crush_lu", "0309_coaching_offers"),
    ]

    operations = [
        # Pin the column name first so the rename below changes no SQL.
        migrations.AlterField(
            model_name="coachingoffer",
            name="coach",
            field=models.ForeignKey(
                db_column="coach_id",
                help_text="The coach who gives this session",
                on_delete=django.db.models.deletion.PROTECT,
                related_name="coaching_offers",
                to="crush_lu.crushcoach",
            ),
        ),
        migrations.RenameField(
            model_name="coachingoffer",
            old_name="coach",
            new_name="legacy_coach",
        ),
        migrations.AlterField(
            model_name="coachingoffer",
            name="legacy_coach",
            field=models.ForeignKey(
                blank=True,
                db_column="coach_id",
                editable=False,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="crush_lu.crushcoach",
            ),
        ),
        migrations.AddField(
            model_name="coachingoffer",
            name="coaches",
            field=models.ManyToManyField(
                blank=True,
                help_text="Coaches who give this session",
                related_name="coaching_offers",
                to="crush_lu.crushcoach",
            ),
        ),
        migrations.RunPython(copy_coach_to_coaches, migrations.RunPython.noop),
    ]
