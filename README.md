# pip-search-ex

**A fast PyPI search with a classic table mode and an interactive TUI that can install, update and uninstall what it finds. The replacement for the discontinued `pip search`. Part of the [DwarvenSuite](https://github.com/gitdwarf).**

## Philosophy

- **One search, two front ends** -- the TUI, `--raw` and `--raw --raw` (CSV) all run the same core search. They differ only in how the results are drawn
- **Works immediately** -- every package name on PyPI is searchable from the first run; descriptions fill in as the cache grows
- **Gentle on PyPI** -- ETag-validated index, a browser-style metadata cache, and a rate-limited background worker. Never a request storm. The price is that anything not cached yet is fetched one request every 0.15 seconds, so a broad `--full` search on a cold cache is slow by design (about 720 matches took 110 seconds) and takes a second or two once cached
- **No surprises** -- the status column tells you what is installed, what is outdated, and who installed it

## What it does

`pip-search-ex` searches all of PyPI by package name, and by summary wherever the local metadata cache already knows it. The cache builds quietly in the background, so searches get richer the more you use it.

- **Name search** -- all 790K+ PyPI package names, instantly, from a local index
- **Description search** -- opportunistic, from cached metadata, improving over time
- **Installed status** -- every result is marked Installed, Outdated, Newer or Not Installed
- **Package management** -- install, update, reinstall, downgrade and uninstall from inside the TUI, with the list refreshing as soon as the action finishes

## Features

- **Inclusive OR search** -- `pip-search-ex pip search ex` matches `pip` OR `search` OR `ex` in name or description. No quotes needed
- **Exact lookups** -- `--packages` / `-p` looks up specific names; `--explicit` makes a normal query exact
- **Filters** -- `--installed` and `--outdated` are always exact and cache-only, so they never hit PyPI
- **Origin markers** -- `[S]` for a system (root) pip install, `[D]` for a distro-managed package. Your own user installs are left plain. A legend line explains them, and drops `[S]` when you are root
- **Two display modes** -- interactive TUI (default), or `--raw` for the classic table
- **CSV output** -- `--raw --raw` for scripts and pipes
- **PEP 668 aware** -- on externally-managed systems (Ubuntu, Debian and friends) the TUI adds `--break-system-packages` for you
- **20+ themes** -- including a light-terminal theme, plus your own drop-in XML themes
- **Cache status** -- `--status` shows how complete the local metadata cache is
- **Self-update notice** -- checked at most once every 24 hours

## Screenshots

A few examples, from a clean test environment with real PyPI data. Two of the packages are deliberately one version behind, to show Outdated.

**Search results.** Six exact lookups at once, with Installed, Outdated and Not Installed side by side.
<img width="1458" height="391" alt="01-tui-search-results" src="https://github.com/user-attachments/assets/84eb938d-2d78-4bd9-8806-997f7465cbf6" />

**Installed packages.** `--installed` lists what is on the machine, with the latest version and summary wherever the cache knows them. Outdated ones stand out.
<img width="1458" height="733" alt="02-tui-installed-only" src="https://github.com/user-attachments/assets/5d3c38e5-ec5a-4f9e-8e57-db9bd1aae265" />

**Package actions.** Enter on a package offers what fits its state. Here, an outdated one: update, uninstall or cancel.
<img width="1458" height="586" alt="03-tui-package-actions" src="https://github.com/user-attachments/assets/87faba5f-fd37-4ede-a109-e801d893017e" />

**Search box.** Press `s` to search again. Several words are an inclusive OR search, exactly as `--raw` treats them.
<img width="1458" height="586" alt="04-tui-search-box" src="https://github.com/user-attachments/assets/e33b4491-8ced-495a-83d0-c708f9840661" />

**Theme picker.** Press `t` to change theme on the fly.
<img width="1458" height="782" alt="05-tui-theme-selector" src="https://github.com/user-attachments/assets/113f41be-e0b1-4d3a-8cec-18dab23a7162" />

**Raw table.** `--raw` prints the classic bordered table, with colour-coded status.
<img width="1477" height="640" alt="06-raw-table" src="https://github.com/user-attachments/assets/a8c378ac-bd2e-49fe-92b5-274d6987ad18" />

**Filters and cache status.** `--outdated --raw --status` in the Nord theme: the filter banner, the cache banner and the table.
<img width="1477" height="545" alt="07-raw-outdated-status" src="https://github.com/user-attachments/assets/c77787e6-7f1d-4291-9cd1-e3aec30ab82c" />

**CSV.** `--raw --raw` for scripts and pipes: name, version, status, summary.
<img width="1477" height="234" alt="08-raw-csv" src="https://github.com/user-attachments/assets/236577fa-3702-431a-8a7a-5db22cdf5fcf" />

**No colour.** `--no-color` is plain text with no escape codes at all, safe to redirect to a file.
<img width="1477" height="640" alt="09-raw-no-color" src="https://github.com/user-attachments/assets/960f6115-d97b-4c67-aa99-da6b918e035a" />

**Every theme, in the TUI.** All 22 built-in themes. The six light themes get a light background in the TUI, from 2.0.14.
<img width="1824" height="3132" alt="10-themes-tui" src="https://github.com/user-attachments/assets/f50ca39d-151f-4015-8c0e-cf476301dedb" />

**Every theme, in `--raw`.** The same 22 in the raw table. Raw output uses your own terminal background, so the light themes are shown on a light one.
<img width="1824" height="4628" alt="11-themes-raw" src="https://github.com/user-attachments/assets/18b09c99-9e24-4d1a-95e3-29f8fc2db72f" />

## Installation

    pip install pip-search-ex

Or from source:

    git clone https://github.com/gitdwarf/pip-search-ex.git
    cd pip-search-ex
    pip install -e .

Requires Python 3.10+. Dependencies: requests, wcwidth, packaging, and textual.

`textual` is only needed for the interactive TUI. `pip install` brings it with the rest, but if it is missing (a source checkout, or you removed it later), `--version`, `--help`, `--raw` and `--raw --raw` all still work, with their themes. Run without `--raw` and pip-search-ex tells you that the TUI needs `textual` and how to install it (`pip install textual`, or your distro's `python3-textual`).

## Usage

    # Interactive TUI
    pip-search-ex django

    # Classic table
    pip-search-ex django --raw

    # CSV: name,version,status,summary
    pip-search-ex django --raw --raw

    # Inclusive OR across several words
    pip-search-ex pip search ex

    # Exact lookups
    pip-search-ex -p gtk4 jellyfin kodi
    pip-search-ex --explicit requests

    # What you have
    pip-search-ex --installed --raw
    pip-search-ex --outdated --raw

    # No 200-result cap
    pip-search-ex flask --full

    # Cache completion
    pip-search-ex django --raw --status

    # Force a fresh download of the PyPI index
    pip-search-ex django --flush

## Flags

| Flag | Action |
|---|---|
| `--raw` | Table output. Twice (`--raw --raw`) gives CSV |
| `--packages`, `-p` | Exact lookup of one or more package names (same matching as `--explicit`; names PyPI does not have show nothing) |
| `--explicit` | Exact name match only (case-insensitive; `-` `_` `.` equivalent); with several words each must match a name exactly |
| `--installed` | Only installed packages |
| `--outdated` | Only outdated packages |
| `--full` | Return every match instead of the first 200 (slow the first time on a broad query, by design: see Philosophy) |
| `--status` | Show the cache status banner |
| `--flush` | Force a fresh download of the PyPI index |
| `--version` | Print the version |
| theme flags | `--nord`, `--dracula`, `--inverse` and so on (see Themes) |

## TUI

- **Arrow keys or mouse** to move through results
- **Enter or click** on a package for its actions:
  - Install (not installed)
  - Update (outdated)
  - Reinstall (installed)
  - Uninstall (installed)
  - Downgrade (installed version newer than the server's)
- **s** opens the search box. It takes the same input as the command line: several words are an inclusive OR search, exactly as `--raw` treats them
- **e** toggles Explicit, **i** Installed only, **o** Outdated only, **f** Full (no 200-result cap)
- **t** changes theme on the fly
- **q** quits (or press **esc** twice)

## Raw mode

`--raw` prints a bordered table like the original `pip search`, with colour-coded status, origin markers, and wrapped descriptions. It plays well with the usual tools:

    pip-search-ex django --raw | grep -i rest
    pip-search-ex flask --raw --no-color > packages.txt

## Origin markers

| Marker | Meaning |
|---|---|
| (none) | Installed by you with pip, as your user |
| `[S]` | Installed system-wide by pip as root (not shown when you are root) |
| `[D]` | Distro-managed; check your package manager |

## Themes

Built in: `default`, `light-terminal`, `nord`, `solarized` (dark and light), `dracula`, `monokai`, `gruvbox`, `rose-pine` (and Moon, Dawn), `tokyo-night`, `catppuccin` (Latte, Frappe, Macchiato, Mocha), `atom-one` (dark and light), and more. `none` (also `--no-color`) gives plain text with no escape codes, safe to redirect to a file.

    pip-search-ex django --nord
    pip-search-ex flask --theme-solarized
    pip-search-ex numpy --inverse           # light terminal theme
    pip-search-ex pandas --light-terminal   # same thing
    pip-search-ex requests --no-color

Each theme has several alias flags (for example `--nord`, `--theme-nord`, `--tnrd`).

The TUI needs a terminal that reports 256 colours; with only 8 colours every theme looks much the same. PSE asks for 256 itself when `TERM` is plain `xterm` (the xterm default) or the terminal's terminfo says it has them. The linux console, `screen` and `vt100` are left as they are. For full 24-bit colour set `COLORTERM=truecolor`.

### Custom themes

Drop theme XML files into either directory. Both are scanned automatically; the config directory wins on a name clash, and both override bundled themes of the same name.

- `~/.config/pip-search-ex/themes/`
- `~/.cache/pip_search_ex/themes/`

Invalid or corrupt files are skipped with a warning and never crash PSE (it falls back to `default`). Check your themes with:

    python3 validate_themes.py

A valid theme needs all seven colour keys:

    <theme name="my-theme">
      <aliases>
        <alias>--theme-my-theme</alias>
        <alias>--my-theme</alias>
      </aliases>
      <colors>
        <installed>#56949f</installed>
        <outdated>#ea9d34</outdated>
        <not_installed>#575279</not_installed>
        <error>#b4637a</error>
        <header>#907aa9</header>
        <border>#cecacd</border>
        <default>#575279</default>
      </colors>
    </theme>

Colours are hex values, converted to ANSI 256-colour codes for the terminal. Add `plain="true"` to the `<theme>` tag (as the bundled `none` theme does) for a theme that emits no colour codes at all. Add `light="true"` for a theme made for a light terminal (as `light-terminal` and `solarized-light` are): the TUI then uses a light background instead of its black one. Add `<background>#fafafa</background>` inside `<colors>` to choose that background (hex, optional; without it Textual's light grey is used). Raw mode always uses your own terminal background.

## Cache

Everything lives in `~/.cache/pip_search_ex/`:

| File | Holds |
|---|---|
| `simple_index.json` | Every PyPI package name. Refreshed with ETags, 24 hour TTL |
| `metadata_db.json` | Version and summary per package. Each entry expires 360 days after it was last used, so packages you touch never go stale |
| `version_cache.json` | Fast version lookups |

A detached background worker fills the metadata cache at 2 requests a second.

## Changelog

See [CHANGELOG.md](CHANGELOG.md) for what changed in each release.

## Part of DwarvenSuite

All tools follow the same philosophy: small, fast, correct, as few dependencies as possible.

## Author

thedwarf -- gitdwarf

## Support / Tip Jar

If you find pip-search-ex useful, you can support the project:

[![Donate via PayPal](https://img.shields.io/badge/Donate-PayPal-blue?logo=paypal)](https://www.paypal.com/paypalme/gitdwarf)

## License

MIT -- see the LICENSE file for details.
