"""Buffer GraphQL API integration for the Hub marketing planner."""

from __future__ import annotations

import json
import logging
from ipaddress import ip_address
from urllib.parse import urlparse

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

BUFFER_GRAPHQL_URL = "https://api.buffer.com"

# Buffer answers a bad key with 401; 403 covers a key whose organization access
# was withdrawn. Both are credential problems, neither survives a retry.
BUFFER_AUTH_STATUS_CODES = frozenset({401, 403})


class BufferServiceError(RuntimeError):
    """Raised for Buffer configuration, transport, or GraphQL errors."""


class BufferAuthError(BufferServiceError):
    """Raised when Buffer rejects the configured API key.

    Split from the generic error because it is *permanent*: retrying cannot
    revive a revoked key, so callers surface "check the credential" instead of
    "try again later". Conflating the two is what made a 401 on production read
    as a Buffer outage for a full planning cycle.
    """


class BufferDeliveryUnknown(BufferServiceError):
    """A mutation may have succeeded; reconcile in Buffer before retrying."""


class BufferPartialFailure(BufferServiceError):
    """Raised when Buffer created some channel posts before a later failure."""

    def __init__(
        self,
        created_post_ids: list[str],
        created_profile_ids: list[str] | None = None,
        uncertain: bool = False,
    ):
        super().__init__("Buffer created only some requested channel posts")
        self.created_post_ids = created_post_ids
        self.created_profile_ids = created_profile_ids or []
        # True when the failing channel may still have been accepted by Buffer.
        self.uncertain = uncertain


def _is_public_media_url(url: str) -> bool:
    parsed = urlparse(url)
    hostname = parsed.hostname
    if parsed.scheme not in {"http", "https"} or not hostname:
        return False
    if hostname == "localhost" or hostname.endswith(".local"):
        return False
    try:
        return ip_address(hostname).is_global
    except ValueError:
        return "." in hostname


def _graphql(query: str, variables: dict | None = None) -> dict:
    api_key = settings.BUFFER_API_KEY
    if not api_key:
        raise BufferAuthError("BUFFER_API_KEY is not configured")

    try:
        response = requests.post(
            BUFFER_GRAPHQL_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={"query": query, "variables": variables or {}},
            timeout=settings.BUFFER_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        payload = response.json()
    except requests.HTTPError as exc:
        status_code = getattr(exc.response, "status_code", None)
        if status_code in BUFFER_AUTH_STATUS_CODES:
            # Logged without a traceback: the status code is the whole
            # diagnosis, and this fires on every channel refresh for as long as
            # the key stays broken.
            logger.error(
                "Buffer rejected the configured API key (HTTP %s). BUFFER_API_KEY "
                "is invalid, revoked, or an unresolved Key Vault reference.",
                status_code,
            )
            raise BufferAuthError(
                f"Buffer rejected the configured API key (HTTP {status_code})"
            ) from exc
        logger.exception("Buffer GraphQL request failed")
        if "mutation CreatePost" in query and status_code and status_code >= 500:
            raise BufferDeliveryUnknown(
                "Buffer delivery response is uncertain"
            ) from exc
        raise BufferServiceError("Buffer is temporarily unavailable") from exc
    except (requests.RequestException, ValueError) as exc:
        logger.exception("Buffer GraphQL request failed")
        if "mutation CreatePost" in query:
            raise BufferDeliveryUnknown(
                "Buffer delivery response is uncertain"
            ) from exc
        raise BufferServiceError("Buffer is temporarily unavailable") from exc

    if payload.get("errors"):
        errors = payload["errors"]
        message = errors[0].get("message", "Buffer GraphQL error")
        if "mutation CreatePost" in query and any(
            isinstance(error, dict) and error.get("path") for error in errors
        ):
            # An error with a path failed while executing the mutation, after
            # Buffer may already have created the post. Parse and validation
            # errors carry no path and were rejected before anything ran.
            raise BufferDeliveryUnknown(message)
        raise BufferServiceError(message)
    return payload.get("data") or {}


def _organization_id() -> str:
    configured = settings.BUFFER_ORGANIZATION_ID
    if configured:
        return configured

    data = _graphql("""
        query GetOrganizations {
          account { organizations { id name } }
        }
        """)
    organizations = data.get("account", {}).get("organizations", [])
    if len(organizations) == 1:
        return organizations[0]["id"]
    if not organizations:
        raise BufferServiceError("No Buffer organization is available for this API key")
    raise BufferServiceError(
        "BUFFER_ORGANIZATION_ID is required when the API key has multiple organizations"
    )


def list_buffer_profiles() -> list[dict]:
    """Fetch the connected Buffer channels for the configured organization."""

    organization_id = json.dumps(_organization_id())
    data = _graphql(f"""
        query GetChannels {{
          channels(input: {{ organizationId: {organization_id} }}) {{
            id
            name
            displayName
            service
            avatar
            isQueuePaused
            isDisconnected
            isLocked
            timezone
            postingSchedule {{ day paused times }}
          }}
        }}
        """)
    return [
        {
            "id": channel["id"],
            "service": channel.get("service", ""),
            "service_username": channel.get("name") or "",
            "avatar_url": channel.get("avatar") or None,
            "formatted_username": channel.get("displayName")
            or channel.get("name")
            or channel["id"],
            "is_queue_paused": bool(channel.get("isQueuePaused")),
            "is_disconnected": bool(channel.get("isDisconnected")),
            "is_locked": bool(channel.get("isLocked")),
            "timezone": channel.get("timezone") or "Europe/Luxembourg",
            "posting_schedule": channel.get("postingSchedule") or [],
        }
        for channel in data.get("channels", [])
    ]


def _create_channel_post(
    *,
    channel_id: str,
    text: str,
    scheduled_at: str | None,
    media_url: str | None,
    media_urls: list[str] | None = None,
    platform: str | None = None,
    media_type: str = "image",
    share_now: bool = False,
) -> str:
    post_input: dict = {
        "text": text,
        "channelId": channel_id,
        "schedulingType": "automatic",
        "mode": (
            "shareNow"
            if share_now
            else "customScheduled" if scheduled_at else "addToQueue"
        ),
        "aiAssisted": True,
        "source": "crush-hub",
        "assets": [],
    }
    if scheduled_at and not share_now:
        post_input["dueAt"] = scheduled_at
    images = media_urls or ([media_url] if media_url else [])
    if images:
        if any(not _is_public_media_url(url) for url in images):
            raise BufferServiceError(
                "Buffer media must use a publicly reachable HTTP(S) URL"
            )
        post_input["assets"] = [{media_type: {"url": url}} for url in images]

    metadata: dict = {}
    if platform == "facebook":
        metadata["facebook"] = {"type": "reel" if media_type == "video" else "post"}
    elif platform == "instagram":
        metadata["instagram"] = {
            "type": "reel" if media_type == "video" else "post",
            "shouldShareToFeed": True,
        }
    if metadata:
        post_input["metadata"] = metadata

    data = _graphql(
        """
        mutation CreatePost($input: CreatePostInput!) {
          createPost(input: $input) {
            __typename
            ... on PostActionSuccess { post { id status dueAt } }
            ... on MutationError { message }
          }
        }
        """,
        {"input": post_input},
    )
    result = data.get("createPost") or {}
    if result.get("__typename") != "PostActionSuccess":
        raise BufferServiceError(result.get("message") or "Buffer rejected the post")
    try:
        return result["post"]["id"]
    except (KeyError, TypeError) as exc:
        raise BufferDeliveryUnknown("Buffer returned no post identifier") from exc


def create_buffer_update(
    *,
    text: str,
    profile_ids: list[str],
    scheduled_at: str | None = None,
    media_url: str | None = None,
    media_urls: list[str] | None = None,
    profile_platforms: dict[str, str] | None = None,
    require_resolved_platforms: bool = False,
    media_type: str = "image",
    share_now: bool = False,
) -> dict:
    """Create one Buffer post per selected channel.

    ``share_now`` publishes at once instead of scheduling or queueing.
    """

    if not profile_ids:
        raise BufferServiceError("Select at least one Buffer channel")

    profile_platforms = profile_platforms or {}
    images = media_urls or ([media_url] if media_url else [])
    if media_type not in {"image", "video"}:
        raise BufferServiceError("Unsupported media type")
    if media_type == "video" and (
        len(images) != 1
        or media_urls
        or any(
            profile_platforms.get(pid) not in {"instagram", "facebook"}
            for pid in profile_ids
        )
    ):
        raise BufferServiceError(
            "Videos require one MP4 and resolved Instagram/Facebook channels"
        )
    # Validate the entire deck before creating any external channel post.
    if len(images) > 5:
        raise BufferServiceError("Provide up to five images")
    if any(not _is_public_media_url(url) for url in images):
        raise BufferServiceError(
            "Buffer media must use a publicly reachable HTTP(S) URL"
        )
    # Instagram feed posts need an image and Buffer rejects them without one.
    # Refuse up front, before any channel is posted: failing on the Instagram
    # channel after an earlier one succeeded would leave a partial external
    # publication. A caller that could not resolve every channel's platform
    # can ask for text-only posts to be refused too, since an unresolved
    # channel could be Instagram.
    if not images and any(
        profile_platforms.get(channel_id) == "instagram"
        or (require_resolved_platforms and not profile_platforms.get(channel_id))
        for channel_id in profile_ids
    ):
        raise BufferServiceError(
            "Text-only posts need every channel resolved and none on Instagram"
        )
    post_ids = []
    created_profile_ids = []
    for channel_id in profile_ids:
        try:
            post_ids.append(
                _create_channel_post(
                    channel_id=channel_id,
                    text=text,
                    scheduled_at=scheduled_at,
                    media_url=media_url,
                    media_urls=media_urls,
                    platform=profile_platforms.get(channel_id),
                    **({"media_type": "video"} if media_type == "video" else {}),
                    **({"share_now": True} if share_now else {}),
                )
            )
            created_profile_ids.append(channel_id)
        except BufferServiceError as exc:
            if post_ids:
                raise BufferPartialFailure(
                    post_ids,
                    created_profile_ids,
                    uncertain=isinstance(exc, BufferDeliveryUnknown),
                ) from exc
            raise
    return {
        "success": True,
        "buffer_ids": post_ids,
        "buffer_id": ",".join(post_ids),
        "created_profile_ids": created_profile_ids,
    }


def delete_buffer_post(post_id: str) -> None:
    """Take a post that is still scheduled out of Buffer.

    Buffer only forgets it: what a network already shows stays there.
    """
    data = _graphql(
        """
        mutation DeletePost($input: DeletePostInput!) {
          deletePost(input: $input) {
            __typename
            ... on DeletePostSuccess { id }
            ... on MutationError { message }
          }
        }
        """,
        {"input": {"id": post_id}},
    )
    result = data.get("deletePost") or {}
    if result.get("__typename") not in {"DeletePostSuccess", "NotFoundError"}:
        raise BufferServiceError(result.get("message") or "Buffer kept the post")
