import html
import re

_CODE_KEYWORDS: dict[str, set[str]] = {
    "python": {
        "def", "class", "return", "if", "elif", "else", "for", "while", "try", "except",
        "finally", "with", "as", "import", "from", "pass", "break", "continue", "yield",
        "async", "await", "lambda", "in", "not", "and", "or", "is", "None", "True", "False", "raise",
    },
    "js": {
        "function", "const", "let", "var", "return", "if", "else", "for", "while", "try",
        "catch", "async", "await", "import", "export", "from", "class", "new", "true", "false", "null",
    },
    "bash": {
        "if", "then", "else", "fi", "for", "do", "done", "case", "esac", "export", "local",
        "cd", "echo", "git", "python", "pytest", "ls", "mkdir", "rm", "cp", "mv", "grep",
    },
    "swift": {
        "func", "let", "var", "struct", "class", "enum", "return", "if", "else", "guard",
        "import", "for", "in", "while", "switch", "case", "true", "false", "nil", "try", "catch",
    },
}

_LANG_ALIAS = {
    "py": "python", "python3": "python",
    "javascript": "js", "ts": "js", "typescript": "js", "tsx": "js", "jsx": "js",
    "sh": "bash", "zsh": "bash", "shell": "bash",
}

_TOKEN_RE = re.compile(
    r"(?P<comment>#[^\n]*|//[^\n]*)"
    r"|(?P<string>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')"
    r"|(?P<number>\b\d+(?:\.\d+)?\b)"
    r"|(?P<ident>\b[A-Za-z_][A-Za-z0-9_]*\b)"
)


def highlight_code_html(raw_code: str, lang: str = "", *, theme: str = "dark") -> str:
    """Lightweight, zero-dependency syntax highlighting returning safe HTML."""
    norm_lang = _LANG_ALIAS.get(lang.strip().lower(), lang.strip().lower())
    keywords = _CODE_KEYWORDS.get(norm_lang, set())
    dark = theme != "light"
    c_comment = "#6A7891" if dark else "#6B7280"
    c_string = "#6EE7B7" if dark else "#047857"
    c_number = "#FCD34D" if dark else "#B45309"
    c_kw = "#A5B4FC" if dark else "#4F46E5"
    c_key = "#67E8F9" if dark else "#0E7490"

    if norm_lang == "json":
        def _json_sub(m: re.Match[str]) -> str:
            tok = html.escape(m.group(0))
            if m.group("string"):
                return f"<span style='color:{c_key};'>{tok}</span>"
            if m.group("number"):
                return f"<span style='color:{c_number};'>{tok}</span>"
            if m.group("ident") in {"true", "false", "null"}:
                return f"<span style='color:{c_kw}; font-weight:600;'>{tok}</span>"
            return tok

        parts: list[str] = []
        last = 0
        for m in _TOKEN_RE.finditer(raw_code):
            parts.append(html.escape(raw_code[last:m.start()]))
            parts.append(_json_sub(m))
            last = m.end()
        parts.append(html.escape(raw_code[last:]))
        return "".join(parts)

    if not keywords:
        return html.escape(raw_code)

    parts = []
    last = 0
    for m in _TOKEN_RE.finditer(raw_code):
        parts.append(html.escape(raw_code[last:m.start()]))
        tok = html.escape(m.group(0))
        if m.group("comment"):
            parts.append(f"<span style='color:{c_comment}; font-style:italic;'>{tok}</span>")
        elif m.group("string"):
            parts.append(f"<span style='color:{c_string};'>{tok}</span>")
        elif m.group("number") and norm_lang != "bash":
            parts.append(f"<span style='color:{c_number};'>{tok}</span>")
        elif m.group("ident") and m.group("ident") in keywords:
            parts.append(f"<span style='color:{c_kw}; font-weight:600;'>{tok}</span>")
        else:
            parts.append(tok)
        last = m.end()
    parts.append(html.escape(raw_code[last:]))
    return "".join(parts)


def extract_code_blocks(markdown_text: str) -> list[tuple[str, str]]:
    """Extract (language, code) tuples from fenced code blocks for Copy Code actions."""
    blocks: list[tuple[str, str]] = []
    lines = markdown_text.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        st = lines[i].strip()
        if st.startswith("```"):
            lang = st[3:].strip()
            body: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                body.append(lines[i])
                i += 1
            blocks.append((lang, "\n".join(body)))
        i += 1
    return blocks


def _format_inline(escaped_text: str, *, theme: str = "dark") -> str:
    """Apply inline Markdown formatting to already-HTML-escaped text."""
    dark = theme != "light"
    code_bg = "#191F2C" if dark else "#EEF1F6"
    code_fg = "#67E8F9" if dark else "#0E7490"
    code_bd = "#283144" if dark else "#D7DCE6"
    bold_fg = "#ffffff" if dark else "#0F172A"

    code_spans: list[str] = []

    def _stash_code(match: re.Match[str]) -> str:
        idx = len(code_spans)
        code_spans.append(
            f"<code style='background:{code_bg}; color:{code_fg}; border:1px solid {code_bd}; "
            f"padding:1px 5px; border-radius:4px; font-family:\"SF Mono\",Menlo,Monaco,monospace; font-size:12px;'>{match.group(1)}</code>"
        )
        return f"\x00CODE{idx}\x00"

    text = re.sub(r"`([^`]+)`", _stash_code, escaped_text)
    text = re.sub(r"\*\*([^*]+)\*\*", rf"<b style='color:{bold_fg};'>\1</b>", text)
    text = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<i>\1</i>", text)

    for idx, snippet in enumerate(code_spans):
        text = text.replace(f"\x00CODE{idx}\x00", snippet)
    return text


def _is_table_separator(line: str) -> bool:
    stripped = line.strip().strip("|").strip()
    if not stripped or "-" not in stripped:
        return False
    cells = [c.strip() for c in stripped.split("|")]
    return all(bool(re.match(r"^:?-{2,}:?$", c)) for c in cells)


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    stripped = stripped.removeprefix("|")
    stripped = stripped.removesuffix("|")
    return [cell.strip() for cell in stripped.split("|")]


def markdown_to_html(markdown_text: str, *, theme: str = "dark") -> str:
    """Convert Markdown (tables, lists, syntax-highlighted code blocks, headings, bold/code) to HTML."""
    dark = theme != "light"
    pre_bg = "#0B0E14" if dark else "#F4F6FA"
    pre_bd = "#1E2534" if dark else "#D7DCE6"
    pre_fg = "#D5DFEE" if dark else "#1E293B"
    lang_fg = "#667188" if dark else "#64748B"
    th_bg = "#191F2C" if dark else "#EEF1F6"
    th_fg = "#F3F6FA" if dark else "#111827"
    tbl_bd = "#283144" if dark else "#D7DCE6"
    row_a = "#10141C" if dark else "#FFFFFF"
    row_b = "#151A25" if dark else "#F8F9FB"
    td_bd = "#1E2534" if dark else "#E6E9F0"
    td_fg = "#D5DFEE" if dark else "#1F2937"
    head_fg = "#f8fafc" if dark else "#0F172A"

    lines = markdown_text.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Fenced code block with syntax highlighting + subtle language tag
        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            code_lines: list[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            highlighted = highlight_code_html("\n".join(code_lines), lang, theme=theme)
            lang_hdr = (
                f"<div style='background:{th_bg}; color:{lang_fg}; border:1px solid {pre_bd}; "
                f"border-bottom:none; border-top-left-radius:9px; border-top-right-radius:9px; "
                f"padding:4px 12px; margin:8px 0 0 0; font-size:10px; font-weight:700; "
                f"text-transform:uppercase; letter-spacing:0.7px;'>{html.escape(lang)}</div>"
                if lang
                else ""
            )
            top_radius = "0px" if lang else "9px"
            top_margin = "0" if lang else "8px"
            out.append(
                f"{lang_hdr}<pre style='background:{pre_bg}; border:1px solid {pre_bd}; "
                f"border-top-left-radius:{top_radius}; border-top-right-radius:{top_radius}; "
                f"border-bottom-left-radius:9px; border-bottom-right-radius:9px; "
                f"padding:10px 13px; margin:{top_margin} 0 8px 0; "
                f"font-family:\"SF Mono\",Menlo,Monaco,monospace; font-size:12px; color:{pre_fg}; line-height:1.45;'>"
                f"{highlighted}</pre>"
            )
            continue

        # Markdown table
        if "|" in stripped and i + 1 < n and _is_table_separator(lines[i + 1]):
            headers = _split_table_row(line)
            i += 2
            rows: list[list[str]] = []
            while i < n and "|" in lines[i].strip() and lines[i].strip():
                rows.append(_split_table_row(lines[i]))
                i += 1

            table_parts = [
                (
                    "<table cellspacing='0' cellpadding='6' "
                    f"style='border-collapse:collapse; width:100%; margin:8px 0; "
                    f"border:1px solid {tbl_bd}; font-size:12px;'>"
                ),
                f"<thead><tr style='background:{th_bg}; color:{th_fg};'>",
            ]
            for h in headers:
                cell = _format_inline(html.escape(h), theme=theme)
                table_parts.append(
                    f"<th align='left' style='border:1px solid {tbl_bd}; padding:7px 10px;'>{cell}</th>"
                )
            table_parts.append("</tr></thead><tbody>")

            for r_idx, row in enumerate(rows):
                bg = row_a if r_idx % 2 == 0 else row_b
                table_parts.append(f"<tr style='background:{bg};'>")
                for c_idx in range(len(headers)):
                    raw_val = row[c_idx] if c_idx < len(row) else ""
                    cell = _format_inline(html.escape(raw_val), theme=theme)
                    table_parts.append(
                        f"<td style='border:1px solid {td_bd}; padding:6px 10px; color:{td_fg};'>{cell}</td>"
                    )
                table_parts.append("</tr>")

            table_parts.append("</tbody></table>")
            out.append("".join(table_parts))
            continue

        # Headings
        heading_match = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if heading_match:
            level = len(heading_match.group(1))
            sizes = {1: "16.5px", 2: "15px", 3: "14px", 4: "13px"}
            text = _format_inline(html.escape(heading_match.group(2)), theme=theme)
            out.append(
                f"<div style='font-size:{sizes[level]}; font-weight:700; "
                f"color:{head_fg}; margin:10px 0 4px 0;'>{text}</div>"
            )
            i += 1
            continue

        # Unordered list
        if re.match(r"^[-*•]\s+", stripped):
            items: list[str] = []
            while i < n and re.match(r"^\s*[-*•]\s+", lines[i]):
                item_text = re.sub(r"^\s*[-*•]\s+", "", lines[i]).strip()
                items.append(
                    f"<li style='margin:3px 0;'>{_format_inline(html.escape(item_text), theme=theme)}</li>"
                )
                i += 1
            out.append(
                "<ul style='margin:6px 0 8px 18px; padding:0;'>" + "".join(items) + "</ul>"
            )
            continue

        # Ordered list
        if re.match(r"^\d+[.)]\s+", stripped):
            items = []
            while i < n and re.match(r"^\s*\d+[.)]\s+", lines[i]):
                item_text = re.sub(r"^\s*\d+[.)]\s+", "", lines[i]).strip()
                items.append(
                    f"<li style='margin:3px 0;'>{_format_inline(html.escape(item_text), theme=theme)}</li>"
                )
                i += 1
            out.append(
                "<ol style='margin:6px 0 8px 18px; padding:0;'>" + "".join(items) + "</ol>"
            )
            continue

        # Normal paragraph
        para_lines: list[str] = []
        while i < n:
            cur = lines[i].strip()
            if (
                not cur
                or cur.startswith("```")
                or re.match(r"^(#{1,4})\s+", cur)
                or re.match(r"^[-*•]\s+", cur)
                or re.match(r"^\d+[.)]\s+", cur)
                or ("|" in cur and i + 1 < n and _is_table_separator(lines[i + 1]))
            ):
                break
            para_lines.append(_format_inline(html.escape(cur), theme=theme))
            i += 1
        out.append(
            "<p style='margin:4px 0 8px 0; line-height:1.52;'>"
            + "<br>".join(para_lines)
            + "</p>"
        )

    return "".join(out)
