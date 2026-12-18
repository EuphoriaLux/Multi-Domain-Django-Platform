"""Private Azure Blob storage with a separate Luxembourg residency boundary."""

import re
from functools import cached_property
from time import monotonic

import requests
from azure.core.exceptions import ResourceNotFoundError
from azure.identity import ManagedIdentityCredential
from azure.storage.blob import ContainerClient, ContentSettings
from django.core.exceptions import ImproperlyConfigured
from django.core.files.base import ContentFile
from django.core.files.storage import Storage

from .config import PRODUCTION_RESOURCE_ID


def _luxembourg_location(account):
    """ARM reports an EdgeZone separately from its parent region."""
    region = (account.get("location") or "").lower()
    primary = (account.get("properties", {}).get("primaryLocation") or "").lower()
    zone = account.get("extendedLocation")
    if zone is None:
        return region == primary == "luxembourg"
    return (
        region == "germanywestcentral"
        and primary in {"germanywestcentral", "luxembourg"}
        and zone.get("type") == "EdgeZone"
        and (zone.get("name") or "").lower() == "luxembourg"
        and account.get("kind") == "BlockBlobStorage"
        and account.get("sku", {}).get("name") == "Premium_LRS"
    )


class PrivatePhotos(Storage):
    def __init__(self, resource_id, container):
        self.resource_id = resource_id
        self.container = container
        self._verified_until = 0

    @property
    def configured(self):
        if (
            self.resource_id.lower() == PRODUCTION_RESOURCE_ID.lower()
            and self.container
            not in {"maxlooking-private", "maxlooking-private-staging"}
        ):
            return False
        return bool(
            re.fullmatch(
                r"/subscriptions/[0-9a-fA-F-]+/resourceGroups/[\w.()-]+/providers/Microsoft\.Storage/storageAccounts/[a-z0-9]{3,24}",
                self.resource_id,
            )
            and re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", self.container)
        )

    @cached_property
    def credential(self):
        return ManagedIdentityCredential()

    @cached_property
    def client(self):
        if not self.configured:
            raise ImproperlyConfigured(
                "MaxLooking needs its own Azure account resource ID"
            )
        account = self.resource_id.rsplit("/", 1)[-1]
        return ContainerClient(
            account_url=f"https://{account}.blob.core.windows.net",
            container_name=self.container,
            credential=self.credential,
            retry_total=2,
        )

    def verify_region(self):
        # Never infer physical location from the DNS name or account label.
        if not self.configured:
            raise ImproperlyConfigured("Missing MaxLooking storage destination")
        if monotonic() < self._verified_until:
            return
        token = self.credential.get_token("https://management.azure.com/.default")
        response = requests.get(
            f"https://management.azure.com{self.resource_id}",
            params={"api-version": "2023-05-01"},
            headers={"Authorization": f"Bearer {token.token}"},
            timeout=5,
            allow_redirects=False,
        )
        response.raise_for_status()
        account = response.json()
        props = account.get("properties", {})
        # This shared account also serves public assets for other sites.
        # Only the two dedicated containers can use its mixed access policy.
        shared = self.resource_id.lower() == PRODUCTION_RESOURCE_ID.lower()
        if (
            account.get("id", "").lower() != self.resource_id.lower()
            or account.get("sku", {}).get("name")
            not in {"Standard_LRS", "Standard_ZRS", "Premium_LRS", "Premium_ZRS"}
            or props.get("secondaryLocation")
            or (not shared and props.get("allowBlobPublicAccess") is not False)
            or not _luxembourg_location(account)
        ):
            raise ImproperlyConfigured(
                "Private Luxembourg storage could not be verified"
            )
        self._verified_until = monotonic() + 300

    def verified_container(self):
        self.verify_region()
        if (
            self.client.get_container_properties().get("public_access", "unknown")
            is not None
        ):
            raise ImproperlyConfigured("MaxLooking requires a private container")
        return self.client

    def _save(self, name, content):
        self.verified_container().upload_blob(
            name,
            content.read(),
            overwrite=False,
            content_settings=ContentSettings(
                content_type="image/jpeg", cache_control="private, no-store"
            ),
        )
        return name

    def get_available_name(self, name, max_length=None):
        # An immutable UUID is also the deletion key. Never silently rename it.
        return name

    def _open(self, name, mode="rb"):
        return ContentFile(self.verified_container().download_blob(name).readall())

    def delete(self, name):
        # Permit cleanup even when residency or public access settings have drifted.
        try:
            self.client.delete_blob(name, delete_snapshots="include")
        except ResourceNotFoundError as exc:
            if exc.error_code != "BlobNotFound":
                raise
