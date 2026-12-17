"""A creator imports private content separately from the deployed site."""

import json
from io import BytesIO

from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from PIL import Image, ImageOps

from .decorators import crush_login_required
from .models import JourneyConfiguration, Keepsake, KeepsakeMedia

LANGS = ("EN", "DE", "FR", "LB")
# Minimum numbers of localized captions and control labels for each interactive scene.
SCENES = {
    "seal": (1, 1),
    "chat": (3, 2),
    "piano": (2, 0),
    "pizza": (2, 0),
    "windows": (3, 3),
    "orbit": (2, 3),
    "mirror": (2, 1),
    "ice": (2, 1),
    "rail": (3, 1),
}
KINDS = {
    "scene",
    "pick",
    "pairs",
    "echo",
    "tiles",
    "hunt",
    "word",
    "catch",
    "nickname",
    "order",
    "pack",
    "reel",
    "postcard",
}
SLOTS = [(0, "Photo 1"), (1, "Photo 2"), (2, "Photo 3"), (3, "Voice • MP3")]


def _four(values):
    return (
        isinstance(values, list)
        and len(values) == 4
        and all(isinstance(s, str) and s.strip() for s in values)
    )


def _valid(story):
    if not isinstance(story, dict) or not _four(story.get("title")):
        return False
    if not isinstance(story.get("chapters"), list) or len(story["chapters"]) != 13:
        return False
    for ch in story["chapters"]:
        if not isinstance(ch, dict) or not all(
            _four(ch.get(k)) for k in ("title", "letter", "question", "badge")
        ):
            return False
        if not isinstance(ch.get("games"), list) or not 1 <= len(ch["games"]) <= 30:
            return False
        for g in ch["games"]:
            if (
                not isinstance(g, dict)
                or not isinstance(g.get("kind"), str)
                or g.get("kind") not in KINDS
                or not _four(g.get("prompt"))
                or not _four(g.get("hint"))
            ):
                return False
            if (
                not isinstance(g.get("items"), str)
                or not 1 <= len(g["items"].split()) <= 20
                or not isinstance(g.get("answer"), str)
            ):
                return False
            if g["kind"] == "scene":
                if g["items"] not in SCENES:
                    return False
                for field, count in zip(("lines", "labels"), SCENES[g["items"]]):
                    values = g.get(field)
                    if (
                        not isinstance(values, list)
                        or len(values) != count
                        or not all(_four(value) for value in values)
                    ):
                        return False
    return True


def _upload(upload, slot):
    if not upload or upload.size > 8 * 1024 * 1024:
        raise ValueError
    if slot == 3:
        data = upload.read()
        if not data.startswith((b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")):
            raise ValueError
        return dict(mime="audio/mpeg", content=data)
    with Image.open(upload, formats=["JPEG", "PNG", "WEBP"]) as im:
        if im.width * im.height > 25000000:
            raise ValueError
        im.thumbnail((1440, 1440))
        image = ImageOps.exif_transpose(im).convert("RGB")
        image.info.clear()
        buf = BytesIO()
        image.save(buf, "JPEG", quality=86)
        return dict(mime="image/jpeg", content=buf.getvalue())


def _target(pk):
    return get_object_or_404(
        JourneyConfiguration.objects.select_related("special_experience__linked_user"),
        pk=pk,
        journey_type="wonderland",
        special_experience__linked_user__is_active=True,
    ).special_experience.linked_user


def _edit(request, book, action):
    data = request.POST
    if action == "import":
        file = request.FILES.get("story")
        if not file or file.size > 1000000 or (book and book.recipient_id):
            raise ValueError
        story = json.load(file)
        if not _valid(story):
            raise ValueError
        if book:
            book.assets.all().delete()
        Keepsake.objects.update_or_create(
            owner=request.user, defaults={"story": story, "preview": {}}
        )
        return
    if not book:
        raise Http404
    if action == "reset":
        book.preview = {}
    elif action == "pause":
        book.active = False
    elif action == "activate":
        if getattr(settings, "DJANGO_ENV", "") == "staging":
            raise Http404
        recipient = _target(int(data["configuration"]))
        if (
            recipient.pk != int(data["confirm"])
            or recipient.pk == request.user.pk
            or book.recipient_id not in (None, recipient.pk)
        ):
            raise ValueError
        book.recipient = recipient
        book.active = True
    elif action in ("upload", "remove", "write") and not book.active:
        index = int(data["chapter"])
        if not 0 <= index < 13:
            raise ValueError
        if action == "write":
            ch = book.story["chapters"][index]
            for field in ("letter", "question"):
                values = [data[field + lang].strip() for lang in LANGS]
                if not _four(values) or max(map(len, values)) > 8000:
                    raise ValueError
                ch[field] = values
        else:
            slot = int(data["slot"])
            if slot not in dict(SLOTS):
                raise ValueError
            key = dict(book=book, chapter=index, slot=slot)
            if action == "remove":
                KeepsakeMedia.objects.filter(**key).delete()
            else:
                KeepsakeMedia.objects.update_or_create(
                    **key, defaults=_upload(request.FILES.get("asset"), slot)
                )
    else:
        raise ValueError
    book.save()


@never_cache
@crush_login_required
@require_http_methods(["GET", "POST"])
@sensitive_post_parameters()
def studio(request):
    if not request.user.is_superuser:
        raise Http404
    books = Keepsake.objects.filter(owner=request.user)
    error = ""
    target = None
    config = ""
    if request.method == "POST":
        try:
            with transaction.atomic():
                book = books.select_for_update().first()
                action = request.POST["action"]
                if action == "identify" and book:
                    config = int(request.POST["configuration"])
                    target = _target(config)
                else:
                    _edit(request, book, action)
                    return redirect("crush_lu:keepsake_studio")
        except (
            ValueError,
            TypeError,
            KeyError,
            OSError,
            OverflowError,
            IntegrityError,
            RecursionError,
            Image.DecompressionBombError,
            Http404,
        ):
            error = "Could not save. Check the file, linked original journey ID or account confirmation."
    book = books.select_related("recipient").first()
    rows = []
    if book:
        assets = set(book.assets.values_list("chapter", "slot"))
        for i, ch in enumerate(book.story["chapters"]):
            rows.append(
                dict(
                    index=i,
                    title=ch["title"][0],
                    texts=list(zip(LANGS, ch["letter"], ch["question"])),
                    slots=[(n, label, (i, n) in assets) for n, label in SLOTS],
                    reply=book.replies.get(str(i), ""),
                )
            )
    return render(
        request,
        "crush_lu/keepsake/studio.html",
        dict(
            book=book,
            rows=rows,
            error=error,
            target=target,
            config=config,
            staging=getattr(settings, "DJANGO_ENV", "") == "staging",
        ),
    )


def _book(request, mode, lock=False):
    books = Keepsake.objects.all()
    if lock:
        books = books.select_for_update()
    if mode == "preview" and request.user.is_superuser:
        return get_object_or_404(books, owner=request.user), "preview"
    if mode == "play":
        return get_object_or_404(books, recipient=request.user, active=True), "progress"
    raise Http404


@never_cache
@crush_login_required
@require_GET
def reader(request, mode):
    book, field = _book(request, mode)
    state = getattr(book, field)
    limit = 13 if field == "preview" else min(13, state.get("chapter", 0) + 1)
    payload = dict(
        title=book.story["title"],
        chapters=book.story["chapters"][:limit],
        state=state,
        assets=[
            [i, s] for i, s in book.assets.values_list("chapter", "slot") if i < limit
        ],
        preview=field == "preview",
        replies={} if field == "preview" else book.replies,
    )
    response = render(
        request, "crush_lu/keepsake/read.html", {"payload": payload, "mode": mode}
    )
    response["Referrer-Policy"] = "no-referrer"
    response["X-Robots-Tag"] = "noindex, nofollow"
    return response


@never_cache
@crush_login_required
@require_GET
def asset(request, mode, index, slot):
    book, field = _book(request, mode)
    if field != "preview" and index > book.progress.get("chapter", 0):
        raise Http404
    obj = get_object_or_404(book.assets, chapter=index, slot=slot)
    response = HttpResponse(bytes(obj.content), content_type=obj.mime)
    response["X-Content-Type-Options"] = "nosniff"
    return response


@never_cache
@crush_login_required
@require_POST
@sensitive_post_parameters()
@transaction.atomic
def checkpoint(request, mode):
    book, field = _book(request, mode, lock=True)
    state = getattr(book, field)
    chapter = state.get("chapter", 0)
    data = request.POST
    try:
        index = int(data["index"])
        if not 0 <= index < 13 or (field != "preview" and index > chapter):
            raise ValueError
        action = data["action"]
        games = book.story["chapters"][index]["games"]
        steps = state.setdefault("steps", {})
        key = str(index)
        step = steps.get(key, 0)
        if action == "reply":
            if (
                field == "progress"
                and step == len(games)
                and data["text"].strip()
                and len(data["text"]) <= 2000
            ):
                book.replies[key] = data["text"].strip()
            else:
                raise ValueError
        elif action == "find":
            found = state.setdefault("found", [])
            if index not in found:
                found.append(index)
        elif action == "solve":
            n = int(data["step"])
            if not 0 <= n < len(games) or (n > step and field != "preview"):
                raise ValueError
            if games[n]["kind"] == "nickname":
                name = data["text"].strip()
                if not 1 <= len(name) <= 32:
                    raise ValueError
                state["nickname"] = name
            game = games[n]
            choice = data.get("text", "")
            if game["kind"] == "scene" and choice:
                if len(choice) > 16 or not set(choice) <= set("01234"):
                    raise ValueError
                if game["items"] == "piano":
                    state["tune"] = choice
                elif game["items"] == "pizza":
                    state["toppings"] = choice
                else:
                    raise ValueError
            if game["kind"] == "postcard" and choice == "pin":
                state["favorite"] = [index, n]
            steps[key] = max(step, n + 1)
        elif action == "finish" and step == len(games):
            state["chapter"] = max(chapter, index + 1)
        else:
            raise ValueError
    except (ValueError, KeyError):
        return JsonResponse({"error": "invalid checkpoint"}, status=400)
    book.save(update_fields=[field, "replies"])
    return JsonResponse(state)
