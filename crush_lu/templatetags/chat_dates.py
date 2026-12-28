"""When a chat message was sent, the way a messenger writes it.

The website twin of ``messageTime`` and the day lines in the Flutter app
(``mobile/app/lib/src/dates.dart``, ``chat.dart``).
"""

from django import template
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext

register = template.Library()


@register.filter
def chat_day(sent_at):
    """The line above a day's messages: "Today", or "Fri, 25 Dec"."""
    day = timezone.localtime(sent_at)
    if day.date() == timezone.localdate():
        return gettext("Today")
    return date_format(day, "D, j M")


@register.filter
def chat_time(sent_at):
    """In the list of chats: "19:00" today, "Mon" this week, else "5 Jan"."""
    time = timezone.localtime(sent_at)
    age = (timezone.localdate() - time.date()).days
    if age == 0:
        return date_format(time, "H:i")
    return date_format(time, "D" if 0 < age < 7 else "j M")
