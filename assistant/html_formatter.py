"""HTML Formatter, New Uzbek Latin Alphabet Enforcer, and Validator for Telegram Posts.

Ensures strict Telegram HTML compliance, converts residual Markdown,
preserves one-click copyable code blocks (<pre><code class="language-python"> / bash / etc.),
escapes code characters via html.escape(), enforces New Uzbek Latin orthography
(Ö ö, Ğ ğ, Ş ş, Ç ç, ʼ) with no legacy o‘/g‘/sh/ch/Cyrillic, requires >= 5 emojis,
and guarantees the unified @Jumanazarov_Coder footer.
"""

from __future__ import annotations

import html
import re
from typing import List, Tuple

ALLOWED_TAGS = {"b", "i", "code", "pre", "blockquote", "a", "s", "u"}

SPECIAL_HASHTAGS = "#ai_engineering #python #build_in_public"
DIGEST_HASHTAGS = "#ai_digest #ai_engineering #python #build_in_public"
REPO_HASHTAGS = "#github #python #ai_engineering #open_source"
DIGEST_RECOMMENDED_MAX_CHARS = 2200
DIGEST_HARD_MAX_CHARS = 3800
TELEGRAM_MESSAGE_LIMIT = 4096
SPECIAL_FOOTER_HTML = (
    '📩 Aloqa: @ltzz_999 | 💻 GitHub: '
    '<a href="https://github.com/jumanazarov-coder">github.com/jumanazarov-coder</a>'
)
# Keep FOOTER_HTML equal to the unified brand footer so both 20:00 and 23:00 share one style
FOOTER_HTML = SPECIAL_FOOTER_HTML

BANNED_FICTION_PATTERNS = [
    re.compile(r"yevropa\s+(ittifoqi\s+)?qonun", re.IGNORECASE),
    re.compile(r"\beu\s+ai\s+act\b", re.IGNORECASE),
    re.compile(r"ke[cçş]a\s+(katta\s+)?korporatsiya", re.IGNORECASE),
    re.compile(r"\bmen\s+ke[cç]a\b", re.IGNORECASE),
    re.compile(r"millionlab\s+foydalanuv[cç]", re.IGNORECASE),
]

ENGLISH_TECH_KEEP_WORDS = {
    "approach", "architect", "architecture", "architectural", "async", "asynchronous",
    "attach", "attached", "bash", "batch", "batches", "benchmark", "benchmarking", "benchmarks",
    "branch", "branches", "branching", "cache", "cached", "caches", "caching",
    "catch", "catching", "chain", "channel", "channels", "chat", "chatbot", "chatbots", "chats",
    "check", "checker", "checklist", "checklists", "checkout", "checkpoint", "checkpoints", "checks", "chroma", "chrome",
    "chunk", "chunked", "chunking", "chunks", "crash", "crashed", "crashes", "crashing",
    "dash", "dashboard", "dashboards", "dispatch", "dispatcher", "docker", "each",
    "english", "epoch", "exception", "fetch", "fetched", "fetches", "fetching",
    "fish", "flash", "flush", "fresh", "hash", "hashed", "hashes", "hashing",
    "healthcheck", "langchain", "launch", "localhost", "machine", "machines", "match",
    "matched", "matcher", "matches", "matching", "mesh", "orchestration", "orchestrator",
    "patch", "patched", "patches",
    "path", "powershell", "push", "pushed", "pushes", "pushing", "pytorch", "refresh", "research",
    "rich", "scheduler", "schedulers", "scheduling", "schema", "schemas", "scratch",
    "search", "searched", "searches", "searching", "session", "share", "shared",
    "shell", "short", "should", "show", "shutdown", "speech", "ssh", "stash", "switch",
    "switches", "switching", "sync", "tech", "technical", "technology", "torch",
    "touch", "watch", "watcher", "webhook", "webhooks", "which", "zsh",
}

_HTML_CODE_BLOCK_RE = re.compile(
    r"<pre>\s*<code(?:\s+class=[\"']language-([a-zA-Z0-9_-]+)[\"'])?>(.*?)</code>\s*</pre>|<pre>(.*?)</pre>",
    re.DOTALL | re.IGNORECASE,
)
_FENCED_CODE_BLOCK_RE = re.compile(
    r"```([a-zA-Z0-9_-]*)[ \t]*\r?\n(.*?)```",
    re.DOTALL | re.IGNORECASE,
)
_INLINE_CODE_RE = re.compile(r"<code(?:\s+[^>]*)?>.*?</code>", re.DOTALL | re.IGNORECASE)
_ENTITY_CHECK_RE = re.compile(r"&(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);")
_RAW_AMP_RE = re.compile(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)")

_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\u2600-\u27BF"
    "\u23E9-\u23FA"
    "\u231A-\u231B"
    "]",
    flags=re.UNICODE,
)

_CYRILLIC_TO_LATIN = {
    "А": "A", "а": "a", "Б": "B", "б": "b", "Д": "D", "д": "d",
    "Е": "E", "е": "e", "Ф": "F", "ф": "f", "Г": "G", "г": "g",
    "Ғ": "Ğ", "ғ": "ğ", "Ҳ": "H", "ҳ": "h", "И": "I", "и": "i",
    "Ж": "J", "ж": "j", "К": "K", "к": "k", "Қ": "Q", "қ": "q",
    "Л": "L", "л": "l", "М": "M", "м": "m", "Н": "N", "н": "n",
    "О": "O", "о": "o", "Ў": "Ö", "ў": "ö", "П": "P", "п": "p",
    "Р": "R", "р": "r", "С": "S", "с": "s", "Ш": "Ş", "ш": "ş",
    "Ч": "Ç", "ч": "ç", "Т": "T", "т": "t", "У": "U", "у": "u",
    "В": "V", "в": "v", "Х": "X", "х": "x", "Й": "Y", "й": "y",
    "З": "Z", "з": "z", "Ъ": "ʼ", "ъ": "ʼ", "Э": "E", "э": "e",
    "Ё": "Yo", "ё": "yo", "Ю": "Yu", "ю": "yu", "Я": "Ya", "я": "ya",
    "Ц": "Ts", "ц": "ts", "Щ": "Ş", "щ": "ş", "Ь": "", "ь": "",
    "Ы": "I", "ы": "i",
}


def count_emojis(text: str) -> int:
    """Count visual emoji/sticker characters outside HTML tags and code blocks."""
    prose = _strip_code_blocks(text or "")
    prose = re.sub(r"<[^>]+>", "", prose)
    return len(_EMOJI_RE.findall(prose))


def _escape_code_inner(code: str, *, already_html: bool = False) -> str:
    """Safely escape <, >, & inside a code block without double-escaping existing entities."""
    clean_code = code.strip("\r\n")
    if not already_html or not _ENTITY_CHECK_RE.search(clean_code):
        return html.escape(clean_code, quote=False)
    escaped = _RAW_AMP_RE.sub("&amp;", clean_code)
    return escaped.replace("<", "&lt;").replace(">", "&gt;")


def _normalize_code_lang(lang: str | None) -> str:
    cleaned = (lang or "python").strip().lower()
    if cleaned in ("", "py", "python3"):
        return "python"
    if cleaned == "sh":
        return "bash"
    return cleaned


def format_code_block(code: str, language: str = "python") -> str:
    """Escape code with html.escape() and wrap in Telegram one-click copy HTML tags."""
    escaped = html.escape(code.strip("\r\n"), quote=False)
    lang_norm = _normalize_code_lang(language)
    return f'<pre><code class="language-{lang_norm}">{escaped}</code></pre>'


def format_python_code_block(code: str) -> str:
    """Escape Python code with html.escape() and wrap in Telegram one-click copy HTML tags."""
    return format_code_block(code, language="python")


def _extract_code_blocks(
    text: str,
    *,
    include_fenced_markdown: bool = False,
) -> Tuple[str, List[str]]:
    """Temporarily replace <pre>...</pre> (and optionally ```...```) blocks with safe tokens."""
    blocks: List[str] = []

    def _replace_html(match: re.Match[str]) -> str:
        lang = _normalize_code_lang(match.group(1))
        inner = match.group(2) if match.group(2) is not None else (match.group(3) or "")
        escaped_inner = _escape_code_inner(inner, already_html=True)
        idx = len(blocks)
        blocks.append(f'<pre><code class="language-{lang}">{escaped_inner}</code></pre>')
        return f"@@TG_CODE_BLOCK_{idx}@@"

    protected = _HTML_CODE_BLOCK_RE.sub(_replace_html, text)

    if include_fenced_markdown:
        def _replace_fenced(match: re.Match[str]) -> str:
            lang = _normalize_code_lang(match.group(1))
            inner = match.group(2) or ""
            idx = len(blocks)
            blocks.append(format_code_block(inner, language=lang))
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
    """Return prose outside <pre>...</pre> and <code>...</code> tags for inspection."""
    without_pre = _HTML_CODE_BLOCK_RE.sub("", text)
    return _INLINE_CODE_RE.sub("", without_pre)


def _should_keep_english_word(word: str) -> bool:
    """Return True if token is an English technical identifier whose sh/ch should stay intact."""
    low = word.lower()
    if low in ENGLISH_TECH_KEEP_WORDS:
        return True
    # Preserve CamelCase identifiers (must contain lowercase AND uppercase after index 0, e.g. FastAPI, ChatGPT)
    if any(ch.islower() for ch in word) and any(ch.isupper() for ch in word[1:]):
        return True
    # Preserve English tech nouns with Uzbek agglutinative suffixes (e.g. branchda, webhooklar)
    for suf in ("larda", "larga", "larni", "lari", "lar", "dan", "ning", "da", "ga", "ni"):
        if low.endswith(suf) and len(low) - len(suf) >= 4:
            if low[: -len(suf)] in ENGLISH_TECH_KEEP_WORDS:
                return True
    return False


def _transliterate_uzbek_segment(segment: str) -> str:
    """Convert Cyrillic, legacy o‘/g‘/sh/ch digraphs, and apostrophes to New Uzbek Latin."""
    # 1. Transliterate any Cyrillic character
    if re.search(r"[\u0400-\u04FF]", segment):
        segment = "".join(_CYRILLIC_TO_LATIN.get(ch, ch) for ch in segment)

    # 2. Convert o‘/g‘ (with any apostrophe/okina variant) -> ö / ğ
    segment = re.sub(r"O[‘ʻ'’ʼʽ´′]+", "Ö", segment)
    segment = re.sub(r"o[‘ʻ'’ʼʽ´′]+", "ö", segment)
    segment = re.sub(r"G[‘ʻ'’ʼʽ´′]+", "Ğ", segment)
    segment = re.sub(r"g[‘ʻ'’ʼʽ´′]+", "ğ", segment)

    # 3. Convert remaining word-internal apostrophes -> ʼ (\u02bc)
    segment = re.sub(
        r"(?<=[A-Za-zÖöĞğŞşÇç])[‘ʻ'’ʽ´′](?=[A-Za-zÖöĞğŞşÇç])",
        "ʼ",
        segment,
    )

    # 4. Word-by-word sh -> ş and ch -> ç while preserving English tech terms
    def _convert_word(match: re.Match[str]) -> str:
        w = match.group(0)
        if _should_keep_english_word(w):
            return w
        w = re.sub(r"SH(?=[A-ZÖĞŞÇ]|$)", "Ş", w)
        w = re.sub(r"Sh", "Ş", w)
        w = re.sub(r"sh", "ş", w)
        w = re.sub(r"CH(?=[A-ZÖĞŞÇ]|$)", "Ç", w)
        w = re.sub(r"Ch", "Ç", w)
        w = re.sub(r"ch", "ç", w)
        return w

    return re.sub(r"[A-Za-zÖöĞğŞşÇç]+", _convert_word, segment)


def to_new_uzbek_alphabet(
    text: str,
    *,
    preserve_fenced_markdown: bool = False,
) -> str:
    """Convert Uzbek prose into the New Uzbek Latin alphabet while protecting code, HTML tags, URLs, @/# handles, and /commands."""
    if not text:
        return ""

    # Protect <pre>...</pre> (and convert fenced ```...``` to HTML unless caller asks to keep raw markdown)
    protected, code_blocks = _extract_code_blocks(
        text,
        include_fenced_markdown=(not preserve_fenced_markdown),
    )

    # Protect fenced markdown (when preserved), inline <code>...</code>, `...`, HTML tags, URLs, @mentions, #hashtags, /commands
    spans: List[str] = []

    def _stash(match: re.Match[str]) -> str:
        idx = len(spans)
        spans.append(match.group(0))
        return f"@@TG_PROTECT_{idx}@@"

    fenced_part = r"|```[\s\S]*?```" if preserve_fenced_markdown else ""
    protect_re = re.compile(
        r"@@TG_CODE_BLOCK_\d+@@"
        + fenced_part
        + r"|<code(?:\s+[^>]*)?>.*?</code>"
        r"|`[^`\n]+`"
        r"|<[^>]+>"
        r"|https?://[^\s<>\"']+"
        r"|github\.com/[^\s<>\"']+"
        r"|t\.me/[^\s<>\"']+"
        r"|@[A-Za-z0-9_]+"
        r"|#[A-Za-z0-9_]+"
        r"|(?<![A-Za-z0-9_/:])/[A-Za-z][A-Za-z0-9_]*",
        re.DOTALL | re.IGNORECASE,
    )
    masked = protect_re.sub(_stash, protected)

    # Split back on @@TG_PROTECT_idx@@ so placeholders are never mutated
    parts = re.split(r"(@@TG_PROTECT_\d+@@)", masked)
    converted_parts = [
        p if p.startswith("@@TG_PROTECT_") else _transliterate_uzbek_segment(p)
        for p in parts
    ]
    result = "".join(converted_parts)

    for idx, orig in enumerate(spans):
        result = result.replace(f"@@TG_PROTECT_{idx}@@", orig)

    return _restore_code_blocks(result, code_blocks)


def check_new_uzbek_alphabet_issues(text: str) -> List[str]:
    """Inspect Uzbek prose for forbidden Cyrillic, legacy o‘/g‘/sh/ch, or ASCII internal apostrophes."""
    issues: List[str] = []
    prose = _strip_code_blocks(text or "")
    prose = re.sub(r"`[^`\n]+`", "", prose)
    prose = re.sub(r"<[^>]+>", "", prose)
    prose = re.sub(
        r"https?://\S+|github\.com/\S+|t\.me/\S+|@[A-Za-z0-9_]+|#[A-Za-z0-9_]+|(?<![A-Za-z0-9_/:])/[A-Za-z][A-Za-z0-9_]*",
        "",
        prose,
    )

    if re.search(r"[\u0400-\u04FF]", prose):
        issues.append("Matnda kirill harflari topildi")

    if re.search(r"[OoGg][‘ʻ'’]", prose):
        issues.append("Matnda eski o‘/g‘ birikmasi topildi")

    if re.search(r"(?<=[A-Za-zÖöĞğŞşÇç])[‘ʻ'’](?=[A-Za-zÖöĞğŞşÇç])", prose):
        issues.append("Matnda 'ʼ' o'rniga oddiy apostrof ishlatilgan")

    for m in re.finditer(r"[A-Za-zÖöĞğŞşÇç]+", prose):
        w = m.group(0)
        if _should_keep_english_word(w):
            continue
        if re.search(r"(sh|ch)", w, re.IGNORECASE):
            issues.append(f"Eski 'sh/ch' birikmasi qolib ketgan: '{w}'")
            break

    return issues


def sanitize_markdown_to_html(text: str) -> str:
    """Converts common markdown syntax to Telegram-safe HTML while protecting code blocks."""
    if not text:
        return ""

    protected, blocks = _extract_code_blocks(text, include_fenced_markdown=True)

    inline_codes: List[str] = []

    def _protect_inline_code(match: re.Match[str]) -> str:
        idx = len(inline_codes)
        inline_codes.append(match.group(0))
        return f"@@TG_INLINE_CODE_{idx}@@"

    protected = _INLINE_CODE_RE.sub(_protect_inline_code, protected)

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

        heading_match = re.match(r"^\s*#{1,4}\s+(.+)$", line)
        if heading_match:
            line_clean = f"<b>{heading_match.group(1).strip()}</b>"
        else:
            line_clean = line

        line_clean = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", line_clean)
        line_clean = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", line_clean)

        if not re.match(r"^\s*[\*\-•]\s+", line_clean):
            line_clean = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<i>\1</i>", line_clean)

        processed_lines.append(line_clean)

    if in_blockquote and blockquote_lines:
        processed_lines.append(f"<blockquote>{' '.join(blockquote_lines)}</blockquote>")

    result = "\n".join(processed_lines)
    result = re.sub(r"\[([^\]]+)\]\((https?://[^\)]+)\)", r'<a href="\2">\1</a>', result)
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

    footer_pattern = re.compile(
        r"📩\s*Aloqa:[^\n]*(?:github\.com/jumanazarov-coder|GitHub)[^\n]*",
        re.IGNORECASE,
    )
    has_footer = bool(footer_pattern.search(clean_text))

    if has_footer:
        body_without_footer = footer_pattern.sub("", clean_text).strip()
    else:
        body_without_footer = clean_text

    if required_hashtags:
        required_list = required_hashtags.split()
        lower_body = body_without_footer.lower()
        missing_tags = [tag for tag in required_list if tag.lower() not in lower_body]
        if missing_tags:
            last_line = body_without_footer.splitlines()[-1] if body_without_footer else ""
            if last_line.strip().startswith("#"):
                body_without_footer = f"{body_without_footer} {' '.join(missing_tags)}"
            else:
                body_without_footer = f"{body_without_footer}\n\n{' '.join(missing_tags)}"

    return f"{body_without_footer}\n\n{footer_html}".strip()


def validate_and_format_html(
    raw_post: str,
    *,
    footer_html: str = FOOTER_HTML,
    required_hashtags: str = "",
    enforce_new_alphabet: bool = True,
) -> Tuple[bool, str, List[str]]:
    """Complete validation pipeline for a Telegram channel post."""
    issues: List[str] = []
    if not raw_post or not raw_post.strip():
        return False, "", ["Matn bo'sh!"]

    converted = sanitize_markdown_to_html(raw_post)
    if enforce_new_alphabet:
        converted = to_new_uzbek_alphabet(converted)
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

    if enforce_new_alphabet:
        issues.extend(check_new_uzbek_alphabet_issues(final_post))

    return len(issues) == 0, final_post, issues


def extract_code_blocks(html_text: str, language: str | None = None) -> List[Tuple[str, str]]:
    """Extract (language, unescaped_code) pairs from <pre><code class=\"language-...\"> blocks."""
    pattern = re.compile(
        r'<pre>\s*<code(?:\s+class=["\']language-([a-zA-Z0-9_-]+)["\'])?>(.*?)</code>\s*</pre>',
        re.DOTALL | re.IGNORECASE,
    )
    results: List[Tuple[str, str]] = []
    for m in pattern.finditer(html_text):
        lang = _normalize_code_lang(m.group(1))
        if language is None or lang == _normalize_code_lang(language):
            results.append((lang, html.unescape(m.group(2))))
    return results


def extract_python_code_blocks(html_text: str) -> List[str]:
    """Extract unescaped Python code snippets from <pre><code class=\"language-python\"> blocks."""
    return [code for _, code in extract_code_blocks(html_text, language="python")]


def validate_unified_brand_post(
    raw_post: str,
    post_type: str = "code",
    *,
    require_code_block: bool = True,
    min_emojis: int = 5,
) -> Tuple[bool, str, List[str]]:
    """Validate and enforce unified @Jumanazarov_Coder brand rules for both 20:00 and 23:00 posts."""
    is_valid, final_post, issues = validate_and_format_html(
        raw_post,
        footer_html=SPECIAL_FOOTER_HTML,
        required_hashtags=SPECIAL_HASHTAGS,
        enforce_new_alphabet=True,
    )

    for pat in BANNED_FICTION_PATTERNS:
        if pat.search(final_post):
            issues.append("Matnda taqiqlangan uydirma ibora aniqlandi")
            break

    emoji_count = count_emojis(final_post)
    if emoji_count < min_emojis:
        issues.append(f"Kamida {min_emojis} ta stiker/emoji bölişi kerak (hozir {emoji_count} ta)")

    code_blocks = extract_code_blocks(final_post)
    if require_code_block or post_type == "code":
        if not code_blocks:
            issues.append(
                'Postda amaliy kod bloki (<pre><code class="language-python">...</code></pre>) topilmadi'
            )
        else:
            first_lang, first_code = code_blocks[0]
            code_lines = [ln for ln in first_code.splitlines() if ln.strip()]
            if len(code_lines) < 3:
                issues.append(f"Kod bloki juda qisqa ({len(code_lines)} qator)")

            raw_match = re.search(
                r'<pre>\s*<code(?:\s+class=["\']language-[a-zA-Z0-9_-]+["\'])?>(.*?)</code>\s*</pre>',
                final_post,
                re.DOTALL | re.IGNORECASE,
            )
            if raw_match:
                raw_inner = raw_match.group(1)
                if "<" in raw_inner or ">" in raw_inner:
                    issues.append("Kod blokida escape qilinmagan '<' yoki '>' belgisi qolib ketgan")

    return len(issues) == 0, final_post, issues


def validate_special_post_html(raw_post: str, post_type: str = "article") -> Tuple[bool, str, List[str]]:
    """Validate and format special 23:00 or 20:00 posts under the unified brand pipeline."""
    return validate_unified_brand_post(
        raw_post,
        post_type=post_type,
        require_code_block=(post_type == "code"),
        min_emojis=5,
    )


def enforce_telegram_length_limit(
    html_text: str,
    *,
    max_chars: int = TELEGRAM_MESSAGE_LIMIT,
) -> str:
    """Compact a Telegram HTML post cleanly to <= max_chars without splitting HTML tags or code blocks."""
    text = (html_text or "").strip()
    if len(text) <= max_chars:
        return text

    # Preserve footer + hashtags tail if present
    tail_match = re.search(
        r"(\n+#[a-z0-9_]+(?:\s+#[a-z0-9_]+)*\s*\n+📩\s*Aloqa:[^\n]*)$",
        text,
        re.IGNORECASE,
    )
    if tail_match:
        tail = tail_match.group(1).strip()
        core = text[: tail_match.start()].strip()
    else:
        tail = ""
        core = text

    # Preserve first <pre><code>...</code></pre> block safely if present
    code_match = _HTML_CODE_BLOCK_RE.search(core)
    code_block = ""
    if code_match:
        code_block = code_match.group(0).strip()
        core_without_code = (core[: code_match.start()] + "\n" + core[code_match.end() :]).strip()
    else:
        core_without_code = core

    lines = [ln.rstrip() for ln in core_without_code.splitlines()]
    header_line = lines[0] if lines else ""
    body_lines = lines[1:]

    def _assemble(b_lines: List[str], c_block: str, t_block: str) -> str:
        parts = [p for p in (header_line, "\n".join(b_lines).strip(), c_block, t_block) if p]
        return normalize_whitespace(balance_html_tags("\n\n".join(parts)))

    # 1. Trim verbose bullet lines in the body (prefer keeping section headings)
    compacted_body: List[str] = []
    for ln in body_lines:
        s = ln.strip()
        if s.startswith("—") and len(s) > 155 and "<a " not in s and "<code>" not in s:
            compacted_body.append(s[:152].rstrip() + "…")
        else:
            compacted_body.append(ln)

    candidate = _assemble(compacted_body, code_block, tail)
    if len(candidate) <= max_chars:
        return candidate

    # 2. Drop long trailing detail bullets (keeping headings and non-empty rhythm)
    while len(candidate) > max_chars:
        drop_idx = None
        for i in range(len(compacted_body) - 1, -1, -1):
            if compacted_body[i].strip().startswith("—"):
                drop_idx = i
                break
        if drop_idx is None:
            break
        compacted_body.pop(drop_idx)
        candidate = _assemble(compacted_body, code_block, tail)

    # 3. If still too long, drop remaining body lines from the bottom
    while len(candidate) > max_chars and compacted_body:
        compacted_body.pop()
        candidate = _assemble(compacted_body, code_block, tail)

    # 4. If still too long, compact the code block lines safely
    if len(candidate) > max_chars and code_block:
        extracted = extract_code_blocks(code_block)
        if extracted:
            lang, code_inner = extracted[0]
            code_lines = [ln for ln in code_inner.splitlines() if ln.strip()]
            while len(candidate) > max_chars and len(code_lines) > 3:
                code_lines.pop()
                code_block = format_code_block("\n".join(code_lines), language=lang)
                candidate = _assemble(compacted_body, code_block, tail)

    # 5. Final hard safety cap (strip HTML only in extreme small-limit cases)
    if len(candidate) > max_chars:
        plain = re.sub(r"<[^>]+>", "", candidate)
        suffix = "…"
        candidate = plain[: max(0, max_chars - len(suffix))].rstrip() + suffix
    return candidate


def validate_weekly_digest_html(
    raw_post: str,
    *,
    digest_number: int,
    max_chars: int = DIGEST_HARD_MAX_CHARS,
    recommended_max_chars: int = DIGEST_RECOMMENDED_MAX_CHARS,
) -> Tuple[bool, str, List[str]]:
    """Validate concise Weekly AI Engineering Digest HTML (top 4-5 items, >=5 emojis, <=2200 rec / <=3800 hard limit)."""
    _, final_post, issues = validate_and_format_html(
        raw_post,
        footer_html=SPECIAL_FOOTER_HTML,
        required_hashtags=DIGEST_HASHTAGS,
        enforce_new_alphabet=True,
    )

    if len(final_post) > max_chars:
        final_post = enforce_telegram_length_limit(final_post, max_chars=max_chars)
        final_post = ensure_channel_footer(
            final_post,
            footer_html=SPECIAL_FOOTER_HTML,
            required_hashtags=DIGEST_HASHTAGS,
        )
        if len(final_post) > max_chars:
            final_post = enforce_telegram_length_limit(final_post, max_chars=max_chars)

    prose_only = _strip_code_blocks(final_post)
    if "__" in prose_only:
        issues.append("Matnda qoldiq Markdown '__' belgisi topildi")
    if re.search(r"\[[^\]]+\]\(https?://[^\)]+\)", prose_only):
        issues.append("Matnda qoldiq Markdown havolasi [matn](url) topildi")

    expected_tag = f"AI Dayjest #{digest_number:02d}"
    if expected_tag.lower() not in final_post.lower():
        issues.append(f"Sarlavhada '{expected_tag}' topilmadi")

    for pat in BANNED_FICTION_PATTERNS:
        if pat.search(final_post):
            issues.append("Matnda taqiqlangan uydirma ibora aniqlandi")
            break

    emoji_count = count_emojis(final_post)
    if emoji_count < 5:
        issues.append(f"Kamida 5 ta stiker/emoji bölişi kerak (hozir {emoji_count} ta)")

    code_blocks = extract_code_blocks(final_post)
    if not code_blocks:
        issues.append(
            'Dayjestda amaliy kod bloki (<pre><code class="language-python">...</code></pre>) topilmadi'
        )
    else:
        _, first_code = code_blocks[0]
        code_lines = [ln for ln in first_code.splitlines() if ln.strip()]
        if len(code_lines) < 3:
            issues.append(f"Kod bloki juda qisqa ({len(code_lines)} qator)")
        raw_match = _HTML_CODE_BLOCK_RE.search(final_post)
        if raw_match:
            raw_inner = raw_match.group(2) if raw_match.group(2) is not None else (raw_match.group(3) or "")
            if "<" in raw_inner or ">" in raw_inner:
                issues.append("Kod blokida escape qilinmagan '<' yoki '>' belgisi qolib ketgan")

    if len(final_post) > max_chars:
        issues.append(f"Dayjest hajmi {max_chars} belgilik limitdan oşib ketdi ({len(final_post)})")
    elif recommended_max_chars and len(final_post) > recommended_max_chars:
        issues.append(
            f"Dayjest hajmi tavsiya etilgan {recommended_max_chars} belgi chegarasidan oşdi ({len(final_post)})"
        )

    return len(issues) == 0, final_post, issues


def validate_repo_spotlight_html(
    raw_post: str,
    *,
    max_chars: int = TELEGRAM_MESSAGE_LIMIT,
) -> Tuple[bool, str, List[str]]:
    """Validate '1 daqiqalik GitHub topilmasi' HTML post (bash + python blocks, >=5 emojis, New Uzbek Latin)."""
    _, final_post, issues = validate_and_format_html(
        raw_post,
        footer_html=SPECIAL_FOOTER_HTML,
        required_hashtags=REPO_HASHTAGS,
        enforce_new_alphabet=True,
    )

    if "1 daqiqalik github topilmasi" not in final_post.lower():
        issues.append("Sarlavhada '1 daqiqalik GitHub topilmasi' topilmadi")

    if "github.com/" not in final_post.lower():
        issues.append("Haqiqiy GitHub havolasi topilmadi")

    for pat in BANNED_FICTION_PATTERNS:
        if pat.search(final_post):
            issues.append("Matnda taqiqlangan uydirma ibora aniqlandi")
            break

    emoji_count = count_emojis(final_post)
    if emoji_count < 5:
        issues.append(f"Kamida 5 ta stiker/emoji bölişi kerak (hozir {emoji_count} ta)")

    bash_blocks = extract_code_blocks(final_post, language="bash")
    python_blocks = extract_code_blocks(final_post, language="python")
    if not bash_blocks:
        issues.append('Örnatiş buyruği (<pre><code class="language-bash">...</code></pre>) topilmadi')
    if not python_blocks:
        issues.append('Python namunasi (<pre><code class="language-python">...</code></pre>) topilmadi')
    else:
        py_lines = [ln for ln in python_blocks[0][1].splitlines() if ln.strip()]
        if len(py_lines) < 3:
            issues.append(f"Python kod bloki juda qisqa ({len(py_lines)} qator)")

    if len(final_post) > max_chars:
        issues.append(f"Post hajmi {max_chars} belgilik limitdan oşib ketdi ({len(final_post)})")

    return len(issues) == 0, final_post, issues
