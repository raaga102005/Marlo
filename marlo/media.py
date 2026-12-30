"""Voice notes and photos on disk, in a folder beside the shop's database."""

import secrets
from pathlib import Path

from marlo.forms import OTHER, PHOTO, VOICE, Media
from marlo.records import store

UNHEARD = "[?]"  # how the AI marks what it could not make out
LARGEST = 12_000_000  # bytes. Gemini takes 20 MB in one request, and sending makes a file a third bigger

# What Gemini can open: the name it is given there, the ending on disk, and the other names it goes by.
TYPES = {
    "audio/ogg": (VOICE, "ogg", "audio/opus application/ogg video/ogg"),  # WhatsApp's voice notes
    "audio/mpeg": (VOICE, "mp3", "audio/mp3"),
    "audio/m4a": (VOICE, "m4a", "audio/mp4 audio/x-m4a"),
    "audio/aac": (VOICE, "aac", ""),
    "audio/wav": (VOICE, "wav", "audio/x-wav audio/wave audio/vnd.wave"),
    "image/jpeg": (PHOTO, "jpg", "image/jpg"),
    "image/png": (PHOTO, "png", ""),
    "image/webp": (PHOTO, "webp", ""),
}
NAMES = {name: mime for mime, (_, _, others) in TYPES.items() for name in (mime, *others.split())}
ENDINGS = [ending for _, ending, _ in TYPES.values()] + ["jpeg", "opus"]  # for the desk's file box


def type_of(name: str, mime: str | None) -> str | None:
    """What a browser says about a file, or else what its name says: Windows does not know .ogg or .opus."""
    if mime in NAMES:
        return mime
    ending = name.rpartition(".")[2].lower()
    return {e: m for m, (_, e, _) in TYPES.items()}.get({"jpeg": "jpg", "opus": "ogg"}.get(ending, ending))


def folder_for(database: store.Where, shop_id: str) -> Path:
    return store.beside(database, shop_id, "media")


def keep(folder: Path, data: bytes, mime: str | None) -> Media:
    """Save it. A type that Marlo cannot open is not saved, and a person has to look at the original."""
    mime = NAMES.get((mime or "").split(";")[0].strip().lower())
    if mime is None or not data or len(data) > LARGEST:
        return Media(OTHER)
    kind, ending, _ = TYPES[mime]
    folder.mkdir(exist_ok=True)
    name = f"{secrets.token_hex(12)}.{ending}"  # never a name from outside
    (folder / name).write_bytes(data)
    return Media(kind, name, mime)
