"""Fill the German event-card description only for the reviewed English copy."""

from django.db import migrations
from django.db.models import Q
from django.db.models.functions import Trim


def translate_specialization(apps, schema_editor):
    coach = apps.get_model("crush_lu", "CrushCoach")
    source = (
        "35+ singles, reserved or introverts, curious minds, professionals, "
        "people starting a new chapter, people looking for real connections."
    )
    # Match the text rather than a coach ID. Leave subsequent edits and
    # translations written by the coach alone, including on a second run.
    (
        coach.objects.using(schema_editor.connection.alias)
        .alias(english=Trim("specializations_en"), german=Trim("specializations_de"))
        .filter(english=source)
        .filter(Q(german__isnull=True) | Q(german__in=["", source]))
        .update(
            specializations_de=(
                "Singles ab 35, zurückhaltende oder introvertierte Menschen, "
                "Neugierige, Berufstätige und alle, die neu anfangen oder "
                "echte Verbindungen suchen."
            )
        )
    )


class Migration(migrations.Migration):
    dependencies = [("crush_lu", "0323_single_cache_beta")]

    operations = [
        migrations.RunPython(translate_specialization, migrations.RunPython.noop),
    ]
