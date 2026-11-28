"""Read iCalendar (.ics) files into calendar and event dicts. Nothing is dropped: an event's complete text (alarms, conference links, vendor properties) goes into `raw`."""

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from .vcf import unescape, unfold

PROP = re.compile(r"^([A-Za-z0-9\-]+)((?:;(?:[^:\";]|\"[^\"]*\")*)*):(.*)$")


def params(p: str) -> dict[str, str]:
    out = {}
    for x in re.findall(r";((?:[^;\"]|\"[^\"]*\")*)", p):
        k, _, v = x.partition("=")
        out[k.upper()] = v.strip('"')
    return out


def when(value: str, p: dict[str, str], default_tz: str | None = None) -> tuple[datetime | None, bool, str | None]:
    """(UTC datetime, all_day, zone name). A date-only value is midnight UTC with all_day; a floating time takes the calendar's zone, else UTC."""
    v = value.strip()
    if p.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", v):
        try:
            d = datetime.strptime(v[:8], "%Y%m%d").replace(tzinfo=UTC)
        except ValueError:
            return None, True, None
        return d, True, None
    try:
        if v.endswith("Z"):
            return datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC), False, "UTC"
        naive = datetime.strptime(v, "%Y%m%dT%H%M%S")
    except ValueError:
        return None, False, None
    name = p.get("TZID") or default_tz
    if name:
        try:
            return naive.replace(tzinfo=ZoneInfo(name)).astimezone(UTC), False, name
        except Exception:  # a vendor zone name (`GMT Standard Time`): keep it, read the time as UTC
            return naive.replace(tzinfo=UTC), False, name
    return naive.replace(tzinfo=UTC), False, None


def calendar(path: str) -> Iterator[dict]:
    """Every VEVENT of a file: event fields, `attendees`, and `raw` = {"ics": the event's text}; each also carries the calendar's `calendar_name` / `calendar_tz`."""
    with open(path, encoding="utf-8", errors="replace") as f:
        raw_lines = f.read().replace("\r\n", "\n").split("\n")
    lines = unfold("\n".join(raw_lines))
    cal_name = cal_tz = None
    depth: list[str] = []
    cur: list[str] | None = None
    for line in lines:
        u = line.strip().upper()
        if u.startswith("BEGIN:"):
            depth.append(u[6:])
            if u == "BEGIN:VEVENT" and len(depth) == 2:
                cur = []
                continue
        elif u.startswith("END:"):
            if u == "END:VEVENT" and len(depth) == 2 and cur is not None:
                yield event(cur, cal_name, cal_tz)
                cur = None
            if depth:
                depth.pop()
            continue
        if cur is not None:
            cur.append(line)
        elif depth == ["VCALENDAR"]:
            m = PROP.match(line)
            if m and m.group(1).upper() == "X-WR-CALNAME":
                cal_name = unescape(m.group(3))
            elif m and m.group(1).upper() == "X-WR-TIMEZONE":
                cal_tz = m.group(3).strip()


def event(lines: list[str], cal_name: str | None, cal_tz: str | None) -> dict:
    e: dict = dict(attendees=[], calendar_name=cal_name, calendar_tz=cal_tz, all_day=False)
    nested = 0
    for line in lines:
        u = line.strip().upper()
        if u.startswith("BEGIN:"):
            nested += 1
        elif u.startswith("END:"):
            nested -= 1
        if nested:  # inside a VALARM: kept in raw only
            continue
        m = PROP.match(line)
        if not m:
            continue
        name, p, v = m.group(1).upper(), params(m.group(2)), m.group(3)
        if name == "UID":
            e["uid"] = v.strip()
        elif name == "SUMMARY":
            e["summary"] = unescape(v) or None
        elif name == "DESCRIPTION":
            e["description"] = unescape(v) or None
        elif name == "LOCATION":
            e["location"] = unescape(v) or None
        elif name == "DTSTART":
            e["start_at"], e["all_day"], e["tz"] = when(v, p, cal_tz)
        elif name == "DTEND":
            e["end_at"] = when(v, p, cal_tz)[0]
        elif name == "STATUS":
            e["status"] = v.strip().lower() or None
        elif name == "TRANSP":
            e["transparency"] = v.strip().lower() or None
        elif name == "RRULE":
            e["rrule"] = v.strip()
        elif name == "EXDATE":
            e["exdates"] = (e.get("exdates") + "," if e.get("exdates") else "") + v.strip()
        elif name == "RECURRENCE-ID":
            e["recurrence_id"] = v.strip()
        elif name == "ORGANIZER":
            e["organizer"] = re.sub(r"^mailto:", "", v.strip(), flags=re.I) or None
        elif name == "CATEGORIES":
            e["categories"] = unescape(v) or None
        elif name == "SEQUENCE":
            e["sequence"] = int(v) if v.strip().isdigit() else None
        elif name in ("CREATED", "LAST-MODIFIED"):
            e["created_at" if name == "CREATED" else "modified_at"] = when(v, p)[0]
        elif name == "ATTENDEE":
            e["attendees"].append(
                dict(
                    address=re.sub(r"^mailto:", "", v.strip(), flags=re.I) or None,
                    name=p.get("CN"),
                    role=(p.get("ROLE") or "").lower() or None,
                    response=(p.get("PARTSTAT") or "").lower() or None,
                )
            )
    e["raw"] = {"ics": "\n".join(["BEGIN:VEVENT", *lines, "END:VEVENT"])}
    return e
