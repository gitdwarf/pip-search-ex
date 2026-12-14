#!/usr/bin/env python3
import argparse
import os
import sys
from importlib.metadata import version as pkg_version, PackageNotFoundError

from pip_search_ex.core.theme_loader import load_themes

THEMES = load_themes("themes")

TUI_MISSING_MESSAGE = """\
pip-search-ex: the interactive (TUI) mode needs the 'textual' package (0.47 or newer), which is not available.

  Install it with:  pip install textual     (or your distro's python3-textual package)

Without it, raw output still works, with themes:
  pip-search-ex <query> --raw          table output
  pip-search-ex <query> --raw --raw    CSV output"""

def load_tui():
    """Import the TUI, the only part of pip-search-ex that needs textual.

    Returns the PipSearchApp class. If textual is missing (or too old to import),
    prints how to fix it and how to carry on without it, then exits. Any other
    import failure is a real bug and is raised as normal.
    """
    try:
        from pip_search_ex.tui.app import PipSearchApp
    except ImportError as e:
        if (e.name or "").split(".")[0] != "textual":
            raise
        print(TUI_MISSING_MESSAGE, file=sys.stderr)
        sys.exit(1)
    return PipSearchApp

def get_version():
    try:
        return pkg_version("pip-search-ex")
    except PackageNotFoundError:
        return "dev"

def add_theme_flags(parser):
    for name, data in THEMES.items():
        for alias in data["aliases"]:
            parser.add_argument(alias, action="store_const", const=name, dest="theme")

def parse_args():
    p = argparse.ArgumentParser(
        prog="pip-search-ex",
        description="Search PyPI packages with TUI or raw output."
    )
    p.add_argument("--version", action="version", version=f"pip-search-ex {get_version()}")
    p.add_argument("query", nargs="*", default=[])
    p.add_argument("--packages", "-p", nargs="+", metavar="PKG",
                   help="Look up specific packages by exact name (multi-item)")
    p.add_argument("--raw", action="count", default=0, help="Raw table output. Use twice for CSV.")

    # Cache control
    p.add_argument("--flush", "--force-refresh", action="store_true", dest="flush",
                   help="Force a fresh download of the PyPI index (ignore cache)")

    # Search mode
    p.add_argument("--explicit", action="store_true",
                   help="Exact name match only (case-insensitive, - _ . equivalent). No description search.")

    # Filters
    p.add_argument("--installed", action="store_true",
                   help="Show only installed packages (includes outdated, current, and newer)")
    p.add_argument("--outdated", action="store_true",
                   help="Show only outdated packages (installed but newer version available)")
    
    # Status display
    p.add_argument("--status", action="store_true",
                   help="Show cache status banner (local enhanced cache percentage)")

    # Limit
    p.add_argument("--full", action="store_true", dest="full",
                   help="Return all matches (no 200-result cap)")
    p.add_argument("--override-limit", action="store_true", dest="full",
                   help=argparse.SUPPRESS)  # Hidden backward compatibility alias

    add_theme_flags(p)
    p.set_defaults(theme="default")
    return p.parse_args()

def main():
    a = parse_args()
    theme_name = a.theme
    if theme_name not in THEMES:
        print(f"Warning: theme '{theme_name}' not found or invalid -- falling back to 'default'", file=sys.stderr)
        theme_name = "default"
    theme_entry = THEMES[theme_name]

    # Too narrow for any table or the TUI: fall back to CSV and say so
    import shutil
    from pip_search_ex.raw.table import MIN_TABLE_COLS
    term_cols = shutil.get_terminal_size(fallback=(120, 40)).columns
    if term_cols < MIN_TABLE_COLS and a.raw < 2:
        a.raw = 2
        print(f"Note: this terminal is only {term_cols} columns wide and the table and TUI need "
              f"at least {MIN_TABLE_COLS}, so output was switched to CSV (--raw --raw).", file=sys.stderr)

    # TUI mode needs textual: find out now, before any network or cache work
    PipSearchApp = None if a.raw else load_tui()
    from pip_search_ex.core.terminal import smart_colour_depth

    from pip_search_ex.core.pypi import plan_search
    query, or_search, no_live_fetch = plan_search(
        a.query, packages=a.packages, installed=a.installed, outdated=a.outdated)

    # --packages is an exact lookup, so it is --explicit for the search core
    explicit = a.explicit or bool(a.packages)

    # Set cache logging preference (core state, set once at startup)
    from pip_search_ex.core.pypi import set_cache_logging, check_self_update, gather_packages, IndexUnavailable
    set_cache_logging(a.status)

    # Self-update check (before anything else)
    check_self_update()

    # Shared kwargs for gather_packages (core search params only)
    gather_kwargs = dict(
        force_refresh=a.flush,
        explicit=explicit,
        override_limit=a.full,
        no_live_fetch=no_live_fetch,
        or_search=or_search,
    )
    
    # Filter state (separate from search params)
    filters = dict(
        installed=a.installed,
        outdated=a.outdated,
        full=a.full,
        status=a.status,
        or_search=or_search,
        no_live_fetch=no_live_fetch,
    )

    if a.raw:
        # Raw mode: pass function + params, it handles everything
        from pip_search_ex.raw.renderer import run_raw_mode
        try:
            run_raw_mode(query, theme_entry, gather_packages, gather_kwargs, filters, raw_level=a.raw)
            sys.stdout.flush()
        except BrokenPipeError:
            # The reader (head, a closed pager) stopped early. That is normal, not an error:
            # point stdout at /dev/null so the exit flush stays quiet, and leave.
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
            sys.exit(0)
        except IndexUnavailable as e:
            print(f"\n{e}\n", file=sys.stderr)
            sys.exit(1)
    else:
        # TUI mode: Launch immediately with empty data, search in background
        # This prevents blocking before TUI even starts
        smart_colour_depth()
        app = PipSearchApp(
            [],  # Start with empty results
            theme_entry, THEMES, query,
            explicit=explicit,
            installed_only=a.installed,
            outdated_only=a.outdated,
            full_mode=a.full,
            basic_mode=True,  # Will be updated when search completes
            initial_search=True,  # Signal that we need to search on mount
            show_cache_status=a.status,  # Pass --status flag
            or_search=or_search,
            no_live_fetch=no_live_fetch,
            force_refresh=a.flush,
        )
        app.run()
        
        # Force exit to kill any lingering threads
        # os._exit(0) bypasses cleanup and kills ThreadPoolExecutor workers immediately
        os._exit(0)

if __name__ == "__main__":
    main()
