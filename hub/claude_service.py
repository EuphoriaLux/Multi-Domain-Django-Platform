"""Claude-backed copy generation for the Crush Hub marketing planner."""

from __future__ import annotations

import base64
import json
import logging
from dataclasses import dataclass

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

ANTHROPIC_MESSAGES_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"


class ClaudeServiceError(RuntimeError):
    """Raised when Claude is unavailable, misconfigured, or returns bad data."""


@dataclass(frozen=True)
class GeneratedArticle:
    title: str
    content: str


# The approved tone for everything published as Crush.lu. Shared by every
# generator so they can't drift apart.
BRAND_VOICE = (
    "You are the social-media editor of Crush.lu, a Luxembourg community where "
    "people meet in real life, at hosted evenings with Crush Coaches.\n"
    "Tone: warm, playful and specific, like a friend who hosts great evenings. "
    "Never pushy, never corporate, no clichés about being single.\n"
    'Never use the word "dating" or its equivalents, such as "speed dating", '
    '"site de rencontre", "rencontres amoureuses", "Partnersuche" or '
    '"Singlebörse". Talk about meeting people, evenings out and real '
    "conversations instead. The only exception is an event whose official title, "
    "given to you as a fact, contains such a word.\n"
    "Never invent facts, numbers, event details, quotes or testimonials. Never "
    "name or describe a Crush.lu member beyond what you are given, and add no "
    "personal details."
)

# What a pillar means, without the internal labels ("dating_tip") that would
# hand the model the very word the brand avoids.
PILLAR_BRIEFS = {
    "event_recap": "looking back at an evening",
    "dating_tip": "a practical tip for meeting someone and starting a conversation",
    "milestone": "a community milestone",
    "community": "life in the community",
    "promo": "an invitation to an upcoming evening",
}

# Generous on purpose: current models think before they write, and that counts
# towards the limit. Unused room costs nothing; too little cuts the JSON short.
MAX_TOKENS = 16000


def _messages_request(
    *,
    prompt: str,
    schema: dict,
    max_tokens: int = MAX_TOKENS,
    system: str = BRAND_VOICE,
    model: str | None = None,
    image_jpeg: bytes | None = None,
) -> dict:
    """One Messages API call whose answer must match ``schema``.

    No ``temperature``: Claude Sonnet 5 and later answer 400 to it. ``schema``
    may only use what structured outputs support, so no length or item limits;
    callers check those on the result.
    """
    api_key = settings.ANTHROPIC_API_KEY
    if not api_key:
        raise ClaudeServiceError("ANTHROPIC_API_KEY is not configured")

    # GA request shape for Claude 4.5+; no beta header is required:
    # https://platform.claude.com/docs/en/build-with-claude/structured-outputs
    output_config: dict = {"format": {"type": "json_schema", "schema": schema}}
    if settings.ANTHROPIC_EFFORT:
        output_config["effort"] = settings.ANTHROPIC_EFFORT
    content: str | list = prompt
    if image_jpeg:
        content = [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/jpeg",
                    "data": base64.b64encode(image_jpeg).decode(),
                },
            },
            {"type": "text", "text": prompt},
        ]
    payload = {
        "model": model or settings.ANTHROPIC_MODEL,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": content}],
        "output_config": output_config,
    }

    try:
        response = requests.post(
            ANTHROPIC_MESSAGES_URL,
            headers={
                "content-type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": ANTHROPIC_VERSION,
            },
            json=payload,
            timeout=settings.ANTHROPIC_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        data = response.json()
    except requests.HTTPError as exc:
        # The API's own message names the rejected parameter; without it a 400
        # looks like an outage.
        logger.exception(
            "Claude Messages API answered HTTP %s: %s",
            exc.response.status_code if exc.response is not None else "?",
            exc.response.text[:500] if exc.response is not None else "",
        )
        raise ClaudeServiceError(
            "Claude generation is temporarily unavailable"
        ) from exc
    except (requests.RequestException, ValueError) as exc:
        logger.exception("Claude Messages API request failed")
        raise ClaudeServiceError(
            "Claude generation is temporarily unavailable"
        ) from exc

    # Anything else ("max_tokens", "refusal", "schema_enforcement_failed") can
    # carry cut-short JSON, which must not be used.
    stop_reason = data.get("stop_reason") if isinstance(data, dict) else None
    if stop_reason != "end_turn":
        logger.error("Claude stopped early (stop_reason=%s)", stop_reason)
        raise ClaudeServiceError("Claude did not finish its answer")

    try:
        text_blocks = [
            block["text"]
            for block in data["content"]
            if block.get("type") == "text" and block.get("text")
        ]
        return json.loads(text_blocks[-1])
    except (IndexError, KeyError, TypeError, json.JSONDecodeError) as exc:
        logger.error("Claude returned an invalid structured response")
        raise ClaudeServiceError("Claude returned an invalid response") from exc


def generate_social_copy(
    *,
    category: str,
    pillar: str,
    hook: str,
    platforms: list[str],
    languages: list[str],
    context: dict,
) -> dict[str, str]:
    """Return one platform-ready post per requested language."""

    language_names = {"fr": "French", "en": "English", "de": "German"}
    requested = [lang for lang in languages if lang in language_names]
    if not requested:
        raise ClaudeServiceError("At least one supported language is required")

    schema = {
        "type": "object",
        "properties": {
            "posts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "language": {"type": "string", "enum": requested},
                        "content": {"type": "string"},
                    },
                    "required": ["language", "content"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["posts"],
        "additionalProperties": False,
    }
    prompt = (
        "Create exactly one distinct social post for each requested language.\n"
        f"Category: {category}\nTheme: {PILLAR_BRIEFS.get(pillar, pillar)}\n"
        f"Hook: {hook}\n"
        f"Target platforms: {', '.join(platforms)}\n"
        f"Languages: {', '.join(language_names[lang] for lang in requested)}\n"
        f"Verified source context (the only factual source): {json.dumps(context, ensure_ascii=False)}\n\n"
        "Requirements: write naturally in each language; keep each post under "
        "1,500 characters; include a clear but non-pushy call to action; use no "
        "more than four relevant hashtags; do not claim a result or quote a "
        "person unless it is present in the verified source context."
    )
    result = _messages_request(prompt=prompt, schema=schema)
    posts = {item["language"]: item["content"].strip() for item in result["posts"]}
    if set(posts) != set(requested) or not all(posts.values()):
        raise ClaudeServiceError("Claude did not return every requested language")
    return posts


def expand_social_post(
    *, hook: str, pillar: str, language: str, content: str
) -> GeneratedArticle:
    """Expand a reviewed social post into a long-form Markdown article draft."""

    schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "content": {"type": "string"},
        },
        "required": ["title", "content"],
        "additionalProperties": False,
    }
    prompt = (
        "Expand the following approved social post into a useful 600-900 word "
        "Markdown article draft. Preserve its language, facts, and tone. Add a "
        "short introduction, descriptive H2 sections, and a final call to action. "
        "Do not invent facts or testimonials.\n\n"
        f"Language: {language}\nTheme: {PILLAR_BRIEFS.get(pillar, pillar)}\n"
        f"Hook: {hook}\nPost: {content}"
    )
    result = _messages_request(prompt=prompt, schema=schema)
    title, body = result["title"].strip(), result["content"].strip()
    if not title or not body:
        raise ClaudeServiceError("Claude returned an empty article")
    # HubResource.title holds 255 characters.
    return GeneratedArticle(title=title[:255], content=body)
