from pathlib import Path
from types import SimpleNamespace

import pytest
from dotfiles_setup import uninstallers as un
from dotfiles_setup.log import Logger
from dotfiles_setup.result import Err, Ok
from dotfiles_setup.tooling import Tooling

UV_LIST = "serena-agent v1.0\n- serena\n"


class Machine:
    def __init__(self, answers=None):
        self.commands = []
        self.envs = []
        self.answers = answers or {}

    def __call__(self, argv, **kwargs):
        self.commands.append(list(argv))
        self.envs.append(kwargs.get("env"))
        for prefix, (code, out) in self.answers.items():
            if argv[: len(prefix)] == list(prefix):
                return SimpleNamespace(returncode=code, stdout=out, stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def ran(self, *prefix):
        return any(c[: len(prefix)] == list(prefix) for c in self.commands)


def make(tmp_path, machine=None, dry_run=False):
    return Tooling(Logger(dry_run=dry_run, verbosity=1), tmp_path, run=machine or Machine())


def test_parse_skips_comments_blanks_and_duplicates():
    assert un.parse("# x\n\nserena\nserena\nfoo\n") == ("serena", "foo")


def test_load_appends_overlay_extras_and_treats_missing_files_as_empty(tmp_path):
    base, overlay = tmp_path / "base", tmp_path / "overlay"
    (base / "packages").mkdir(parents=True)
    (overlay / "packages").mkdir(parents=True)
    assert un.load(base, overlay) == Ok(())
    (base / un.BASE_FILE).write_text("serena\n")
    (overlay / un.EXTRAS_FILE).write_text("other\nserena\n")
    assert un.load(base, overlay) == Ok(("serena", "other"))
    assert un.load(base, None) == Ok(("serena",))


def test_load_errs_on_an_unreadable_file(tmp_path):
    (tmp_path / un.BASE_FILE).mkdir(parents=True)
    assert isinstance(un.load(tmp_path, None), Err)


@pytest.mark.parametrize("relative", ["", "/etc", "../x", "a/../b"])
def test_home_path_rejects_empty_absolute_and_parent_paths(relative):
    with pytest.raises(ValueError):
        un.HomePath(relative)


def test_uv_tool_is_present_when_uv_tool_list_names_it(tmp_path):
    t = make(tmp_path, Machine({("uv", "tool", "list"): (0, UV_LIST)}))
    assert un.is_present(t, un.UvTool("serena-agent"))
    assert not un.is_present(t, un.UvTool("serena"))
    assert not un.is_present(t, un.UvTool("serena-agent-extra"))


def test_uv_tool_is_absent_when_uv_is_missing(tmp_path):
    t = make(tmp_path, Machine({("uv",): (127, "")}))
    assert not un.is_present(t, un.UvTool("serena-agent"))


def test_mcp_is_present_when_claude_json_lists_it_without_running_claude(tmp_path):
    machine = Machine()
    t = make(tmp_path, machine)
    assert not un.is_present(t, un.ClaudeMcp("serena"))
    (tmp_path / ".claude.json").write_text("not json")
    assert not un.is_present(t, un.ClaudeMcp("serena"))
    (tmp_path / ".claude.json").write_text('{"mcpServers": {"other": {}}}')
    assert not un.is_present(t, un.ClaudeMcp("serena"))
    (tmp_path / ".claude.json").write_text('{"mcpServers": {"serena": {}}}')
    assert un.is_present(t, un.ClaudeMcp("serena"))
    assert machine.commands == []


def test_pipx_tool_is_present_when_pipx_list_names_it(tmp_path):
    t = make(tmp_path, Machine({("pipx", "list", "--short"): (0, "other-tool 1.0\nserena-agent 1.2\n")}))
    assert un.is_present(t, un.PipxTool("serena-agent"))
    assert not un.is_present(t, un.PipxTool("serena"))


def test_pipx_tool_is_absent_when_pipx_is_missing(tmp_path):
    t = make(tmp_path, Machine({("pipx",): (127, "")}))
    assert not un.is_present(t, un.PipxTool("serena-agent"))


def test_remove_uninstalls_a_pipx_install(tmp_path):
    machine = Machine({("pipx", "list", "--short"): (0, "serena-agent 1.2\n")})
    assert un.remove(make(tmp_path, machine), "serena") is True
    assert machine.ran("pipx", "uninstall", "serena-agent")


def test_a_symlinked_parent_never_redirects_a_deletion(tmp_path):
    outside = tmp_path / "outside"
    (outside / "b").mkdir(parents=True)
    home = tmp_path / "home"
    home.mkdir()
    (home / "a").symlink_to(outside)
    assert un.remove_action(make(home), un.HomePath("a/b")) is False
    assert (outside / "b").is_dir()


def test_home_path_is_present_for_a_directory_and_for_a_symlink(tmp_path):
    t = make(tmp_path)
    assert not un.is_present(t, un.HomePath(".serena"))
    (tmp_path / ".serena").mkdir()
    assert un.is_present(t, un.HomePath(".serena"))
    (tmp_path / ".serena").rmdir()
    (tmp_path / ".serena").symlink_to(tmp_path / "missing")
    assert un.is_present(t, un.HomePath(".serena"))


def test_a_stale_link_is_present_only_while_it_dangles(tmp_path):
    t, link = make(tmp_path), un.StaleLink(un.HomePath(".config/zsh/functions/old"))
    path = tmp_path / ".config/zsh/functions/old"
    path.parent.mkdir(parents=True)
    assert not un.is_present(t, link)
    path.symlink_to(tmp_path / "gone")
    assert un.is_present(t, link)
    (tmp_path / "gone").write_text("x")
    assert not un.is_present(t, link)


def test_removing_a_stale_link_unlinks_a_dangling_link_and_keeps_anything_live(tmp_path):
    t = make(tmp_path)
    (tmp_path / "dangling").symlink_to(tmp_path / "gone")
    (tmp_path / "live").write_text("mine")
    assert un.remove_action(t, un.StaleLink(un.HomePath("dangling"))) is True
    assert un.remove_action(t, un.StaleLink(un.HomePath("live"))) is True
    assert not (tmp_path / "dangling").is_symlink()
    assert (tmp_path / "live").read_text() == "mine"


def test_removing_a_stale_link_keeps_a_directory_and_a_link_to_a_live_directory(tmp_path):
    t = make(tmp_path)
    (tmp_path / "tree").mkdir()
    (tmp_path / "tree" / "keep").write_text("mine")
    (tmp_path / "target").mkdir()
    (tmp_path / "live-link").symlink_to(tmp_path / "target")
    assert un.remove_action(t, un.StaleLink(un.HomePath("tree"))) is True
    assert un.remove_action(t, un.StaleLink(un.HomePath("live-link"))) is True
    assert (tmp_path / "tree" / "keep").read_text() == "mine"
    assert (tmp_path / "live-link").is_symlink()


def test_removing_a_stale_link_refuses_a_parent_outside_home(tmp_path):
    home, outside = tmp_path / "home", tmp_path / "outside"
    home.mkdir()
    outside.mkdir()
    (outside / "dangling").symlink_to(outside / "gone")
    (home / "escape").symlink_to(outside)
    assert un.remove_action(make(home), un.StaleLink(un.HomePath("escape/dangling"))) is False
    assert (outside / "dangling").is_symlink()


def test_a_file_that_replaces_the_link_after_the_check_is_kept(tmp_path, monkeypatch):
    t = make(tmp_path)
    path = tmp_path / "raced"
    path.symlink_to(tmp_path / "gone")
    real_rename = un.os.rename

    def swap_then_rename(src, dst, **fds):
        if src == "raced":
            path.unlink()
            path.write_text("mine")
        real_rename(src, dst, **fds)

    monkeypatch.setattr(un.os, "rename", swap_then_rename)
    assert un.remove_action(t, un.StaleLink(un.HomePath("raced"))) is True
    assert path.read_text() == "mine"
    assert [p.name for p in tmp_path.iterdir()] == ["raced"]


def test_a_held_file_never_replaces_a_newer_file_at_the_path(tmp_path, monkeypatch, capsys):
    t = make(tmp_path)
    path = tmp_path / "raced"
    path.symlink_to(tmp_path / "gone")
    real_rename = un.os.rename

    def swap_twice(src, dst, **fds):
        if src != "raced":
            real_rename(src, dst, **fds)
            return
        path.unlink()
        path.write_text("first")
        real_rename(src, dst, **fds)
        path.write_text("second")

    monkeypatch.setattr(un.os, "rename", swap_twice)
    assert un.remove_action(t, un.StaleLink(un.HomePath("raced"))) is False
    assert path.read_text() == "second"
    held = [p for p in tmp_path.iterdir() if p.name.startswith(".raced.dfctl-stale-")]
    assert [(h / "raced").read_text() for h in held] == ["first"]
    captured = capsys.readouterr()
    assert f"Could not remove {held[0]}; move anything in it you want to keep back to {path} by hand." in captured.out + captured.err


def test_a_file_left_by_an_earlier_run_is_never_reused_as_the_holding_place(tmp_path):
    t = make(tmp_path)
    earlier = tmp_path / ".raced.dfctl-stale-old"
    earlier.mkdir()
    (earlier / "raced").write_text("kept from before")
    (tmp_path / "raced").symlink_to(tmp_path / "gone")
    assert un.remove_action(t, un.StaleLink(un.HomePath("raced"))) is True
    assert (earlier / "raced").read_text() == "kept from before"
    assert sorted(p.name for p in tmp_path.iterdir()) == [".raced.dfctl-stale-old"]


def test_a_link_whose_target_cannot_be_checked_counts_as_live(tmp_path, monkeypatch):
    t = make(tmp_path)
    (tmp_path / "locked").symlink_to(tmp_path / "gone")
    real_stat = un.os.stat

    def denied(target, **kwargs):
        if Path(target) == tmp_path / "locked" and kwargs.get("follow_symlinks", True):
            raise PermissionError("denied")
        return real_stat(target, **kwargs)

    monkeypatch.setattr(un.os, "stat", denied)
    assert not un.is_present(t, un.StaleLink(un.HomePath("locked")))
    assert un.remove_action(t, un.StaleLink(un.HomePath("locked"))) is True
    assert (tmp_path / "locked").is_symlink()


def test_a_held_link_whose_target_cannot_be_checked_is_put_back(tmp_path, monkeypatch):
    t = make(tmp_path)
    (tmp_path / "locked").symlink_to(tmp_path / "gone")
    real_stat = un.os.stat

    def denied_from_parent(target, **kwargs):
        if target == str(tmp_path / "gone") and "dir_fd" in kwargs:
            raise PermissionError("denied")
        return real_stat(target, **kwargs)

    monkeypatch.setattr(un.os, "stat", denied_from_parent)
    assert un.remove_action(t, un.StaleLink(un.HomePath("locked"))) is True
    assert (tmp_path / "locked").is_symlink()
    assert [p.name for p in tmp_path.iterdir()] == ["locked"]


def test_a_relative_link_that_dangles_only_from_its_own_directory_is_removed(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / "dangling").symlink_to("../dangling.target")
    (home / "dangling.target").write_text("reachable only from the holding place")
    assert un.remove_action(make(home), un.StaleLink(un.HomePath("dangling"))) is True
    assert not (home / "dangling").is_symlink()


def test_a_relative_link_that_replaces_the_stale_link_and_is_live_is_kept(tmp_path, monkeypatch):
    t = make(tmp_path)
    (tmp_path / "sibling").write_text("x")
    (tmp_path / "raced").symlink_to(tmp_path / "gone")
    real_rename = un.os.rename

    def swap_then_rename(src, dst, **fds):
        if src == "raced":
            (tmp_path / "raced").unlink()
            (tmp_path / "raced").symlink_to("sibling")
        real_rename(src, dst, **fds)

    monkeypatch.setattr(un.os, "rename", swap_then_rename)
    assert un.remove_action(t, un.StaleLink(un.HomePath("raced"))) is True
    assert (tmp_path / "raced").read_text() == "x"


def test_a_link_through_a_regular_file_counts_as_dangling(tmp_path):
    t = make(tmp_path)
    (tmp_path / "blocker").write_text("x")
    (tmp_path / "broken").symlink_to("blocker/child")
    assert un.is_present(t, un.StaleLink(un.HomePath("broken")))
    assert un.remove_action(t, un.StaleLink(un.HomePath("broken"))) is True
    assert sorted(p.name for p in tmp_path.iterdir()) == ["blocker"]


def test_a_link_in_a_loop_counts_as_dangling(tmp_path):
    t = make(tmp_path)
    (tmp_path / "ping").symlink_to("pong")
    (tmp_path / "pong").symlink_to("ping")
    (tmp_path / "into-loop").symlink_to("ping")
    assert un.is_present(t, un.StaleLink(un.HomePath("into-loop")))
    assert un.remove_action(t, un.StaleLink(un.HomePath("into-loop"))) is True
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ping", "pong"]


def test_a_holding_place_swapped_for_a_symlink_is_never_entered(tmp_path, monkeypatch):
    home, outside = tmp_path / "home", tmp_path / "outside"
    home.mkdir()
    outside.mkdir()
    (home / "raced").symlink_to(home / "gone")
    (outside / "raced").write_text("never checked")
    real_open = un.os.open

    def swap_hold_then_open(target, flags, *args, **kwargs):
        if str(target).startswith(".raced.dfctl-stale-"):
            (home / target).rmdir()
            (home / target).symlink_to(outside)
        return real_open(target, flags, *args, **kwargs)

    monkeypatch.setattr(un.os, "open", swap_hold_then_open)
    assert un.remove_action(make(home), un.StaleLink(un.HomePath("raced"))) is False
    assert (outside / "raced").read_text() == "never checked"
    assert (home / "raced").is_symlink()


def test_a_holding_place_replaced_before_the_move_is_never_reported_as_a_removal(tmp_path, monkeypatch):
    t = make(tmp_path)
    (tmp_path / "raced").symlink_to(tmp_path / "gone")
    real_rename = un.os.rename

    def replace_hold_then_rename(src, dst, **fds):
        if src == "raced":
            hold = next(p for p in tmp_path.iterdir() if p.name.startswith(".raced.dfctl-stale-"))
            hold.rmdir()
            hold.mkdir()
        real_rename(src, dst, **fds)

    monkeypatch.setattr(un.os, "rename", replace_hold_then_rename)
    assert un.remove_action(t, un.StaleLink(un.HomePath("raced"))) is False
    assert (tmp_path / "raced").is_symlink()


def test_a_parent_opened_while_swapped_outside_home_is_refused(tmp_path, monkeypatch):
    home, outside = tmp_path / "home", tmp_path / "outside"
    (home / "dir").mkdir(parents=True)
    outside.mkdir()
    (home / "dir" / "dangling").symlink_to(home / "gone")
    (outside / "dangling").symlink_to(outside / "gone")
    real_open = un.os.open

    def open_while_swapped(target, flags, *args, **kwargs):
        if Path(target) != home / "dir":
            return real_open(target, flags, *args, **kwargs)
        (home / "dir").rename(home / "moved")
        (home / "dir").symlink_to(outside)
        opened = real_open(target, flags, *args, **kwargs)
        (home / "dir").unlink()
        (home / "moved").rename(home / "dir")
        return opened

    monkeypatch.setattr(un.os, "open", open_while_swapped)
    assert un.remove_action(make(home), un.StaleLink(un.HomePath("dir/dangling"))) is False
    assert (outside / "dangling").is_symlink()
    assert sorted(p.name for p in outside.iterdir()) == ["dangling"]


def test_the_deprecated_commands_entry_unlinks_the_links_of_the_removed_files(tmp_path):
    t = make(tmp_path)
    links = [un.stale_link_path(t, action) for action in un.REGISTRY["deprecated-commands"]]
    for link in links:
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(tmp_path / "removed" / link.name)
    assert un.pending(t, ["deprecated-commands"]) == ("deprecated-commands",)
    assert un.remove(t, "deprecated-commands") is True
    assert not any(link.is_symlink() for link in links)
    assert un.pending(t, ["deprecated-commands"]) == ()


def test_the_deprecated_commands_entry_covers_the_renamed_registry_command(tmp_path):
    t = make(tmp_path)
    links = {un.stale_link_path(t, action) for action in un.REGISTRY["deprecated-commands"]}
    assert {tmp_path / ".local/bin/registry", tmp_path / ".oh-my-zsh/custom/completions/_registry"} <= links


def test_a_live_user_binary_is_not_a_stale_link(tmp_path):
    t = make(tmp_path)
    action = un.StaleLink(un.UserBinary("registry"))
    path = tmp_path / ".local/bin/registry"
    path.parent.mkdir(parents=True)
    path.write_text("mine")
    assert un.is_present(t, action) is False
    un.remove_action(t, action)
    assert path.read_text() == "mine"


def test_a_user_binary_symlink_to_a_live_file_is_not_a_stale_link(tmp_path):
    t = make(tmp_path)
    action = un.StaleLink(un.UserBinary("registry"))
    target = tmp_path / "other-tool"
    target.write_text("mine")
    path = tmp_path / ".local/bin/registry"
    path.parent.mkdir(parents=True)
    path.symlink_to(target)
    assert un.is_present(t, action) is False
    un.remove_action(t, action)
    assert path.is_symlink()
    assert path.read_text() == "mine"


def test_pending_lists_only_registered_names_with_something_present(tmp_path):
    t = make(tmp_path, Machine({("uv", "tool", "list"): (0, "")}))
    assert un.pending(t, ["serena", "nope"]) == ()
    (tmp_path / ".serena").mkdir()
    assert un.pending(t, ["serena", "nope"]) == ("serena",)


def test_unknown_names_are_reported_and_never_removed(tmp_path):
    machine = Machine()
    assert un.unknown(["serena", "nope"]) == ("nope",)
    assert un.remove(make(tmp_path, machine), "nope") is False
    assert machine.commands == []


def test_remove_runs_uv_uninstall_and_mcp_remove_with_user_scope(tmp_path):
    (tmp_path / ".claude.json").write_text('{"mcpServers": {"serena": {}}}')
    machine = Machine({("uv", "tool", "list"): (0, UV_LIST)})
    assert un.remove(make(tmp_path, machine), "serena") is True
    assert machine.ran("uv", "tool", "uninstall", "serena-agent")
    assert machine.ran("claude", "mcp", "remove", "serena", "--scope", "user")


def test_remove_deletes_the_directory_tree_under_home(tmp_path):
    (tmp_path / ".serena/language_servers").mkdir(parents=True)
    (tmp_path / ".serena/language_servers/x").write_text("x")
    assert un.remove(make(tmp_path), "serena") is True
    assert not (tmp_path / ".serena").exists()


def test_mcp_removal_targets_the_main_config_even_when_an_account_dir_is_set(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/elsewhere")
    monkeypatch.setenv("UNINSTALL_TEST_MARKER", "kept")
    (tmp_path / ".claude.json").write_text('{"mcpServers": {"serena": {}}}')
    machine = Machine()
    assert un.remove_action(make(tmp_path, machine), un.ClaudeMcp("serena")) is True
    env = machine.envs[machine.commands.index(["claude", "mcp", "remove", "serena", "--scope", "user"])]
    assert "CLAUDE_CONFIG_DIR" not in env
    assert env["UNINSTALL_TEST_MARKER"] == "kept"


def test_home_path_is_present_for_a_regular_file_and_remove_deletes_it(tmp_path):
    t = make(tmp_path)
    assert not un.is_present(t, un.HomePath(".claude/example-sessions.json"))
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/example-sessions.json").write_text("{}")
    assert un.is_present(t, un.HomePath(".claude/example-sessions.json"))
    assert un.remove_action(t, un.HomePath(".claude/example-sessions.json")) is True
    assert not (tmp_path / ".claude/example-sessions.json").exists()
    assert (tmp_path / ".claude").is_dir()


def test_remove_grafana_deletes_its_binary_and_mcp_registration_and_nothing_else(tmp_path):
    bin_dir = tmp_path / ".local/bin"
    bin_dir.mkdir(parents=True)
    for name in ("mcp-grafana", "chip"):
        (bin_dir / name).write_text("x")
    (tmp_path / ".claude.json").write_text('{"mcpServers": {"grafana": {}}}')
    machine = Machine()
    assert un.remove(make(tmp_path, machine), "grafana") is True
    assert machine.ran("claude", "mcp", "remove", "grafana", "--scope", "user")
    assert sorted(p.name for p in bin_dir.iterdir()) == ["chip"]


def test_remove_unlinks_a_symlinked_dir_without_touching_its_target(tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "keep").write_text("k")
    (tmp_path / ".serena").symlink_to(target)
    assert un.remove(make(tmp_path), "serena") is True
    assert not (tmp_path / ".serena").is_symlink()
    assert (target / "keep").read_text() == "k"


def test_remove_skips_absent_actions_without_running_commands(tmp_path):
    machine = Machine({("uv", "tool", "list"): (0, "")})
    assert un.remove(make(tmp_path, machine), "serena") is True
    assert not machine.ran("uv", "tool", "uninstall")
    assert not machine.ran("claude", "mcp", "remove")


def test_remove_returns_false_when_a_command_fails_and_still_tries_the_rest(tmp_path):
    (tmp_path / ".serena").mkdir()
    (tmp_path / ".claude.json").write_text('{"mcpServers": {"serena": {}}}')
    machine = Machine({("uv", "tool", "list"): (0, UV_LIST), ("uv", "tool", "uninstall"): (1, "")})
    assert un.remove(make(tmp_path, machine), "serena") is False
    assert machine.ran("claude", "mcp", "remove")
    assert not (tmp_path / ".serena").exists()


def test_the_shipped_uninstall_file_lists_only_registered_names():
    repo = Path(__file__).resolve().parent.parent
    names = un.load(repo, None).value
    assert {"serena", "antigravity"} <= set(names)
    assert un.unknown(names) == ()


@pytest.mark.parametrize("relative", [
    "", "opt", "/opt/x", "opt/..", "opt/a/b", "etc/passwd", "usr/local/bin/../x", "usr/bin/x",
])
def test_system_path_accepts_only_a_direct_child_of_an_allowed_directory(relative):
    with pytest.raises(ValueError):
        un.SystemPath(relative)


def test_system_path_removal_runs_sudo_rm_on_exactly_that_path(tmp_path, system_root):
    (system_root / "opt/antigravity-ide").mkdir()
    machine = Machine()
    action = un.SystemPath("opt/antigravity-ide")
    t = make(tmp_path, machine)
    assert un.is_present(t, action)
    assert un.remove_action(t, action) is True
    assert machine.commands == [["sudo", "rm", "-rf", "--", str(system_root / "opt/antigravity-ide")]]


def test_system_path_removal_reports_a_failed_rm(tmp_path, system_root):
    (system_root / "opt/antigravity-ide").mkdir()
    t = make(tmp_path, Machine({("sudo", "rm"): (1, "")}))
    assert un.remove_action(t, un.SystemPath("opt/antigravity-ide")) is False


def test_a_symlinked_system_parent_never_redirects_a_deletion(tmp_path, system_root):
    (system_root / "opt").rmdir()
    (tmp_path / "elsewhere/antigravity-ide").mkdir(parents=True)
    (system_root / "opt").symlink_to(tmp_path / "elsewhere")
    machine = Machine()
    assert un.remove_action(make(tmp_path, machine), un.SystemPath("opt/antigravity-ide")) is False
    assert machine.commands == []


@pytest.mark.parametrize("relative,refresh", [
    ("usr/share/applications/antigravity-ide.desktop",
     ["sudo", "update-desktop-database", "usr/share/applications"]),
    ("usr/share/icons/hicolor/512x512/apps/antigravity-ide.png",
     ["sudo", "gtk-update-icon-cache", "-f", "-t", "usr/share/icons/hicolor"]),
])
def test_removing_a_desktop_file_or_icon_refreshes_its_cache(tmp_path, system_root, relative, refresh):
    (system_root / relative).write_text("x")
    machine = Machine()
    assert un.remove_action(make(tmp_path, machine), un.SystemPath(relative)) is True
    assert machine.commands[-1] == [*refresh[:-1], str(system_root / refresh[-1])]


def test_a_failed_cache_refresh_warns_but_the_removal_still_succeeds(tmp_path, system_root, capsys):
    relative = "usr/share/applications/antigravity-ide.desktop"
    (system_root / relative).write_text("x")
    t = make(tmp_path, Machine({("sudo", "update-desktop-database"): (1, "")}))
    assert un.remove_action(t, un.SystemPath(relative)) is True
    captured = capsys.readouterr()
    assert "update-desktop-database failed" in captured.out + captured.err


def test_a_name_needs_root_only_while_one_of_its_system_paths_is_there(tmp_path, system_root):
    t = make(tmp_path)
    (tmp_path / ".cache/dotfiles-setup/antigravity-ide").mkdir(parents=True)
    assert not un.needs_root(t, "antigravity")
    (system_root / "opt/antigravity-ide").mkdir()
    assert un.needs_root(t, "antigravity")
    assert not un.needs_root(t, "serena")
    assert not un.needs_root(t, "no-such-name")


LEGACY_FILES = (
    "usr/local/bin/antigravity",
    "usr/share/applications/antigravity.desktop",
    "usr/share/icons/hicolor/512x512/apps/antigravity.png",
)
LEGACY = un.MarkedInstall(un.SystemPath("opt/antigravity"), tuple(map(un.SystemPath, LEGACY_FILES)))


def test_the_registry_removes_every_location_antigravity_was_installed_to():
    assert set(un.REGISTRY["antigravity"]) == {
        un.SystemPath("opt/antigravity-ide"), un.SystemPath("opt/antigravity-ide.staging"),
        un.SystemPath("opt/antigravity-ide.old"), un.SystemPath("usr/local/bin/antigravity-ide"),
        un.SystemPath("usr/share/applications/antigravity-ide.desktop"),
        un.SystemPath("usr/share/icons/hicolor/512x512/apps/antigravity-ide.png"),
        LEGACY, un.CacheDir("antigravity-ide"),
    }


def _removed_paths(machine, system_root):
    return [argv[-1].removeprefix(f"{system_root}/") for argv in machine.commands if argv[:2] == ["sudo", "rm"]]


def test_legacy_files_without_the_legacy_install_directory_are_left_alone(tmp_path, system_root):
    for relative in LEGACY_FILES:
        (system_root / relative).write_text("x")
    t = make(tmp_path)
    assert not un.is_present(t, LEGACY)
    assert not un.needs_root(t, "antigravity")
    assert un.pending(t, ("antigravity",)) == ()


def test_a_legacy_install_removes_its_files_before_its_directory(tmp_path, system_root):
    (system_root / "opt/antigravity").mkdir()
    for relative in LEGACY_FILES:
        (system_root / relative).write_text("x")
    machine = Machine()
    assert un.remove_action(make(tmp_path, machine), LEGACY) is True
    assert _removed_paths(machine, system_root) == [*LEGACY_FILES, "opt/antigravity"]


def test_a_failed_legacy_file_removal_keeps_the_directory_so_it_is_offered_again(tmp_path, system_root):
    (system_root / "opt/antigravity").mkdir()
    for relative in LEGACY_FILES:
        (system_root / relative).write_text("x")
    machine = Machine({("sudo", "rm", "-rf", "--", str(system_root / LEGACY_FILES[0])): (1, "")})
    assert un.remove_action(make(tmp_path, machine), LEGACY) is False
    assert _removed_paths(machine, system_root) == list(LEGACY_FILES)
    assert un.needs_root(make(tmp_path), "antigravity")


def test_the_download_cache_follows_xdg_cache_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    cache = tmp_path / "xdg/dotfiles-setup/antigravity-ide"
    cache.mkdir(parents=True)
    t = make(tmp_path / "home")
    action = un.CacheDir("antigravity-ide")
    assert un.is_present(t, action)
    assert un.remove_action(t, action) is True
    assert not cache.exists()


def test_a_symlinked_cache_parent_never_redirects_a_deletion(tmp_path):
    outside = tmp_path / "outside/antigravity-ide"
    outside.mkdir(parents=True)
    (tmp_path / "home/.cache").mkdir(parents=True)
    (tmp_path / "home/.cache/dotfiles-setup").symlink_to(tmp_path / "outside")
    assert un.remove_action(make(tmp_path / "home"), un.CacheDir("antigravity-ide")) is False
    assert outside.is_dir()


@pytest.mark.parametrize("tool", ["", ".", "..", "a/b", "/abs"])
def test_cache_dir_accepts_only_a_bare_tool_name(tool):
    with pytest.raises(ValueError):
        un.CacheDir(tool)


def test_the_registry_covers_serena_with_all_three_actions():
    assert un.REGISTRY["serena"] == (
        un.UvTool("serena-agent"), un.PipxTool("serena-agent"), un.ClaudeMcp("serena"), un.HomePath(".serena"),
    )
