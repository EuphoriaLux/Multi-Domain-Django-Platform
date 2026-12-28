"""Address of the JavaScript translations (see views_language)."""

from django import template

from crush_lu.views_language import LanguageScopedJavaScriptCatalog

register = template.Library()


@register.simple_tag
def js_catalog_version(lang):
    """Changes when the JavaScript translations for ``lang`` change."""
    return LanguageScopedJavaScriptCatalog.version(lang)
