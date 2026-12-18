"""Listed hours for Valley Table.

week(raw) reads the free-text hours field into seven values, Monday first.
Each value is one of
- a formatted listing such as "11 am–10 pm", "noon–midnight" or
  "7:30 am–2 pm, 5–9 pm"
- "24 hours", only when the whole text is exactly "Open 24 hours"
- "Closed"
- "not listed", for a day the text leaves out or says is not listed
- "unclear"

"unclear" is all or nothing. When any part of a nonblank text cannot be read
with confidence, or the text hedges, names conflicting sources, or gives app
ordering windows, all seven days are "unclear". A blank text gives seven
"not listed". Times are never guessed and a missing day is never taken as
closed.

The reader is deliberately strict. It accepts day lists followed by time
ranges, "closed" or "not listed", separated by "·", ",", ".", ";" or "and".
Any other word makes the text unclear.

local_date() gives today's date in McAllen (America/Chicago).
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

CLOSED = "Closed"
NOT_LISTED = "not listed"
UNCLEAR = "unclear"
ALL_DAY = "24 hours"

# The one round-the-clock wording read. Any other wording stays unclear.
OPEN_ALL_DAY = "Open 24 hours"

MAX_LENGTH = 300

try:
    _CENTRAL = ZoneInfo("America/Chicago")
except ZoneInfoNotFoundError:
    _CENTRAL = None


# Today's date


def _central_fallback(now: datetime) -> datetime:
    """US Central time under the daylight saving rules in force since 2007.

    Daylight time runs from 08:00 UTC on the second Sunday of March to
    07:00 UTC on the first Sunday of November. Used only without tzdata.
    """
    utc = now.astimezone(timezone.utc)
    year = utc.year
    march = 8 + (6 - date(year, 3, 1).weekday()) % 7
    november = 1 + (6 - date(year, 11, 1).weekday()) % 7
    start = datetime(year, 3, march, 8, tzinfo=timezone.utc)
    end = datetime(year, 11, november, 7, tzinfo=timezone.utc)
    hours = -5 if start <= utc < end else -6
    return utc.astimezone(timezone(timedelta(hours=hours)))


def local_date(now: datetime | None = None) -> date:
    """Today's date in America/Chicago. A given now must be timezone-aware."""
    if now is None:
        now = datetime.now(timezone.utc)
    if _CENTRAL is not None:
        return now.astimezone(_CENTRAL).date()
    return _central_fallback(now).date()


# Reading the hours text

# Words that hedge or point at a second source. Checked on the whole text,
# including source notes that are otherwise dropped.
_DOUBT = re.compile(
    r"\b(?:conflict\w*|uncertain|unclear|unconfirmed|unverified|confirm\w*"
    r"|verify|check|var(?:y|ies|ied|iable)|differ\w*|approx\w*|around|about"
    r"|typical\w*|generally|usually|may|might|another|other|only|except"
    r"|temporar\w*|seasonal\w*|possibl\w*|estimat\w*|outdated|caveat"
    r"|holiday\w*)\b"
)

# Ordering and delivery windows are not the restaurant's listed hours.
_PLATFORM = re.compile(
    r"\b(?:doordash|uber\s*eats|grubhub|postmates|ordering|delivery|pickup)\b"
)

# A trailing source note, such as "(directory listing)" or ", per the
# restaurant site". It is dropped only when every word in it names a source.
_NOTE = re.compile(
    r"(?:\s*\([^()\d]*\)|,?\s+(?:per|according to|as listed on)\s[^()\d·]*)"
    r"\.?\s*$"
)
_NOTE_WORDS = {
    "per", "according", "to", "as", "listed", "on", "the", "a", "an", "its",
    "restaurant", "restaurant’s", "restaurant's", "site", "website", "page",
    "pages", "listing", "listings", "hours", "directory", "third", "party",
    "online", "menu", "schedule", "public", "official", "posted", "business",
    "square",
}

_WORD = re.compile(r"[a-z’']+")
_MERIDIEM = re.compile(r"(?<![a-z])([ap])\.\s?m\b\.?")
_DASH = re.compile(r"\s*[-‐‑‒–—−]\s*|\s+(?:to|through|thru)\s+")
_SPACE = re.compile(r"[    ]")

_TOKEN = re.compile(
    r"\s*(?:"
    r"(?P<time>(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>am|pm)?\b)"
    r"|(?P<named>noon|midnight)\b"
    r"|(?P<dash>–)"
    r"|(?P<notlisted>not\s+(?:listed|shown)|unknown)\b"
    r"|(?P<closed>closed)\b"
    r"|(?P<group>daily|every\s+day|weekdays|weekends?)\b"
    r"|(?P<day>mon(?:day)?|tue(?:sday|s)?|wed(?:nesday)?|thu(?:rsday|rs|r)?"
    r"|fri(?:day)?|sat(?:urday)?|sun(?:day)?)\b"
    r"|(?P<and>and\b|&)"
    r"|(?P<comma>[,:])"
    r"|(?P<sep>[·•.;()])"
    r"|(?P<word>[a-z’']+)"
    r")"
)

# Words that add nothing, as in "Listed daily" or "Sunday hours not listed".
_NEUTRAL = {"listed", "as", "open", "hours"}

_KINDS = ("time", "named", "dash", "notlisted", "closed", "group", "day",
          "and", "comma", "sep", "word")
_TIMES = ("time", "named")
_GROUPS = {"weekdays": (0, 1, 2, 3, 4), "weekend": (5, 6), "weekends": (5, 6)}


def week(raw: str) -> tuple[str, ...]:
    """Seven listed-hours values, Monday first. See the module docstring."""
    if raw is None or not raw.strip():
        return (NOT_LISTED,) * 7
    unclear = (UNCLEAR,) * 7
    text = raw.strip()
    if text == OPEN_ALL_DAY:
        return (ALL_DAY,) * 7
    if len(text) > MAX_LENGTH:
        return unclear
    text = _SPACE.sub(" ", text.lower())
    if _DOUBT.search(text) or _PLATFORM.search(text):
        return unclear
    text = _MERIDIEM.sub(r"\1m", text)
    for _ in range(2):
        note = _NOTE.search(text)
        if note is None or not set(_WORD.findall(note.group(0))) <= _NOTE_WORDS:
            break
        text = text[:note.start()]
    text = _DASH.sub("–", text)
    tokens = _tokenize(text.strip())
    days = _parse(tokens) if tokens else None
    if not days or not any(isinstance(v, list) for v in days.values()):
        return unclear
    return tuple(_show(days.get(d, NOT_LISTED)) for d in range(7))


def _tokenize(text: str) -> list[tuple[str, object]] | None:
    """Split normalized text into (kind, value) tokens, or None."""
    tokens = []
    pos = 0
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if match is None or match.end() == pos:
            return None
        pos = match.end()
        kind = next(k for k in _KINDS if match.group(k) is not None)
        if kind == "word":
            if match.group(kind) not in _NEUTRAL:
                return None
            continue
        if kind == "time":
            value = (int(match["h"]), int(match["m"] or 0), match["ap"])
        elif kind == "named":
            value = match["named"]
        elif kind == "day":
            value = ("mon", "tue", "wed", "thu", "fri", "sat", "sun").index(
                match["day"][:3])
        elif kind == "group":
            value = _GROUPS.get(match["group"], tuple(range(7)))
        else:
            value = None
        tokens.append((kind, value))
    return tokens


def _parse(tokens) -> dict | None:
    """Map day index to a list of ranges, CLOSED or NOT_LISTED, or None."""
    days: dict = {}
    i = 0
    while i < len(tokens):
        if _kind(tokens, i) == "closed":
            listed, i = _days(tokens, i + 1)
            value = CLOSED
        else:
            listed, i = _days(tokens, i)
            if listed is None:
                return None
            if _kind(tokens, i) == "comma":
                i += 1
            if _kind(tokens, i) == "closed":
                value, i = CLOSED, i + 1
            elif _kind(tokens, i) == "notlisted":
                value, i = NOT_LISTED, i + 1
            else:
                value, i = _ranges(tokens, i)
        if listed is None or value is None:
            return None
        for day in listed:
            if not _assign(days, day, value):
                return None
        if i < len(tokens) and _kind(tokens, i) not in ("sep", "comma", "and"):
            return None
        while _kind(tokens, i) in ("sep", "comma", "and"):
            i += 1
    return days


def _kind(tokens, i):
    return tokens[i][0] if i < len(tokens) else None


def _days(tokens, i):
    """Read a day list such as "mon, wed–fri and sun". Return (days, i)."""
    days = []
    while True:
        kind = _kind(tokens, i)
        if kind == "group":
            days.extend(tokens[i][1])
            i += 1
        elif kind == "day":
            first = tokens[i][1]
            if _kind(tokens, i + 1) == "dash" and _kind(tokens, i + 2) == "day":
                last = tokens[i + 2][1]
                if last == first:
                    return None, i
                span = (last - first) % 7
                days.extend((first + step) % 7 for step in range(span + 1))
                i += 3
            else:
                days.append(first)
                i += 1
        else:
            return None, i
        if (_kind(tokens, i) in ("comma", "and")
                and _kind(tokens, i + 1) in ("day", "group")):
            i += 1
            continue
        return days, i


def _ranges(tokens, i):
    """Read ranges such as "11am–2pm and 5–9pm". Return (ranges, i)."""
    ranges = []
    while True:
        if (_kind(tokens, i) not in _TIMES or _kind(tokens, i + 1) != "dash"
                or _kind(tokens, i + 2) not in _TIMES):
            return None, i
        pair = _range(tokens[i][1], tokens[i + 2][1])
        if pair is None:
            return None, i
        ranges.append(pair)
        i += 3
        if (_kind(tokens, i) in ("comma", "and")
                and _kind(tokens, i + 1) in _TIMES):
            i += 1
            continue
        return ranges, i


def _range(start_token, end_token):
    """Minutes (start, end) for one range, or None when it is not clear.

    End is 1440 for a close at midnight. An overnight close keeps an end
    below the start, and must open after 6 am and close by 6 am.
    """
    end = _minutes(end_token, None)
    if end is None:
        return None
    if end == 0:
        end = 1440
    inherited = isinstance(start_token, tuple) and start_token[2] is None
    if inherited:
        if end_token == "noon":
            meridiem = "am"
        elif end_token == "midnight":
            return None
        else:
            meridiem = end_token[2]
        start = _minutes(start_token, meridiem)
        if start is None or not 0 < end - start < 720:
            return None
        return start, end
    start = _minutes(start_token, None)
    if start is None or start == end % 1440:
        return None
    if end > start:
        return start, end
    if end <= 360 < start:
        return start, end
    return None


def _minutes(token, meridiem):
    """Minutes after midnight for a time token, or None."""
    if token == "noon":
        return 720
    if token == "midnight":
        return 0
    hour, minute, given = token
    meridiem = given or meridiem
    if meridiem is None or not 1 <= hour <= 12 or minute > 59:
        return None
    return (hour % 12) * 60 + minute + (720 if meridiem == "pm" else 0)


def _assign(days, day, value) -> bool:
    """Record a value for a day. A second set of ranges joins as a split
    shift when the ranges do not overlap. Anything else is a conflict."""
    old = days.get(day)
    if old is None:
        combined = value
    elif isinstance(old, list) and isinstance(value, list):
        combined = old + value
    else:
        return False
    if isinstance(combined, list):
        combined = sorted(combined)
        for (start, end), (later, _) in zip(combined, combined[1:]):
            if end <= start or end >= later:
                return False
    days[day] = combined
    return True


def _show(value) -> str:
    if not isinstance(value, list):
        return value
    return ", ".join(_format_range(start, end) for start, end in value)


def _clock(minutes: int) -> str:
    minutes %= 1440
    if minutes == 0:
        return "midnight"
    if minutes == 720:
        return "noon"
    hour, minute = divmod(minutes, 60)
    hour = hour % 12 or 12
    return f"{hour}:{minute:02d}" if minute else str(hour)


def _half(minutes: int) -> str:
    minutes %= 1440
    if minutes in (0, 720):
        return ""
    return "am" if minutes < 720 else "pm"


def _format_range(start: int, end: int) -> str:
    first, last = _clock(start), _clock(end)
    first_half, last_half = _half(start), _half(end)
    if last_half and first_half == last_half and end > start:
        return f"{first}–{last} {last_half}"
    opening = f"{first} {first_half}" if first_half else first
    closing = f"{last} {last_half}" if last_half else last
    return f"{opening}–{closing}"
