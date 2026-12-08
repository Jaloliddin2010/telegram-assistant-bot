"""HTML Formatter and Validator for Telegram Posts.

Ensures strict Telegram HTML compliance, converts residual Markdown,
preserves one-click copyable Python code blocks (<pre><code class="language-python">),
escapes code characters via html.escape(), validates tag balance, and appends channel footers.
"""

from __future__ import annotations

import html
import re
from typing import List, Tuple

ALLOWED_TAGS = {"b", "i", "code", "pre", "blockquote", "a", "s", "u"}

FOOTER_HTML = (
    '📩 Aloqa: TG: @ltzz_999 | 💻 Kodlar: '
    '<a href="https://github.com/jumanazarov-coder">GitHub</a>'
)

SPECIAL_HASHTAGS = "#ai_engineering #python #build_in_public"
SPECIAL_FOOTER_HTML = (
    '📩 Aloqa: @ltzz_999 | 💻 GitHub: '
    '<a href="https://github.com/jumanazarov-coder">github.com/jumanazarov-coder</a>'
)

BANNED_FICTION_PATTERNS = [
    re.compile(r"yevropa\s+(ittifoqi\s+)?qonun", re.IGNORECASE),
    re.compile(r"\beu\s+ai\s+act\b", re.IGNORECASE),
    re.compile(r"kecha\s+(katta\s+)?korporatsiya", re.IGNORECASE),
    re.compile(r"millionlab\s+foydalanuvchi(ga|lar)", re.IGNORECASE),
]

_HTML_CODE_BLOCK_RE = re.compile(
    r"<pre>\s*<code(?:\s+class=[\"'][^\"']*[\"'])?>(.*?)</code>\s*</pre>|<pre>(.*?)</pre>",
    re.DOTALL | re.IGNORECASE,
)
_FENCED_CODE_BLOCK_RE = re.compile(
    r"```(?:python|py)?[ \t]*\r?\n(.*?)```",
    re.DOTALL | re.IGNORECASE,
)
_ENTITY_CHECK_RE = re.compile(r"&(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);")
_RAW_AMP_RE = re.compile(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)")


def _escape_code_inner(code: str, *, already_html: bool = False) -> str:
    """Safely escape <, >, & inside a code block without double-escaping existing entities."""
    clean_code = code.strip("\r\n")
    if not already_html or not _ENTITY_CHECK_RE.search(clean_code):
        return html.escape(clean_code, quote=False)
    # Already contains valid entities: only escape stray unescaped &, <, >
    escaped = _RAW_AMP_RE.sub("&amp;", clean_code)
    return escaped.replace("<", "&lt;").replace(">", "&gt;")


def format_python_code_block(code: str) -> str:
    """Escape code with html.escape() and wrap in Telegram one-click copy HTML tags."""
    escaped = html.escape(code.strip("\r\n"), quote=False)
    return f'<pre><code class="language-python">{escaped}</code></pre>'


def _extract_code_blocks(
    text: str,
    *,
    include_fenced_markdown: bool = False,
) -> Tuple[str, List[str]]:
    """Temporarily replace <pre>...</pre> (and optionally ```...```) blocks with safe tokens."""
    blocks: List[str] = []

    def _replace_html(match: re.Match[str]) -> str:
        inner = match.group(1) if match.group(1) is not None else (match.group(2) or "")
        escaped_inner = _escape_code_inner(inner, already_html=True)
        idx = len(blocks)
        blocks.append(f'<pre><code class="language-python">{escaped_inner}</code></pre>')
        return f"@@TG_CODE_BLOCK_{idx}@@"

    protected = _HTML_CODE_BLOCK_RE.sub(_replace_html, text)

    if include_fenced_markdown:
        def _replace_fenced(match: re.Match[str]) -> str:
            inner = match.group(1) or ""
            idx = len(blocks)
            blocks.append(format_python_code_block(inner))
            return f"@@TG_CODE_BLOCK_{idx}@@"

        protected = _FENCED_CODE_BLOCK_RE.sub(_replace_fenced, protected)

    return protected, blocks


def _restore_code_blocks(text: str, blocks: List[str]) -> str:
    """Restore placeholder tokens back to formatted <pre><code> blocks."""
    restored = text
    for idx, block in enumerate(blocks):
        restored = restored.replace(f"@@TG_CODE_BLOCK_{idx}@@", block)
    return restored


def _strip_code_blocks(text: str) -> str:
    """Return prose outside <pre>...</pre> and <code>...</code> tags for residual markdown inspection."""
    without_pre = _HTML_CODE_BLOCK_RE.sub("", text)
    return re.sub(r"<code(?:\s+[^>]*)?>.*?</code>", "", without_pre, flags=re.DOTALL | re.IGNORECASE)


def sanitize_markdown_to_html(text: str) -> str:
    """Converts common markdown syntax to Telegram-safe HTML while protecting Python code blocks."""
    if not text:
        return ""

    protected, blocks = _extract_code_blocks(text, include_fenced_markdown=True)

    # Also protect already-formatted inline <code>...</code> spans from inline backtick regex
    inline_codes: List[str] = []

    def _protect_inline_code(match: re.Match[str]) -> str:
        idx = len(inline_codes)
        inline_codes.append(match.group(0))
        return f"@@TG_INLINE_CODE_{idx}@@"

    protected = re.sub(
        r"<code(?:\s+[^>]*)?>.*?</code>",
        _protect_inline_code,
        protected,
        flags=re.DOTALL | re.IGNORECASE,
    )

    lines = protected.split("\n")
    processed_lines: List[str] = []
    in_blockquote = False
    blockquote_lines: List[str] = []

    for line in lines:
        stripped = line.strip()

        if stripped.startswith(">"):
            content = re.sub(r"^>\s?", "", stripped)
            blockquote_lines.append(content)
            in_blockquote = True
            continue
        elif in_blockquote:
            processed_lines.append(f"<blockquote>{' '.join(blockquote_lines)}</blockquote>")
            blockquote_lines = []
            in_blockquote = False

        # Convert markdown headings like "### Sarlavha" into bold
        heading_match = re.match(r"^\s*#{1,4}\s+(.+)$", line)
        if heading_match:
            line_clean = f"<b>{heading_match.group(1).strip()}</b>"
        else:
            line_clean = line

        # Inline `code` -> <code>code</code>
        line_clean = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", line_clean)

        # **bold** -> <b>bold</b>
        line_clean = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", line_clean)

        # *italic* (avoid touching bullet points "* item")
        if not re.match(r"^\s*[\*\-•]\s+", line_clean):
            line_clean = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<i>\1</i>", line_clean)

        processed_lines.append(line_clean)

    if in_blockquote and blockquote_lines:
        processed_lines.append(f"<blockquote>{' '.join(blockquote_lines)}</blockquote>")

    result = "\n".join(processed_lines)

    # Convert markdown links [text](url) -> <a href="url">text</a>
    result = re.sub(r"\[([^\]]+)\]\((https?://[^\)]+)\)", r'<a href="\2">\1</a>', result)

    # Remove leftover stray ** markers in prose
    result = result.replace("**", "")

    for idx, inline_html in enumerate(inline_codes):
        result = result.replace(f"@@TG_INLINE_CODE_{idx}@@", inline_html)

    return _restore_code_blocks(result, blocks)


def escape_stray_angle_brackets(text: str) -> str:
    """Escapes <, >, & that are not part of allowed Telegram HTML tags or protected code blocks."""
    protected, blocks = _extract_code_blocks(text, include_fenced_markdown=False)

    tag_pattern = re.compile(
        r"(</?(?:b|i|code|pre|blockquote|s|u)>"
        r"|<code\s+class=[\"']language-[a-zA-Z0-9_-]+[\"']>"
        r"|<a\s+href=[\"'][^\"']+[\"']>|</a>)",
        re.IGNORECASE,
    )

    parts: List[str] = []
    last_end = 0

    for match in tag_pattern.finditer(protected):
        start, end = match.span()
        plain_segment = protected[last_end:start]
        plain_segment = _RAW_AMP_RE.sub("&amp;", plain_segment)
        plain_segment = plain_segment.replace("<", "&lt;").replace(">", "&gt;")
        parts.append(plain_segment)
        parts.append(match.group(0))
        last_end = end

    remaining = protected[last_end:]
    remaining = _RAW_AMP_RE.sub("&amp;", remaining)
    remaining = remaining.replace("<", "&lt;").replace(">", "&gt;")
    parts.append(remaining)

    return _restore_code_blocks("".join(parts), blocks)


def balance_html_tags(text: str) -> str:
    """Ensures all open tags (<b>, <i>, <code>, <pre>, <blockquote>, <a>) have matching closing tags."""
    protected, blocks = _extract_code_blocks(text, include_fenced_markdown=False)

    tag_pattern = re.compile(r"<(/)?([a-zA-Z]+)(?:\s+[^>]*)?>")
    stack: List[str] = []

    for match in tag_pattern.finditer(protected):
        is_closing = bool(match.group(1))
        tag_name = match.group(2).lower()

        if tag_name not in ALLOWED_TAGS:
            continue

        if is_closing:
            if stack and stack[-1] == tag_name:
                stack.pop()
        else:
            stack.append(tag_name)

    for unclosed in reversed(stack):
        protected += f"</{unclosed}>"

    return _restore_code_blocks(protected, blocks)


def normalize_whitespace(text: str) -> str:
    """Collapses 3+ consecutive newlines in prose while preserving indentation/spacing inside code blocks."""
    protected, blocks = _extract_code_blocks(text, include_fenced_markdown=False)
    cleaned = re.sub(r"\n{3,}", "\n\n", protected).strip()
    return _restore_code_blocks(cleaned, blocks)


def ensure_channel_footer(
    text: str,
    *,
    footer_html: str = FOOTER_HTML,
    required_hashtags: str = "",
) -> str:
    """Guarantees required hashtags and standardized footer are present at the end of the post."""
    clean_text = text.strip()

    # Detect existing footer line
    footer_pattern = re.compile(
        r"📩\s*Aloqa:[^\n]*(?:github\.com/jumanazarov-coder|GitHub)[^\n]*",
        re.IGNORECASE,
    )
    has_footer = bool(footer_pattern.search(clean_text))

    if has_footer:
        # Strip temporary footer to verify/append hashtags right above footer
        existing_match = footer_pattern.search(clean_text)
        existing_footer = existing_match.group(0) if existing_match else footer_html
        body_without_footer = footer_pattern.sub("", clean_text).strip()
    else:
        existing_footer = footer_html
        body_without_footer = clean_text

    if required_hashtags:
        required_list = required_hashtags.split()
        lower_body = body_without_footer.lower()
        missing_tags = [tag for tag in required_list if tag.lower() not in lower_body]
        if missing_tags:
            # Append missing tags to existing hashtag line if present, else add a hashtag block
            last_line = body_without_footer.splitlines()[-1] if body_without_footer else ""
            if last_line.strip().startswith("#"):
                body_without_footer = f"{body_without_footer} {' '.join(missing_tags)}"
            else:
                body_without_footer = f"{body_without_footer}\n\n{' '.join(missing_tags)}"

    if not has_footer:
        final_footer = footer_html
    elif footer_html == SPECIAL_FOOTER_HTML and "github.com/jumanazarov-coder</a>" not in existing_footer:
        final_footer = SPECIAL_FOOTER_HTML
    elif footer_html == FOOTER_HTML and "<a href=" not in existing_footer:
        final_footer = FOOTER_HTML
    else:
        final_footer = existing_footer

    return f"{body_without_footer}\n\n{final_footer}".strip()


def validate_and_format_html(
    raw_post: str,
    *,
    footer_html: str = FOOTER_HTML,
    required_hashtags: str = "",
) -> Tuple[bool, str, List[str]]:
    """Complete validation pipeline for a Telegram channel post.

    Returns:
        (is_valid: bool, formatted_html: str, issues: List[str])
    """
    issues: List[str] = []
    if not raw_post or not raw_post.strip():
        return False, "", ["Matn bo'sh!"]

    converted = sanitize_markdown_to_html(raw_post)
    escaped = escape_stray_angle_brackets(converted)
    balanced = balance_html_tags(escaped)
    normalized = normalize_whitespace(balanced)
    final_post = ensure_channel_footer(
        normalized,
        footer_html=footer_html,
        required_hashtags=required_hashtags,
    )

    prose_only = _strip_code_blocks(final_post)
    if "**" in prose_only:
        issues.append("Matnda qoldiq '**' topildi")
    if "`" in prose_only:
        issues.append("Matnda yopilmagan '`' belgisi topildi")

    is_valid = len(issues) == 0
    return is_valid, final_post, issues


def extract_python_code_blocks(html_text: str) -> List[str]:
    """Extract unescaped Python code snippets from <pre><code class=\"language-python\"> blocks."""
    pattern = re.compile(
        r'<pre>\s*<code\s+class=["\']language-python["\']>(.*?)</code>\s*</pre>',
        re.DOTALL | re.IGNORECASE,
    )
    return [html.unescape(m.group(1)) for m in pattern.finditer(html_text)]


def validate_special_post_html(raw_post: str, post_type: str = "article") -> Tuple[bool, str, List[str]]:
    """Validate and format a special December 2026 channel post (article or code)."""
    is_valid, final_post, issues = validate_and_format_html(
        raw_post,
        footer_html=SPECIAL_FOOTER_HTML,
        required_hashtags=SPECIAL_HASHTAGS,
    )

    for pat in BANNED_FICTION_PATTERNS:
        if pat.search(final_post):
            issues.append("Matnda taqiqlangan uydirma ibora aniqlandi")
            break

    if post_type == "code":
        code_blocks = extract_python_code_blocks(final_post)
        if not code_blocks:
            issues.append(
                'Kodli postda <pre><code class="language-python">...</code></pre> bloki topilmadi'
            )
        else:
            code_lines = [ln for ln in code_blocks[0].splitlines() if ln.strip()]
            if len(code_lines) < 5:
                issues.append(f"Python kodi juda qisqa ({len(code_lines)} qator)")

            # Check raw code body inside HTML tag to ensure < and > are properly escaped
            raw_match = re.search(
                r'<pre>\s*<code\s+class=["\']language-python["\']>(.*?)</code>\s*</pre>',
                final_post,
                re.DOTALL | re.IGNORECASE,
            )
            if raw_match:
                raw_inner = raw_match.group(1)
                if "<" in raw_inner or ">" in raw_inner:
                    issues.append("Kod blokida escape qilinmagan '<' yoki '>' belgisi qolib ketgan")

    return len(issues) == 0, final_post, issues
