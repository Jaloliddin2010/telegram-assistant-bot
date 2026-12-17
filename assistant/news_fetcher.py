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
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import aiohttp

from assistant.html_formatter import (
    DIGEST_HARD_MAX_CHARS,
    DIGEST_HASHTAGS,
    DIGEST_RECOMMENDED_MAX_CHARS,
    SPECIAL_FOOTER_HTML,
    TELEGRAM_MESSAGE_LIMIT,
    enforce_telegram_length_limit,
    format_code_block,
    to_new_uzbek_alphabet,
    validate_weekly_digest_html,
)
from assistant.prompts import STYLE_AND_ALPHABET_RULES

from assistant.language import detect_language
from assistant.prompts import STYLE_AND_ALPHABET_RULES

logger = logging.getLogger("news_fetcher")

TZ_TASHKENT = timezone(timedelta(hours=5))
DEFAULT_USER_AGENT = "JumanazarovAIEngineeringBot/1.0 (+https://t.me/Jumanazarov_Coder)"
MAX_VIDEO_DURATION_SECONDS = 180
MEDIA_PAGE_TIMEOUT_SECONDS = 5.0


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
    keywords_filter: Tuple[str, ...] = ()


UZ_AI_KEYWORDS: Tuple[str, ...] = (
    "ai",
    "sun'iy intellekt",
    "sunʼiy intellekt",
    "ии",
    "llm",
    "chatgpt",
    "openai",
    "gemini",
    "agent",
    "neyrotarmoq",
    "neyrotarmoqlar",
    "mashinaviy o'qitish",
    "deep learning",
    "dasturlash",
    "dasturchi",
    "backend",
    "frontend",
    "devops",
    "cloud",
    "server",
    "api",
    "github",
    "kiberxavfsizlik",
    "cybersecurity",
    "fintex",
    "fintech",
    "startap",
    "startup",
    "raqamli",
    "it park",
    "ит",
    "программирование",
    "кибербезопасность",
    "стартап",
    "облако",
    "it",
)


@dataclass
class NewsItem:
    category: str
    source_name: str
    title: str
    url: str
    summary: str = ""
    published_at: Optional[datetime] = None
    is_snapshot: bool = False
    also_sources: List[str] = field(default_factory=list)
    media_url: Optional[str] = None
    media_type: Optional[str] = None  # "video", "animation", "photo", or None
    thumbnail_url: Optional[str] = None
    duration_seconds: Optional[int] = None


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

    def to_prompt_context(
        self,
        max_items_per_category: int = 3,
        max_total_candidates: int = 14,
        *,
        seen_urls: Optional[set[str]] = None,
        seen_topics: Optional[set[str]] = None,
    ) -> str:
        """Build a lean ground-truth candidate list (deduped against history and merged across sources)."""
        ranked = select_top_news_items(
            self,
            limit=max_total_candidates,
            seen_urls=seen_urls,
            seen_topics=seen_topics,
        )
        lines = [
            f"Yiğilgan sana: {self.fetched_at.strftime('%Y-%m-%d %H:%M')} (+05)",
            f"Oraliq: oxirgi {self.days} kun | Faol manbalar: {self.ok_sources}/{self.total_sources} | Jami topilgan: {self.total_items}",
            "Körsatma: quyidagi nomzodlardan FAQAT eng muhim 4–5 ta sara yangilikni tanla; marketing, şov-şuv va avvalgi dayjestdagilarni taşlab ket.",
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
            src_label = item.source_name
            if item.also_sources:
                src_label = f"{src_label} + {' + '.join(item.also_sources)}"
            summary_part = f" — {item.summary}" if item.summary else ""
            cat_label = cat_titles.get(item.category, item.category)
            lines.append(
                f"- [{cat_label} | {src_label} | {date_str}] {item.title}{summary_part} ({item.url})"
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
        name="Latent Space / AINews (Newsletter & Podcast)",
        url="https://www.latent.space/feed",
        kind="rss",
        fallback_url="https://latent.space/feed",
    ),
    # Verified RSS/Atom/Trending feeds covering the 6 required primary resources
    SourceConfig(
        key="simon_willison",
        category="dev_tools",
        name="Simon Willison's Weblog",
        url="https://simonwillison.net/atom/everything/",
        kind="rss",
        fallback_url="https://simonwillison.net/",
    ),
    SourceConfig(
        key="import_ai",
        category="models",
        name="Import AI — Jack Clark",
        url="https://importai.substack.com/feed",
        kind="rss",
        fallback_url="https://importai.substack.com/",
    ),
    SourceConfig(
        key="tldr_ai_feed",
        category="agents",
        name="TLDR AI (GitHub RSS)",
        url="https://raw.githubusercontent.com/alan-turing-institute/ai-rss-feeds/refs/heads/main/feeds/tldr-ai.xml",
        kind="rss",
        fallback_url="https://github.com/alan-turing-institute/ai-rss-feeds",
    ),
    SourceConfig(
        key="github_trending",
        category="open_weight",
        name="GitHub Trending",
        url="https://github.com/trending?since=weekly",
        kind="github_trending",
        fallback_url="https://github.com/trending/python?since=weekly",
    ),
)

# Real internet RSS feeds with media/image/video support (no AI-generated media or invented links)
MEDIA_NEWS_SOURCES: Tuple[SourceConfig, ...] = (
    SourceConfig(
        key="openai_news",
        category="models",
        name="OpenAI News",
        url="https://openai.com/news/rss.xml",
        kind="rss",
    ),
    SourceConfig(
        key="huggingface_blog",
        category="open_weight",
        name="Hugging Face Blog",
        url="https://huggingface.co/blog/feed.xml",
        kind="rss",
    ),
    SourceConfig(
        key="nvidia_blog",
        category="inference",
        name="NVIDIA Blog",
        url="https://blogs.nvidia.com/feed/",
        kind="rss",
    ),
    SourceConfig(
        key="techcrunch_ai",
        category="models",
        name="TechCrunch AI",
        url="https://techcrunch.com/category/artificial-intelligence/feed/",
        kind="rss",
    ),
    SourceConfig(
        key="the_verge_ai",
        category="models",
        name="The Verge AI",
        url="https://www.theverge.com/rss/ai-artificial-intelligence/index.xml",
        kind="rss",
        fallback_url="https://www.theverge.com/rss/artificial-intelligence/index.xml",
    ),
    SourceConfig(
        key="ars_technica_ai",
        category="dev_tools",
        name="Ars Technica AI",
        url="https://arstechnica.com/ai/feed/",
        kind="rss",
    ),
    SourceConfig(
        key="techcrunch_videos",
        category="dev_tools",
        name="TechCrunch Videos",
        url="https://techcrunch.com/video/feed/",
        kind="rss",
    ),
    SourceConfig(
        key="youtube_ai_engineer",
        category="agents",
        name="AI Engineer (YouTube)",
        url="https://www.youtube.com/feeds/videos.xml?channel_id=UCLKPca3kwwd-B59HNr-_lvA",
        kind="rss",
    ),
    SourceConfig(
        key="youtube_two_minute_papers",
        category="models",
        name="Two Minute Papers (YouTube)",
        url="https://www.youtube.com/feeds/videos.xml?channel_id=UCbfYPyITQ-7l4upoX8nvctg",
        kind="rss",
    ),
    # Global AI feeds (unfiltered)
    SourceConfig(
        key="deepmind_blog",
        category="models",
        name="Google DeepMind Blog",
        url="https://deepmind.google/blog/rss.xml",
        kind="rss",
    ),
    SourceConfig(
        key="google_ai_blog",
        category="models",
        name="Google AI Blog",
        url="https://blog.google/innovation-and-ai/technology/ai/rss/",
        kind="rss",
    ),
    SourceConfig(
        key="aws_ml_blog",
        category="inference",
        name="AWS Machine Learning Blog",
        url="https://aws.amazon.com/blogs/machine-learning/feed/",
        kind="rss",
    ),
    SourceConfig(
        key="arxiv_cs_ai",
        category="models",
        name="arXiv cs.AI",
        url="https://rss.arxiv.org/rss/cs.AI",
        kind="rss",
    ),
    # Global IT & software engineering feeds (unfiltered)
    SourceConfig(
        key="github_blog",
        category="dev_tools",
        name="The GitHub Blog",
        url="https://github.blog/feed/",
        kind="rss",
    ),
    SourceConfig(
        key="cloudflare_blog",
        category="inference",
        name="The Cloudflare Blog",
        url="https://blog.cloudflare.com/rss/",
        kind="rss",
    ),
    SourceConfig(
        key="stackoverflow_blog",
        category="dev_tools",
        name="Stack Overflow Blog",
        url="https://stackoverflow.blog/feed/",
        kind="rss",
    ),
    SourceConfig(
        key="meta_engineering",
        category="inference",
        name="Engineering at Meta",
        url="https://engineering.fb.com/feed/",
        kind="rss",
    ),
    # Uzbekistan general news & IT RSS feeds (strictly AI+IT keyword filtered)
    SourceConfig(
        key="kun_uz",
        category="models",
        name="Kun.uz",
        url="https://kun.uz/news/rss",
        kind="rss",
        keywords_filter=UZ_AI_KEYWORDS,
    ),
    SourceConfig(
        key="uza_uz",
        category="models",
        name="O'zA",
        url="https://uza.uz/uz/rss",
        kind="rss",
        fallback_url="https://uza.uz/rss",
        keywords_filter=UZ_AI_KEYWORDS,
    ),
    SourceConfig(
        key="gazeta_uz",
        category="models",
        name="Gazeta.uz",
        url="https://www.gazeta.uz/ru/rss/",
        kind="rss",
        fallback_url="https://www.gazeta.uz/oz/rss/",
        keywords_filter=UZ_AI_KEYWORDS,
    ),
    SourceConfig(
        key="spot_uz",
        category="dev_tools",
        name="Spot.uz",
        url="https://www.spot.uz/ru/rss/",
        kind="rss",
        keywords_filter=UZ_AI_KEYWORDS,
    ),
)

NEWS_SOURCES = NEWS_SOURCES + MEDIA_NEWS_SOURCES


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


def _is_http_url(url: Optional[str]) -> bool:
    if not url:
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def is_youtube_url(url: Optional[str]) -> bool:
    """Return True if URL points to YouTube or youtu.be."""
    if not url:
        return False
    host = (urlparse(url.strip()).netloc or "").lower()
    return any(dom in host for dom in ("youtube.com", "youtu.be", "youtube-nocookie.com"))


def is_direct_mp4_url(url: Optional[str], mime_type: str = "") -> bool:
    """Return True if URL or MIME type identifies a direct MP4 video stream."""
    if not _is_http_url(url) or is_youtube_url(url):
        return False
    path = urlparse(url.strip()).path.lower()
    if path.endswith(".mp4"):
        return True
    return "video/mp4" in (mime_type or "").lower() and not any(
        path.endswith(ext) for ext in (".html", ".htm", ".php", ".m3u8", ".mpd")
    )


def is_direct_gif_url(url: Optional[str], mime_type: str = "") -> bool:
    """Return True if URL or MIME type identifies a direct GIF animation."""
    if not _is_http_url(url):
        return False
    path = urlparse(url.strip()).path.lower()
    if path.endswith(".gif"):
        return True
    return (mime_type or "").lower().split(";", 1)[0].strip() == "image/gif"


def _parse_duration_seconds(value: Any) -> Optional[int]:
    """Parse duration expressed as seconds, MM:SS, HH:MM:SS, or ISO-8601 PTxHxMxS."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", raw):
        return max(0, int(float(raw)))
    if re.fullmatch(r"\d+:\d{1,2}(?::\d{1,2})?", raw):
        parts = [int(p) for p in raw.split(":")]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    iso_match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", raw, re.IGNORECASE)
    if iso_match and any(iso_match.groups()):
        hrs = int(iso_match.group(1) or 0)
        mins = int(iso_match.group(2) or 0)
        secs = int(iso_match.group(3) or 0)
        return hrs * 3600 + mins * 60 + secs
    return None


def _classify_media_url(url: Optional[str], mime_type: str = "", medium: str = "") -> Optional[str]:
    """Classify a verified http(s) URL as 'video', 'animation', 'photo', or None."""
    if not _is_http_url(url) or is_youtube_url(url):
        return None
    if is_direct_gif_url(url, mime_type):
        return "animation"
    if is_direct_mp4_url(url, mime_type):
        return "video"
    path = urlparse(url.strip()).path.lower()
    mime_low = (mime_type or "").lower()
    med_low = (medium or "").lower()
    if mime_low.startswith("image/") or med_low == "image" or path.endswith(
        (".jpg", ".jpeg", ".png", ".webp", ".avif")
    ):
        return "photo"
    return None


def _finalize_media_fields(
    *,
    article_url: str,
    media_url: Optional[str],
    media_type: Optional[str],
    thumbnail_url: Optional[str],
    duration_seconds: Optional[int],
    max_video_seconds: int = MAX_VIDEO_DURATION_SECONDS,
) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[int]]:
    """Apply strict YouTube and >180s video duration fallback rules."""
    thumb = thumbnail_url.strip() if _is_http_url(thumbnail_url) else None
    m_url = media_url.strip() if _is_http_url(media_url) else None
    m_type = media_type if m_url else None

    if is_youtube_url(article_url) or is_youtube_url(m_url):
        return (thumb, "photo" if thumb else None, thumb, duration_seconds)

    if m_type == "video":
        if duration_seconds is not None and duration_seconds > max_video_seconds:
            return (thumb, "photo" if thumb else None, thumb, duration_seconds)
        if not is_direct_mp4_url(m_url):
            return (thumb, "photo" if thumb else None, thumb, duration_seconds)
        return (m_url, "video", thumb, duration_seconds)

    if m_type == "animation" and is_direct_gif_url(m_url):
        return (m_url, "animation", thumb, duration_seconds)

    if m_type == "photo" and m_url:
        return (m_url, "photo", thumb or m_url, duration_seconds)

    if thumb:
        return (thumb, "photo", thumb, duration_seconds)

    return (None, None, None, duration_seconds)


def _extract_rss_entry_media(elem: ET.Element, article_url: str) -> Dict[str, Any]:
    """Step 1: extract real media URLs and duration from RSS/Atom tags (<enclosure>, <media:*>, <itunes:duration>)."""
    video_url: Optional[str] = None
    anim_url: Optional[str] = None
    photo_url: Optional[str] = None
    thumb_url: Optional[str] = None
    duration_seconds: Optional[int] = None
    description_hint = ""

    def _visit(node: ET.Element) -> None:
        nonlocal video_url, anim_url, photo_url, thumb_url, duration_seconds, description_hint
        for child in node:
            full_tag = child.tag.lower()
            ctag = _local_tag(child.tag)
            attrs = {k.lower(): v.strip() for k, v in child.attrib.items() if isinstance(v, str)}

            if ctag == "group":
                _visit(child)
                continue

            if ctag == "duration":
                parsed_dur = _parse_duration_seconds(child.text)
                if parsed_dur is not None and duration_seconds is None:
                    duration_seconds = parsed_dur
                continue

            if ctag == "description" and ("media" in full_tag or "mrss" in full_tag) and not description_hint:
                description_hint = _strip_html("".join(child.itertext()), max_len=170)
                continue

            if ctag == "thumbnail":
                t_url = attrs.get("url", "")
                if _is_http_url(t_url) and not thumb_url:
                    thumb_url = t_url
                continue

            if ctag == "enclosure":
                e_url = attrs.get("url", "")
                e_type = attrs.get("type", "")
                e_dur = _parse_duration_seconds(attrs.get("duration"))
                if e_dur is not None and duration_seconds is None:
                    duration_seconds = e_dur
                kind = _classify_media_url(e_url, e_type)
                if kind == "video" and not video_url:
                    video_url = e_url
                elif kind == "animation" and not anim_url:
                    anim_url = e_url
                elif kind == "photo" and not photo_url:
                    photo_url = e_url
                continue

            if ctag == "content" and attrs.get("url"):
                mc_url = attrs.get("url", "")
                mc_type = attrs.get("type", "")
                mc_med = attrs.get("medium", "")
                mc_dur = _parse_duration_seconds(attrs.get("duration"))
                if mc_dur is not None and duration_seconds is None:
                    duration_seconds = mc_dur
                kind = _classify_media_url(mc_url, mc_type, mc_med)
                if kind == "video" and not video_url:
                    video_url = mc_url
                elif kind == "animation" and not anim_url:
                    anim_url = mc_url
                elif kind == "photo" and not photo_url:
                    photo_url = mc_url
                continue

            if ctag == "link" and attrs.get("rel", "").lower() == "enclosure" and attrs.get("href"):
                l_url = attrs.get("href", "")
                l_type = attrs.get("type", "")
                kind = _classify_media_url(l_url, l_type)
                if kind == "video" and not video_url:
                    video_url = l_url
                elif kind == "animation" and not anim_url:
                    anim_url = l_url
                elif kind == "photo" and not photo_url:
                    photo_url = l_url

    _visit(elem)

    if video_url:
        cand_url, cand_type = video_url, "video"
    elif anim_url:
        cand_url, cand_type = anim_url, "animation"
    elif photo_url:
        cand_url, cand_type = photo_url, "photo"
    elif thumb_url:
        cand_url, cand_type = thumb_url, "photo"
    else:
        cand_url, cand_type = None, None

    final_url, final_type, final_thumb, final_dur = _finalize_media_fields(
        article_url=article_url,
        media_url=cand_url,
        media_type=cand_type,
        thumbnail_url=thumb_url or photo_url,
        duration_seconds=duration_seconds,
    )
    return {
        "media_url": final_url,
        "media_type": final_type,
        "thumbnail_url": final_thumb,
        "duration_seconds": final_dur,
        "description_hint": description_hint,
    }


def _parse_meta_tags(html_text: str) -> Dict[str, List[str]]:
    """Parse <meta> tags regardless of attribute ordering."""
    meta_map: Dict[str, List[str]] = {}
    for tag_match in re.finditer(r"<meta\b[^>]*>", html_text or "", re.IGNORECASE):
        tag_str = tag_match.group(0)
        key_match = re.search(
            r'\b(?:property|name)\s*=\s*(?:"([^"]+)"|\'([^\']+)\'|([^\s>]+))',
            tag_str,
            re.IGNORECASE,
        )
        val_match = re.search(
            r'\bcontent\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s>]+))',
            tag_str,
            re.IGNORECASE,
        )
        if not key_match or not val_match:
            continue
        key = next(g for g in key_match.groups() if g is not None).strip().lower()
        val = next(g for g in val_match.groups() if g is not None).strip()
        if key and val:
            meta_map.setdefault(key, []).append(html.unescape(val))
    return meta_map


def extract_media_from_html(
    html_text: str,
    page_url: str,
    *,
    max_video_seconds: int = MAX_VIDEO_DURATION_SECONDS,
) -> Dict[str, Any]:
    """Step 2: extract real video (og:video, <video><source>) or image (og:image, twitter:image) from HTML."""
    if not html_text:
        return {"media_url": None, "media_type": None, "thumbnail_url": None, "duration_seconds": None}

    meta_map = _parse_meta_tags(html_text)

    def _resolve(raw_val: str) -> Optional[str]:
        abs_url = urljoin(page_url, html.unescape(raw_val.strip()))
        return abs_url if _is_http_url(abs_url) else None

    duration_seconds: Optional[int] = None
    for dkey in ("og:video:duration", "video:duration"):
        if dkey in meta_map:
            parsed = _parse_duration_seconds(meta_map[dkey][0])
            if parsed is not None:
                duration_seconds = parsed
                break
    if duration_seconds is None:
        ld_dur = re.search(r'"duration"\s*:\s*"(PT[^"]+)"', html_text, re.IGNORECASE)
        if ld_dur:
            duration_seconds = _parse_duration_seconds(ld_dur.group(1))

    thumb_url: Optional[str] = None
    for ikey in ("og:image:secure_url", "og:image:url", "og:image", "twitter:image:src", "twitter:image"):
        for raw_img in meta_map.get(ikey, []):
            resolved = _resolve(raw_img)
            if resolved:
                thumb_url = resolved
                break
        if thumb_url:
            break

    video_candidates: List[Tuple[str, str]] = []
    for vkey in ("og:video:secure_url", "og:video:url", "og:video"):
        for raw_vid in meta_map.get(vkey, []):
            resolved = _resolve(raw_vid)
            if resolved:
                video_candidates.append((resolved, ""))

    for video_block in re.findall(r"<video\b[^>]*>.*?</video>", html_text, re.DOTALL | re.IGNORECASE):
        v_src = re.search(r'<video\b[^>]*\bsrc\s*=\s*["\']([^"\']+)["\']', video_block, re.IGNORECASE)
        if v_src:
            resolved = _resolve(v_src.group(1))
            if resolved:
                video_candidates.append((resolved, ""))
        for src_tag in re.findall(r"<source\b[^>]*>", video_block, re.IGNORECASE):
            s_url_m = re.search(r'\bsrc\s*=\s*["\']([^"\']+)["\']', src_tag, re.IGNORECASE)
            if not s_url_m:
                continue
            s_type_m = re.search(r'\btype\s*=\s*["\']([^"\']+)["\']', src_tag, re.IGNORECASE)
            resolved = _resolve(s_url_m.group(1))
            if resolved:
                video_candidates.append((resolved, s_type_m.group(1) if s_type_m else ""))

    cand_url: Optional[str] = None
    cand_type: Optional[str] = None
    for v_url, v_mime in video_candidates:
        kind = _classify_media_url(v_url, v_mime)
        if kind == "video":
            cand_url, cand_type = v_url, "video"
            break
        if kind == "animation" and not cand_url:
            cand_url, cand_type = v_url, "animation"

    if not cand_url and thumb_url:
        cand_url, cand_type = thumb_url, "photo"

    final_url, final_type, final_thumb, final_dur = _finalize_media_fields(
        article_url=page_url,
        media_url=cand_url,
        media_type=cand_type,
        thumbnail_url=thumb_url,
        duration_seconds=duration_seconds,
        max_video_seconds=max_video_seconds,
    )
    return {
        "media_url": final_url,
        "media_type": final_type,
        "thumbnail_url": final_thumb,
        "duration_seconds": final_dur,
    }


def _normalize_apostrophes(text: str) -> str:
    return re.sub(r"[‘ʻ’ʼ`]", "'", text or "")


def matches_keywords(text: str, keywords: Tuple[str, ...]) -> bool:
    """Return True if text matches any AI keyword with safe word boundaries (avoiding e.g. 'России' or 'said')."""
    if not keywords:
        return True
    haystack = _normalize_apostrophes(text).lower()
    if not haystack.strip():
        return False

    for kw in keywords:
        norm_kw = _normalize_apostrophes(kw).strip().lower()
        if not norm_kw:
            continue
        escaped = re.escape(norm_kw)
        if len(norm_kw) <= 3 or " " in norm_kw:
            # Exact word/phrase boundaries so 'ai' skips 'main'/'said' and 'ии' skips 'России'
            if norm_kw == "llm":
                pattern = r"(?<!\w)llms?(?!\w)"
            else:
                pattern = rf"(?<!\w){escaped}(?!\w)"
        else:
            # Allow Uzbek/Russian suffixes (e.g. ChatGPTga, neyrotarmoqlar, agentlar)
            pattern = rf"(?<!\w){escaped}"
        if re.search(pattern, haystack, flags=re.IGNORECASE):
            return True
    return False


def _parse_rss_or_atom(
    xml_text: str,
    source: SourceConfig,
    cutoff_dt: datetime,
    max_items: int = 4,
) -> List[NewsItem]:
    """Parse RSS 2.0 or Atom XML, resolve <guid isPermaLink="true">, extract media, and sort newest-first."""
    if not xml_text or "<" not in xml_text:
        return []
    root = ET.fromstring(xml_text.strip())
    entries: List[NewsItem] = []

    for elem in root.iter():
        tag = _local_tag(elem.tag)
        if tag not in ("item", "entry"):
            continue

        title = ""
        link = ""
        guid_permalink = ""
        summary = ""
        pub_raw: Optional[str] = None

        for child in elem:
            ctag = _local_tag(child.tag)
            attrs = {k.lower(): v.strip() for k, v in child.attrib.items() if isinstance(v, str)}
            if ctag == "title" and child.text:
                title = _strip_html(child.text, max_len=140)
            elif ctag == "link":
                rel = attrs.get("rel", "").lower()
                if rel == "enclosure":
                    continue
                href = attrs.get("href")
                if href and not link:
                    link = href
                elif child.text and child.text.strip() and not link:
                    link = child.text.strip()
            elif ctag == "guid":
                if attrs.get("ispermalink", "").lower() == "true" and child.text:
                    cand_guid = child.text.strip()
                    if _is_http_url(cand_guid) and not guid_permalink:
                        guid_permalink = cand_guid
            elif ctag in ("description", "summary", "content") and not summary and not attrs.get("url"):
                summary = _strip_html("".join(child.itertext()), max_len=170)
            elif ctag in ("pubdate", "published", "updated", "date") and not pub_raw:
                pub_raw = (child.text or "").strip()

        if not title:
            continue
        pub_dt = _parse_date(pub_raw)
        if pub_dt is not None and pub_dt < cutoff_dt:
            continue

        resolved_url = link or guid_permalink or source.url
        if source.keywords_filter and not matches_keywords(f"{title} {summary}", source.keywords_filter):
            continue

        media_info = _extract_rss_entry_media(elem, resolved_url)
        if not summary and media_info["description_hint"]:
            summary = media_info["description_hint"]

        entries.append(
            NewsItem(
                category=source.category,
                source_name=source.name,
                title=title,
                url=resolved_url,
                summary=summary,
                published_at=pub_dt,
                is_snapshot=False,
                media_url=media_info["media_url"],
                media_type=media_info["media_type"],
                thumbnail_url=media_info["thumbnail_url"],
                duration_seconds=media_info["duration_seconds"],
            )
        )

    entries.sort(
        key=lambda item: (
            item.published_at is not None,
            item.published_at.timestamp() if item.published_at is not None else 0.0,
        ),
        reverse=True,
    )
    return entries[:max_items]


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


def _parse_github_trending_html(
    html_text: str,
    source: SourceConfig,
    max_items: int = 5,
) -> List[NewsItem]:
    """Parse GitHub Trending HTML (<article class=\"Box-row\">) into grounded NewsItem entries."""
    items: List[NewsItem] = []
    for block in re.findall(r'<article[^>]*class=["\'][^"\']*Box-row[^"\']*["\'][^>]*>(.*?)</article>', html_text, re.DOTALL | re.IGNORECASE):
        repo_match = re.search(r'<h2[^>]*>.*?<a[^>]+href=["\']/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)["\']', block, re.DOTALL | re.IGNORECASE)
        if not repo_match:
            continue
        repo_name = repo_match.group(1).strip()
        desc_match = re.search(r"<p[^>]*>(.*?)</p>", block, re.DOTALL | re.IGNORECASE)
        desc = _strip_html(desc_match.group(1), max_len=150) if desc_match else ""
        lang_match = re.search(r'itemprop=["\']programmingLanguage["\'][^>]*>([^<]+)<', block, re.IGNORECASE)
        parts = []
        if lang_match:
            parts.append(lang_match.group(1).strip())
        if desc:
            parts.append(desc)
        items.append(
            NewsItem(
                category=source.category,
                source_name=source.name,
                title=repo_name,
                url=f"https://github.com/{repo_name}",
                summary=" — ".join(parts),
                published_at=None,
                is_snapshot=False,
            )
        )
        if len(items) >= max_items:
            break
    if not items:
        return _parse_html_snapshot(html_text, source, max_items=max_items)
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
    if source.kind == "github_trending":
        return _parse_github_trending_html(raw_text, source)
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


async def enrich_item_media(
    item: NewsItem,
    *,
    url_fetcher: Optional[UrlFetcher] = None,
    timeout_seconds: float = MEDIA_PAGE_TIMEOUT_SECONDS,
) -> NewsItem:
    """Step 2: when RSS lacks a usable media URL, HTTP GET the article page (5s timeout) for og/video/image meta."""
    if item.media_url:
        return item
    if not _is_http_url(item.url):
        return item

    try:
        if url_fetcher is not None:
            status, body, _ = await url_fetcher(item.url, timeout_seconds)
        else:
            headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"}
            async with aiohttp.ClientSession(headers=headers) as session:
                status, body, _ = await _aiohttp_get(session, item.url, timeout_seconds)
        if not (200 <= status < 300 and body):
            return item
    except Exception as exc:
        logger.warning(f"Media page fetch failed for {item.url}: {type(exc).__name__}: {exc}")
        return item

    page_media = extract_media_from_html(body, item.url)
    merged_dur = item.duration_seconds if item.duration_seconds is not None else page_media["duration_seconds"]
    merged_thumb = item.thumbnail_url or page_media["thumbnail_url"]
    # Respect an RSS >180s video limit: only take page thumbnail, never override with og:video
    rss_was_overlong = (
        item.duration_seconds is not None and item.duration_seconds > MAX_VIDEO_DURATION_SECONDS
    )
    cand_url = merged_thumb if rss_was_overlong else page_media["media_url"]
    cand_type = ("photo" if merged_thumb else None) if rss_was_overlong else page_media["media_type"]

    final_url, final_type, final_thumb, final_dur = _finalize_media_fields(
        article_url=item.url,
        media_url=cand_url,
        media_type=cand_type,
        thumbnail_url=merged_thumb,
        duration_seconds=merged_dur,
    )
    item.media_url = final_url
    item.media_type = final_type
    item.thumbnail_url = final_thumb
    item.duration_seconds = final_dur
    return item


def _order_with_source_rotation(
    candidates: List[NewsItem],
    last_source_name: Optional[str] = None,
) -> List[NewsItem]:
    """Reorder newest-first candidates so consecutive picks rotate away from last_source_name."""
    if not candidates:
        return []
    remaining = list(candidates)
    ordered: List[NewsItem] = []
    prev_src = (last_source_name or "").strip().lower()

    while remaining:
        pick_idx = 0
        if prev_src:
            for idx, item in enumerate(remaining):
                if item.source_name.strip().lower() != prev_src:
                    pick_idx = idx
                    break
        chosen = remaining.pop(pick_idx)
        ordered.append(chosen)
        prev_src = chosen.source_name.strip().lower()

    return ordered


async def fetch_media_news_items(
    *,
    days: int = 7,
    limit: int = 5,
    feed_timeout_seconds: float = 10.0,
    page_timeout_seconds: float = MEDIA_PAGE_TIMEOUT_SECONDS,
    sources: Tuple[SourceConfig, ...] = MEDIA_NEWS_SOURCES,
    url_fetcher: Optional[UrlFetcher] = None,
    now_dt: Optional[datetime] = None,
    enrich_media: bool = True,
    exclude_urls: Optional[set[str]] = None,
    last_source_name: Optional[str] = None,
) -> List[NewsItem]:
    """Fetch real AI news items sorted newest-first, skipping exclude_urls and rotating source_name."""
    report = await fetch_weekly_ai_news(
        days=days,
        timeout_seconds=feed_timeout_seconds,
        sources=sources,
        url_fetcher=url_fetcher,
        now_dt=now_dt,
    )
    raw_items = [item for cat in report.categories for item in cat.items]
    excluded_norm = {_normalize_url(u) for u in (exclude_urls or set()) if u}
    candidates: List[NewsItem] = []
    seen_urls: set[str] = set()
    for item in sorted(
        raw_items,
        key=lambda x: (
            x.published_at is not None,
            x.published_at.timestamp() if x.published_at is not None else 0.0,
        ),
        reverse=True,
    ):
        norm = _normalize_url(item.url)
        if norm and (norm in seen_urls or norm in excluded_norm):
            continue
        if norm:
            seen_urls.add(norm)
        candidates.append(item)

    rotated = _order_with_source_rotation(candidates, last_source_name=last_source_name)
    deduped = rotated[: max(0, limit)]

    if enrich_media and deduped:
        if url_fetcher is not None:
            await asyncio.gather(
                *(enrich_item_media(it, url_fetcher=url_fetcher, timeout_seconds=page_timeout_seconds) for it in deduped)
            )
        else:
            headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"}
            async with aiohttp.ClientSession(headers=headers) as session:
                async def _page_get(u: str, t: float) -> Tuple[int, str, str]:
                    return await _aiohttp_get(session, u, t)

                await asyncio.gather(
                    *(enrich_item_media(it, url_fetcher=_page_get, timeout_seconds=page_timeout_seconds) for it in deduped)
                )

    return deduped


_UZ_TEXT_MARKERS_RE = re.compile(
    r"(?:\b(?:va|bilan|uchun|uçun|haqida|bo['‘ʻ’ʼ]yicha|böyiça|qildi|qilindi|yangi|"
    r"tizimi|modeli|ishga|işga|tushdi|tuşdi|boshlandi|boşlandi|orqali|sifatida|"
    r"tomonidan|özbek|ozbek|sun['‘ʻ’ʼ]iy|intellekt)\b|"
    r"[öğşçÖĞŞÇўқғҳЎҚҒҲ]|(?:o|g)['‘ʻ’ʼ])",
    re.IGNORECASE,
)


def _is_uzbek_text(text: str) -> bool:
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    if detect_language(cleaned) == "ru":
        # Check for Uzbek Cyrillic letters specifically (ў қ ғ ҳ) vs pure Russian
        return bool(re.search(r"[ўқғҳЎҚҒҲ]", cleaned))
    if re.search(r"[öğşçÖĞŞÇўқғҳЎҚҒҲ]", cleaned):
        return True
    hits = _UZ_TEXT_MARKERS_RE.findall(cleaned)
    return len(hits) >= 2


def _parse_translation_response(
    raw: str,
    fallback_title: str,
    fallback_summary: str,
) -> Tuple[str, str]:
    text = (raw or "").strip()
    if not text:
        return fallback_title, fallback_summary
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.DOTALL).strip()

    parsed_dict: Optional[Dict[str, Any]] = None
    try:
        candidate = json.loads(text)
        if isinstance(candidate, dict):
            parsed_dict = candidate
    except Exception:
        json_match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if json_match:
            try:
                candidate = json.loads(json_match.group(0))
                if isinstance(candidate, dict):
                    parsed_dict = candidate
            except Exception:
                parsed_dict = None

    if parsed_dict is not None:
        t = re.sub(r"<[^>]+>", "", str(parsed_dict.get("title") or "")).strip() or fallback_title
        s = re.sub(r"<[^>]+>", "", str(parsed_dict.get("summary") or "")).strip()
        if not fallback_summary and s == "(yöq)":
            s = ""
        return t, s or fallback_summary

    lines = [re.sub(r"<[^>]+>", "", ln).strip() for ln in text.splitlines() if ln.strip()]
    if lines:
        t = re.sub(r"^(?:title|sarlavha)\s*:\s*", "", lines[0], flags=re.IGNORECASE).strip() or fallback_title
        rest = " ".join(re.sub(r"^(?:summary|xulosa)\s*:\s*", "", ln, flags=re.IGNORECASE).strip() for ln in lines[1:]).strip()
        return t, rest or fallback_summary

    return fallback_title, fallback_summary


async def translate_news_item_uz(
    item: NewsItem,
    generator: Any = None,
) -> Tuple[str, str]:
    """Translate non-Uzbek news title & summary via Gemini strictly from real RSS text, or apply New Uzbek Latin."""
    raw_title = (item.title or "").strip()
    raw_summary = (item.summary or "").strip()
    combined = f"{raw_title} {raw_summary}".strip()

    if _is_uzbek_text(combined):
        return to_new_uzbek_alphabet(raw_title), to_new_uzbek_alphabet(raw_summary)

    if generator is None or not hasattr(generator, "generate"):
        return raw_title, raw_summary

    sys_prompt = (
        "Sen texnik muharrir va tarjimonsan. Faqat berilgan real yangilik sarlavhasi "
        "va qisqa xulosasini özbek tiliga qisqa, aniq va tüşunarli tarjima qil.\n"
        f"{STYLE_AND_ALPHABET_RULES}\n"
        "QATʼIY QOIDALAR:\n"
        "- FAQAT berilgan asl sarlavha va asl xulosadagi maʼlumotlarga tayan.\n"
        "- Heç qanday yangi fakt, raqam, benchmark, rasm yoki havola qöşma va öylab topma.\n"
        "- Javobni faqat oddiy JSON körinişida qaytar (`<code>`, `<pre>`, Markdown qöşma):\n"
        '{"title": "...", "summary": "..."}'
    )
    usr_prompt = (
        f"Manba: {item.source_name}\n"
        f"Asl sarlavha: {raw_title}\n"
        f"Asl xulosa: {raw_summary or '(yöq)'}"
    )
    try:
        raw_reply = await generator.generate(sys_prompt, usr_prompt)
        t_out, s_out = _parse_translation_response(raw_reply, raw_title, raw_summary)
        return to_new_uzbek_alphabet(t_out), to_new_uzbek_alphabet(s_out)
    except Exception as exc:
        logger.warning(f"News translation failed for '{raw_title[:60]}': {exc}")
        return raw_title, raw_summary


def format_real_news_post_html(
    item: NewsItem,
    *,
    translated_title: Optional[str] = None,
    translated_summary: Optional[str] = None,
) -> str:
    """Format a strictly grounded Telegram HTML post without <code> or <pre> wrappers."""
    if is_youtube_url(item.url):
        icon = "▶️"
    elif item.media_type == "video":
        icon = "🎬"
    elif item.media_type == "animation":
        icon = "🎞"
    else:
        icon = "📰"

    raw_title = (translated_title if translated_title is not None else item.title).strip()
    raw_summary = (translated_summary if translated_summary is not None else item.summary).strip()

    if translated_title is not None or _is_uzbek_text(raw_title):
        clean_title = to_new_uzbek_alphabet(raw_title)
    else:
        clean_title = raw_title

    if raw_summary and (translated_summary is not None or _is_uzbek_text(raw_summary)):
        clean_summary = to_new_uzbek_alphabet(raw_summary)
    else:
        clean_summary = raw_summary

    safe_title = html.escape(clean_title)
    safe_src = html.escape(item.source_name)
    safe_url = html.escape(item.url, quote=True)
    date_str = item.published_at.strftime("%Y-%m-%d") if item.published_at else "yangi"

    lines = [f"{icon} <b>{safe_title}</b>"]
    if clean_summary:
        lines.append(f"\n{html.escape(clean_summary)}")

    if is_youtube_url(item.url):
        lines.append(
            "\n" + to_new_uzbek_alphabet("Video YouTubeʼda joylangan: rasm va asl havola berildi.")
        )
    elif item.duration_seconds is not None and item.duration_seconds > MAX_VIDEO_DURATION_SECONDS:
        lines.append(
            "\n" + to_new_uzbek_alphabet(
                f"Video davomiyligi {item.duration_seconds} soniya (3 daqiqadan uzun): rasm va asl havola berildi."
            )
        )

    lines.append(f'\n🔗 {safe_src} ({date_str}) — <a href="{safe_url}">Manba</a>')
    lines.append("\n#ai_news #ai_engineering")
    return "\n".join(lines).strip()


async def prepare_real_news_post_html(item: NewsItem, generator: Any = None) -> str:
    """Translate non-Uzbek items via Gemini (strictly grounded) and format clean Telegram HTML."""
    t_uz, s_uz = await translate_news_item_uz(item, generator=generator)
    return format_real_news_post_html(item, translated_title=t_uz, translated_summary=s_uz)


_TITLE_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "by", "for", "from", "how", "in",
    "is", "it", "new", "of", "on", "or", "the", "this", "to", "with", "ai",
}
_MARKETING_RUMOR_RE = re.compile(
    r"\b(rumor|rumours?|unconfirmed|leaked?|sponsored|advertisement|webinar|register\s+now|"
    r"discount|promo\s+code|giveaway|limited\s+time\s+offer)\b",
    re.IGNORECASE,
)
_PRIORITY_KEYWORDS_RE = re.compile(
    r"\b(model|release|open[- ]weight|agent|agents|rag|mcp|tool\s+calling|function\s+calling|"
    r"inference|latency|cost|quantiz|vllm|coding|benchmark|weights|sdk|api)\b",
    re.IGNORECASE,
)


def _normalize_url(url: str) -> str:
    """Canonicalize URLs while preserving essential identifiers like YouTube ?v=."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    keep_params = []
    for k, v in parse_qsl(parsed.query, keep_blank_values=False):
        kl = k.lower()
        if kl.startswith("utm_") or kl in ("fbclid", "gclid", "si", "mc_cid", "mc_eid", "ref", "source"):
            continue
        keep_params.append((kl, v))
    return urlunparse((
        parsed.scheme.lower(),
        parsed.netloc.lower(),
        parsed.path.rstrip("/"),
        "",
        urlencode(sorted(keep_params)),
        "",
    ))


def _title_tokens(title: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9]+", (title or "").lower())
        if len(tok) > 2 and tok not in _TITLE_STOPWORDS
    }


def _titles_match(tokens_a: set[str], tokens_b: set[str]) -> bool:
    if not tokens_a or not tokens_b:
        return False
    inter = tokens_a & tokens_b
    if len(inter) < 2:
        return False
    union = tokens_a | tokens_b
    return (len(inter) / len(union)) >= 0.55


def _merge_and_filter_items(
    all_items: List[NewsItem],
    *,
    seen_urls: Optional[set[str]] = None,
    seen_topics: Optional[set[str]] = None,
) -> List[NewsItem]:
    """Filter marketing/rumors and previous digest duplicates, and merge same stories across sources."""
    norm_seen_urls = {_normalize_url(u) for u in (seen_urls or set()) if u}
    norm_seen_topics = {t.strip().lower() for t in (seen_topics or set()) if t}
    seen_topic_tokens = [_title_tokens(t) for t in norm_seen_topics if t]

    merged: List[NewsItem] = []
    merged_tokens: List[set[str]] = []
    merged_urls: List[str] = []

    for item in all_items:
        haystack = f"{item.title} {item.summary}"
        if _MARKETING_RUMOR_RE.search(haystack):
            continue

        norm_u = _normalize_url(item.url)
        norm_t = item.title.strip().lower()
        toks = _title_tokens(item.title)

        if norm_u and norm_u in norm_seen_urls:
            continue
        if norm_t and norm_t in norm_seen_topics:
            continue
        if toks and any(_titles_match(toks, prev_toks) for prev_toks in seen_topic_tokens):
            continue

        # Merge same news story appearing in multiple sources into a single entry
        dup_idx: Optional[int] = None
        for idx, existing in enumerate(merged):
            if norm_u and norm_u == merged_urls[idx]:
                dup_idx = idx
                break
            if toks and _titles_match(toks, merged_tokens[idx]):
                dup_idx = idx
                break

        if dup_idx is not None:
            target = merged[dup_idx]
            if item.source_name != target.source_name and item.source_name not in target.also_sources:
                target.also_sources.append(item.source_name)
            if len(item.summary) > len(target.summary):
                target.summary = item.summary
            if target.published_at is None and item.published_at is not None:
                target.published_at = item.published_at
                target.is_snapshot = False
            continue

        merged.append(
            NewsItem(
                category=item.category,
                source_name=item.source_name,
                title=item.title,
                url=item.url,
                summary=item.summary,
                published_at=item.published_at,
                is_snapshot=item.is_snapshot,
                also_sources=list(item.also_sources),
            )
        )
        merged_tokens.append(toks)
        merged_urls.append(norm_u)

    return merged


def select_top_news_items(
    report: WeeklyDigestReport,
    *,
    limit: int = 5,
    seen_urls: Optional[set[str]] = None,
    seen_topics: Optional[set[str]] = None,
) -> List[NewsItem]:
    """Select the top `limit` unique, non-marketing, high-priority items across all sources."""
    all_items: List[NewsItem] = [item for cat in report.categories for item in cat.items]
    if not all_items or limit <= 0:
        return []

    filtered = _merge_and_filter_items(
        all_items,
        seen_urls=seen_urls,
        seen_topics=seen_topics,
    )
    if not filtered:
        return []

    def _sort_key(item: NewsItem) -> Tuple[int, int, int, int, float]:
        is_dated = 1 if (not item.is_snapshot and item.published_at is not None) else 0
        not_snapshot = 1 if not item.is_snapshot else 0
        multi_source = 1 if item.also_sources else 0
        priority = 1 if _PRIORITY_KEYWORDS_RE.search(f"{item.title} {item.summary}") else 0
        has_summary = 1 if item.summary.strip() else 0
        ts = item.published_at.timestamp() if item.published_at is not None else 0.0
        return (is_dated, not_snapshot, multi_source + priority, has_summary, ts)

    ranked = sorted(filtered, key=_sort_key, reverse=True)
    selected: List[NewsItem] = []
    used_keys: set[str] = set()
    used_categories: set[str] = set()

    # Pass 1: maximize category diversity (1 strongest item per category first)
    for item in ranked:
        dedup_key = _normalize_url(item.url) or item.title.strip().lower()
        if dedup_key in used_keys or item.category in used_categories:
            continue
        selected.append(item)
        used_keys.add(dedup_key)
        used_categories.add(item.category)
        if len(selected) >= limit:
            return selected

    # Pass 2: fill remaining slots with next highest-ranked unique items
    for item in ranked:
        dedup_key = _normalize_url(item.url) or item.title.strip().lower()
        if dedup_key in used_keys:
            continue
        selected.append(item)
        used_keys.add(dedup_key)
        if len(selected) >= limit:
            break

    return selected


def build_digest_fallback_html(
    digest_number: int,
    report: WeeklyDigestReport,
    *,
    max_chars: int = DIGEST_RECOMMENDED_MAX_CHARS,
    max_items: int = 5,
    seen_urls: Optional[set[str]] = None,
    seen_topics: Optional[set[str]] = None,
) -> str:
    """Build a concise (target 1200-1800 chars, top 4-5 items, <=3800 hard cap), grounded New Uzbek Latin HTML digest."""
    top_items = select_top_news_items(
        report,
        limit=max_items,
        seen_urls=seen_urls,
        seen_topics=seen_topics,
    )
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
            f"📡 {report.total_sources} ta manbadan oxirgi {report.days} kunda tasdiqlangan yangi yozuv olinmadi "
            f"(faol: {report.ok_sources}/{report.total_sources})."
        )
        lines.append("— Uydirma xabar qöşilmadi; keyingi tekşiruvda faqat real yangiliklar tanlanadi.")
    else:
        for item in top_items:
            em = cat_emoji.get(item.category, "📌")
            safe_title = html.escape(item.title[:95])
            src_label = item.source_name
            if item.also_sources:
                src_label = f"{src_label} + {item.also_sources[0]}"
            safe_src = html.escape(src_label)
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
        "📌 Uşbu yangiliklardan qaysi birini öz loyihangizda sinab körmoqçisiz? 👇",
        "",
        DIGEST_HASHTAGS,
        "",
        SPECIAL_FOOTER_HTML,
    ])

    raw_html = "\n".join(lines)
    _, validated, _ = validate_weekly_digest_html(
        raw_html,
        digest_number=digest_number,
        max_chars=DIGEST_HARD_MAX_CHARS,
        recommended_max_chars=max_chars,
    )
    return enforce_telegram_length_limit(validated, max_chars=min(max_chars, DIGEST_HARD_MAX_CHARS))
