"""Slot-specific defaults for the private gallery."""

import os

PRODUCTION_RESOURCE_ID = (
    "/subscriptions/64c21818-0806-461a-919c-1c02b989a2d1/resourceGroups/rg-lux-ez"
    "/providers/Microsoft.Storage/storageAccounts/mediacrushlux"
)


def photo_storage(environment=None):
    default = PRODUCTION_RESOURCE_ID if environment == "production" else ""
    return {
        "BACKEND": "maxlooking.storage.PrivatePhotos",
        "OPTIONS": {
            # Explicitly empty disables uploads, even in production.
            "resource_id": os.getenv("MAXLOOKING_LU_RESOURCE_ID", default),
            "container": os.getenv("MAXLOOKING_LU_CONTAINER", "maxlooking-private"),
        },
    }
