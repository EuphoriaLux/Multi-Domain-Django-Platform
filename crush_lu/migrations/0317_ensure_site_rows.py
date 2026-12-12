"""Create the Site rows a fresh database needs.

entreprinder 0006 used to create them (crush.lu at id=1 for SITE_ID, plus the
Power-Up and local hosts). entreprinder left the codebase (moved to
power-up-platform), so this takes over for fresh databases. Every row is
skipped when its domain already exists, so it changes nothing on production.
"""

from django.db import migrations

OTHER_SITES = (
    ("power-up.lu", "Power-Up"),
    ("powerup.lu", "Power-Up"),
    ("localhost", "Local Development"),
    ("127.0.0.1", "Local Development"),
    ("testserver", "Test Server"),
)


def ensure_sites(apps, schema_editor):
    Site = apps.get_model("sites", "Site")
    if not Site.objects.filter(domain="crush.lu").exists():
        if Site.objects.filter(id=1).exists():
            Site.objects.filter(id=1).update(domain="crush.lu", name="Crush.lu")
        else:
            Site.objects.create(id=1, domain="crush.lu", name="Crush.lu")
    for domain, name in OTHER_SITES:
        Site.objects.get_or_create(domain=domain, defaults={"name": name})
    if schema_editor.connection.vendor == "postgresql":
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(
                "SELECT setval(pg_get_serial_sequence('django_site', 'id'), "
                "(SELECT MAX(id) FROM django_site));"
            )


class Migration(migrations.Migration):

    dependencies = [
        ("crush_lu", "0316_event_type_banner"),
        ("sites", "0002_alter_domain_unique"),
    ]

    operations = [
        migrations.RunPython(ensure_sites, migrations.RunPython.noop),
    ]
