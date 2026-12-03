"""Enables the apt component that some wanted packages come from, before apt installs them."""
from __future__ import annotations

from dotfiles_setup.system_steps import SystemContext
from dotfiles_setup.tooling import dry_run_all

COMPONENT = "multiverse"
# Add every listed package that comes from COMPONENT, or apt cannot find it while the component is disabled.
MULTIVERSE_PACKAGES = frozenset({"mbrola", "mbrola-en1", "ubuntu-restricted-addons"})
# apt expands $(BASE_URI) and $(COMPONENT) itself. Without --no-release-info, sources with no downloaded index are omitted.
LIST_COMPONENTS = (
    "apt-get", "indextargets", "--no-release-info", "--format", "$(BASE_URI) $(COMPONENT)", "Created-By: Packages",
)
# Only Ubuntu archive suites carry these components; PPAs and vendor repositories do not.
ARCHIVE_COMPONENTS = frozenset({"restricted", "universe", COMPONENT})
ROLLBACK_ACTION = "APT_COMPONENT_ENABLED"


def _components_by_suite(listing: str) -> dict[str, set[str]]:
    suites: dict[str, set[str]] = {}
    for base_uri, _, component in (line.partition(" ") for line in listing.splitlines() if line.strip()):
        suites.setdefault(base_uri, set()).add(component)
    return suites


def _archive_suites(ctx: SystemContext) -> list[set[str]] | None:
    """The components of each suite carrying ARCHIVE_COMPONENTS, or None when apt cannot list its sources."""
    done = ctx.t.run(list(LIST_COMPONENTS), capture_output=True, text=True)
    if done.returncode != 0:
        return None
    suites = _components_by_suite(done.stdout or "").values()
    return [components for components in suites if components & ARCHIVE_COMPONENTS]


def _missing(suites: list[set[str]]) -> bool:
    return any(COMPONENT not in components for components in suites)


def pending(ctx: SystemContext) -> bool:
    """True when a wanted package needs the component and a readable suite carrying ARCHIVE_COMPONENTS lacks it."""
    if not MULTIVERSE_PACKAGES.intersection(ctx.packages):
        return False
    suites = _archive_suites(ctx)
    return suites is not None and _missing(suites)


def enable_multiverse(ctx: SystemContext) -> bool:
    before = _archive_suites(ctx) if MULTIVERSE_PACKAGES.intersection(ctx.packages) else None
    if before is None or not _missing(before) or dry_run_all(ctx.t, f"Would enable the {COMPONENT} apt component"):
        return True
    if not ctx.quiet("sudo", "add-apt-repository", "-y", "--no-update", "--component", COMPONENT):
        return False
    return _verify_enabled(ctx, before)


def _verify_enabled(ctx: SystemContext, before: list[set[str]]) -> bool:
    after = _archive_suites(ctx)
    # add-apt-repository exits 0 without a change when the Ubuntu entries are in a file it does not edit.
    if after is None or _missing(after):
        ctx.t.logger.error(f"The {COMPONENT} apt component is still missing; enable it by hand and re-run.")
        return False
    # Rollback removes the component from every suite, so it is recorded only when no suite had it before.
    if all(COMPONENT not in components for components in before):
        ctx.track(f"{ROLLBACK_ACTION}:{COMPONENT}")
    else:
        ctx.t.logger.info(f"Rollback keeps the {COMPONENT} apt component: some suites had it before.")
    ctx.t.logger.success(f"Enabled the {COMPONENT} apt component.")
    return True
