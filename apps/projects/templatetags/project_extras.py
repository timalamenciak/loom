"""Template filters for the project pages."""

from django import template

register = template.Library()


@register.filter
def duration(seconds):
    """Render a count of seconds as a compact human duration: '1 h 05 min'."""
    try:
        seconds = int(seconds or 0)
    except (TypeError, ValueError):
        return ""
    if seconds <= 0:
        return ""
    if seconds < 60:
        return "< 1 min"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min"
    return f"{minutes // 60} h {minutes % 60:02d} min"
