import pytest
from cli_support import ScriptedPrompts
from dotfiles_setup.log import Logger
from dotfiles_setup.setup_prompts import Option, choose, text, yes_no

OPTIONS = (Option("work", "Work"), Option("personal", "Personal"))


@pytest.mark.parametrize(("answers", "expected"), [
    (("",), "personal"), (("1",), "work"), (("work",), "work"), (("0", "3", "nope", "2"), "personal"),
    (("-1", "\u00b2", "1"), "work"),
])
def test_choose_takes_a_number_a_key_or_the_default(answers, expected):
    assert choose(ScriptedPrompts(*answers).prompts, Logger(dry_run=False), "Preset", OPTIONS, "personal") == expected


@pytest.mark.parametrize(("answer", "expected"), [("1", "2"), ("2", "personal"), ("", "2")])
def test_a_menu_number_beats_an_option_with_that_name(answer, expected):
    options = (Option("2", "Second"), Option("personal", "Personal"))
    assert choose(ScriptedPrompts(answer).prompts, Logger(dry_run=False), "Preset", options, "2") == expected


def test_choose_lists_every_option(capsys):
    choose(ScriptedPrompts("").prompts, Logger(dry_run=False), "Preset", OPTIONS, "personal")
    shown = capsys.readouterr().out
    assert "1) work - Work" in shown
    assert "2) personal - Personal" in shown


@pytest.mark.parametrize(("answers", "default", "expected"), [
    (("",), True, True), (("",), False, False), (("YES",), False, True), (("maybe", "n"), True, False),
])
def test_yes_no(answers, default, expected):
    assert yes_no(ScriptedPrompts(*answers).prompts, "Sign?", default=default) is expected


@pytest.mark.parametrize(("default", "suffix"), [(True, "[Y/n]"), (False, "[y/N]")])
def test_yes_no_shows_its_default(default, suffix):
    scripted = ScriptedPrompts("")
    yes_no(scripted.prompts, "Sign?", default=default)
    assert suffix in scripted.labels[0]


def test_text_strips_and_falls_back_to_the_default():
    scripted = ScriptedPrompts("  Ada ", "  ")
    assert [text(scripted.prompts, "Name", "Bob") for _ in range(2)] == ["Ada", "Bob"]
    assert "[Bob]" in scripted.labels[0]


@pytest.mark.parametrize("error", [EOFError, KeyboardInterrupt])
@pytest.mark.parametrize("ask", [
    lambda prompts: text(prompts, "Name"),
    lambda prompts: yes_no(prompts, "Sign?", default=True),
    lambda prompts: choose(prompts, Logger(dry_run=False), "Preset", OPTIONS, "work"),
], ids=["text", "yes_no", "choose"])
def test_the_end_of_input_and_ctrl_c_pass_through(error, ask):
    prompts = ScriptedPrompts(error()).prompts
    with pytest.raises(error):
        ask(prompts)
