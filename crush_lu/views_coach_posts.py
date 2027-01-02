"""Coach page "Create a post": photo and idea in, a finished post out.

The rules (who may, how many, what goes out when) live in ``hub.coach_posts``;
these views only collect the input and show the result. Every view looks posts
up among the coach's own, so nobody ever sees someone else's.
"""

from functools import wraps
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.utils import timezone
from django.utils.cache import patch_cache_control
from django.utils.translation import get_language
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_GET, require_POST

from crush_lu.decorators import coach_required, ratelimit
from crush_lu.forms import TAILWIND_INPUT
from crush_lu.utils.image_processing import process_uploaded_image
from hub import coach_post_image, coach_posts
from hub.models import CoachPost, CoachPostSettings, SocialPost
from hub.social_planning import LUXEMBOURG

PAGE_SIZE = 12
# Enough for the 1080 x 1350 picture, also from a landscape photo.
PHOTO_MAX_DIMENSION = 2400

#: ``coach_posts.state`` -> label and ``.badge`` tone.
STATES = {
    "draft": (gettext_lazy("Draft"), "secondary"),
    "own": (gettext_lazy("For my account"), "info"),
    "waiting": (gettext_lazy("Waiting for approval"), "warning"),
    "scheduled": (gettext_lazy("Scheduled"), "info"),
    "published": (gettext_lazy("Published"), "success"),
    "returned": (gettext_lazy("Not published"), "danger"),
    "cancelled": (gettext_lazy("Cancelled"), "secondary"),
    "problem": (gettext_lazy("The team is checking"), "warning"),
}


class NewPostForm(forms.Form):
    photo = forms.ImageField(
        label=gettext_lazy("Your photo"),
        widget=forms.FileInput(
            attrs={"accept": "image/*", "class": "input-crush", "data-post-photo": ""}
        ),
    )
    idea = forms.CharField(
        label=gettext_lazy("Your idea in one sentence"),
        max_length=300,
        widget=forms.Textarea(
            attrs={
                "rows": 2,
                "class": TAILWIND_INPUT,
                "placeholder": gettext_lazy(
                    "You can come on your own: we'll introduce you to people"
                ),
            }
        ),
    )
    language = forms.ChoiceField(
        label=gettext_lazy("Language of the post"),
        choices=[("fr", "Français"), ("de", "Deutsch"), ("en", "English")],
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    event = forms.ModelChoiceField(
        label=gettext_lazy("Event (optional)"),
        queryset=None,
        required=False,
        empty_label=gettext_lazy("No event"),
        help_text=gettext_lazy("Date and place then come straight from the site."),
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    consent = forms.BooleanField(
        label=gettext_lazy(
            "Everyone you can recognise in the photo has agreed to be shown, and no "
            "Crush.lu member is in it."
        ),
        error_messages={
            "required": gettext_lazy("Please confirm this before you go on.")
        },
    )
    photo_for_ai = forms.BooleanField(
        label=gettext_lazy(
            "The AI may look at the photo, so the text fits it better. The people in "
            "it agree to that too."
        ),
        required=False,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["event"].queryset = coach_posts.linkable_events()
        self.fields["event"].label_from_instance = lambda event: (
            f"{event.title} ({coach_posts.local_time(event.date_time)})"
        )

    def clean_photo(self):
        return process_uploaded_image(
            self.cleaned_data["photo"],
            filename="photo.jpg",
            max_dimension=PHOTO_MAX_DIMENSION,
        )


class EditPostForm(forms.Form):
    """The text and, for the "send" button, where and when.

    One form for all buttons, so none of them loses what was just typed.
    """

    title = forms.CharField(
        label=gettext_lazy("Title on the picture"),
        max_length=coach_posts.TITLE_MAX_LENGTH,
        required=False,
        widget=forms.TextInput(
            attrs={"class": TAILWIND_INPUT, "data-post-preview": "title"}
        ),
    )
    crop = forms.ChoiceField(
        label=gettext_lazy("Part of the photo to keep"),
        choices=[
            ("start", gettext_lazy("Left or top")),
            ("center", gettext_lazy("Middle")),
            ("end", gettext_lazy("Right or bottom")),
        ],
        widget=forms.Select(
            attrs={"class": "form-select", "data-post-preview": "crop"}
        ),
    )
    caption = forms.CharField(
        label=gettext_lazy("Text under the picture"),
        max_length=coach_posts.CAPTION_MAX_LENGTH,
        required=False,
        widget=forms.Textarea(
            attrs={"rows": 10, "class": TAILWIND_INPUT, "data-post-caption": ""}
        ),
    )
    instruction = forms.CharField(max_length=300, required=False)
    platforms = forms.MultipleChoiceField(
        choices=list(coach_posts.PLATFORM_NAMES.items()), required=False
    )
    when = forms.ChoiceField(choices=[("now", ""), ("later", "")], required=False)
    wanted_at = forms.DateTimeField(
        required=False, input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"]
    )

    def clean_wanted_at(self):
        # Coaches plan in Luxembourg time, whatever their phone is set to.
        value = self.cleaned_data["wanted_at"]
        return value.replace(tzinfo=LUXEMBOURG) if value else None


def _page(function):
    """Active coaches the team lets in. For everyone else the page isn't there."""

    @coach_required
    @wraps(function)
    def wrapper(request, *args, **kwargs):
        request.post_settings = CoachPostSettings.load()
        if not coach_posts.may_create(request.coach, request.post_settings):
            messages.info(
                request, _("Creating posts is switched off for you right now.")
            )
            return redirect("crush_lu:coach_dashboard")
        return function(request, *args, **kwargs)

    return wrapper


def _own_posts(coach):
    return (
        CoachPost.objects.filter(coach=coach)
        .exclude(status=CoachPost.Status.DELETED)
        .select_related("coach__user", "event", "social_post")
    )


def _decorate(post):
    post.state = coach_posts.state(post)
    post.state_label, post.state_tone = STATES[post.state]
    post.picture_query = urlencode({"v": int(post.updated_at.timestamp())})
    post.goes_out_at = (
        coach_posts.local_time(post.social_post.scheduled_for)
        if post.social_post and post.social_post.scheduled_for
        else ""
    )
    post.network_names = ", ".join(
        coach_posts.PLATFORM_NAMES.get(name, name) for name in post.platforms
    )
    return post


def _counter(request):
    used = coach_posts.used_this_week(request.coach)
    limit = request.post_settings.posts_per_week
    return {"used": used, "limit": limit, "left": max(0, limit - used)}


@_page
@require_GET
def coach_post_list(request):
    page = Paginator(_own_posts(request.coach), PAGE_SIZE).get_page(
        request.GET.get("page")
    )
    return TemplateResponse(
        request,
        "crush_lu/coach_posts.html",
        {
            "posts": [_decorate(post) for post in page],
            "page_obj": page,
            "counter": _counter(request),
        },
    )


@_page
@ratelimit(key="user", rate="30/h", method="POST")
def coach_post_new(request):
    counter = _counter(request)
    if not counter["left"]:
        messages.info(
            request,
            _("You have used your %(count)d posts for this week. Next one: Monday.")
            % {"count": counter["limit"]},
        )
        return redirect("crush_lu:coach_posts")

    language = (get_language() or "fr")[:2]
    form = NewPostForm(
        request.POST or None,
        request.FILES or None,
        initial={"language": language if language in SocialPost.Language else "fr"},
    )
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        post = CoachPost.objects.create(
            coach=request.coach,
            language=data["language"],
            idea=data["idea"],
            event=data["event"],
            photo=data["photo"],
            consent_at=timezone.now(),
            photo_for_ai=data["photo_for_ai"],
        )
        try:
            coach_posts.write_with_ai(post.pk)
        except coach_posts.CoachPostError as exc:
            messages.error(request, exc.message)
        return redirect("crush_lu:coach_post_edit", post_id=post.pk)
    return TemplateResponse(
        request,
        "crush_lu/coach_post_new.html",
        {
            "form": form,
            "counter": counter,
            "consent_fields": [form["consent"], form["photo_for_ai"]],
        },
    )


def _edit_context(request, post, form):
    config = request.post_settings
    now = timezone.now().astimezone(LUXEMBOURG)
    return {
        "post": _decorate(post),
        "form": form,
        "counter": _counter(request),
        "ai_changes_left": max(0, config.ai_changes_per_post - post.ai_changes),
        "has_ai_text": bool(post.ai_model),
        "goes_out_directly": coach_posts.goes_out_directly(post),
        "networks": [
            {"value": value, "name": name, "checked": value in post.platforms}
            for value, name in coach_posts.PLATFORM_NAMES.items()
        ],
        "earliest": now.strftime("%Y-%m-%dT%H:%M"),
        "latest": (now + coach_posts.PLANNING_HORIZON).strftime("%Y-%m-%dT%H:%M"),
        "per_day": config.posts_per_day,
        "avoided_word": coach_posts.avoided_word(post),
    }


@_page
@ratelimit(key="user", rate="60/h", method="POST")
def coach_post_edit(request, post_id):
    post = get_object_or_404(_own_posts(request.coach), pk=post_id)
    if not post.is_editable:
        if request.method == "POST":
            messages.error(request, _("This post has already been sent."))
            return redirect("crush_lu:coach_post_edit", post_id=post.pk)
        return TemplateResponse(
            request, "crush_lu/coach_post_sent.html", {"post": _decorate(post)}
        )

    form = EditPostForm(
        request.POST or None,
        initial={"title": post.title, "crop": post.crop, "caption": post.caption},
    )
    if request.method == "POST" and form.is_valid():
        try:
            return _act(request, post, form.cleaned_data)
        except coach_posts.CoachPostError as exc:
            messages.error(request, exc.message)
            return redirect("crush_lu:coach_post_edit", post_id=post.pk)
    return TemplateResponse(
        request, "crush_lu/coach_post_edit.html", _edit_context(request, post, form)
    )


def _act(request, post, data):
    """Save what was typed, then do what the clicked button says."""
    coach_posts.save_text(
        post.pk, title=data["title"], caption=data["caption"], crop=data["crop"]
    )
    action = request.POST.get("action")
    here = redirect("crush_lu:coach_post_edit", post_id=post.pk)
    if action == "ai":
        if post.ai_model and not data["instruction"].strip():
            raise coach_posts.CoachPostError(_("Tell the AI what it should change."))
        coach_posts.write_with_ai(post.pk, data["instruction"])
        return here
    if action == "own":
        coach_posts.mark_used(post.pk)
        messages.success(
            request, _("Ready: download the picture and copy the text below.")
        )
        return here
    if action == "send":
        if data["when"] == "later" and not data["wanted_at"]:
            raise coach_posts.CoachPostError(_("Choose a day and a time."))
        post, moved = coach_posts.send(
            post.pk,
            platforms=data["platforms"],
            wanted_at=data["wanted_at"] if data["when"] == "later" else None,
        )
        messages.success(request, _sent_message(post, moved))
        return here
    messages.success(request, _("Saved."))
    return here


def _sent_message(post, moved) -> str:
    state = coach_posts.state(post)
    if state == "waiting":
        return _("Sent to the team. You'll see here when it goes out.")
    if state == "problem":
        return _(
            "Not every network answered. The team is checking, don't send it again."
        )
    if state == "published":
        return _("It's out!")
    when = {"when": coach_posts.local_time(post.social_post.scheduled_for)}
    if moved:
        return _("That day is full, so your post goes out on %(when)s instead.") % when
    return _("Scheduled for %(when)s.") % when


@_page
@require_GET
def coach_post_picture(request, post_id):
    """The finished picture. ``title`` and ``crop`` preview unsaved changes."""
    post = get_object_or_404(_own_posts(request.coach), pk=post_id)
    title = coach_posts.clean_title(request.GET.get("title", post.title))
    crop = request.GET.get("crop", post.crop)
    with post.photo.open("rb") as file:
        response = HttpResponse(
            coach_post_image.render(file, title, crop), content_type="image/jpeg"
        )
    if "download" in request.GET:
        response["Content-Disposition"] = (
            f'attachment; filename="crush-lu-post-{post.pk}.jpg"'
        )
    patch_cache_control(response, private=True, max_age=3600)
    return response


@_page
@require_POST
def coach_post_cancel(request, post_id):
    post = get_object_or_404(_own_posts(request.coach), pk=post_id)
    try:
        coach_posts.cancel(post.pk, by_team=False)
        messages.success(request, _("Stopped. Your post is a draft again."))
    except coach_posts.CoachPostError as exc:
        messages.error(request, exc.message)
    return redirect("crush_lu:coach_post_edit", post_id=post.pk)


@_page
@require_POST
def coach_post_delete(request, post_id):
    post = get_object_or_404(_own_posts(request.coach), pk=post_id)
    try:
        coach_posts.delete(post.pk)
        messages.success(request, _("Deleted."))
    except coach_posts.CoachPostError as exc:
        messages.error(request, exc.message)
        return redirect("crush_lu:coach_post_edit", post_id=post.pk)
    return redirect("crush_lu:coach_posts")
