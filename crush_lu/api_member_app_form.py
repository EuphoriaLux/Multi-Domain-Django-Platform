"""A Django form as questions for the member app, and its answers back.

The app draws the kinds it knows ("choice", "choices", "select", "text",
"email", "password", "phone", "number", "code", "date", "check", "range"), so a
new question needs no new version of the app. The Dart side is
``mobile/app/lib/src/form_models.dart``.
"""

from django.http import QueryDict


def field_json(form, name, kind, label="", **more):
    bound = form[name]
    value = bound.value()
    if kind == "password":
        value = ""  # A browser does not get it back either.
    elif kind == "choices":
        value = [str(getattr(item, "pk", item)) for item in value or []]
    elif kind == "check":
        value = bool(value)
    else:
        value = "" if value is None else str(value)
    return question_json(
        name, kind, label, value, error=errors_text(bound.errors), **more
    )


def question_json(name, kind, label, value, error=None, **more):
    """A question that no Django form asks."""
    return {
        "name": name,
        "kind": kind,
        "label": str(label),
        "value": value,
        "error": error,
        **more,
    }


def range_json(form, name, label, lowest, highest, note=""):
    """The two fields ``<name>_min`` and ``<name>_max`` as one question."""
    ends = [form[f"{name}_min"], form[f"{name}_max"]]
    try:
        low, high = (int(end.value()) if end.value() else None for end in ends)
    except ValueError:
        low, high = None, None
    return {
        "name": name,
        "kind": "range",
        "label": str(label),
        "value": [low or lowest, high or highest],
        "min": lowest,
        "max": highest,
        "help": str(note),
        "error": errors_text([error for end in ends for error in end.errors]),
    }


def choices_json(field):
    return [
        {"value": str(value), "label": str(label)}
        for value, label in field.choices
        if value
    ]


def section_json(title, text, *fields, **more):
    return {"title": str(title), "text": str(text), "fields": list(fields), **more}


def errors_text(errors):
    return " ".join(str(error) for error in errors) or None


def form_data(data, ranges=()):
    """The app's answers as a browser would post them."""
    form = QueryDict(mutable=True)
    for name, value in data.items():
        if name in ranges:
            if isinstance(value, list) and len(value) == 2:
                form[f"{name}_min"], form[f"{name}_max"] = map(str, value)
        elif isinstance(value, list):
            form.setlist(name, [str(item) for item in value])
        elif value is True:
            form[name] = "on"
        elif value not in (None, False):
            form[name] = str(value)
    return form
