"""Who made a series: the writers and artists among Series.authors, without the translators, letterers,
assistants and other staff a provider lists (AniList's staff list has them all)."""

import re
from collections.abc import Iterable

# role names (lower case, a provider's note in brackets dropped) that make someone a creator:
# AniList's Story & Art / Story / Art / Original Story / Original Creator, MangaUpdates' Author / Artist
CREATOR_ROLES = {
    "story & art",
    "story and art",
    "story",
    "art",
    "original story",
    "original creator",
    "original work",
    "author",
    "artist",
    "writer",
    "illustration",
    "illustrator",
}

# the ones of them who drew it
ART_ROLES = ("story & art", "story and art", "art", "artist", "illustration", "illustrator")


def creator_roles(role: str | None) -> list[str] | None:
    """The creator roles in an author's role text ("Story & Art, Translator" -> ["Story & Art"]), or
    None when there are none, so the person isn't a creator. No role at all (a name typed in the editor,
    a provider that doesn't say) counts as a creator, with no roles."""
    parts = [re.sub(r"\s*\(.*?\)", "", p).strip() for p in (role or "").split(",")]
    parts = [p for p in parts if p]
    if not parts:
        return []
    kept = [p for p in parts if p.lower() in CREATOR_ROLES]
    return kept or None


def role_parts(roles: Iterable[str]) -> set[str]:
    """What someone with these creator roles did: "story", "art" or both. The sites name the same thing differently
    (AniList's "Story & Art" is MangaUpdates' "Author, Artist")."""
    out: set[str] = set()
    for role in (r.lower() for r in roles):
        if role in ART_ROLES:
            out.add("art")
        if role not in ART_ROLES or role.startswith("story"):
            out.add("story")
    return out


def creators(authors: Iterable[dict] | None) -> list[dict]:
    """Series.authors' creators, each name once with its creator roles: [{"name", "roles": [...]}]."""
    out: dict[str, list[str]] = {}
    for a in authors or []:
        name = (a.get("name") or "").strip()
        roles = creator_roles(a.get("role")) if name else None
        if roles is None:
            continue
        mine = out.setdefault(name, [])
        mine += [r for r in roles if r not in mine]
    return [{"name": n, "roles": r} for n, r in out.items()]
