"""HTML Formatter and Validator for Telegram Posts.

Ensures strict Telegram HTML compliance, converts residual Markdown,
validates tag balance, strips excessive blank lines, and guarantees proper formatting.
"""

from __future__ import annotations

import html
import re
from typing import List, Tuple

ALLOWED_TAGS = {"b", "i", "code", "blockquote", "a", "s", "u"}
FOOTER_HTML = '📩 Aloqa: TG: @ltzz_999 | 💻 Kodlar: <a href="https://github.com/jumanazarov-coder">GitHub</a>'


def sanitize_markdown_to_html(text: str) -> str:
    """Converts common markdown syntax to Telegram-safe HTML and cleans residual markdown markers."""
    if not text:
        return ""

    lines = text.split("\n")
    processed_lines: List[str] = []
    in_blockquote = False
    blockquote_lines: List[str] = []

    for line in lines:
        stripped = line.strip()

        # Check for blockquote line (> text)
        if stripped.startswith(">"):
            content = re.sub(r"^>\s?", "", stripped)
            blockquote_lines.append(content)
            in_blockquote = True
            continue
        elif in_blockquote:
            # End of blockquote block
            processed_lines.append(f"<blockquote>{' '.join(blockquote_lines)}</blockquote>")
            blockquote_lines = []
            in_blockquote = False

        # Convert ``` code blocks ``` if any
        # Convert `code` to <code>code</code>
        line_clean = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", line)

        # Convert **bold** to <b>bold</b>
        line_clean = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", line_clean)

        # Convert lone *bold* or *italic* if bounded by word characters
        # But avoid messing with bullet points like "* point"
        if not re.match(r"^\s*[\*\-•]\s+", line_clean):
            line_clean = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<i>\1</i>", line_clean)

        processed_lines.append(line_clean)

    if in_blockquote and blockquote_lines:
        processed_lines.append(f"<blockquote>{' '.join(blockquote_lines)}</blockquote>")

    result = "\n".join(processed_lines)

    # Convert markdown links [text](url) to <a href="url">text</a>
    result = re.sub(r"\[([^\]]+)\]\((https?://[^\)]+)\)", r'<a href="\2">\1</a>', result)

    # Clean up any leftover stray markdown symbols that would ruin formatting
    # E.g. ** at start/end of words
    result = result.replace("**", "")

    return result


def escape_stray_angle_brackets(text: str) -> str:
    """Escapes < and > characters that are not part of allowed Telegram HTML tags."""
    # Pattern to match valid allowed HTML tags
    # E.g. <b>, </b>, <i>, </i>, <code>, </code>, <blockquote>, </blockquote>, <a href="...">, </a>
    tag_pattern = re.compile(
        r"(</?(?:b|i|code|blockquote|s|u)>|<a\s+href=[\"'][^\"']+[\"']>|</a>)",
        re.IGNORECASE,
    )

    parts: List[str] = []
    last_end = 0

    for match in tag_pattern.finditer(text):
        start, end = match.span()
        # Non-tag text before the match: escape stray < and >
        plain_segment = text[last_end:start]
        # Escape & first if not already part of entity
        plain_segment = re.sub(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;)", "&amp;", plain_segment)
        plain_segment = plain_segment.replace("<", "&lt;").replace(">", "&gt;")
        parts.append(plain_segment)

        # Add the valid tag as-is
        parts.append(match.group(0))
        last_end = end

    # Remaining text after last tag
    remaining = text[last_end:]
    remaining = re.sub(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;)", "&amp;", remaining)
    remaining = remaining.replace("<", "&lt;").replace(">", "&gt;")
    parts.append(remaining)

    return "".join(parts)


def balance_html_tags(text: str) -> str:
    """Ensures all open tags (<b>, <i>, <code>, <blockquote>, <a>) have matching closing tags."""
    tag_pattern = re.compile(r"<(/)?([a-zA-Z]+)(?:\s+[^>]*)?>")
    stack: List[str] = []

    for match in tag_pattern.finditer(text):
        is_closing = bool(match.group(1))
        tag_name = match.group(2).lower()

        if tag_name not in ALLOWED_TAGS:
            continue

        if is_closing:
            if stack and stack[-1] == tag_name:
                stack.pop()
            else:
                # Unmatched closing tag: ignore or handle
                pass
        else:
            stack.append(tag_name)

    # Close any remaining unclosed tags in reverse order
    for unclosed in reversed(stack):
        text += f"</{unclosed}>"

    return text


def normalize_whitespace(text: str) -> str:
    """Collapses 3+ consecutive newlines into 2 (exactly one blank line between blocks)."""
    # Replace multiple blank lines with a single blank line
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def ensure_channel_footer(text: str) -> str:
    """Guarantees the standardized footer is present at the end of the post."""
    clean_text = text.strip()
    if FOOTER_HTML not in clean_text:
        # Check if an older plain-text footer exists and replace it
        plain_footer_pattern = re.compile(
            r"📩\s*Aloqa:[^\n]+GitHub[^\n]*",
            re.IGNORECASE,
        )
        if plain_footer_pattern.search(clean_text):
            clean_text = plain_footer_pattern.sub(FOOTER_HTML, clean_text)
        else:
            clean_text = f"{clean_text}\n\n{FOOTER_HTML}"
    return clean_text


def validate_and_format_html(raw_post: str) -> Tuple[bool, str, List[str]]:
    """Complete validation pipeline for a Telegram channel post.

    Returns:
        (is_valid: bool, formatted_html: str, issues: List[str])
    """
    issues: List[str] = []
    if not raw_post or not raw_post.strip():
        return False, "", ["Matn bo'sh!"]

    # 1. Convert markdown to HTML
    converted = sanitize_markdown_to_html(raw_post)

    # 2. Escape stray angle brackets
    escaped = escape_stray_angle_brackets(converted)

    # 3. Ensure balanced tags
    balanced = balance_html_tags(escaped)

    # 4. Normalize spacing (1 blank line between blocks)
    normalized = normalize_whitespace(balanced)

    # 5. Ensure footer
    final_post = ensure_channel_footer(normalized)

    # Check for remaining forbidden raw tokens
    if "**" in final_post:
        issues.append("Matnda qoldiq '**' topildi")
    if "`" in final_post:
        issues.append("Matnda yopilmagan '`' belgisi topildi")

    is_valid = len(issues) == 0
    return is_valid, final_post, issues
