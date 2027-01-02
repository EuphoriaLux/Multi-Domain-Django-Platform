"""One way to ask an AI for text, whichever company runs the model.

``settings.COACH_POST_AI_MODEL`` names it as ``<provider>/<model>``. To add a
provider, write a function with the signature of ``_anthropic`` and list it in
``PROVIDERS``; nothing that calls ``write`` changes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from django.conf import settings

from . import claude_service


class AITextError(RuntimeError):
    """The model is not available, not configured, or gave no usable answer."""


@dataclass(frozen=True)
class AITextRequest:
    system: str
    prompt: str
    # JSON schema of the answer, without length or item limits.
    schema: dict
    image_jpeg: bytes | None = None


def _anthropic(model: str, request: AITextRequest) -> dict:
    try:
        return claude_service._messages_request(
            prompt=request.prompt,
            schema=request.schema,
            system=request.system,
            model=model,
            image_jpeg=request.image_jpeg,
        )
    except claude_service.ClaudeServiceError as exc:
        raise AITextError(str(exc)) from exc


PROVIDERS: dict[str, Callable[[str, AITextRequest], dict]] = {"anthropic": _anthropic}


def write(request: AITextRequest) -> tuple[dict, str]:
    """Return the answer and the ``<provider>/<model>`` that wrote it."""
    name = settings.COACH_POST_AI_MODEL
    provider, _, model = name.partition("/")
    if provider not in PROVIDERS or not model:
        raise AITextError(f"COACH_POST_AI_MODEL is not usable: {name!r}")
    return PROVIDERS[provider](model, request), name
