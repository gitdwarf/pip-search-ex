from wcwidth import wcwidth, wcswidth

BREAK_CHARS = [" ", "-", "_", "/", "."]

def wrap_cell(text, width):
    """Wrap cell text with intelligent line breaking."""
    if not text:
        return [""]

    # Control characters (tab, newline, ESC ...) have no width and would break the box
    # (or inject terminal escape codes from a package summary): show them as spaces.
    text = "".join(" " if wcwidth(ch) < 0 else ch for ch in text)

    lines = []
    current = ""
    current_width = 0
    first = True
    max_width = width

    for ch in text:
        w = wcwidth(ch)
        if w < 0:
            w = 0

        if current_width + w > max_width:
            # Find break position
            break_pos = None
            for i in range(len(current) - 1, -1, -1):
                if current[i] in BREAK_CHARS:
                    break_pos = i
                    break

            if break_pos is not None:
                line = current[:break_pos + 1]
                remainder = current[break_pos + 1:]
            else:
                line = current
                remainder = ""

            # Add line with proper indentation
            if first:
                lines.append(line)
                first = False
                max_width = width - 2  # Indent continuation lines
            else:
                lines.append("  " + line)

            current = remainder + ch
            current_width = wcswidth(current)
        else:
            current += ch
            current_width += w

    # Add remaining text
    if current:
        if first:
            lines.append(current)
        else:
            lines.append("  " + current)

    return lines or [""]

def pad_block(lines, width, height):
    """Pad lines to fill a block of given width and height."""
    out = []
    for ln in lines:
        pad_len = width - wcswidth(ln)
        out.append(ln + " " * pad_len)
    while len(out) < height:
        out.append(" " * width)
    return out

# Narrowest terminal the four-column table fits in without overflowing:
# NAME 10 + VERSION 12 + STATUS 20 + SUMMARY 10 + 13 for borders and padding.
FULL_LAYOUT_MIN_COLS = 65
COMPACT_MIN_LINE = 22
MIN_TABLE_COLS = COMPACT_MIN_LINE + 2   # narrower than this, no table layout fits

def row_color_for(status_lines, theme):
    """Pick the row colour from the last status line (empty means Not Installed)."""
    status_head = status_lines[-1].split(" ", 1)[0] if status_lines else "Not"
    if status_head in ("Installed", "Newer"):
        return theme["installed"]
    if status_head == "Outdated":
        return theme["outdated"]
    if status_head == "Error":
        return theme["error"]
    return theme["not_installed"]

def print_compact_rows(rows, theme, line_width):
    """Narrow terminals: one block per package (name, version and status, then summary)."""
    border, header, default = theme["border"], theme["header"], theme["default"]
    inner = line_width - 2

    def emit(color, text):
        print(f"{border}│{default} {color}{pad_block([text], inner, 1)[0]}{default} {border}│{default}")

    title = "PACKAGES".center(inner)
    print(f"{border}│{default} {header}{title}{default} {border}│{default}")
    print(f"{border}├{'─' * line_width}┤{default}")
    for idx, (name, version, status_lines, summary) in enumerate(rows):
        color = row_color_for(status_lines, theme)
        status = " ".join(status_lines)
        for ln in wrap_cell(name, inner):
            emit(color, ln)
        for ln in wrap_cell(f"{version}  {status}".strip(), inner - 2):
            emit(color, "  " + ln)
        if summary:
            for ln in wrap_cell(summary, inner - 2):
                emit(color, "  " + ln)
        if idx < len(rows) - 1:
            print(f"{border}├{'─' * line_width}┤{default}")
    print(f"{border}└{'─' * line_width}┘{default}")

def print_table(rows, theme, basic_mode=False, cache_percent=0, result_count_text=None, filters=None):
    """Print formatted table with proper color coding and wrapping.
    
    Args:
        rows: List of (name, version, status_lines, summary) tuples
        theme: Color theme dict
        basic_mode: If True, shows "BASIC MODE" banner
        cache_percent: 0-100, shows cache building status if enhanced mode with <90% cache
        result_count_text: Optional result count text to show in header
        filters: Dict with 'installed', 'outdated', 'query' keys for filter banners
    """
    import shutil
    term_cols, _ = shutil.get_terminal_size(fallback=(120, 40))
    compact = term_cols < FULL_LAYOUT_MIN_COLS
    cols = max(term_cols - 2, 60)

    VER_WIDTH = 12
    STATUS_WIDTH = 20
    fixed_overhead = 8 + 5 + 2
    remaining = cols - (VER_WIDTH + STATUS_WIDTH + fixed_overhead)
    if remaining < 20:
        remaining = 20

    NAME_WIDTH = max(10, int(remaining * 0.35))
    SUMMARY_WIDTH = max(10, remaining - NAME_WIDTH)

    border = theme["border"]
    header = theme["header"]
    default = theme["default"]
    warning = theme["warning"]
    info = theme["info"]
    
    def hline(left, mid, right):
        """Line with column dividers (for table structure)"""
        return (
            f"{border}{left}"
            f"{'─' * (NAME_WIDTH + 2)}{mid}"
            f"{'─' * (VER_WIDTH + 2)}{mid}"
            f"{'─' * (STATUS_WIDTH + 2)}{mid}"
            f"{'─' * (SUMMARY_WIDTH + 2)}"
            f"{right}{default}"
        )
    
    # Width between the outer corners: (NAME+2) + │ + (VER+2) + │ + (STATUS+2) + │ + (SUMMARY+2)
    # = columns + padding (8) + dividers (3). Compact layout simply fills the terminal.
    if compact:
        line_width = max(term_cols - 2, COMPACT_MIN_LINE)
    else:
        line_width = NAME_WIDTH + VER_WIDTH + STATUS_WIDTH + SUMMARY_WIDTH + 8 + 3

    def hline_solid(left, right):
        """Solid line for banner separators (no column dividers)"""
        return f"{border}{left}{'─' * line_width}{right}{default}"

    # Add blank line before table for readability
    print()
    
    # Top border - solid line (no column dividers in banner section)
    print(hline_solid("┌", "┐"))
    
    # Target width for banners (should match hline solid width)
    banner_target_width = line_width
    
    # Helper to print left-aligned banner content
    def print_banner_left(text, color=info, print_separator=True, width_adjust=0):
        if compact and wcswidth(text) > banner_target_width:
            # Narrow terminal: wrap the banner instead of cutting it off
            *head, last = wrap_cell(text, banner_target_width)
            for ln in head:
                print_banner_left(ln, color, False, width_adjust)
            text = last
        # Use wcswidth for accurate display width (handles emoji correctly)
        text_display_width = wcswidth(text)
        if text_display_width < 0:
            text_display_width = len(text)

        padding_needed = banner_target_width - text_display_width + width_adjust
        if padding_needed > 0:
            line = text + " " * padding_needed
        else:
            # Text too long - truncate by display width
            out = ""
            wsum = 0
            for ch in text:
                w = wcwidth(ch)
                if w < 0:
                    w = 0
                if wsum + w > banner_target_width:
                    break
                out += ch
                wsum += w
            line = out + " " * max(0, banner_target_width - wsum)

        print(f"{border}│{color}{line}{default}{border}│{default}")
        if print_separator:
            print(hline_solid("├", "┤"))
    
    # Determine if status banner will be shown (show if --status flag, regardless of cache %)
    will_show_status_banner = filters and filters.get('status', False)

    # Combined search + result count banner
    from pip_search_ex.core.pypi import query_label
    search_text = query_label(
        filters.get('query') if filters else None,
        or_search=bool(filters and filters.get('or_search')),
        generated=bool(filters and filters.get('generated')),
    ) or "<ALL>"
    combined = f"🔍 Search: {search_text}     {result_count_text if result_count_text else ''}"
    has_more_banners = (filters and (filters.get('installed') or filters.get('outdated') or filters.get('full'))) or will_show_status_banner
    print_banner_left(combined, print_separator=has_more_banners)
    
    # Filter banners on second line (if any active) (📦🔓 display wide, need -1)
    filter_tags = []
    if filters:
        if filters.get('installed'):
            filter_tags.append("📦 INSTALLED")
        if filters.get('outdated'):
            filter_tags.append("🔴 OUTDATED")
        if filters.get('full'):
            filter_tags.append("🔓 FULL (no limit)")
    
    if filter_tags:
        filter_line = "  ".join(filter_tags)
        # Don't print separator if this is the last banner (no status banner after)
        print_banner_left(filter_line, warning, print_separator=will_show_status_banner)
    
    # Show status banner (if --status flag active)
    if will_show_status_banner:
        from pip_search_ex.core.pypi import cache_status_label
        print_banner_left(cache_status_label(cache_percent), info, print_separator=False)

    # Legend -- always last in the banner section, just above the table
    import os
    _is_root = (os.getuid() == 0) if hasattr(os, 'getuid') else False
    dim = theme["dim"]
    if _is_root:
        legend_text = "  [D] = distro-managed (check your package manager)"
    else:
        legend_text = "  [S] = system/root pip install  |  [D] = distro-managed (check your package manager)"
    print(hline_solid("├", "┤"))
    print_banner_left(legend_text, color=dim, print_separator=False)

    if compact:
        print(hline_solid("├", "┤"))
        print_compact_rows(rows, theme, line_width)
        return

    # Transition line from banners to table (with column dividers ┬)
    print(hline("├", "┬", "┤"))

    # Header row
    name_hdr = "NAME".center(NAME_WIDTH)
    version_hdr = "VERSION".center(VER_WIDTH)
    status_hdr = "INSTALLATION STATUS".center(STATUS_WIDTH)
    summary_hdr = "SUMMARY".center(SUMMARY_WIDTH)

    print(
        f"{border}│{default} {header}{name_hdr}{default} "
        f"{border}│{default} {header}{version_hdr}{default} "
        f"{border}│{default} {header}{status_hdr}{default} "
        f"{border}│{default} {header}{summary_hdr}{default} {border}│{default}"
    )

    print(hline("├", "┼", "┤"))

    # Data rows
    for idx, (name, version, status_lines, summary) in enumerate(rows):
        row_color = row_color_for(status_lines, theme)

        # Wrap cells
        name_lines = wrap_cell(name, NAME_WIDTH)
        summary_lines = wrap_cell(summary, SUMMARY_WIDTH)

        # Process status lines (may already be multi-line)
        status_cell_lines = []
        for line in status_lines:
            vis = wcswidth(line)
            if vis > STATUS_WIDTH:
                # Truncate if too long
                cut = STATUS_WIDTH
                out = ""
                wsum = 0
                for ch in line:
                    w = wcwidth(ch)
                    if w < 0:
                        w = 0
                    if wsum + w > cut:
                        break
                    out += ch
                    wsum += w
                line = out
                vis = wsum
            pad = STATUS_WIDTH - vis
            status_cell_lines.append(line + " " * pad)

        version_lines = [version[:VER_WIDTH].ljust(VER_WIDTH)]

        # Calculate row height
        row_height = max(
            len(name_lines),
            len(summary_lines),
            len(status_cell_lines),
            len(version_lines),
        )

        # Pad all blocks to same height
        name_block = pad_block(name_lines, NAME_WIDTH, row_height)
        version_block = pad_block(version_lines, VER_WIDTH, row_height)
        status_block = pad_block(status_cell_lines, STATUS_WIDTH, row_height)
        summary_block = pad_block(summary_lines, SUMMARY_WIDTH, row_height)

        # Print each line of the row
        for i in range(row_height):
            print(
                f"{border}│{default} {row_color}{name_block[i]}{default} "
                f"{border}│{default} {row_color}{version_block[i]}{default} "
                f"{border}│{default} {row_color}{status_block[i]}{default} "
                f"{border}│{default} {row_color}{summary_block[i]}{default} {border}│{default}"
            )

        # Print separator after row, but not after the last row
        if idx < len(rows) - 1:
            print(hline("├", "┼", "┤"))

    # Bottom border
    print(hline("└", "┴", "┘"))
