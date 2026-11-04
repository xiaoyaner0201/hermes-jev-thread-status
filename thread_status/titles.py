"""Literal, anchored ownership-only title manipulation."""
import re


def strip_authorized(title, recognized, authorized):
    """Remove whole longest recognized tokens, stopping at a foreign token."""
    values = sorted(set(recognized), key=lambda p: (-len(p), p))
    allowed = set(authorized)
    while True:
        token = next((p for p in values if p and title.startswith(p)), '')
        if not token or token not in allowed:
            return title
        title = title[len(token):].lstrip(' \t')


def strip_prefixes(title, prefixes, *, recognized=None):
    if recognized is not None:
        return strip_authorized(title, recognized, prefixes)
    # No channels: retain the literal v0.2.1 stripping sequence below.
    values = sorted(set(prefixes), key=lambda x: (-len(x), x))
    if not values:
        return title
    pattern = re.compile(r'^(?:' + '|'.join(re.escape(p) for p in values) + r')[ \t]*')
    while True:
        stripped, count = pattern.subn('', title, count=1)
        if not count:
            return title
        title = stripped


def render_title(title, display, prefixes, *, recognized=None):
    base = strip_prefixes(title, (*prefixes, display), recognized=recognized).strip()
    if not base:
        return None  # Never manufacture a business title from a status-only rename.
    remaining = 100 - len((display + ' ').encode('utf-16-le')) // 2
    chars = []
    for char in base:
        units = len(char.encode('utf-16-le')) // 2
        if units > remaining:
            break
        chars.append(char)
        remaining -= units
    base = ''.join(chars).rstrip()
    return display + ' ' + base if base else None


def leading_prefix(title, prefixes):
    return next((p for p in sorted(set(prefixes), key=lambda p: (-len(p), p)) if title.startswith(p)), '')


def validate_generated(title, previous, prefixes):
    """Reject, never silently truncate identifiers or repair malformed model output."""
    if (type(title) is not str or not title.strip() or title != title.strip()
            or any(ord(c) < 32 or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF
                   or 0x200B <= ord(c) <= 0x200F or 0x2028 <= ord(c) <= 0x202E
                   or 0x2060 <= ord(c) <= 0x2069 for c in title)
            or len(title.encode('utf-16-le')) // 2 > 100
            or any(p in title for p in prefixes)):
        raise ValueError('invalid_generated_title')
    identifiers = set(re.findall(r'(?i)\b(?:EP|PR|issue)[ -]?\d+\b|#\d+|\[\d+\]', ' '.join(previous)))
    if any(identifier not in title for identifier in identifiers):
        raise ValueError('identifier_lost')
    return title
