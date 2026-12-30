"""Who did something and why, the way every history in Marlo writes it down."""

from datetime import timedelta, timezone

INDIA = timezone(timedelta(hours=5, minutes=30))
MARLO = "Marlo"  # how the history names steps no person took


def person(name: str) -> str:
    name = (name or "").strip()
    if not name or name.casefold() == MARLO.casefold():
        raise ValueError("A decision needs the name of the person who made it")
    return name


def reason(text: str) -> str:
    if not (text or "").strip():
        raise ValueError("Give a reason")
    return text.strip()
