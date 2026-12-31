import html
import re


def _format_inline(escaped_text: str) -> str:
    """Apply inline Markdown formatting to already-HTML-escaped text."""
    # Inline code first so asterisks inside backticks aren't touched
    code_spans: list[str] = []

    def _stash_code(match: re.Match[str]) -> str:
        idx = len(code_spans)
        code_spans.append(
            "<code style='background:#191F2C; color:#67E8F9; border:1px solid #283144; "
            f"padding:1px 5px; border-radius:4px; font-family:\"SF Mono\",Menlo,Monaco,monospace; font-size:12px;'>{match.group(1)}</code>"
        )
        return f"\x00CODE{idx}\x00"

    text = re.sub(r"`([^`]+)`", _stash_code, escaped_text)
    text = re.sub(r"\*\*([^*]+)\*\*", r"<b style='color:#ffffff;'>\1</b>", text)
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
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def markdown_to_html(markdown_text: str) -> str:
    """Convert Markdown (tables, lists, code blocks, headings, bold/code) to dark-mode HTML."""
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

        # Fenced code block
        if stripped.startswith("```"):
            code_lines: list[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(html.escape(lines[i]))
                i += 1
            if i < n:
                i += 1
            code_body = "\n".join(code_lines)
            out.append(
                "<pre style='background:#0A0C10; border:1px solid #1E2534; "
                "border-radius:8px; padding:10px 12px; margin:8px 0; "
                "font-family:\"SF Mono\",Menlo,Monaco,monospace; font-size:12px; color:#D5DFEE;'>"
                f"{code_body}</pre>"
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
                "<table cellspacing='0' cellpadding='6' "
                "style='border-collapse:collapse; width:100%; margin:8px 0; "
                "border:1px solid #283144; font-size:12px;'>",
                "<thead><tr style='background:#191F2C; color:#F3F6FA;'>",
            ]
            for h in headers:
                cell = _format_inline(html.escape(h))
                table_parts.append(
                    f"<th align='left' style='border:1px solid #283144; padding:7px 10px;'>{cell}</th>"
                )
            table_parts.append("</tr></thead><tbody>")

            for r_idx, row in enumerate(rows):
                bg = "#10141C" if r_idx % 2 == 0 else "#151A25"
                table_parts.append(f"<tr style='background:{bg};'>")
                for c_idx in range(len(headers)):
                    raw_val = row[c_idx] if c_idx < len(row) else ""
                    cell = _format_inline(html.escape(raw_val))
                    table_parts.append(
                        f"<td style='border:1px solid #1E2534; padding:6px 10px; color:#D5DFEE;'>{cell}</td>"
                    )
                table_parts.append("</tr>")

            table_parts.append("</tbody></table>")
            out.append("".join(table_parts))
            continue

        # Headings
        heading_match = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if heading_match:
            level = len(heading_match.group(1))
            sizes = {1: "16px", 2: "15px", 3: "14px", 4: "13px"}
            text = _format_inline(html.escape(heading_match.group(2)))
            out.append(
                f"<div style='font-size:{sizes[level]}; font-weight:700; "
                f"color:#f8fafc; margin:10px 0 4px 0;'>{text}</div>"
            )
            i += 1
            continue

        # Unordered list
        if re.match(r"^[-*•]\s+", stripped):
            items: list[str] = []
            while i < n and re.match(r"^\s*[-*•]\s+", lines[i]):
                item_text = re.sub(r"^\s*[-*•]\s+", "", lines[i]).strip()
                items.append(
                    f"<li style='margin:3px 0;'>{_format_inline(html.escape(item_text))}</li>"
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
                    f"<li style='margin:3px 0;'>{_format_inline(html.escape(item_text))}</li>"
                )
                i += 1
            out.append(
                "<ol style='margin:6px 0 8px 18px; padding:0;'>" + "".join(items) + "</ol>"
            )
            continue

        # Normal paragraph (collect consecutive plain lines)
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
            para_lines.append(_format_inline(html.escape(cur)))
            i += 1
        out.append(
            "<p style='margin:4px 0 8px 0; line-height:1.45;'>"
            + "<br>".join(para_lines)
            + "</p>"
        )

    return "".join(out)
