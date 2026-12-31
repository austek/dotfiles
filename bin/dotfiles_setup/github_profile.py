"""The git identity that a GitHub account suggests."""
from __future__ import annotations

import http.client
import json
import os
import unicodedata
import urllib.error
from collections.abc import Mapping
from dataclasses import dataclass, field
from http import HTTPStatus

from dotfiles_setup.identity import Identity
from dotfiles_setup.tooling import GITHUB_API, Tooling

_REFUSED: Mapping[int, str] = {
    HTTPStatus.UNAUTHORIZED: "Check that it is still valid.",
    HTTPStatus.FORBIDDEN: "The token has no access, or its rate limit is used up.",
}
_CONTROL_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
# Persian and Indic names need these two, although Unicode counts them as format characters.
_JOINERS = "\u200c\u200d"


@dataclass(frozen=True)
class Account:
    """A GitHub login and the token for its lookup. GitHub returns the public email only to a request with a token."""

    login: str
    token: str | None = field(default=None, repr=False)


def _fetch(t: Tooling, account: Account) -> str:
    """The profile as JSON text. Asks again without a token when GitHub refuses the token."""
    url = f"{GITHUB_API}users/{account.login}"
    token = account.token or os.environ.get("GITHUB_TOKEN")
    if not token:
        return t.fetch(url)
    try:
        return t.fetch(url, token=token)
    except urllib.error.HTTPError as error:
        if error.code not in _REFUSED:
            raise
        t.logger.warn(f"GitHub refused the GITHUB_TOKEN (HTTP {error.code}). {_REFUSED[error.code]}")
    return t.fetch(url, token="")


def _cause(error: Exception) -> str:
    """Leaves out the text of an unexpected error, because it can hold the token."""
    match error:
        case urllib.error.HTTPError(code=code):
            return f"HTTP {code}"
        case urllib.error.URLError(reason=reason):
            return str(reason)
        case _:
            return type(error).__name__


def _profile(t: Tooling, account: Account) -> Mapping[str, object]:
    """The public profile, or an empty one after a warning."""
    try:
        profile = json.loads(_fetch(t, account))
        cause = "unexpected answer"
    except (OSError, http.client.HTTPException, ValueError, RecursionError) as error:
        profile, cause = None, _cause(error)
    if isinstance(profile, dict):
        return profile
    t.logger.warn(f"Could not read the GitHub profile ({cause}), so some git defaults are missing.")
    return {}


def _is_plain(char: str) -> bool:
    return char in _JOINERS or unicodedata.category(char) not in _CONTROL_CATEGORIES


def _line(value: object) -> str:
    if not isinstance(value, str) or not all(map(_is_plain, value)):
        return ""
    return value.strip() if any(char not in _JOINERS and not char.isspace() for char in value) else ""


def _no_reply(login: str, account_id: object) -> str:
    return f"{account_id}+{login}@users.noreply.github.com" if type(account_id) is int else ""


def suggested_identity(t: Tooling, account: Account) -> Identity:
    """The account's public name and email, else its login and GitHub no-reply address. The email can be blank."""
    profile = _profile(t, account)
    email = _line(profile.get("email")) or _no_reply(account.login, profile.get("id"))
    return Identity(_line(profile.get("name")) or account.login, email)
