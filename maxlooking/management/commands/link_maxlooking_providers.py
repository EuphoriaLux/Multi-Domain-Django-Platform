"""Opt existing, explicitly named Crush.lu apps into a MaxLooking Site."""

from allauth.socialaccount.models import SocialApp
from django.contrib.sites.models import Site
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from maxlooking.social import PROVIDERS, usable


class Command(BaseCommand):
    help = "Check provider assignments and callback URLs. Pass --apply to link apps."

    def add_arguments(self, parser):
        parser.add_argument(
            "--site", required=True, choices=["test.maxlooking.lu", "maxlooking.lu"]
        )
        parser.add_argument("providers", nargs="+", choices=list(PROVIDERS))
        parser.add_argument("--apply", action="store_true")

    @transaction.atomic
    def handle(self, *args, **options):
        domain = options["site"]
        source = "test.crush.lu" if domain.startswith("test.") else "crush.lu"
        site = Site.objects.select_for_update().filter(domain=domain).first()
        if not site:
            raise CommandError(f"Visit https://{domain}/ first to provision its Site.")
        changes = []
        for provider in dict.fromkeys(options["providers"]):
            apps = SocialApp.objects.filter(provider=provider, sites__domain=source)
            matches = [app for app in apps if not app.settings.get("hidden")]
            if len(matches) != 1 or not usable(matches[0], provider):
                raise CommandError(
                    f"Expected one configured {provider} app on {source}."
                )
            app = matches[0]
            if (
                SocialApp.objects.filter(provider=provider, sites=site)
                .exclude(pk=app.pk)
                .exists()
            ):
                raise CommandError(f"{domain} already uses another {provider} app.")
            self.stdout.write(f"https://{domain}/accounts/{provider}/login/callback/")
            if not app.sites.filter(pk=site.pk).exists():
                changes.append(app)
        if options["apply"]:
            for app in changes:
                app.sites.add(site)
            self.stdout.write(f"Linked {len(changes)} apps to {domain}.")
        else:
            self.stdout.write(
                f"Dry run. {len(changes)} new links. Register callbacks before --apply."
            )
