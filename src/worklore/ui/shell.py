from dataclasses import dataclass
from typing import Literal

from fastapi import Request

Theme = Literal["light", "dark", "system"]
THEME_COOKIE = "wl_theme"
_VALID_THEMES: dict[str, Theme] = {
    "light": "light",
    "dark": "dark",
    "system": "system",
}


@dataclass(frozen=True)
class OrgOption:
    id: str
    name: str
    role: Literal["owner", "admin", "member"]
    status: Literal["active", "suspended", "removed"]
    pending: bool
    disambiguate: bool = False


@dataclass(frozen=True)
class NavProject:
    id: str
    name: str
    sections: tuple[str, ...]


@dataclass(frozen=True)
class Shell:
    display_name: str
    username: str
    actor_id: str | None
    csrf_token: str
    theme: Theme
    org: OrgOption | None
    orgs: tuple[OrgOption, ...]
    inbox_count: int
    projects: tuple[NavProject, ...]
    entries: frozenset[str]
    current: str
    project_roles: tuple[str, ...] = ()
    demo: bool = False
    context_version: int | None = None
    context_scope: str = ""


def theme_preference(request: Request) -> Theme:
    cookie = request.cookies.get(THEME_COOKIE, "")
    return _VALID_THEMES.get(cookie, "system")
