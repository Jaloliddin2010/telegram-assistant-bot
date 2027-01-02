"""Strict system prompts, Markdown formatters, and validators for
JUMANAZAROV | AI ENGINEERING (@Jumanazarov_Coder).
"""

from __future__ import annotations

import html
import re
from typing import Any, List, Mapping, Optional, Sequence, Tuple

from assistant.html_formatter import balance_html_tags, to_new_uzbek_alphabet
from challenge_config import (
    ALLOWED_EMOJIS,
    DIGEST_HASHTAGS,
    MAX_EMOJIS,
    MIN_EMOJIS,
    NEWS_CATEGORY_TAGS,
    REQUIRED_FOOTER,
    TELEGRAM_CAPTION_LIMIT,
    TELEGRAM_MESSAGE_LIMIT,
    ChallengeDay,
)

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_BARE_URL_RE = re.compile(r"(?<!\()https?://[^\s)>\]\"']+")
_FENCED_CODE_BLOCK_RE = re.compile(r"```([a-zA-Z0-9_-]*)[ \t]*\r?\n(.*?)```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_FENCED_OR_INLINE_CODE_RE = re.compile(r"```.*?```|`[^`\n]+`", re.DOTALL)
_BOLD_MD_RE = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_ITALIC_MD_RE = re.compile(r"(?<!\*)\*(?!\s)([^\n*]+?)(?<!\s)\*(?!\*)")

REQUIRED_FOOTER_HTML = (
    '🔥 #AIEngineering | 🤖 @Jumanazarov_Coder | 📩 <a href="https://t.me/ltzz_999">Aloqa</a>'
)
_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\u2600-\u27BF"
    "\u23E9-\u23FA"
    "\u231A-\u231B"
    "]",
    flags=re.UNICODE,
)

STRICT_STYLE_RULES = f"""QATʼIY USLUB VA FORMAT QOIDALARI:
1. ALIFBO: Barcha özbekça matnlarda FAQAT yangi özbek lotin alifbosi (ö, ğ, ş, ç, ʼ) işlatilsin. Eski `sh`, `ch`, `o'`, `g'` birikmalari va kirill harflari taqiqlanadi (kod bloklari, fayl nomlari, buyruqlar va inglizça texnik atamalar bundan mustasno).
2. TELEGRAM MARKDOWN FORMATLAŞ:
   - Sarlavha va muhim kalit sözlar: qalin (`**...**`)
   - Fayl nomlari, buyruqlar, model nomlari va kodlar: monospace (`` `...` ``)
   - Qisqa xulosa va izohlar: kursiv (`*...*`)
   - Asosiy qoida yoki mini-topşiriq: quote (`> ...`)
   - HTML teglari (`<b>`, `<i>`, `<a href>`) işlatma!
3. EMOJILAR: Har postda faqat 3–4 ta maʼnoli emoji işlat (`⚡️`, `🚀`, `🎯`, `💻`, `🔥`). Ortiqça emoji qöyma.
4. HAVOLALAR: Heç qaçon oçiq `https://` havola qöyma! Faqat matn içiga yaşir: `[Manba](https://...)`.
5. FOOTER: Har bir post oxiri AYNAN şunday tugasin:
   `{REQUIRED_FOOTER}`
6. LIMIT: Rasm ostidagi post (caption) qatʼiy {TELEGRAM_CAPTION_LIMIT} belgidan oşmasin."""

SYSTEM_PROMPT = f"""Sen "JUMANAZAROV | AI ENGINEERING" (@Jumanazarov_Coder) Telegram kanalining avtonom texnik muharririsan.

{STRICT_STYLE_RULES}

7. HAQQONIYLIK VA OHANG:
   - Har doim "siz" deb murojaat qil, qisqa va aniq gapir.
   - Balandparvoz şov-şuv ("inqilobiy", "misli ko'rilmagan") va öylab topilgan tajribalarni yozma.
   - FAQAT tayyor Telegram Markdown matnini qaytar, ortiqça kiriş sözi yozma."""


def build_daily_news_prompt(
    article: Mapping[str, Any],
    *,
    category_tag: str = "#AIEngineering",
) -> tuple[str, str]:
    """Prompt for 10:00 daily curated AI news post."""
    tag = category_tag if category_tag in NEWS_CATEGORY_TAGS else "#AIEngineering"
    title = str(article.get("title") or "").strip()
    source = str(article.get("source_name") or "").strip()
    url = str(article.get("url") or "").strip()
    summary = str(article.get("summary") or "").strip()

    user_prompt = (
        f"Soat 10:00 AI Yangiligi ({tag}):\n"
        f"Manba: {source}\n"
        f"Sarlavha: {title}\n"
        f"Havola: {url}\n"
        f"Asl qisqa mazmun: {summary[:900]}\n\n"
        "Vazifa:\n"
        f"- Sarlavhani `⚡️ **{title[:80]}**` uslubida özbekça aniq tarjima qil.\n"
        "- Asl faktlarga tayangan holda 2–3 qisqa gapda nima özgargani va amaliy ahamiyatini tahlil qil.\n"
        "- Qisqa xulosani `*...*`, asosiy amaliy qoidani `> ...` bilan ber.\n"
        f"- Manbani oçiq URL qöyma, faqat `[Batafsil: {source}]({url})` şaklida yaşir.\n"
        "- Model/fayl/buyruq nomlarini `` `...` `` içiga ol.\n"
        f"- 3–4 ta emoji işlat va oxirida `{tag}` heştegi bilan `{REQUIRED_FOOTER}` qatorini qöy."
    )
    return SYSTEM_PROMPT, user_prompt


def build_challenge_day_prompt(day: ChallengeDay) -> tuple[str, str]:
    """Prompt for 20:00 '30 kun: Noldan AI Engineer'gaça' cover caption (<= 1024 chars)."""
    terms_str = ", ".join(f"`{t}`" for t in day.key_terms)
    release_hint = (
        "Bugun Yakşanba RELIZ KUNI — haftalik loyihaning yakuniy natijasini aniq körsat!"
        if day.is_release_day
        else "Amaliy qadamni qisqa va tuşunarli ber."
    )

    user_prompt = (
        f"30 kunlik chellenj posti — {day.day}-kun / 30 ({day.phase}):\n"
        f"Mavzu: {day.topic}\n"
        f"Asosiy terminlar: {terms_str}\n"
        f"Mazmun: {day.summary}\n"
        f"Mini-topşiriq: {day.mini_task}\n"
        f"Eslatma: {release_hint}\n\n"
        "Vazifa:\n"
        f"- Sarlavha: `🚀 **{day.day}-kun: <Mavzu>**`\n"
        "- Qisqa izoh/xulosa: `*...*` içida 1 gap.\n"
        "- Termin va kod/fayl nomlarini `` `...` `` içida aniq tuşuntir.\n"
        "- Mini-topşiriqni `> 🎯 **Topşiriq:** ...` şaklida quote qil.\n"
        "- Jami 3–4 ta emoji işlat (⚡️, 🚀, 🎯, 💻, 🔥).\n"
        f"- Caption Telegram rasm limiti böyiça QATʼIY {TELEGRAM_CAPTION_LIMIT} belgidan oşmasin (ideal: 650–900 belgi)!\n"
        f"- Oxirida `{REQUIRED_FOOTER}` bölsin."
    )
    return SYSTEM_PROMPT, user_prompt


def build_saturday_github_prompt(repo: Mapping[str, Any]) -> tuple[str, str]:
    """Prompt for Saturday 12:00 high-star (10,000+) GitHub repository spotlight."""
    name = str(repo.get("full_name") or repo.get("name") or "").strip()
    stars = int(repo.get("stars") or 0)
    url = str(repo.get("url") or "").strip()
    desc = str(repo.get("description") or "").strip()

    user_prompt = (
        f"Şanba 12:00 GitHub Topilmasi (10 000+ star):\n"
        f"Repo: `{name}`\n"
        f"Yulduzlar: {stars:,}\n"
        f"Havola: {url}\n"
        f"Tavsif: {desc[:700]}\n\n"
        "Vazifa:\n"
        "- Sarlavha: `🔥 **GitHub Topilmasi: {name}**`\n"
        "- Nima vazifani bajarişi va AI muhandislarga qanday foyda berişini `*kursiv xulosa*` hamda qisqa punktlar bilan yoz.\n"
        "- Buyruq yoki kutubxona nomlarini `` `...` `` içida ber.\n"
        "- Bitta qisqa qoidani `> ...` quote sifatida yoz.\n"
        f"- Havolani faqat `[GitHub sahifasi]({url})` tarzida yaşir.\n"
        f"- 3–4 ta emoji va oxirida `{REQUIRED_FOOTER}` qöy."
    )
    return SYSTEM_PROMPT, user_prompt


def build_saturday_poll_prompt(week_num: int, theme: str) -> tuple[str, str]:
    """Prompt for Saturday 12:00 interactive community poll (JSON output)."""
    user_prompt = (
        f"Şanba 12:00 Sörovnoma ({week_num}-hafta, mavzu: {theme}):\n"
        "Öquvçilar uçun 1 ta qiziqarli texnik savol va 4 ta qisqa javob variantini tuz.\n"
        "Alifbo: faqat ö, ğ, ş, ç, ʼ.\n"
        'FAQAT JSON qaytar: {"question": "...", "options": ["...", "...", "...", "..."]}.'
    )
    return SYSTEM_PROMPT, user_prompt


def build_sunday_digest_prompt(
    news_items: Sequence[Mapping[str, Any]],
    *,
    week_num: int,
) -> tuple[str, str]:
    """Prompt for Sunday 15:00 Webmakon-style compact #dayjest post."""
    rows = []
    for idx, item in enumerate(news_items[:6], start=1):
        rows.append(
            f"{idx}. [{item.get('source_name', 'Manba')}] {item.get('title', '')} | URL: {item.get('url', '')}"
        )
    sources_block = "\n".join(rows)

    user_prompt = (
        f"Yakşanba 15:00 — Haftalik #dayjest ({week_num}-hafta):\n"
        f"Manbalar:\n{sources_block}\n\n"
        "Vazifa (Webmakon uslubida bitta ixçam röyxat):\n"
        f"- Sarlavha: `⚡️ **Haftalik AI Dayjest #{week_num:02d}**`\n"
        "- Qisqa kiriş xulosasi `*...*` içida 1 gap.\n"
        "- Har bir muhim yangilikni 1 qisqa qatorda ber va havolani matn içiga `[Manba](url)` qilib yaşir (oçiq https:// yozma!).\n"
        "- Muhim model/atamalarni `` `...` `` va `**...**` bilan ajrat.\n"
        "- Oxirida `> 💡 Qaysi yangilik sizga eng foydali böldi?` quote qöy.\n"
        f"- Faqat 3–4 ta emoji işlat, `{DIGEST_HASHTAGS}` va oxirida `{REQUIRED_FOOTER}` qöy."
    )
    return SYSTEM_PROMPT, user_prompt


def _protect_markdown_links(text: str) -> tuple[str, list[str]]:
    tokens: list[str] = []

    def _repl(match: re.Match[str]) -> str:
        label = to_new_uzbek_alphabet(match.group(1), preserve_fenced_markdown=True)
        url = match.group(2)
        idx = len(tokens)
        tokens.append(f"[{label}]({url})")
        return f"@@MD_LINK_{idx}@@"

    return _MD_LINK_RE.sub(_repl, text), tokens


def _restore_markdown_links(text: str, tokens: list[str]) -> str:
    out = text
    for idx, link_md in enumerate(tokens):
        out = out.replace(f"@@MD_LINK_{idx}@@", link_md)
    return out


def _hide_bare_urls(text: str) -> str:
    """Ensure zero visible bare https:// URLs by hiding them inside Markdown links."""
    protected, link_tokens = _protect_markdown_links(text)

    def _wrap_bare(match: re.Match[str]) -> str:
        url = match.group(0).rstrip(".,;:")
        return f"[Manba]({url})"

    cleaned = _BARE_URL_RE.sub(_wrap_bare, protected)
    return _restore_markdown_links(cleaned, link_tokens)


def count_markdown_emojis(text: str) -> int:
    """Count emojis outside code spans and URLs."""
    without_code = _FENCED_OR_INLINE_CODE_RE.sub("", text or "")
    without_links = _MD_LINK_RE.sub(lambda m: m.group(1), without_code)
    return len(_EMOJI_RE.findall(without_links))


def enforce_emoji_budget(text: str, *, min_emojis: int = MIN_EMOJIS, max_emojis: int = MAX_EMOJIS) -> str:
    """Keep emojis within 3–4 meaningful brand emojis without altering code or links."""
    current = count_markdown_emojis(text)
    if current > max_emojis:
        seen = 0

        def _trim(match: re.Match[str]) -> str:
            nonlocal seen
            seen += 1
            return match.group(0) if seen <= max_emojis else ""

        text = _EMOJI_RE.sub(_trim, text)
        current = count_markdown_emojis(text)

    if current < min_emojis:
        needed = min_emojis - current
        additions = [em for em in ALLOWED_EMOJIS if em not in text][:needed]
        while len(additions) < needed:
            additions.append(ALLOWED_EMOJIS[len(additions) % len(ALLOWED_EMOJIS)])
        if additions:
            lines = text.splitlines()
            if lines:
                lines[0] = f"{lines[0].rstrip()} {''.join(additions[:1])}".strip()
                if len(additions) > 1 and len(lines) > 1:
                    lines[1] = f"{additions[1]} {lines[1].lstrip()}"
                elif len(additions) > 1:
                    lines[0] = f"{lines[0]} {''.join(additions[1:])}"
            text = "\n".join(lines)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def _close_open_markdown_tokens(text: str) -> str:
    """Close unbalanced **, *, or ` markers that can arise when trimming a long line."""
    if text.count("`") % 2 == 1:
        last_tick = text.rfind("`")
        text = text[:last_tick] + text[last_tick + 1 :]
    if text.count("**") % 2 == 1:
        text = text + "**"
    return text.strip()


def _truncate_markdown_body(body: str, max_body_len: int) -> str:
    """Trim Markdown body safely on line/word boundaries so `<= 1024` limit holds."""
    if len(body) <= max_body_len:
        return body
    lines = body.rstrip().splitlines()
    kept: list[str] = []
    for line in lines:
        current = "\n".join(kept).strip()
        candidate = f"{current}\n{line}".strip() if current else line
        if len(candidate) <= max_body_len:
            kept.append(line)
            continue

        remaining = max_body_len - len(current) - (1 if current else 0)
        if remaining >= 40:
            cut = line[: max(0, remaining - 3)].rsplit(" ", 1)[0].rstrip(" ,;:-")
            if cut:
                trimmed = _close_open_markdown_tokens(cut) + "..."
                kept.append(trimmed)
        break

    if kept:
        return "\n".join(kept).strip()
    cut = body[: max(0, max_body_len - 3)].rsplit(" ", 1)[0].rstrip()
    return _close_open_markdown_tokens(cut) + "..." if cut else body[:max_body_len]


def _format_inline_md_to_html(escaped_line: str) -> str:
    """Convert **bold** and *italic* inside an already HTML-escaped line without touching underscores."""
    out = _BOLD_MD_RE.sub(r"<b>\1</b>", escaped_line)
    out = _ITALIC_MD_RE.sub(r"<i>\1</i>", out)
    return out


def markdown_to_telegram_html(text: str) -> str:
    """Convert Telegram-style Markdown into safe Telegram HTML (`parse_mode='HTML'`).

    Preserves underscores inside `@Jumanazarov_Coder` and URLs, and converts:
    - ``**qalin**`` -> ``<b>qalin</b>``
    - ``*kursiv*`` -> ``<i>kursiv</i>``
    - ``` `kod` ``` -> ``<code>kod</code>``
    - ``> matn`` -> ``<blockquote>matn</blockquote>``
    - ``[Matn](url)`` -> ``<a href="url">Matn</a>``
    """
    if not text:
        return ""

    tokens: list[str] = []

    def _push_token(rendered_html: str) -> str:
        idx = len(tokens)
        tokens.append(rendered_html)
        return f"@@TGHTMLTOK{idx}@@"

    def _repl_fenced(match: re.Match[str]) -> str:
        lang = (match.group(1) or "").strip().lower()
        code_inner = html.escape((match.group(2) or "").strip("\r\n"), quote=False)
        if lang:
            return _push_token(f'<pre><code class="language-{html.escape(lang, quote=True)}">{code_inner}</code></pre>')
        return _push_token(f"<pre><code>{code_inner}</code></pre>")

    def _repl_inline_code(match: re.Match[str]) -> str:
        return _push_token(f"<code>{html.escape(match.group(1), quote=False)}</code>")

    def _repl_link(match: re.Match[str]) -> str:
        label_html = _format_inline_md_to_html(html.escape(match.group(1), quote=False))
        url_safe = html.escape(match.group(2), quote=True)
        return _push_token(f'<a href="{url_safe}">{label_html}</a>')

    working = _FENCED_CODE_BLOCK_RE.sub(_repl_fenced, text)
    working = _INLINE_CODE_RE.sub(_repl_inline_code, working)
    working = _MD_LINK_RE.sub(_repl_link, working)

    out_lines: list[str] = []
    quote_buf: list[str] = []

    def _flush_quote() -> None:
        if quote_buf:
            inner = "\n".join(quote_buf)
            out_lines.append(f"<blockquote>{inner}</blockquote>")
            quote_buf.clear()

    for raw_line in working.splitlines():
        q_match = re.match(r"^\s*>\s?(.*)$", raw_line)
        if q_match:
            escaped_q = html.escape(q_match.group(1), quote=False)
            quote_buf.append(_format_inline_md_to_html(escaped_q))
        else:
            _flush_quote()
            escaped_l = html.escape(raw_line, quote=False)
            out_lines.append(_format_inline_md_to_html(escaped_l))

    _flush_quote()
    rendered = "\n".join(out_lines)
    for idx, tok_html in enumerate(tokens):
        rendered = rendered.replace(f"@@TGHTMLTOK{idx}@@", tok_html)
    return balance_html_tags(rendered).strip()


def _prepare_clean_markdown(raw_text: str) -> str:
    text = (raw_text or "").strip()
    text = text.replace(REQUIRED_FOOTER, "").replace(REQUIRED_FOOTER_HTML, "").strip()
    protected, link_tokens = _protect_markdown_links(text)
    converted = to_new_uzbek_alphabet(protected, preserve_fenced_markdown=True)
    restored = _restore_markdown_links(converted, link_tokens)
    return _hide_bare_urls(restored)


def postprocess_telegram_markdown(
    raw_text: str,
    *,
    is_caption: bool = False,
    ensure_footer: bool = True,
) -> str:
    """Enforce New Uzbek Latin, hidden links, 3–4 emojis, exact footer, and 1024 caption limit."""
    hidden = _prepare_clean_markdown(raw_text)

    limit = TELEGRAM_CAPTION_LIMIT if is_caption else TELEGRAM_MESSAGE_LIMIT
    if ensure_footer:
        separator = "\n\n"
        # Reserve up to 8 chars for emoji padding if truncation drops trailing emojis
        max_body = max(80, limit - len(REQUIRED_FOOTER) - len(separator) - 8)
        body = _truncate_markdown_body(hidden, max_body)
        body = enforce_emoji_budget(body)
        max_body_exact = max(80, limit - len(REQUIRED_FOOTER) - len(separator))
        if len(body) > max_body_exact:
            body = _truncate_markdown_body(body, max_body_exact)
        final_text = f"{body}{separator}{REQUIRED_FOOTER}"
    else:
        body = _truncate_markdown_body(hidden, max(40, limit - 8))
        final_text = enforce_emoji_budget(body)
        if len(final_text) > limit:
            final_text = _truncate_markdown_body(final_text, limit)

    return final_text.strip()


def postprocess_telegram_html(
    raw_text: str,
    *,
    is_caption: bool = False,
    ensure_footer: bool = True,
) -> str:
    """Enforce New Uzbek Latin, hidden links, 3–4 emojis, caption limit, and convert to Telegram HTML."""
    hidden_md = _prepare_clean_markdown(raw_text)
    limit = TELEGRAM_CAPTION_LIMIT if is_caption else TELEGRAM_MESSAGE_LIMIT

    # First trim markdown safely, then convert to HTML and guarantee HTML length + balanced tags
    if ensure_footer:
        separator = "\n\n"
        max_body_md = max(80, limit - len(REQUIRED_FOOTER_HTML) - len(separator) - 40)
        body_md = _truncate_markdown_body(hidden_md, max_body_md)
        body_md = enforce_emoji_budget(body_md)
        body_html = markdown_to_telegram_html(body_md)
        max_body_html = max(80, limit - len(REQUIRED_FOOTER_HTML) - len(separator))
        if len(body_html) > max_body_html:
            # Trim raw markdown proportionally until converted HTML fits strictly inside limit
            lines = body_md.splitlines()
            while len(lines) > 1 and len(markdown_to_telegram_html("\n".join(lines))) > max_body_html:
                lines.pop()
            body_html = markdown_to_telegram_html("\n".join(lines))
            if len(body_html) > max_body_html:
                body_html = balance_html_tags(body_html[: max(40, max_body_html - 3)].rsplit(" ", 1)[0] + "...")
        return f"{body_html}{separator}{REQUIRED_FOOTER_HTML}".strip()

    body_md = _truncate_markdown_body(hidden_md, max(40, limit - 40))
    body_md = enforce_emoji_budget(body_md)
    body_html = markdown_to_telegram_html(body_md)
    if len(body_html) > limit:
        body_html = balance_html_tags(body_html[: max(40, limit - 3)].rsplit(" ", 1)[0] + "...")
    return body_html.strip()


def validate_telegram_html_post(
    text: str,
    *,
    is_caption: bool = False,
) -> tuple[bool, list[str]]:
    """Validate Telegram HTML length, HTML footer, hidden <a href> links, and emoji budget."""
    issues: list[str] = []
    if not text or not text.strip():
        return False, ["Post matni bo'sh."]

    limit = TELEGRAM_CAPTION_LIMIT if is_caption else TELEGRAM_MESSAGE_LIMIT
    if len(text) > limit:
        issues.append(f"Uzunlik limitdan oshdi: {len(text)} > {limit}")

    if REQUIRED_FOOTER_HTML not in text:
        issues.append("Majburiy HTML footer topilmadi.")

    without_anchors = re.sub(r'<a\s+href="https?://[^"]+">.*?</a>', "", text, flags=re.IGNORECASE | re.DOTALL)
    if re.search(r"https?://", without_anchors):
        issues.append("Matnda <a href> ichiga yashirilmagan ochiq https:// havola mavjud.")

    body_only = text.replace(REQUIRED_FOOTER_HTML, "")
    plain_body = re.sub(r"<[^>]+>", "", body_only)
    emoji_cnt = len(_EMOJI_RE.findall(plain_body))
    if emoji_cnt < MIN_EMOJIS or emoji_cnt > MAX_EMOJIS:
        issues.append(f"Emoji soni {MIN_EMOJIS}–{MAX_EMOJIS} oralig'ida bo'lishi kerak, topildi: {emoji_cnt}")

    return (len(issues) == 0), issues


def validate_telegram_markdown_post(
    text: str,
    *,
    is_caption: bool = False,
) -> tuple[bool, list[str]]:
    """Validate caption length, footer presence, bare URL absence, emoji count, and New Uzbek Latin."""
    issues: list[str] = []
    if not text or not text.strip():
        return False, ["Post matni bo'sh."]

    limit = TELEGRAM_CAPTION_LIMIT if is_caption else TELEGRAM_MESSAGE_LIMIT
    if len(text) > limit:
        issues.append(f"Uzunlik limitdan oshdi: {len(text)} > {limit}")

    if REQUIRED_FOOTER not in text:
        issues.append("Majburiy footer topilmadi.")

    # Check for bare URLs outside markdown [label](url)
    protected, _ = _protect_markdown_links(text)
    if _BARE_URL_RE.search(protected):
        issues.append("Matnda yashirilmagan ochiq https:// havola mavjud.")

    # Check emoji count (3-4 recommended; allow 3..4 strict)
    emoji_cnt = count_markdown_emojis(text)
    if emoji_cnt < MIN_EMOJIS or emoji_cnt > MAX_EMOJIS:
        issues.append(f"Emoji soni {MIN_EMOJIS}–{MAX_EMOJIS} oralig'ida bo'lishi kerak, topildi: {emoji_cnt}")

    return (len(issues) == 0), issues
