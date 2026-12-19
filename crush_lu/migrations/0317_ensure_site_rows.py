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
    connection = schema_editor.connection
    sites = Site.objects.using(connection.alias)
    if not sites.filter(domain="crush.lu").exists():
        # Replace Django's placeholder only. A real tenant may already own ID 1.
        sites.filter(id=1, domain="example.com").update(
            domain="crush.lu", name="Crush.lu"
        )
        sites.get_or_create(id=1, defaults={"domain": "crush.lu", "name": "Crush.lu"})

    # PostgreSQL doesn't advance the identity sequence on explicit inserts.
    # Catch up before the first automatic ID, without rewinding a used sequence.
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT setval(seq, highest)
                FROM (
                    SELECT pg_get_serial_sequence('django_site', 'id')::regclass AS seq,
                           MAX(id) AS highest
                    FROM django_site
                ) AS site_ids
                WHERE COALESCE(pg_sequence_last_value(seq), 0) < highest
                """)
    sites.get_or_create(domain="crush.lu", defaults={"name": "Crush.lu"})
    for domain, name in OTHER_SITES:
        sites.get_or_create(domain=domain, defaults={"name": name})


class Migration(migrations.Migration):

    dependencies = [
        ("crush_lu", "0316_event_type_banner"),
        ("sites", "0002_alter_domain_unique"),
    ]

    operations = [
        migrations.RunPython(ensure_sites, migrations.RunPython.noop),
    ]
