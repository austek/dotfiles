import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from _zsh_pty import tab

ROOT = Path(__file__).resolve().parent.parent
CREDCTL = ROOT / "local" / ".local" / "bin" / "credctl"
COMPLETION = ROOT / "omz" / ".oh-my-zsh" / "custom" / "completions" / "_credctl"

CONF = """\
# registries
docker  docker.one.example   # first
docker  docker.two.example
helm    charts.example
"""
HASH = "[0-9a-f]{10}"
PROPS = "repositoryUsername = me@example.com\nrepositoryPassword: s3cret=:value\n"


def _stub(stubs: Path, name: str, body: str) -> None:
    path = stubs / name
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(0o755)


@pytest.fixture
def box(tmp_path):
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    home = tmp_path / "home"
    (home / ".config" / "dotfiles").mkdir(parents=True)
    (home / ".gradle").mkdir()
    (home / ".config" / "dotfiles" / "credctl.conf").write_text(CONF)
    (home / ".gradle" / "gradle.properties").write_text(PROPS)
    log = tmp_path / "calls.log"
    for tool in ("docker", "helm", "kubectl"):
        _stub(stubs, tool, f'echo "{tool} $*" >> "$STUB_LOG"\ncat >> "$STUB_LOG.in"\n')
    _stub(stubs, "curl", 'cat >> "$STUB_LOG.in"\necho "curl $*" >> "$STUB_LOG"\nprintf "%s" "${STUB_CURL_OUT:-200}"\n')
    env = {
        "PATH": f"{stubs}:{os.environ['PATH']}",
        "HOME": str(home),
        "STUB_LOG": str(log),
    }
    return tmp_path, stubs, home, env


def _run(args, env, stdin=""):
    return subprocess.run([str(CREDCTL), *args], env=env, input=stdin, capture_output=True, text=True, check=False)


def _calls(env):
    log = Path(env["STUB_LOG"])
    return log.read_text().splitlines() if log.exists() else []


def _stdin(env):
    log = Path(env["STUB_LOG"] + ".in")
    return log.read_text() if log.exists() else ""


def test_no_arguments_prints_usage_and_exits_2(box):
    result = _run([], box[3])
    assert result.returncode == 2
    assert "Usage: credctl" in result.stderr


@pytest.mark.parametrize("args", [["--help"], ["login", "--help"], ["help"]])
def test_help_exits_0_and_names_the_config(box, args):
    result = _run(args, box[3])
    assert result.returncode == 0
    assert str(box[2] / ".config/dotfiles/credctl.conf") in result.stdout


def test_unknown_command_exits_2(box):
    result = _run(["frobnicate"], box[3])
    assert result.returncode == 2
    assert "unknown command 'frobnicate'" in result.stderr


def test_hosts_lists_all_and_filters_by_kind(box):
    assert _run(["hosts"], box[3]).stdout.split() == ["docker.one.example", "docker.two.example", "charts.example"]
    assert _run(["hosts", "helm"], box[3]).stdout.split() == ["charts.example"]


def test_hosts_rejects_an_unknown_kind(box):
    assert _run(["hosts", "oci"], box[3]).returncode == 2


def test_a_missing_config_names_the_path(box):
    (box[2] / ".config/dotfiles/credctl.conf").unlink()
    result = _run(["hosts"], box[3])
    assert result.returncode == 1
    assert "credctl.conf" in result.stderr
    assert "registries.conf" not in result.stderr


def test_a_config_under_the_old_name_is_named_with_the_new_path(box):
    conf = box[2] / ".config/dotfiles/credctl.conf"
    old = conf.rename(conf.with_name("registries.conf"))
    result = _run(["login"], box[3])
    assert result.returncode == 1
    assert f"rename {old} to {conf}" in result.stderr
    assert _calls(box[3]) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_an_unreadable_config_does_not_suggest_the_rename(box):
    conf = box[2] / ".config/dotfiles/credctl.conf"
    conf.with_name("registries.conf").write_text(CONF)
    conf.chmod(0)
    result = _run(["hosts"], box[3])
    assert result.returncode == 1
    assert f"cannot read {conf}" in result.stderr
    assert "registries.conf" not in result.stderr


def test_the_old_config_is_not_named_when_another_path_is_set(box):
    conf = box[2] / ".config/dotfiles/credctl.conf"
    conf.rename(conf.with_name("registries.conf"))
    result = _run(["hosts"], {**box[3], "REGISTRY_CONF": str(box[2] / "other.conf")})
    assert result.returncode == 1
    assert "other.conf" in result.stderr
    assert "registries.conf" not in result.stderr


def test_an_invalid_config_line_is_reported_with_its_number(box):
    (box[2] / ".config/dotfiles/credctl.conf").write_text("docker ok.example\ndockr bad.example\n")
    result = _run(["hosts"], box[3])
    assert result.returncode == 1
    assert "line 2: dockr bad.example" in result.stderr


def test_a_missing_credential_names_the_key_and_file(box):
    (box[2] / ".gradle/gradle.properties").write_text("repositoryUsername=me\n")
    result = _run(["login"], box[3])
    assert result.returncode == 1
    assert "no repositoryPassword" in result.stderr
    assert "gradle.properties" in result.stderr
    assert _calls(box[3]) == []


def test_environment_credentials_override_the_properties_file(box):
    env = {**box[3], "REGISTRY_USERNAME": "env-user", "REGISTRY_PASSWORD": "env-pass"}
    _run(["login", "docker", "docker.one.example"], env)
    assert _calls(env) == ["docker login docker.one.example --username env-user --password-stdin"]
    assert _stdin(env) == "env-pass"


def test_login_sends_the_password_on_stdin_only(box):
    result = _run(["login", "docker.one.example"], box[3])
    assert result.returncode == 0
    assert _calls(box[3]) == ["docker login docker.one.example --username me@example.com --password-stdin"]
    assert _stdin(box[3]) == "s3cret=:value"


def test_login_without_hosts_covers_every_kind(box):
    _run(["login"], box[3])
    assert _calls(box[3]) == [
        "docker login docker.one.example --username me@example.com --password-stdin",
        "docker login docker.two.example --username me@example.com --password-stdin",
        "helm registry login charts.example --username me@example.com --password-stdin",
    ]


def test_login_with_a_kind_covers_only_that_kind(box):
    _run(["login", "helm"], box[3])
    assert _calls(box[3]) == ["helm registry login charts.example --username me@example.com --password-stdin"]


def test_login_to_an_unconfigured_host_explains_how_to_name_its_kind(box):
    result = _run(["login", "other.example"], box[3])
    assert result.returncode == 1
    assert "credctl login docker|helm other.example" in result.stderr


def test_login_to_an_unconfigured_host_works_when_the_kind_is_named(box):
    result = _run(["login", "docker", "other.example"], box[3])
    assert result.returncode == 0
    assert _calls(box[3])[0].startswith("docker login other.example")


def test_login_tries_every_host_and_fails_when_one_fails(box):
    _stub(box[1], "docker", 'echo "docker $*" >> "$STUB_LOG"\ncat > /dev/null\n[[ $2 != docker.one.example ]]\n')
    result = _run(["login", "docker"], box[3])
    assert result.returncode == 1
    assert len(_calls(box[3])) == 2


def test_login_reports_a_missing_tool(box):
    (box[1] / "helm").unlink()
    only_system = {**box[3], "PATH": f"{box[1]}:/usr/bin:/bin"}
    if shutil.which("helm", path="/usr/bin:/bin"):
        pytest.skip("helm is installed system-wide")
    result = _run(["login", "helm"], only_system)
    assert result.returncode == 1
    assert "helm is not installed" in result.stderr


def test_custom_credential_keys_come_from_the_config(box):
    (box[2] / ".config/dotfiles/credctl.conf").write_text("credentials altUser altPass\ndocker d.example\n")
    (box[2] / ".gradle/gradle.properties").write_text("altUser=alt\naltPass=alt-secret\n")
    _run(["login"], box[3])
    assert _calls(box[3]) == ["docker login d.example --username alt --password-stdin"]
    assert _stdin(box[3]) == "alt-secret"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("repositoryPassword=a=b:c", "a=b:c"),
        ("  repositoryPassword : spaced  ", "spaced"),
        ("repositoryPassword = tabbed\r", "tabbed"),
    ],
)
def test_property_parsing_keeps_separators_inside_the_value(box, line, expected):
    (box[2] / ".gradle/gradle.properties").write_text(f"repositoryUsername=u\n{line}\n")
    _run(["login", "docker.one.example"], box[3])
    assert _stdin(box[3]) == expected


def test_check_reports_each_host_and_fails_on_a_rejection(box):
    env = {**box[3], "STUB_CURL_OUT": "401"}
    result = _run(["check", "docker"], env)
    assert result.returncode == 1
    assert result.stdout.count("rejected (401)") == 2


def test_check_passes_when_every_host_answers_200(box):
    result = _run(["check"], box[3])
    assert result.returncode == 0
    assert result.stdout.count(" ok") == 3
    assert "s3cret" not in " ".join(_calls(box[3]))


def test_tags_requires_host_and_repository(box):
    assert _run(["tags", "docker.one.example"], box[3]).returncode == 2


def test_tags_queries_the_v2_endpoint_of_a_configured_host(box):
    env = {**box[3], "STUB_CURL_OUT": '{"tags":["1","2"]}'}
    result = _run(["tags", "docker.one.example", "edge/edgecli"], env)
    assert result.returncode == 0
    assert "https://docker.one.example/v2/edge/edgecli/tags/list" in _calls(env)[0]


def test_repo_add_requires_name_and_url(box):
    assert _run(["repo-add", "only-name"], box[3]).returncode == 2


def test_repo_add_sends_the_password_on_stdin(box):
    _run(["repo-add", "charts", "https://charts.example"], box[3])
    assert _calls(box[3]) == [
        "helm repo add --force-update charts https://charts.example --username me@example.com --password-stdin"
    ]
    assert _stdin(box[3]) == "s3cret=:value"


def test_pull_secrets_applies_one_secret_per_docker_host_and_patches_the_account(box):
    result = _run(["pull-secrets", "-n", "dev", "-a", "robot"], box[3])
    assert result.returncode == 0
    calls = _calls(box[3])
    assert calls[:2] == ["kubectl --namespace dev apply -f -"] * 2
    patch = (
        r"kubectl --namespace dev patch serviceaccount robot --type=merge -p "
        rf'\{{"imagePullSecrets":\[\{{"name":"docker-one-example-{HASH}"\}},\{{"name":"docker-two-example-{HASH}"\}}\]\}}'
    )
    assert re.fullmatch(patch, calls[2])
    assert re.search(rf"^  name: docker-one-example-{HASH}$", _stdin(box[3]), re.MULTILINE)
    assert "s3cret" not in _stdin(box[3])


def test_pull_secrets_defaults_to_the_default_account_without_a_namespace(box):
    _run(["pull-secrets", "docker.two.example"], box[3])
    patch = rf'kubectl patch serviceaccount default --type=merge -p \{{"imagePullSecrets":\[\{{"name":"docker-two-example-{HASH}"\}}\]\}}'
    assert re.fullmatch(patch, _calls(box[3])[-1])


def test_pull_secrets_skips_duplicate_hosts(box):
    (box[2] / ".config" / "dotfiles" / "credctl.conf").write_text("docker Reg.Example:5000\nhelm Reg.Example:5000\n")
    _run(["pull-secrets"], box[3])
    calls = _calls(box[3])
    assert calls.count("kubectl apply -f -") == 1
    assert re.search(rf'"name":"reg-example-5000-{HASH}"\}}\]\}}$', calls[-1])


@pytest.mark.parametrize(
    "hosts",
    [
        ["reg.example:5000", "reg.example-5000"],
        ["a_b.example", "a-b.example"],
        ["_reg.example", "reg.example"],
        ["reg.example:5000", "reg-example-5000-2112360503"],
    ],
)
def test_pull_secrets_gives_distinct_hosts_distinct_dns_safe_secret_names(box, hosts):
    (box[2] / ".config" / "dotfiles" / "credctl.conf").write_text("".join(f"docker {h}\n" for h in hosts))
    _run(["pull-secrets"], box[3])
    names = re.findall(r"^  name: (\S+)$", _stdin(box[3]), re.MULTILINE)
    assert len(set(names)) == len(hosts)
    assert all(re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", n) for n in names)


def test_properties_follow_java_escapes_and_blank_separators(box):
    (box[2] / ".gradle" / "gradle.properties").write_text("repositoryUsername alice\nrepositoryPassword=s3cr\\=et\\\\x\n")
    _run(["login", "docker.one.example"], box[3])
    assert _calls(box[3]) == ["docker login docker.one.example --username alice --password-stdin"]
    assert _stdin(box[3]) == "s3cr=et\\x"


@pytest.mark.parametrize("host", ["typo.example", "charts.example"])
def test_pull_secrets_rejects_hosts_that_are_not_configured_docker_hosts(box, host):
    result = _run(["pull-secrets", host], box[3])
    assert result.returncode == 1
    assert f"{host} is not a docker host" in result.stderr
    assert _calls(box[3]) == []


def test_the_last_duplicate_property_wins(box):
    (box[2] / ".gradle" / "gradle.properties").write_text("repositoryUsername=me\nrepositoryPassword=first\r\nrepositoryPassword=second\r\n")
    _run(["login", "docker.one.example"], box[3])
    assert _stdin(box[3]) == "second"


def test_a_crlf_config_yields_clean_host_names(box):
    (box[2] / ".config" / "dotfiles" / "credctl.conf").write_bytes(b"docker a.example\r\nhelm b.example\r\n")
    assert _run(["hosts"], box[3]).stdout == "a.example\nb.example\n"


def test_help_after_a_host_is_a_usage_error_that_prints_the_help(box):
    result = _run(["tags", "docker.one.example", "-h"], box[3])
    assert result.returncode == 2
    assert "Usage: credctl tags" in result.stderr
    assert _calls(box[3]) == []


@pytest.mark.skipif(shutil.which("helm", path="/usr/bin:/bin") is not None, reason="helm is installed system-wide")
def test_a_missing_helm_does_not_stop_docker_logins(box):
    (box[1] / "helm").unlink()
    result = _run(["login"], {**box[3], "PATH": f"{box[1]}:/usr/bin:/bin"})
    assert result.returncode == 1
    assert "helm is not installed" in result.stderr
    assert [c for c in _calls(box[3]) if c.startswith("docker login")] == [
        "docker login docker.one.example --username me@example.com --password-stdin",
        "docker login docker.two.example --username me@example.com --password-stdin",
    ]


@pytest.mark.parametrize("flag", ["-n", "--account"])
def test_pull_secrets_option_without_a_value_exits_2(box, flag):
    assert _run(["pull-secrets", flag], box[3]).returncode == 2


def test_pull_secrets_rejects_an_unknown_option(box):
    assert _run(["pull-secrets", "--bogus"], box[3]).returncode == 2


COMMANDS = ["hosts", "login", "check", "tags", "repo-add", "pull-secrets"]


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("form", ["{} --help", "{} -h", "help {}"])
def test_each_command_has_its_own_help(box, command, form):
    result = _run(form.format(command).split(), box[3])
    assert result.returncode == 0
    assert result.stdout.startswith(f"Usage: credctl {command}")
    assert "Commands:" not in result.stdout
    assert _calls(box[3]) == []


@pytest.mark.parametrize("command", ["hosts", "login", "check"])
def test_help_is_recognised_after_a_kind(box, command):
    result = _run([command, "docker", "--help"], box[3])
    assert result.stdout.startswith(f"Usage: credctl {command}")
    assert _calls(box[3]) == []


@pytest.mark.parametrize(
    "args",
    [
        ["hosts", "npm"],
        ["login", "docker", "helm"],
        ["check", "helm", "docker"],
        ["tags"],
        ["repo-add", "name"],
        ["pull-secrets", "--bogus"],
        ["pull-secrets", "-n"],
    ],
)
def test_a_usage_error_prints_the_help_of_its_command(box, args):
    result = _run(args, box[3])
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith("credctl: ")
    assert f"Usage: credctl {args[0]}" in result.stderr


UNUSABLE_VALUES = [
    ["login", ""],
    ["login", "docker", ""],
    ["login", "docker", " "],
    ["login", "docker", "a.example b.example"],
    ["login", "docker.one.example", ""],
    ["check", "helm", ""],
    ["tags", "", "repo"],
    ["tags", "docker.one.example", ""],
    ["tags", "docker.one.example", "--help"],
    ["tags", "--bogus", "repo"],
    ["repo-add", "", "https://charts.example"],
    ["repo-add", "charts", ""],
    ["repo-add", "--bogus", "https://charts.example"],
    ["pull-secrets", ""],
    ["pull-secrets", " "],
    ["pull-secrets", "docker.one.example", ""],
    ["pull-secrets", "-n", ""],
    ["pull-secrets", "-a", ""],
    ["pull-secrets", "-n", "-a", "robot"],
    ["pull-secrets", "-n", "a b"],
    ["pull-secrets", "-a", " "],
]


@pytest.mark.parametrize("args", UNUSABLE_VALUES)
def test_an_unusable_value_reaches_no_tool(box, args):
    result = _run(args, box[3])
    assert result.returncode == 2
    assert _calls(box[3]) == []
    assert _stdin(box[3]) == ""


@pytest.mark.parametrize(
    "args",
    [
        *UNUSABLE_VALUES,
        ["hosts", "npm"],
        ["login", "docker", "helm"],
        ["check", "helm", "docker"],
        ["login", "docker", "--bogus"],
        ["login", "docker.one.example", "--bogus"],
        ["check", "--bogus"],
        ["check", "docker.one.example", "helm"],
        ["pull-secrets", "--bogus"],
        ["pull-secrets", "docker.one.example", "--bogus"],
        ["pull-secrets", "docker.one.example", "-n", "ns"],
    ],
)
def test_arguments_are_checked_before_config_and_tools(box, args):
    tools = box[0] / "bare-path"
    tools.mkdir()
    for tool in ("basename", "cat"):
        (tools / tool).symlink_to(shutil.which(tool))
    result = _run(args, {**box[3], "HOME": str(box[0] / "empty"), "PATH": str(tools)})
    assert result.returncode == 2
    assert f"Usage: credctl {args[0]}" in result.stderr


def test_tags_on_an_unlisted_host_does_not_suggest_naming_a_kind(box):
    result = _run(["tags", "unlisted.example", "repo"], box[3])
    assert result.returncode == 1
    assert "docker|helm" not in result.stderr
    assert "add it there" in result.stderr
    assert _calls(box[3]) == []


@pytest.mark.parametrize(
    "args",
    [
        ["tags", "docker.one.example", "-h"],
        ["login", "docker.one.example", "--help"],
        ["pull-secrets", "-n", "apps", "--help"],
    ],
)
def test_misplaced_help_is_not_called_an_unknown_option(box, args):
    result = _run(args, box[3])
    assert result.returncode == 2
    assert f"put '{args[-1]}' right after the command" in result.stderr
    assert "unknown option" not in result.stderr
    assert _calls(box[3]) == []


def test_help_for_an_unknown_command_is_a_usage_error(box):
    result = _run(["bogus", "--help"], box[3])
    assert result.returncode == 2
    assert "unknown command 'bogus'" in result.stderr


@pytest.mark.parametrize(
    "args",
    [["hosts", "helm", "docker"], ["login", "docker", "helm"], ["check", "helm", "docker"]],
)
def test_a_second_kind_is_a_usage_error(box, args):
    result = _run(args, box[3])
    assert result.returncode == 2
    assert result.stdout == ""
    assert f"run 'credctl {args[0]}'" in result.stderr
    assert _calls(box[3]) == []


@pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh not installed")
@pytest.mark.parametrize(
    ("line", "second_kind"),
    [("credctl hosts helm do", "docker"), ("credctl login docker he", "helm")],
)
def test_completion_offers_one_kind_only(box, line, second_kind):
    env = {**box[3], "PATH": f"{CREDCTL.parent}:/usr/bin:/bin", "XDG_CONFIG_HOME": str(box[2] / ".config")}
    screen = tab(box[0] / "zsh-home", line, COMPLETION.parent, env=env)
    assert f"{line.rsplit(' ', 1)[0]} {second_kind}" not in screen
    assert "bad option" not in screen


@pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh not installed")
@pytest.mark.parametrize("line", ["credctl login docker cha", "credctl pull-secrets cha"])
def test_completion_leaves_out_helm_hosts_where_docker_hosts_belong(box, line):
    env = {**box[3], "PATH": f"{CREDCTL.parent}:/usr/bin:/bin", "XDG_CONFIG_HOME": str(box[2] / ".config")}
    screen = tab(box[0] / "zsh-home", line, COMPLETION.parent, env=env)
    assert line in screen
    assert "charts.example" not in screen


@pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh not installed")
@pytest.mark.parametrize("line", ["credctl tags cha", "credctl login cha", "credctl pull-secrets cha"])
def test_completion_shows_why_there_are_no_hosts(box, line):
    conf = box[2] / ".config/dotfiles/credctl.conf"
    conf.rename(conf.with_name("registries.conf"))
    env = {**box[3], "PATH": f"{CREDCTL.parent}:/usr/bin:/bin", "XDG_CONFIG_HOME": str(box[2] / ".config")}
    screen = tab(box[0] / "zsh-home", line, COMPLETION.parent, env=env)
    assert "no registry list" in screen


@pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh not installed")
def test_completion_file_parses_in_zsh():
    assert subprocess.run(["zsh", "-n", str(COMPLETION)], check=False).returncode == 0


@pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh not installed")
@pytest.mark.parametrize(
    ("line", "completed"),
    [
        ("credctl hosts do", "credctl hosts docker"),
        ("credctl login he", "credctl login helm"),
        ("credctl login docker.one.example cha", "credctl login docker.one.example charts.example"),
        ("credctl login cha", "credctl login charts.example"),
        ("credctl login docker docker.o", "credctl login docker docker.one.example"),
        ("credctl tags cha", "credctl tags charts.example"),
        ("credctl pull-secrets docker.t", "credctl pull-secrets docker.two.example"),
    ],
)
def test_completion_offers_the_configured_hosts(box, line, completed):
    env = {**box[3], "PATH": f"{CREDCTL.parent}:/usr/bin:/bin"}
    screen = tab(box[0] / "zsh-home", line, COMPLETION.parent, env={**env, "XDG_CONFIG_HOME": str(box[2] / ".config")})
    assert completed in screen
    assert "bad option" not in screen
