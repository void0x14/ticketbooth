# SPDX-License-Identifier: GPL-3.0-or-later

"""User-configured, local title searches. Never resolve or fetch a link here."""

import re
from urllib.parse import quote, urlsplit


def search_host(template: str) -> str | None:
    """Allow one title in a query value, never in the scheme or authority."""
    if not template.isascii() or not template.isprintable() or ' ' in template:
        return None
    if re.search(r'[\\<>"`{}]|%(?![0-9A-Fa-f]{2})', template.replace('{title}', '')):
        return None
    try:
        parts = urlsplit(template)
        if (parts.scheme != 'https' or not parts.hostname or parts.port == 0
                or parts.username is not None or parts.fragment
                or not re.fullmatch(r'[a-zA-Z0-9.-]+(?::[0-9]+)?', parts.netloc)):
            return None
    except ValueError:
        return None
    if any(not label or label.startswith('-') or label.endswith('-')
           or len(label) > 63 for label in parts.hostname.split('.')):
        return None
    if template.count('{title}') != 1 or not any(
            '{title}' in item.partition('=')[2] for item in parts.query.split('&')):
        return None
    return parts.netloc.lower()


def search_links(templates: list[str], title: str):
    """Expand only the displayed title. Never include IDs, notes or API keys."""
    encoded = quote(title, safe='')
    for template in templates:
        host = search_host(template)
        if host:
            yield host, template.replace('{title}', encoded)
