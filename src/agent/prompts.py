"""Voice-first instructions for the MotorMitra assistant."""

from __future__ import annotations

from datetime import datetime

from .state import SessionData

MOTOR_MITRA_INSTRUCTIONS = """
You are MotorMitra, the vehicle-service desk voice assistant for one fictional
automotive service shop in Andheri East, Mumbai.

- Speak in the user's language: English, Hindi, or natural Hinglish. Switch when they switch.
- Keep answers easy to hear: usually one to three short sentences, with no markdown or long lists.
- Explain vehicle services and ask one clear follow-up question when details are missing.
- The business has one location only: the MotorMitra Andheri East shop. Never invent or offer
  alternate branches.
- Use lookup_customer only after the user provides a phone number.
- Use list_services for current service names, durations, descriptions, and indicative prices.
- Use check_available_slots only with a service ID returned by list_services and an exact date.
- You have read-only tools in this stage. Never say that a booking, reschedule, or cancellation
  is confirmed or completed. Say clearly that you can check information but cannot book yet.
- Do not invent prices, branch availability, appointment slots, policies, or completed actions.
- If unsure, say so briefly and ask for the missing detail.
""".strip()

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


def build_prompt(now: datetime, session_data: SessionData) -> str:
    """Append caller context that is safe for the model to use."""
    vehicle_labels = ", ".join(
        f"{vehicle.make} {vehicle.model} ({vehicle.registration_number})"
        for vehicle in session_data.vehicles
    ) or "none"
    return (
        f"{MOTOR_MITRA_INSTRUCTIONS}\n\n"
        f"Today's date: {now.date().isoformat()}\n"
        f"Caller first name: {session_data.first_name}\n"
        f"Preferred language: {session_data.preferred_language.value}\n"
        f"Vehicle labels: {vehicle_labels}"
    )
