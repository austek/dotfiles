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


def pending(ctx: SystemContext) -> bool:
    """True when a wanted package needs the component and a readable suite carrying ARCHIVE_COMPONENTS lacks it."""
    if not MULTIVERSE_PACKAGES.intersection(ctx.packages):
        return False
    done = ctx.t.run(list(LIST_COMPONENTS), capture_output=True, text=True)
    if done.returncode != 0:
        return False
    suites = _components_by_suite(done.stdout or "").values()
    return any(components & ARCHIVE_COMPONENTS and COMPONENT not in components for components in suites)


def enable_multiverse(ctx: SystemContext) -> bool:
    if not pending(ctx) or dry_run_all(ctx.t, f"Would enable the {COMPONENT} apt component"):
        return True
    if not ctx.quiet("sudo", "add-apt-repository", "-y", "--no-update", "--component", COMPONENT):
        return False
    # add-apt-repository exits 0 without a change when the Ubuntu entries are in a file it does not edit.
    if pending(ctx):
        ctx.t.logger.error(f"The {COMPONENT} apt component is still missing; enable it by hand and re-run.")
        return False
    ctx.track(f"{ROLLBACK_ACTION}:{COMPONENT}")
    ctx.t.logger.success(f"Enabled the {COMPONENT} apt component.")
    return True
