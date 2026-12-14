"""Terminal colour depth for the TUI.

Textual (through Rich) decides how many colours to use from $TERM and $COLORTERM.
Plain `TERM=xterm` is the xterm default, and names such as `alacritty` are not
recognised, so both end up in 8 colours: every theme then collapses to the same
few ANSI colours. Almost every terminal that says one of these names can show 256,
so say so, for this process only.
"""
import os
import sys

PLAIN_XTERM = ("xterm", "xterm-color")
SAID_ENOUGH = ("256color", "truecolor", "direct", "kitty")  # the names Rich reads as 256+


def terminfo_colors(term):
    """How many colours the terminfo entry for `term` claims (0 if unknown)."""
    try:
        import curses
        curses.setupterm(term=term, fd=sys.__stdout__.fileno())
        return curses.tigetnum("colors")
    except Exception:
        return 0


def smart_colour_depth(env=None, colors_of=terminfo_colors):
    """Ask for 256 colours when the terminal clearly has them but its name does not say so.

    Left alone: COLORTERM already set (the user or terminal said), a name that already
    says 256color or truecolor, and everything that really is limited (linux console,
    vt100, screen). Returns True if $TERM was changed."""
    env = os.environ if env is None else env
    term = env.get("TERM", "")
    if not term or env.get("COLORTERM") or term.endswith(SAID_ENOUGH):
        return False
    if term in PLAIN_XTERM or colors_of(term) >= 256:
        env["TERM"] = "xterm-256color"
        return True
    return False
