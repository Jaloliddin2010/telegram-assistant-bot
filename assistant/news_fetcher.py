"""Async weekly AI Engineering news fetcher across 7 categories and 14 primary sources.

Fetches RSS/Atom feeds, Hugging Face JSON APIs, or safe HTML page snapshots from the
last 7 days without failing on individual network errors and without fabricating items.
"""

from __future__ import annotations

import asyncio
import email.utils
import html
import json
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

import aiohttp

from assistant.html_formatter import (
    DIGEST_HASHTAGS,
    DIGEST_RECOMMENDED_MAX_CHARS,
    SPECIAL_FOOTER_HTML,
    TELEGRAM_MESSAGE_LIMIT,
    enforce_telegram_length_limit,
    format_code_block,
    to_new_uzbek_alphabet,
    validate_weekly_digest_html,
)

logger = logging.getLogger("news_fetcher")

TZ_TASHKENT = timezone(timedelta(hours=5))
DEFAULT_USER_AGENT = "JumanazarovAIEngineeringBot/1.0 (+https://t.me/Jumanazarov_Coder)"


@dataclass(frozen=True)
class DigestCategory:
    key: str
    emoji: str
    title: str


@dataclass(frozen=True)
class SourceConfig:
    key: str
    category: str
    name: str
    url: str
    kind: str  # "rss", "hf_models", "hf_space", "html"
    fallback_url: Optional[str] = None


@dataclass
class NewsItem:
    category: str
    source_name: str
    title: str
    url: str
    summary: str = ""
    published_at: Optional[datetime] = None
    is_snapshot: bool = False


@dataclass
class CategoryFetchResult:
    category: DigestCategory
    items: List[NewsItem] = field(default_factory=list)
    sources_checked: int = 0
    sources_ok: int = 0
    errors: List[str] = field(default_factory=list)


@dataclass
class WeeklyDigestReport:
    fetched_at: datetime
    days: int
    categories: List[CategoryFetchResult]
    total_sources: int
    ok_sources: int

    @property
    def total_items(self) -> int:
        return sum(len(cat.items) for cat in self.categories)

    def to_prompt_context(self, max_items_per_category: int = 3, max_total_candidates: int = 14) -> str:
        """Build a lean ground-truth candidate list from 14 sources so Gemini picks only the top 4-5 highlights."""
        ranked = select_top_news_items(self, limit=max_total_candidates)
        lines = [
            f"Yiğilgan sana: {self.fetched_at.strftime('%Y-%m-%d %H:%M')} (+05)",
            f"Oraliq: oxirgi {self.days} kun | Faol manbalar: {self.ok_sources}/{self.total_sources} | Jami topilgan: {self.total_items}",
            "Körsatma: quyidagi nomzodlardan FAQAT eng muhim 4–5 ta sara yangilikni tanla; qolganlarini taşlab ket.",
            "",
        ]
        if not ranked:
            lines.append("Oxirgi 7 kunda manbalardan tasdiqlangan yangi yozuv olinmadi. Yangi xabar öylab topma!")
            return "\n".join(lines).strip()

        cat_titles = {c.category.key: f"{c.category.emoji} {c.category.title}" for c in self.categories}
        per_cat_count: Dict[str, int] = {}
        for item in ranked:
            cnt = per_cat_count.get(item.category, 0)
            if cnt >= max_items_per_category:
                continue
            per_cat_count[item.category] = cnt + 1
            date_str = item.published_at.strftime("%Y-%m-%d") if item.published_at else (
                "snapshot" if item.is_snapshot else "yangi"
            )
            summary_part = f" — {item.summary}" if item.summary else ""
            cat_label = cat_titles.get(item.category, item.category)
            lines.append(
                f"- [{cat_label} | {item.source_name} | {date_str}] {item.title}{summary_part} ({item.url})"
            )
        return "\n".join(lines).strip()


DIGEST_CATEGORIES: Tuple[DigestCategory, ...] = (
    DigestCategory("models", "🧠", "Yangi modellar (LLMs & Foundation Models)"),
    DigestCategory("agents", "🤖", "AI Agentlar (Autonomous Agents & Orchestration)"),
    DigestCategory("rag", "📚", "RAG (Retrieval-Augmented Generation)"),
    DigestCategory("mcp_tools", "🔌", "Tool / Function Calling va MCP"),
    DigestCategory("inference", "⚡️", "Inference, Latency va Cost"),
    DigestCategory("open_weight", "🔓", "Open-Weight modellar"),
    DigestCategory("dev_tools", "🛠", "Muhandislik vositalari (AI Dev Tools)"),
)


NEWS_SOURCES: Tuple[SourceConfig, ...] = (
    # 1. Yangi modellar
    SourceConfig(
        key="artificial_analysis_leaderboard",
        category="models",
        name="Artificial Analysis Leaderboard",
        url="https://artificialanalysis.ai/leaderboards/models",
        kind="html",
    ),
    SourceConfig(
        key="lmsys_chatbot_arena",
        category="models",
        name="LMSYS Chatbot Arena (Hugging Face)",
        url="https://huggingface.co/api/spaces/lmarena-ai/chatbot-arena-leaderboard",
        kind="hf_space",
        fallback_url="https://huggingface.co/spaces/lmarena-ai/chatbot-arena-leaderboard",
    ),
    # 2. AI Agentlar
    SourceConfig(
        key="langchain_blog",
        category="agents",
        name="LangChain Blog",
        url="https://blog.langchain.dev/rss/",
        kind="rss",
        fallback_url="https://blog.langchain.com/rss/",
    ),
    SourceConfig(
        key="llamaindex_blog",
        category="agents",
        name="LlamaIndex Blog",
        url="https://www.llamaindex.ai/blog/rss.xml",
        kind="rss",
        fallback_url="https://www.llamaindex.ai/blog",
    ),
    # 3. RAG
    SourceConfig(
        key="qdrant_blog",
        category="rag",
        name="Qdrant Blog",
        url="https://qdrant.tech/blog/index.xml",
        kind="rss",
        fallback_url="https://qdrant.tech/blog/",
    ),
    SourceConfig(
        key="weaviate_blog",
        category="rag",
        name="Weaviate Blog",
        url="https://weaviate.io/blog/rss.xml",
        kind="rss",
        fallback_url="https://weaviate.io/blog",
    ),
    # 4. Tool / Function Calling & MCP
    SourceConfig(
        key="mcp_blog",
        category="mcp_tools",
        name="Model Context Protocol (MCP) Blog",
        url="https://modelcontextprotocol.io/blog/rss.xml",
        kind="rss",
        fallback_url="https://blog.modelcontextprotocol.io/",
    ),
    SourceConfig(
        key="composio_blog",
        category="mcp_tools",
        name="Composio Blog",
        url="https://composio.dev/blog/rss.xml",
        kind="rss",
        fallback_url="https://composio.dev/blog",
    ),
    # 5. Inference, Latency & Cost
    SourceConfig(
        key="vllm_blog",
        category="inference",
        name="vLLM Blog",
        url="https://blog.vllm.ai/feed.xml",
        kind="rss",
        fallback_url="https://blog.vllm.ai/",
    ),
    SourceConfig(
        key="artificial_analysis_cost",
        category="inference",
        name="Artificial Analysis — Cost & Speed",
        url="https://artificialanalysis.ai/models",
        kind="html",
    ),
    # 6. Open-Weight modellar
    SourceConfig(
        key="hf_trending_models",
        category="open_weight",
        name="Hugging Face Trending Models",
        url="https://huggingface.co/api/models?sort=trendingScore&direction=-1&limit=5",
        kind="hf_models",
    ),
    SourceConfig(
        key="ollama_library",
        category="open_weight",
        name="Ollama Library",
        url="https://ollama.com/library",
        kind="html",
    ),
    # 7. Muhandislik vositalari
    SourceConfig(
        key="cursor_changelog",
        category="dev_tools",
        name="Cursor Changelog",
        url="https://cursor.com/changelog",
        kind="html",
        fallback_url="https://www.cursor.com/changelog",
    ),
    SourceConfig(
        key="latent_space",
        category="dev_tools",
        name="Latent Space (Newsletter & Podcast)",
        url="https://www.latent.space/feed",
        kind="rss",
    ),
)


def _strip_html(raw: str, max_len: int = 180) -> str:
    if not raw:
        return ""
    cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1].rsplit(" ", 1)[0].rstrip(".,;:") + "…"
    return cleaned


def _parse_date(value: Optional[str]) -> Optional[datetime]:
    if not value or not value.strip():
        return None
    raw = value.strip()
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    try:
        normalized = raw.replace("Z", "+00:00")
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1].lower()
    return tag.lower()


def _parse_rss_or_atom(
    xml_text: str,
    source: SourceConfig,
    cutoff_dt: datetime,
    max_items: int = 4,
) -> List[NewsItem]:
    """Parse RSS 2.0 or Atom XML and keep only items published within the cutoff window."""
    if not xml_text or "<" not in xml_text:
        return []
    root = ET.fromstring(xml_text.strip())
    entries: List[NewsItem] = []

    for elem in root.iter():
        tag = _local_tag(elem.tag)
        if tag not in ("item", "entry"):
            continue

        title = ""
        link = source.url
        summary = ""
        pub_raw: Optional[str] = None

        for child in elem:
            ctag = _local_tag(child.tag)
            if ctag == "title" and child.text:
                title = _strip_html(child.text, max_len=140)
            elif ctag == "link":
                href = child.attrib.get("href")
                if href:
                    link = href.strip()
                elif child.text and child.text.strip():
                    link = child.text.strip()
            elif ctag in ("description", "summary", "content") and not summary:
                summary = _strip_html("".join(child.itertext()), max_len=170)
            elif ctag in ("pubdate", "published", "updated", "date") and not pub_raw:
                pub_raw = (child.text or "").strip()

        if not title:
            continue
        pub_dt = _parse_date(pub_raw)
        if pub_dt is not None and pub_dt < cutoff_dt:
            continue

        entries.append(
            NewsItem(
                category=source.category,
                source_name=source.name,
                title=title,
                url=link,
                summary=summary,
                published_at=pub_dt,
                is_snapshot=False,
            )
        )
        if len(entries) >= max_items:
            break

    return entries


def _parse_hf_models_json(
    json_text: str,
    source: SourceConfig,
    cutoff_dt: datetime,
    max_items: int = 4,
) -> List[NewsItem]:
    """Parse Hugging Face trending models JSON API response."""
    data = json.loads(json_text)
    if not isinstance(data, list):
        return []
    items: List[NewsItem] = []
    for row in data[:max_items]:
        if not isinstance(row, dict):
            continue
        model_id = str(row.get("id") or row.get("modelId") or "").strip()
        if not model_id:
            continue
        likes = row.get("likes")
        downloads = row.get("downloads")
        pipe = str(row.get("pipeline_tag") or "").strip()
        pub_dt = _parse_date(row.get("lastModified"))
        if pub_dt is not None and pub_dt < cutoff_dt:
            continue
        parts = []
        if pipe:
            parts.append(pipe)
        if isinstance(downloads, int):
            parts.append(f"downloads={downloads}")
        if isinstance(likes, int):
            parts.append(f"likes={likes}")
        items.append(
            NewsItem(
                category=source.category,
                source_name=source.name,
                title=model_id,
                url=f"https://huggingface.co/{model_id}",
                summary=", ".join(parts),
                published_at=pub_dt,
                is_snapshot=(pub_dt is None),
            )
        )
    return items


def _parse_hf_space_json(
    json_text: str,
    source: SourceConfig,
    cutoff_dt: datetime,
) -> List[NewsItem]:
    """Parse Hugging Face Space metadata JSON (LMSYS Chatbot Arena)."""
    data = json.loads(json_text)
    if not isinstance(data, dict):
        return []
    space_id = str(data.get("id") or "lmarena-ai/chatbot-arena-leaderboard").strip()
    pub_dt = _parse_date(data.get("lastModified"))
    if pub_dt is not None and pub_dt < cutoff_dt:
        return []
    likes = data.get("likes")
    summary_parts = []
    if isinstance(likes, int):
        summary_parts.append(f"likes={likes}")
    if pub_dt:
        summary_parts.append(f"updated={pub_dt.strftime('%Y-%m-%d')}")
    return [
        NewsItem(
            category=source.category,
            source_name=source.name,
            title=f"HF Space: {space_id}",
            url=f"https://huggingface.co/spaces/{space_id}",
            summary=", ".join(summary_parts) or "Space faol",
            published_at=pub_dt,
            is_snapshot=(pub_dt is None),
        )
    ]


def _parse_html_snapshot(
    html_text: str,
    source: SourceConfig,
    max_items: int = 2,
) -> List[NewsItem]:
    """Extract real page title/headings from an HTML source without inventing dates or facts."""
    if not html_text or "<" not in html_text:
        return []
    cleaned_html = re.sub(
        r"<(script|style|noscript)[^>]*>.*?</\1>",
        " ",
        html_text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    meta_desc = ""
    meta_match = re.search(
        r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']',
        cleaned_html,
        flags=re.IGNORECASE,
    )
    if meta_match:
        meta_desc = _strip_html(meta_match.group(1), max_len=160)

    items: List[NewsItem] = []
    seen_titles: set[str] = set()

    for heading_match in re.finditer(r"<h[1-3][^>]*>(.*?)</h[1-3]>", cleaned_html, flags=re.DOTALL | re.IGNORECASE):
        text = _strip_html(heading_match.group(1), max_len=120)
        low = text.lower()
        if len(text) < 12 or low in seen_titles:
            continue
        if any(skip in low for skip in ("cookie", "subscribe", "sign in", "log in", "privacy policy")):
            continue
        seen_titles.add(low)
        items.append(
            NewsItem(
                category=source.category,
                source_name=source.name,
                title=text,
                url=source.url,
                summary=meta_desc if not items else "",
                published_at=None,
                is_snapshot=True,
            )
        )
        if len(items) >= max_items:
            break

    if not items:
        title_match = re.search(r"<title[^>]*>(.*?)</title>", cleaned_html, flags=re.DOTALL | re.IGNORECASE)
        if title_match:
            page_title = _strip_html(title_match.group(1), max_len=120)
            if page_title:
                items.append(
                    NewsItem(
                        category=source.category,
                        source_name=source.name,
                        title=page_title,
                        url=source.url,
                        summary=meta_desc,
                        published_at=None,
                        is_snapshot=True,
                    )
                )

    return items


def parse_source_response(
    raw_text: str,
    source: SourceConfig,
    cutoff_dt: datetime,
    *,
    content_type: str = "",
) -> List[NewsItem]:
    """Dispatch parser cleanly by source kind and actual response format."""
    ct_low = (content_type or "").lower()
    stripped = (raw_text or "").lstrip()

    if source.kind == "hf_models":
        return _parse_hf_models_json(raw_text, source, cutoff_dt)
    if source.kind == "hf_space":
        if stripped.startswith("{"):
            return _parse_hf_space_json(raw_text, source, cutoff_dt)
        return _parse_html_snapshot(raw_text, source)
    if source.kind == "rss":
        if "xml" in ct_low or "rss" in ct_low or "atom" in ct_low or stripped.startswith("<?xml") or "<rss" in stripped[:300].lower() or "<feed" in stripped[:300].lower():
            try:
                return _parse_rss_or_atom(raw_text, source, cutoff_dt)
            except ET.ParseError:
                return _parse_html_snapshot(raw_text, source)
        return _parse_html_snapshot(raw_text, source)
    return _parse_html_snapshot(raw_text, source)


UrlFetcher = Callable[[str, float], Awaitable[Tuple[int, str, str]]]


async def _aiohttp_get(
    session: aiohttp.ClientSession,
    url: str,
    timeout_seconds: float,
) -> Tuple[int, str, str]:
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    async with session.get(url, timeout=timeout, allow_redirects=True) as resp:
        text = await resp.text(errors="replace")
        return resp.status, text, resp.headers.get("Content-Type", "")


async def fetch_single_source(
    source: SourceConfig,
    cutoff_dt: datetime,
    *,
    timeout_seconds: float = 10.0,
    url_fetcher: UrlFetcher,
) -> Tuple[SourceConfig, bool, List[NewsItem], Optional[str]]:
    """Fetch one primary source (plus optional fallback URL) safely without raising."""
    urls_to_try = [source.url]
    if source.fallback_url:
        urls_to_try.append(source.fallback_url)

    last_error: Optional[str] = None
    for candidate_url in urls_to_try:
        try:
            status, body, content_type = await url_fetcher(candidate_url, timeout_seconds)
            if 200 <= status < 300 and body:
                items = parse_source_response(body, source, cutoff_dt, content_type=content_type)
                return source, True, items, None
            last_error = f"HTTP {status} ({candidate_url})"
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"

    logger.warning(f"News source '{source.name}' unavailable: {last_error}")
    return source, False, [], last_error


async def fetch_weekly_ai_news(
    *,
    days: int = 7,
    timeout_seconds: float = 10.0,
    sources: Tuple[SourceConfig, ...] = NEWS_SOURCES,
    url_fetcher: Optional[UrlFetcher] = None,
    now_dt: Optional[datetime] = None,
) -> WeeklyDigestReport:
    """Concurrently fetch AI Engineering news across all 7 categories and 14 primary sources."""
    now_utc = (now_dt or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff_dt = now_utc - timedelta(days=days)

    cat_map: Dict[str, CategoryFetchResult] = {
        cat.key: CategoryFetchResult(category=cat) for cat in DIGEST_CATEGORIES
    }

    async def _run_all(active_fetcher: UrlFetcher) -> List[Tuple[SourceConfig, bool, List[NewsItem], Optional[str]]]:
        tasks = [
            fetch_single_source(
                src,
                cutoff_dt,
                timeout_seconds=timeout_seconds,
                url_fetcher=active_fetcher,
            )
            for src in sources
        ]
        return list(await asyncio.gather(*tasks))

    if url_fetcher is not None:
        results = await _run_all(url_fetcher)
    else:
        headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/rss+xml, application/xml, application/json, text/html;q=0.8"}
        async with aiohttp.ClientSession(headers=headers) as session:
            async def _session_fetch(u: str, t: float) -> Tuple[int, str, str]:
                return await _aiohttp_get(session, u, t)

            results = await _run_all(_session_fetch)

    ok_sources = 0
    for src, ok, items, err in results:
        cat_res = cat_map.get(src.category)
        if cat_res is None:
            continue
        cat_res.sources_checked += 1
        if ok:
            cat_res.sources_ok += 1
            ok_sources += 1
            cat_res.items.extend(items)
        elif err:
            cat_res.errors.append(f"{src.name}: {err}")

    return WeeklyDigestReport(
        fetched_at=now_utc.astimezone(TZ_TASHKENT),
        days=days,
        categories=[cat_map[cat.key] for cat in DIGEST_CATEGORIES],
        total_sources=len(sources),
        ok_sources=ok_sources,
    )


def select_top_news_items(
    report: WeeklyDigestReport,
    *,
    limit: int = 5,
) -> List[NewsItem]:
    """Select the top `limit` most valuable, diverse, deduplicated items across all 14 sources."""
    all_items: List[NewsItem] = [item for cat in report.categories for item in cat.items]
    if not all_items or limit <= 0:
        return []

    def _sort_key(item: NewsItem) -> Tuple[int, int, int, float]:
        is_dated = 1 if (not item.is_snapshot and item.published_at is not None) else 0
        has_summary = 1 if item.summary.strip() else 0
        not_snapshot = 1 if not item.is_snapshot else 0
        ts = item.published_at.timestamp() if item.published_at is not None else 0.0
        return (is_dated, not_snapshot, has_summary, ts)

    ranked = sorted(all_items, key=_sort_key, reverse=True)
    selected: List[NewsItem] = []
    used_keys: set[str] = set()
    used_categories: set[str] = set()

    # Pass 1: maximize category diversity (1 strongest item per category first)
    for item in ranked:
        dedup_key = (item.url or item.title).strip().lower()
        if dedup_key in used_keys or item.category in used_categories:
            continue
        selected.append(item)
        used_keys.add(dedup_key)
        used_categories.add(item.category)
        if len(selected) >= limit:
            return selected

    # Pass 2: fill remaining slots with next highest-ranked unique items
    for item in ranked:
        dedup_key = (item.url or item.title).strip().lower()
        if dedup_key in used_keys:
            continue
        selected.append(item)
        used_keys.add(dedup_key)
        if len(selected) >= limit:
            break

    return selected


def _short_safe_code_snippet(digest_number: int) -> str:
    """Return a concise 6-line runnable Python snippet relevant to digest freshness filtering."""
    return format_code_block(
        "from datetime import datetime, timedelta, timezone\n\n"
        "def is_recent(iso_ts: str, days: int = 7) -> bool:\n"
        "    dt = datetime.fromisoformat(iso_ts.replace('Z', '+00:00'))\n"
        "    return dt >= datetime.now(timezone.utc) - timedelta(days=days)\n\n"
        f"print('AI Dayjest #{digest_number:02d}', is_recent('2099-01-01T00:00:00Z'))",
        language="python",
    )


def build_digest_fallback_html(
    digest_number: int,
    report: WeeklyDigestReport,
    *,
    max_chars: int = DIGEST_RECOMMENDED_MAX_CHARS,
    max_items: int = 5,
) -> str:
    """Build a concise (target 1200-1800 chars, top 4-5 items), grounded New Uzbek Latin HTML digest."""
    top_items = select_top_news_items(report, limit=max_items)
    cat_emoji = {cat.key: cat.emoji for cat in DIGEST_CATEGORIES}
    cat_short = {
        "models": "LLM modellar",
        "agents": "AI Agentlar",
        "rag": "RAG",
        "mcp_tools": "MCP va Tool Calling",
        "inference": "Inference va Latency",
        "open_weight": "Open-Weight",
        "dev_tools": "AI Dev Tools",
    }

    seen_labels: List[str] = []
    for item in top_items:
        lbl = cat_short.get(item.category, item.category)
        if lbl not in seen_labels:
            seen_labels.append(lbl)
        if len(seen_labels) >= 2:
            break
    headline_suffix = " va ".join(seen_labels) if seen_labels else "Haftalik manbalar holati"
    title = to_new_uzbek_alphabet(f"AI Dayjest #{digest_number:02d}: {headline_suffix}")

    lines: List[str] = [
        f"🔥 <b>{html.escape(title)}</b>",
        "",
    ]

    if not top_items:
        lines.append(
            f"📡 14 ta manbadan oxirgi {report.days} kunda tasdiqlangan yangi yozuv olinmadi "
            f"(faol: {report.ok_sources}/{report.total_sources})."
        )
        lines.append("— Uydirma xabar qöşilmadi; keyingi tekşiruvda faqat real yangiliklar tanlanadi.")
    else:
        for item in top_items:
            em = cat_emoji.get(item.category, "📌")
            safe_title = html.escape(item.title[:95])
            safe_src = html.escape(item.source_name)
            safe_url = html.escape(item.url, quote=True)
            tag = "snapshot" if item.is_snapshot else (
                item.published_at.strftime("%Y-%m-%d") if item.published_at else "yangi"
            )
            short_sum = _strip_html(item.summary, max_len=110) if item.summary else ""
            if short_sum:
                lines.append(
                    f'{em} <code>{safe_title}</code> — <code>{html.escape(short_sum)}</code> '
                    f'({tag} · <a href="{safe_url}">{safe_src}</a>)'
                )
            else:
                lines.append(f'{em} <code>{safe_title}</code> ({tag} · <a href="{safe_url}">{safe_src}</a>)')

    lines.extend([
        "",
        "💻 <b>Qisqa amaliy kod (7 kunlik filtr):</b>",
        _short_safe_code_snippet(digest_number),
        "",
        "📌 Xulosa: 14 ta manbadan faqat eng muhim faktlar saralandi — qaysi biri böyiça alohida kod posti kerak? 👇",
        "",
        DIGEST_HASHTAGS,
        "",
        SPECIAL_FOOTER_HTML,
    ])

    raw_html = "\n".join(lines)
    _, validated, _ = validate_weekly_digest_html(
        raw_html,
        digest_number=digest_number,
        max_chars=TELEGRAM_MESSAGE_LIMIT,
        recommended_max_chars=max_chars,
    )
    return enforce_telegram_length_limit(validated, max_chars=min(max_chars, TELEGRAM_MESSAGE_LIMIT))
