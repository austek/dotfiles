import http.client
import json
import urllib.error
from pathlib import Path

import pytest
from dotfiles_setup.github_profile import Account, suggested_identity
from dotfiles_setup.identity import Identity
from dotfiles_setup.log import Logger
from dotfiles_setup.tooling import Tooling

NO_REPLY = "42+ada@users.noreply.github.com"


def _suggest(fetch, token=None):
    return suggested_identity(Tooling(Logger(dry_run=False), Path("unused"), fetch=fetch), Account("ada", token))


def _http_error(code):
    return urllib.error.HTTPError("https://api.github.com/users/ada", code, "no", None, None)


def _answer(**profile):
    return lambda _url: json.dumps(profile)


def test_it_asks_github_for_the_public_profile():
    urls = []
    _suggest(lambda url: urls.append(url) or "{}")
    assert urls == ["https://api.github.com/users/ada"]


@pytest.mark.parametrize(("profile", "expected"), [
    ({"id": 42, "name": "Ada L", "email": "ada@example.com"}, Identity("Ada L", "ada@example.com")),
    ({"id": 42, "name": "Ada L", "email": None}, Identity("Ada L", NO_REPLY)),
    ({"id": 42, "name": None, "email": " "}, Identity("ada", NO_REPLY)),
    ({"id": 42, "name": "Ada\x1b[2J", "email": "a\n@b"}, Identity("ada", NO_REPLY)),
    ({"id": 42, "name": 7, "email": 7}, Identity("ada", NO_REPLY)),
    ({"id": "x\n", "name": "Ada L"}, Identity("Ada L", "")),
    ({"id": True, "name": "Ada L"}, Identity("Ada L", "")),
    ({"id": 42, "name": "\u5c71\u7530\u3000\u592a\u90ce"}, Identity("\u5c71\u7530\u3000\u592a\u90ce", NO_REPLY)),
    ({"id": 42, "name": "\u0639\u0644\u06cc\u200c\u0631\u0636\u0627"},
     Identity("\u0639\u0644\u06cc\u200c\u0631\u0636\u0627", NO_REPLY)),
    ({"id": 42, "name": " \u200c ", "email": "\u200d"}, Identity("ada", NO_REPLY)),
    ({"id": 42, "name": "Ada\u202eL"}, Identity("ada", NO_REPLY)),
    ({"id": 42, "name": "Ada\u2028L"}, Identity("ada", NO_REPLY)),
    ({"id": 42, "name": "Ada\ud800"}, Identity("ada", NO_REPLY)),
    ({}, Identity("ada", "")),
])
def test_the_profile_gives_the_name_and_email(profile, expected):
    assert _suggest(_answer(**profile)) == expected


@pytest.mark.parametrize(("error", "cause"), [
    (urllib.error.URLError("offline"), "offline"), (TimeoutError(), "TimeoutError"),
    (http.client.IncompleteRead(b""), "IncompleteRead"), (_http_error(429), "HTTP 429"),
    (ValueError("Invalid header value b'Bearer t0ken'"), "ValueError"),
])
def test_a_failed_lookup_names_the_cause_and_leaves_the_login_as_the_name(error, cause, capsys):
    def fail(_url):
        raise error

    assert _suggest(fail) == Identity("ada", "")
    out = capsys.readouterr().out
    assert f"Could not read the GitHub profile ({cause})" in out
    assert "t0ken" not in out


@pytest.mark.parametrize(("code", "reason"), [(401, "still valid"), (403, "rate limit")])
def test_a_refused_token_is_reported_and_the_lookup_runs_without_it(code, reason, capsys):
    def fetch(_url, token=None):
        if token:
            raise _http_error(code)
        return '{"id": 42, "name": "Ada L"}'

    assert _suggest(fetch, "t0ken") == Identity("Ada L", NO_REPLY)
    out = capsys.readouterr().out
    assert f"GitHub refused the GITHUB_TOKEN (HTTP {code})" in out
    assert reason in out
    assert "t0ken" not in out


@pytest.mark.parametrize(("exported", "new", "sent"), [
    ("stale", "t0ken", ["t0ken", ""]),
    ("stale", None, ["stale", ""]),
])
def test_the_lookup_after_a_refusal_is_anonymous(monkeypatch, exported, new, sent):
    monkeypatch.setenv("GITHUB_TOKEN", exported)
    tokens = []

    def fetch(_url, token=None):
        tokens.append(token)
        if token != "":
            raise _http_error(401)
        return '{"id": 42, "name": "Ada L"}'

    assert _suggest(fetch, new) == Identity("Ada L", NO_REPLY)
    assert tokens == sent


@pytest.mark.parametrize("error", [urllib.error.URLError("offline"), _http_error(500)])
def test_another_failure_with_a_token_is_not_repeated(error):
    tokens = []

    def fail(_url, token=None):
        tokens.append(token)
        raise error

    assert _suggest(fail, "t0ken") == Identity("ada", "")
    assert tokens == ["t0ken"]


def test_an_account_does_not_show_its_token():
    assert "t0ken" not in repr(Account("ada", "t0ken"))


@pytest.mark.parametrize("body", ["<html>", "[]", "null", "[" * 200_000], ids=["html", "list", "null", "deep"])
def test_an_unexpected_answer_counts_as_a_failed_lookup(body, capsys):
    assert _suggest(lambda _url: body) == Identity("ada", "")
    assert "Could not read the GitHub profile" in capsys.readouterr().out
