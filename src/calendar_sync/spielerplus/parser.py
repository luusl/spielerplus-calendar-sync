"""HTML parsing helpers for the SpielerPlus "Events" page.

SpielerPlus has no public API, so this client scrapes server-rendered
HTML. The selectors and login/team-switch flow below are ported from the
reverse-engineered Rust reference implementation at
https://github.com/janic0/autospieler/blob/main/src/main.rs, translated
to BeautifulSoup and adapted to be independently testable.

All functions here are pure (HTML string in, data out) so they can be
unit tested against static fixtures without any network access.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from bs4 import BeautifulSoup, Tag

from .exceptions import ParseError
from .models import Attendance, SpielerPlusEvent, Team

_LOGIN_TITLES = {"Einloggen", "Login"}
_TEAM_SELECT_TITLES = {"Team auswählen", "Select team"}
_EVENTS_TITLES = {"Termine", "Events"}

_ATTENDANCE_BY_TITLE = {
    "Zugesagt": Attendance.ACCEPTED,
    "Confirmed": Attendance.ACCEPTED,
    "Unsicher": Attendance.UNSURE,
    "Unsure": Attendance.UNSURE,
    "Absagen / Abwesend": Attendance.DECLINED,
    "Declined / Absent": Attendance.DECLINED,
}

_DATE_RE = re.compile(r"(\d{1,2})\.(\d{1,2})\.?")
_TIME_RE = re.compile(r"(\d{1,2}):(\d{2})\s*(AM|PM)?", re.IGNORECASE)

DEFAULT_EVENT_DURATION = timedelta(hours=2)


def page_title(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    title = soup.select_one("title")
    if title is None:
        raise ParseError("page has no <title> element")
    return title.get_text(strip=True)


def requires_login(html: str) -> bool:
    return page_title(html) in _LOGIN_TITLES


def is_team_selection_page(html: str) -> bool:
    return page_title(html) in _TEAM_SELECT_TITLES


def is_events_page(html: str) -> bool:
    return page_title(html) in _EVENTS_TITLES


def extract_csrf_token(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    field = soup.select_one("form#login-form input[name='_csrf']")
    if field is None or not field.get("value"):
        raise ParseError("missing CSRF token on login page")
    return field["value"]


@dataclass(frozen=True)
class LoginForm:
    """The login form as served: where to post it and how its fields are named."""

    action: str | None
    hidden_fields: dict[str, str]
    """Hidden inputs to send back unchanged (notably the ``_csrf`` token)."""
    username_field: str
    password_field: str


def parse_login_form(html: str) -> LoginForm:
    """Read the login form from the login page.

    The field names have changed before (``LoginForm[email]`` /
    ``LoginForm[password]``, later ``username`` / ``password``), so they are
    taken from the page: the form is the one containing the password input,
    and the username is its email/text input.
    """
    soup = BeautifulSoup(html, "html.parser")
    password = soup.select_one("form#login-form input[type='password'][name]") or soup.select_one(
        "form input[type='password'][name]"
    )
    form = password.find_parent("form") if password is not None else None
    if password is None or form is None:
        raise ParseError("login form (with a password field) not found on login page")

    hidden = {
        field["name"]: field.get("value", "")
        for field in form.select("input[type='hidden'][name]")
    }
    if not hidden.get("_csrf"):
        raise ParseError("missing CSRF token on login page")

    username = form.select_one("input[type='email'][name]") or form.select_one("input[type='text'][name]")
    if username is None:
        raise ParseError("login form has no email/username field")

    return LoginForm(
        action=form.get("action") or None,
        hidden_fields=hidden,
        username_field=username["name"],
        password_field=password["name"],
    )


def parse_teams(html: str) -> list[Team]:
    """Parse the (informational) team list shown after login for accounts
    that manage several profiles/teams under one login."""
    soup = BeautifulSoup(html, "html.parser")
    teams: list[Team] = []
    for item in soup.select(".select-team-item"):
        name_el = item.select_one(".select-team-item-meta h4")
        link_el = item.select_one("a")
        if name_el is None or link_el is None or not link_el.get("href"):
            raise ParseError("malformed .select-team-item entry")
        href = link_el["href"]
        if "=" not in href:
            raise ParseError(f"team link href has no id parameter: {href!r}")
        team_id = href.rsplit("=", 1)[-1]
        teams.append(Team(id=team_id, name=name_el.get_text(strip=True)))
    return teams


def parse_time_string(raw: str) -> str | None:
    """Normalize a SpielerPlus time value to 24h ``HH:MM``.

    Returns ``None`` for the SpielerPlus placeholder ``"-:-"`` (no time
    set) or for unparseable input.
    """
    raw = raw.strip()
    if raw == "-:-" or not raw:
        return None

    match = _TIME_RE.fullmatch(raw)
    if match is None:
        return None

    hours, minutes, meridiem = match.groups()
    hours_int = int(hours)

    if meridiem is None:
        # already 24h, just normalize zero-padding
        return f"{hours_int:02d}:{minutes}"

    meridiem = meridiem.upper()
    if hours_int == 12:
        hours_int = 0 if meridiem == "AM" else 12
    elif meridiem == "PM":
        hours_int += 12

    return f"{hours_int:02d}:{minutes}"


def resolve_event_date(day: int, month: int, reference_date: date, grace_days: int = 45) -> date:
    """Resolve a year-less ``day.month`` date shown by SpielerPlus.

    SpielerPlus lists events without a year. We assume the event list only
    ever contains events at or after ``reference_date`` (with a small
    grace window into the past to tolerate timezone/midnight skew): pick
    ``reference_date.year``, and roll over to next year if that would put
    the event further than ``grace_days`` in the past.
    """
    candidate = date(reference_date.year, month, day)
    if candidate < reference_date - timedelta(days=grace_days):
        candidate = date(reference_date.year + 1, month, day)
    return candidate


def _parse_attendance(widget: Tag) -> Attendance:
    selected = widget.select_one(".selected")
    if selected is None:
        return Attendance.UNKNOWN
    title = (selected.get("title") or "").strip()
    return _ATTENDANCE_BY_TITLE.get(title, Attendance.UNKNOWN)


def _parse_event(event_el: Tag, reference_date: datetime) -> SpielerPlusEvent:
    panel = event_el.select_one(".panel")
    if panel is None:
        raise ParseError("event is missing .panel")

    panel_id = panel.get("id")
    if not panel_id:
        raise ParseError("event .panel has no id")
    parts = panel_id.split("-")
    if len(parts) < 3:
        raise ParseError(f"unexpected panel id format: {panel_id!r}")
    event_type, event_id = parts[1], parts[2].strip()

    heading_text = event_el.select_one(".panel-heading-text")
    if heading_text is None:
        raise ParseError("event is missing .panel-heading-text")
    title_el = heading_text.select_one(".panel-title")
    if title_el is None:
        raise ParseError("event is missing .panel-title")
    title = title_el.get_text(strip=True)
    subtitle_el = heading_text.select_one(".panel-subtitle")
    subtitle = subtitle_el.get_text(strip=True) if subtitle_el else ""

    heading_info = event_el.select_one(".panel-heading-info")
    if heading_info is None:
        raise ParseError("event is missing .panel-heading-info")
    date_el = heading_info.select_one(".panel-subtitle")
    if date_el is None:
        raise ParseError("event is missing date in .panel-heading-info .panel-subtitle")
    date_match = _DATE_RE.search(date_el.get_text(strip=True))
    if date_match is None:
        raise ParseError(f"could not parse event date: {date_el.get_text(strip=True)!r}")
    day, month = int(date_match.group(1)), int(date_match.group(2))
    event_date = resolve_event_date(day, month, reference_date.date())

    # SpielerPlus renders up to three time slots per event: a meetup
    # time ("Treffpunkt", index 0 — often earlier than the event itself
    # and sometimes unset, shown as "-:-"), the actual start time
    # (index 1), and the end time (index 2, also optional). We want the
    # actual start, so index 1 takes priority; index 0 is only used as a
    # fallback for the rare event that only has a single time slot at
    # all (no separate meetup/start distinction).
    time_values = [el.get_text(strip=True) for el in panel.select(".event-time-value")]

    start_str = None
    if len(time_values) > 1:
        start_str = parse_time_string(time_values[1])
    if start_str is None and len(time_values) > 0:
        start_str = parse_time_string(time_values[0])
    if start_str is None:
        raise ParseError(f"could not determine start time for event {event_id}")
    start = datetime.combine(event_date, datetime.strptime(start_str, "%H:%M").time())

    # The meeting time is only meaningful when there is a separate start slot
    # and it lies before the start.
    meetup = None
    if len(time_values) > 1:
        meetup_str = parse_time_string(time_values[0])
        if meetup_str is not None:
            candidate = datetime.combine(event_date, datetime.strptime(meetup_str, "%H:%M").time())
            if candidate < start:
                meetup = candidate

    end_str = parse_time_string(time_values[2]) if len(time_values) > 2 else None
    end_is_estimated = end_str is None
    if end_str is not None:
        end = datetime.combine(event_date, datetime.strptime(end_str, "%H:%M").time())
    else:
        end = start + DEFAULT_EVENT_DURATION

    link_el = panel.select_one("a.event-header-border[href]")
    detail_path = link_el["href"] if link_el is not None else f"/{event_type}/view?id={event_id}"

    widget = event_el.select_one(".participation-widget-buttons")
    attendance = _parse_attendance(widget) if widget is not None else Attendance.UNKNOWN

    return SpielerPlusEvent(
        id=event_id,
        event_type=event_type,
        title=title,
        subtitle=subtitle,
        start=start,
        end=end,
        end_is_estimated=end_is_estimated,
        attendance=attendance,
        meetup=meetup,
        detail_path=detail_path,
    )


def parse_events(html: str, reference_date: datetime | None = None) -> list[SpielerPlusEvent]:
    """Parse all events from a SpielerPlus "Events" page.

    ``reference_date`` defaults to ``datetime.now()`` and is used to
    resolve the year of SpielerPlus' year-less event dates; pass an
    explicit value in tests to keep them deterministic.
    """
    if reference_date is None:
        reference_date = datetime.now()

    soup = BeautifulSoup(html, "html.parser")
    return [_parse_event(event_el, reference_date) for event_el in soup.select(".event")]


_ADDRESS_LABELS = {"adresse", "address"}


def is_event_detail_page(html: str) -> bool:
    """True for a (logged-in) event detail page, as opposed to e.g. the
    login page or an error page."""
    return BeautifulSoup(html, "html.parser").select_one(".participation-event-view") is not None


def parse_event_location(html: str) -> str | None:
    """Extract the address shown on an event detail page ("Adresse" box).

    Returns ``None`` if the page has no address. Use
    :func:`is_event_detail_page` first to tell "no address" from "not an
    event page at all".
    """
    soup = BeautifulSoup(html, "html.parser")
    for area in soup.select(".info-area-content"):
        label = area.find("h4")
        if label is None or label.get_text(strip=True).lower() not in _ADDRESS_LABELS:
            continue
        value = area.find("small")
        if value is None:
            continue
        text = re.sub(r"\s+", " ", value.get_text(" ", strip=True)).strip()
        if text and text not in {"-", "\u2013", "-:-"}:
            return text
    return None
