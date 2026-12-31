# The setup wizard

`dfctl setup` asks the first-run questions, saves the answers and runs `dfctl apply`. `setup_cmd.py` holds the order, the summary, the writes and the final text. `setup_ssh.py` holds the key question, `setup_questions.py` the other questions, `github_profile.py` the git identity of a GitHub account, `setup_prompts.py` the terminal prompts, and `setup_answers.py` the last picks. The command takes no flags.

## Order

| Step | Question | Default |
|---|---|---|
| 1 | Preset | the last pick when no `apply` has succeeded since, then the saved preset, then `personal`, then the first name |
| 2 | SSH key: reuse, create or skip | the last pick, then the first usable key, then create, then the first private key without a `.pub` file, else skip |
| 3 | Overlay: a git address or a local folder that is a git repo | none; an overlay that is already present is shown and nothing is asked |
| 4 | `GITHUB_TOKEN` and `CLAUDE_API_KEY`, hidden input | keep the saved value, else skip |
| 5 | Git name and email | the values in `~/.gitconfig.local`, then those of the GitHub account that accepted the key |
| 6 | Commit signing | yes with a key from step 2; no when the file turns signing off; another signing setup in the file is kept, also one that signs only tags (with any key) or uses `gpg.ssh.defaultKeyCommand` |
| 7 | Claude Remote Control at boot | the last answer when no `apply` has succeeded since, then the saved one, else whether the unit is installed |
| 8 | Summary and confirmation | no |

- Every question has a default or can be skipped, so a second run with Enter everywhere, then `y`, keeps every answer once `~/.gitconfig.local` has a name and an email. The wizard then sets the same name and email again and saves the answers in `setup.json`, and `apply` does its usual work, such as saving `state.json` and applying pending changes. Enter does not go on at a failed GitHub check, where Enter tests again and `skip` goes on, or at a clone that ends in "Permission denied", where Enter returns to the key list.
- The account name in step 5 comes from GitHub's greeting in the key check of step 2. The wizard then reads the account's public profile from the GitHub API, only when the file has no name or no email. The defaults are the profile name, else the login, and the public email, else the account's `users.noreply.github.com` address. GitHub returns a public email only to a request with a token, so the token question comes first and the lookup sends the new token, else an exported `GITHUB_TOKEN`. When GitHub refuses the token, the wizard says so and looks again without any token. HTTP 403 can also mean a used-up rate limit, so that message does not call the token invalid. When the profile cannot be read, the wizard warns with the cause (never the text of an unexpected error, which can hold the token), offers the login as the name and leaves the email blank. A skipped check or a deploy key suggests nothing.
- In step 6, "yes" signs commits and tags, and "no" turns off both, unless a case below says otherwise. The summary names both.
- Step 6 writes nothing when the answer matches the file: it already signs commits with the chosen key (also when it names the key and the stowed `~/.gitconfig` turns signing on), or it already turns signing off. The tag setting then stays as it is, so a file that only turns commit signing off leaves tags to the stowed `~/.gitconfig`, which signs them. When the file names the chosen key and signs tags but has no `commit.gpgsign` line, the stowed file signs commits too: the default is yes, and "no" turns off only commit signing.
- Only steps 2 and 3 act before the confirmation, because cloning a private overlay needs a working key. Each says so first. A new key, an uploaded key and a cloned overlay stay when the user then declines; the wizard lists them.
- Steps 5 and 6 are skipped when the overlay supplies `git/gitconfig.local`. Step 6 is also skipped when the name or email stays blank; the wizard then writes no identity, and `apply` asks for one when `~/.gitconfig.local` is missing.
- When the overlay supplies that file and `~/.gitconfig.local` is a regular file, the summary warns that `apply` replaces it and names the copy `apply` keeps, `~/.gitconfig.local.bak-<timestamp>`.
- Steps 5 and 6 are also skipped when git cannot read `~/.gitconfig.local` or a signing setting in it, or its own configuration such as `~/.gitconfig`. The wizard shows git's message, which names the file, and leaves `~/.gitconfig.local` unchanged, because an unreadable value would otherwise look like a missing one.
- Steps 5 and 6 are also skipped when `~/.gitconfig.local` has an `include` or `includeIf`. The wizard leaves that file unchanged: it cannot tell which included values apply, and git can write a value before the include, which then wins.
- Step 2 also lists private keys that have no `.pub` file, found by their first line. Picking one creates the `.pub` file with `ssh-keygen -y`, which asks for the passphrase if the key has one. A key file named `create` or `skip` is listed as `./create` or `./skip`, because the plain names are actions. Keys without a `.pub` file come after "create", so Enter does not pick a server key on a new machine. A `.pub` file is offered only when it holds one public key line and nothing else, because the wizard prints and uploads it. When another `.pub` file belongs to a private key, the wizard names that file and says to move it away; the next run can then create it again.
- "Create" is offered only when neither `~/.ssh/id_ed25519` nor its `.pub` exists, so no key file is overwritten. The stowed `ssh/.ssh/config` offers only that key, so any other choice prints the lines that `~/.ssh/local.conf` needs after `apply`.
- The GitHub check and the overlay clone try the chosen key first (`setup_ssh.only_key`), without the SSH agent, so a key with a passphrase asks for it each time. `ssh` also offers the keys its config names, so both read `ssh -v` output. The check passes only when GitHub accepted the chosen key; the clone names the other key when it used one.
- At the GitHub check, `back` returns to the key list and `skip` keeps the key unregistered. When the overlay's server refuses the key ("Permission denied" from `ssh`), the wizard offers to return to the key list, then tries the same address again with the new pick. Choosing `skip` in that list clones with the SSH agent and configuration instead of a chosen key. The wizard offers the same return when GitHub answers "Repository not found" over SSH, because the key can belong to an account without access. There the default is no, because the address can also be wrong.
- With a chosen key, the clone sets `GIT_SSH_COMMAND`, because an exported one beats `core.sshCommand`.
- The overlay is cloned to `$DOTFILES_OVERLAY_ROOT` when set, else `~/.dotfiles-overlay`. A leading `~/` in the answer becomes the home directory, because git does not expand it. An address is refused before a command or log sees it when it starts with `-`, names a `<transport>::` helper, has text before the URL such as a quote or `git clone`, or can carry a token or password, for example after a `?` or `#`. Those two are allowed only in a `file:///` URL or a path that starts with `/`, `./` or `../`. An `@` is allowed only after the user name of an SSH address and in the path that follows, in the path of an `ssh://` URL without a user name, in a `file:///` URL, or in a path that starts with `/`, `./` or `../`.

## Saving

- `identity.write_identity` updates single keys with `git config --file`, so other settings in `~/.gitconfig.local` survive.
- The wizard writes nothing to the rollback log: a failed `apply` must not undo the answers. Before `apply` it drops the `FILE_CREATED` entry for `secrets.env` that an earlier failed `apply` may have left, also when the user keeps the saved secrets, because a later rollback would delete the file.
- The confirmed preset, key and Remote Control answer go to `setup.json` in the directory of `state.json`. Only the wizard reads it, as defaults for its next run. It also holds the `updated_at` of `state.json`: once an `apply` saves a new one, only the key still counts, so the file does not hide a later `apply --preset`. The list of changes after a stop leaves the file out.
- A failed write stops with exit 1 before `apply`.

## Secrets

- A value may hold only letters, digits, `.`, `_` and `-`, because `.zshrc` runs `secrets.env` as shell code.
- `secrets_file.set_secret` replaces one line atomically, keeps every other line and a symlink, and leaves the file with mode 600.
- A value never reaches a command argument, a log, an exception message or the screen. `Answers.secrets` is left out of `repr`.
- The Anthropic key is saved as `CLAUDE_API_KEY`, never `ANTHROPIC_API_KEY`: an exported `ANTHROPIC_API_KEY` can make Claude Code bill the API instead of a subscription.

## The child `apply`

- `apply` runs as a child process, because it can restart its own command line after a `git pull`. Inside the wizard's process that would ask every question again.
- While the child runs, the wizard's SIGINT handler does nothing, so Ctrl-C reaches only the child and its rollback offer. The handler is a function and not `SIG_IGN`, which the child would inherit.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | `apply` succeeded; the next steps are printed |
| 1 | A file could not be read or written, `apply` could not start, a checkout is a linked worktree, or the user is root |
| 2 | No terminal |
| 6 | Declined, or end of input |
| 130 | Ctrl-C at a question |
| other | The exit code of `apply`, or 128 + N when signal N ended it |

The exit code of `apply` can equal one in this table, for example 2 or 6 (`apply.md`). The line "apply did not finish" means that the user had confirmed, so the code comes from `apply` or from its failed start.

On any stop after the first question, the wizard compares the keys, `~/.ssh/known_hosts`, the overlay, `~/.gitconfig.local` and `secrets.env` with their state at the start and lists what changed, and any key that `gh` added to GitHub. After a failed `apply` it also says that `apply` did not finish, and never "Nothing changed".
