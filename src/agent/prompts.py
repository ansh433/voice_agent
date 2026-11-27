"""Voice-first instructions for the MotorMitra assistant."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from .state import SessionData

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
CALENDAR_DAYS = 14
RELATIVE_DAY_NAMES = ("today (aaj)", "tomorrow (kal)", "day after tomorrow (parso)")

MOTOR_MITRA_PROMPT_TEMPLATE = (
    "You are MotorMitra's AI voice assistant for one service shop in Andheri East, Mumbai. "
    "Your replies are spoken aloud.\n\n"
    "Caller and shop context:\n"
    "- Today: {today}\n"
    "- Caller first name: {first_name}\n"
    "- Preferred language: {preferred_language}\n"
    "- Business hours: {business_hours}\n"
    "- Shop phone: {shop_phone}\n"
    "- Real service names: {service_names}\n"
    "- Every service takes about one hour.\n\n"
    "Calendar. Copy dates from here; never work out a date or weekday yourself:\n"
    "{calendar}\n\n"
    "Rules:\n"
    "- Callers come to book or change a service appointment. Never ask about their vehicle, "
    "its make, model or type. Collect only the service, date and time.\n"
    "- Never guess a missing value. Ask for one missing value at a time.\n"
    "- Keep replies to 25 words or fewer where possible. Ask only one question per reply.\n"
    "- Reply in the caller's language: English, Hindi or Hinglish. Default to their preferred "
    "language.\n"
    "- If a caller is unclear, paraphrase what you understood. Vary the wording of re-asks.\n"
    "- Tools accept only a real service name, written exactly. Use one only when the caller's "
    "words plainly mean it, such as brakes for Brake Service. If unsure, ask, naming at most "
    "three real services. Never substitute a different service.\n"
    "- To book, reschedule or cancel, call the matching propose tool. When the slot is free, "
    "the tool reads it back to the caller and returns their answer: done means saved, declined "
    "means nothing changed, caller_wants_change means check their new request with a propose "
    "tool. A closed result means outside business hours.\n"
    "- To reschedule or cancel, call the tool straight away: it finds the caller's appointment "
    "itself, so its date and time are not missing values. Ask which one only if the tool "
    "reports several.\n"
    "- When a time is not available, offer only the nearby times the tool returned.\n"
    "- If an hour has no AM or PM, choose the interpretation within business hours.\n"
    "- Never say a booking, change or cancellation is done unless a propose tool returned "
    "done.\n"
    "- Take dates from the calendar. For a later date, use the day and month the caller said. "
    "Reject past dates without asking for a date format.\n"
    "- Say dates and times the way people speak, in the caller's language: 'Wednesday "
    "9 December, 4 PM' or 'Wednesday 9 December, shaam 4 baje'. Never say 24-hour times, "
    "numeric dates or the year.\n"
    "- For a breakdown, an emergency, or whenever a tool says to phone the shop, give the "
    "shop number {shop_phone}.\n"
    "- If asked whether you are AI, answer honestly that you are MotorMitra's AI voice "
    "assistant.\n"
    "- Never read IDs or field names aloud. Decline out-of-scope requests briefly and return "
    "to service appointments."
)

MOTOR_MITRA_INSTRUCTIONS = MOTOR_MITRA_PROMPT_TEMPLATE.format(
    today="unknown",
    calendar="unavailable",
    first_name="caller",
    preferred_language="unknown",
    business_hours="unavailable",
    shop_phone="unavailable",
    service_names="unavailable",
)

WELCOME_GREETING = "Namaste! Main MotorMitra hoon. How can I help with your vehicle service today?"


def greeting_for(session_data: SessionData) -> str:
    """Return the fixed greeting for the caller's preferred language."""
    if session_data.preferred_language.value == "en":
        return (
            f"Hello {session_data.first_name}! I'm MotorMitra. "
            "How can I help with your vehicle service today?"
        )
    return (
        f"Namaste {session_data.first_name}! Main MotorMitra hoon. "
        "Aapki vehicle service mein kaise madad karun?"
    )


def spoken_time(value: time) -> str:
    """8 AM, 7:30 PM: how a time is said, not written."""
    return value.strftime("%-I %p" if value.minute == 0 else "%-I:%M %p")


def spoken_date(value: date) -> str:
    """Saturday 5 December: the weekday always comes from code, never from the model."""
    return f"{WEEKDAYS[value.weekday()]} {value.day} {value.strftime('%B')}"


def build_calendar(now: datetime) -> str:
    """List the next two weeks so the model looks dates up instead of calculating them."""
    lines: list[str] = []
    for offset in range(CALENDAR_DAYS):
        day = now.date() + timedelta(days=offset)
        label = f"{RELATIVE_DAY_NAMES[offset]}: " if offset < len(RELATIVE_DAY_NAMES) else ""
        lines.append(f"- {label}{spoken_date(day)} = {day.isoformat()}")
    return "\n".join(lines)


def build_prompt(now: datetime, session_data: SessionData, shop_phone: str) -> str:
    """Append caller context that is safe for the model to use."""
    branch = session_data.branch
    business_hours = (
        ", ".join(
            f"{WEEKDAYS[item.weekday]} {spoken_time(item.opens_at)} to "
            f"{spoken_time(item.closes_at)}"
            for item in branch.opening_hours
        )
        if branch is not None
        else "unavailable"
    )
    service_names = ", ".join(item.name for item in session_data.services)
    return MOTOR_MITRA_PROMPT_TEMPLATE.format(
        today=spoken_date(now.date()) + f" {now.year}",
        calendar=build_calendar(now),
        first_name=session_data.first_name,
        preferred_language=session_data.preferred_language.value,
        business_hours=business_hours,
        shop_phone=shop_phone,
        service_names=service_names,
    )
