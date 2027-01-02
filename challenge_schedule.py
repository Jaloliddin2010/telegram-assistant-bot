"""Automated weekly & 30-day challenge scheduler for
JUMANAZAROV | AI ENGINEERING (@Jumanazarov_Coder).

Weekly schedule (Asia/Tashkent, UTC+5):
- Daily 10:00 : Top 1 curated AI news (last 24-48h) from the 5 selected RSS sources.
- Daily 20:00 : '30 kun: Noldan AI Engineer'gaça' (make_cover.py cover + <=1024 Markdown caption).
- Sat   12:00 : Interactive Poll OR 10,000+ star GitHub repo spotlight.
- Sun   15:00 : Compact Webmakon-style weekly #dayjest.
"""

from __future__ import annotations

import argparse
import asyncio
import email.utils
import json
import logging
import os
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Coroutine, Optional, Sequence
from urllib.parse import quote_plus

import aiohttp
from aiogram.types import FSInputFile
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from challenge_config import (
    CHALLENGE_DAYS,
    CURATED_RSS_SOURCES,
    DIGEST_HASHTAGS,
    REQUIRED_FOOTER,
    TIMEZONE_NAME,
    WEEKLY_SCHEDULE,
    ChallengeDay,
    CuratedRssSource,
)
from challenge_prompts import (
    build_challenge_day_prompt,
    build_daily_news_prompt,
    build_saturday_github_prompt,
    build_saturday_poll_prompt,
    build_sunday_digest_prompt,
    postprocess_telegram_markdown,
)
from make_cover import DEFAULT_OUTPUT_DIR, make_cover

logger = logging.getLogger("challenge_schedule")

TZ_TASHKENT = timezone(timedelta(hours=5))
STATE_FILE_DEFAULT = Path(__file__).resolve().parent / "data" / "challenge_state.json"

MIN_GITHUB_STARS = 10_000


@dataclass
class CuratedNewsEntry:
    source_name: str
    title: str
    url: str
    summary: str
    published_at: datetime
    default_tag: str = "#AIEngineering"


def _strip_html(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    return re.sub(r"\s+", " ", text).strip()


def _parse_datetime(raw: str) -> Optional[datetime]:
    val = (raw or "").strip()
    if not val:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(val)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        pass
    try:
        iso = val.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def parse_rss_or_atom(xml_text: str, source: CuratedRssSource) -> list[CuratedNewsEntry]:
    """Parse RSS 2.0 or Atom XML feed into `CuratedNewsEntry` items."""
    root = ET.fromstring(xml_text)
    entries: list[CuratedNewsEntry] = []
    now_utc = datetime.now(timezone.utc)

    # RSS <item>
    for item in root.findall(".//item"):
        title = _strip_html(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        if not link:
            guid = item.find("guid")
            if guid is not None and guid.attrib.get("isPermaLink", "").lower() == "true":
                link = (guid.text or "").strip()
        summary = _strip_html(item.findtext("description") or "")
        pub = _parse_datetime(item.findtext("pubDate") or "") or now_utc
        if title and link:
            entries.append(
                CuratedNewsEntry(
                    source_name=source.name,
                    title=title,
                    url=link,
                    summary=summary,
                    published_at=pub,
                    default_tag=source.default_tag,
                )
            )

    # Atom <entry>
    atom_ns = "{http://www.w3.org/2005/Atom}"
    for entry in root.findall(f".//{atom_ns}entry"):
        title = _strip_html(entry.findtext(f"{atom_ns}title") or "")
        link = ""
        for link_el in entry.findall(f"{atom_ns}link"):
            rel = link_el.attrib.get("rel", "alternate")
            href = (link_el.attrib.get("href") or "").strip()
            if href and rel in ("alternate", ""):
                link = href
                break
        summary = _strip_html(
            entry.findtext(f"{atom_ns}summary") or entry.findtext(f"{atom_ns}content") or ""
        )
        pub = (
            _parse_datetime(entry.findtext(f"{atom_ns}published") or "")
            or _parse_datetime(entry.findtext(f"{atom_ns}updated") or "")
            or now_utc
        )
        if title and link:
            entries.append(
                CuratedNewsEntry(
                    source_name=source.name,
                    title=title,
                    url=link,
                    summary=summary,
                    published_at=pub,
                    default_tag=source.default_tag,
                )
            )

    return entries


async def _default_http_get(url: str, timeout_s: float = 12.0) -> str:
    headers = {"User-Agent": "JumanazarovAIEngineeringBot/1.0"}
    async with aiohttp.ClientSession(headers=headers) as session:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=timeout_s)) as resp:
            resp.raise_for_status()
            return await resp.text()


async def fetch_curated_ai_news(
    *,
    hours: int = 48,
    http_get: Optional[Callable[[str], Coroutine[Any, Any, str]]] = None,
    sources: Sequence[CuratedRssSource] = CURATED_RSS_SOURCES,
    now: Optional[datetime] = None,
) -> list[CuratedNewsEntry]:
    """Fetch AI news from the 5 curated sources within the last `hours` (24-48h window)."""
    fetcher = http_get or _default_http_get
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(hours=hours)
    collected: list[CuratedNewsEntry] = []

    async def _fetch_source(src: CuratedRssSource) -> list[CuratedNewsEntry]:
        urls = [src.url] + ([src.fallback_url] if src.fallback_url else [])
        for candidate in urls:
            try:
                raw_xml = await fetcher(candidate)
                return parse_rss_or_atom(raw_xml, src)
            except Exception as exc:
                logger.warning("RSS manba o'qilmadi (%s -> %s): %s", src.name, candidate, exc)
        return []

    results = await asyncio.gather(*(_fetch_source(s) for s in sources))
    for group in results:
        for entry in group:
            if entry.published_at >= cutoff:
                collected.append(entry)

    collected.sort(key=lambda e: e.published_at, reverse=True)
    return collected


async def fetch_top_github_repo(
    *,
    min_stars: int = MIN_GITHUB_STARS,
    query: str = "ai agent llm python",
    http_get: Optional[Callable[[str], Coroutine[Any, Any, str]]] = None,
) -> Optional[dict[str, Any]]:
    """Fetch a popular AI Engineering GitHub repository with strictly >= 10,000 stars."""
    fetcher = http_get or _default_http_get
    q = quote_plus(f"{query} stars:>={min_stars}")
    url = f"https://api.github.com/search/repositories?q={q}&sort=stars&order=desc&per_page=10"
    try:
        raw = await fetcher(url)
        payload = json.loads(raw)
        for item in payload.get("items", []):
            stars = int(item.get("stargazers_count") or 0)
            if stars >= min_stars:
                return {
                    "full_name": item.get("full_name", ""),
                    "url": item.get("html_url", ""),
                    "stars": stars,
                    "description": item.get("description") or "",
                    "language": item.get("language") or "Python",
                }
    except Exception as exc:
        logger.warning("GitHub qidiruvda xatolik: %s", exc)
    return None


def build_challenge_day_fallback_markdown(day: ChallengeDay) -> str:
    """Deterministic <=1024 Telegram Markdown caption fallback for a challenge day."""
    terms = " ".join(f"`{t}`" for t in day.key_terms)
    badge = "🔥 **RELIZ KUNI**" if day.is_release_day else f"💻 **{day.phase}**"
    body = (
        f"🚀 **{day.day}-kun: {day.topic}**\n\n"
        f"{badge}\n"
        f"*{day.summary}*\n\n"
        f"**Asosiy terminlar:** {terms}\n\n"
        f"> 🎯 **Topşiriq:** {day.mini_task}"
    )
    return postprocess_telegram_markdown(body, is_caption=True, ensure_footer=True)


def build_morning_news_fallback_markdown(entry: CuratedNewsEntry) -> str:
    """Deterministic Telegram Markdown fallback for 10:00 curated RSS news."""
    body = (
        f"⚡️ **{entry.title}**\n\n"
        f"*{entry.summary[:240] or 'Sönggi muhim AI yangiligi.'}*\n\n"
        f"🔥 Muhim jihat: `{entry.source_name}` tarmoqda rasmiy tafsilotlarni eʼlon qildi. "
        f"[Batafsil: {entry.source_name}]({entry.url})\n\n"
        f"> 🎯 Amaliy xulosa: Yangi imkoniyatni öz loyihangizda qöllab körişdan oldin hujjatlarini tekşiring.\n\n"
        f"{entry.default_tag}"
    )
    return postprocess_telegram_markdown(body, is_caption=False, ensure_footer=True)


def build_sunday_digest_fallback_markdown(
    entries: Sequence[CuratedNewsEntry],
    *,
    week_num: int = 1,
) -> str:
    """Deterministic Webmakon-style compact weekly #dayjest Markdown post."""
    lines = [
        f"⚡️ **Haftalik AI Dayjest #{week_num:02d}**",
        "",
        "*Hafta davomidagi eng muhim AI yangiliklari bitta ixçam röyxatda:*",
        "",
    ]
    for item in entries[:5]:
        lines.append(f"— **{item.source_name}:** `{item.title}` — [Manba]({item.url})")
    lines.extend(
        [
            "",
            "> 🎯 Qaysi yangilik sizning iş oqimingizga eng katta taʼsir qiladi?",
            "",
            DIGEST_HASHTAGS,
        ]
    )
    return postprocess_telegram_markdown("\n".join(lines), is_caption=False, ensure_footer=True)


def build_github_spotlight_fallback_markdown(repo: dict[str, Any]) -> str:
    """Deterministic New Uzbek Latin Markdown fallback for 10,000+ star GitHub repo."""
    desc = str(repo.get("description") or "").strip()[:220] or "AI Engineering uçun oçiq kodli loyiha."
    lang = str(repo.get("language") or "Python")
    stars = int(repo.get("stars") or 0)
    full_name = str(repo.get("full_name") or "").strip()
    url = str(repo.get("url") or "").strip()
    body = (
        f"🔥 **GitHub Topilmasi: `{full_name}`**\n\n"
        f"*{desc}*\n\n"
        f"💻 Yulduzlar soni: **{stars:,}+** (`{lang}`). "
        f"[GitHub sahifasi]({url})\n\n"
        f"> 🎯 Amaliy maslahat: Kod tuzilmasini öqib öz agentingizga moslang."
    )
    return postprocess_telegram_markdown(body, is_caption=False, ensure_footer=True)


class ChallengeStateStore:
    """Minimal JSON persistence tracking published day number, seen URLs, and week progress."""

    def __init__(self, path: Path = STATE_FILE_DEFAULT):
        self.path = path

    def load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"next_day": 1, "week_num": 1, "seen_urls": [], "saturday_mode": "poll"}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {"next_day": 1, "week_num": 1, "seen_urls": [], "saturday_mode": "poll"}

    def save(self, state: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


class ChallengeChannelScheduler:
    """Coordinates 10:00 news, 20:00 30-day cover+post, Sat 12:00 poll/GitHub, and Sun 15:00 #dayjest."""

    def __init__(
        self,
        bot: Any = None,
        channel_id: str | int = "@Jumanazarov_Coder",
        *,
        channel_resolver: Optional[Callable[[], str | int]] = None,
        llm_generate: Optional[Callable[[str, str], Coroutine[Any, Any, str]]] = None,
        http_get: Optional[Callable[[str], Coroutine[Any, Any, str]]] = None,
        state_store: Optional[ChallengeStateStore] = None,
        output_dir: Path = DEFAULT_OUTPUT_DIR,
    ):
        self.bot = bot
        self.channel_id = channel_id
        self.channel_resolver = channel_resolver
        self.llm_generate = llm_generate
        self.http_get = http_get
        self.state_store = state_store or ChallengeStateStore()
        self.output_dir = output_dir
        self.scheduler = AsyncIOScheduler(timezone=TIMEZONE_NAME)
        self._started = False

    def _target_channel(self) -> str | int:
        if self.channel_resolver is not None:
            resolved = self.channel_resolver()
            if resolved:
                return resolved
        return self.channel_id

    @staticmethod
    def get_next_slot_kind(now: Optional[datetime] = None) -> str:
        """Return `'news'` if 10:00 slot is next chronologically, otherwise `'challenge'` (20:00)."""
        local_now = (now or datetime.now(TZ_TASHKENT)).astimezone(TZ_TASHKENT)
        if 10 <= local_now.hour < 20:
            return "challenge"
        return "news"

    def register_jobs(self) -> None:
        """Attach all cron triggers in Asia/Tashkent timezone."""
        dispatch_map = {
            "daily_curated_ai_news_1000": self.publish_morning_news,
            "daily_challenge_30_2000": self.publish_next_challenge_day,
            "saturday_poll_or_github_1200": self.publish_saturday_feature,
            "sunday_weekly_digest_1500": self.publish_sunday_digest,
        }
        for slot in WEEKLY_SCHEDULE:
            fn = dispatch_map[slot.job_id]
            self.scheduler.add_job(
                fn,
                trigger=CronTrigger(
                    day_of_week=slot.day_of_week,
                    hour=slot.hour,
                    minute=slot.minute,
                    second=0,
                    timezone=TIMEZONE_NAME,
                ),
                id=slot.job_id,
                replace_existing=True,
                misfire_grace_time=3600,
            )

    def start(self) -> None:
        if not self._started:
            self.register_jobs()
            self.scheduler.start()
            self._started = True

    def shutdown(self) -> None:
        if self._started:
            self.scheduler.shutdown(wait=False)
            self._started = False

    async def _generate_with_llm(self, sys_p: str, usr_p: str, fallback: str, *, is_caption: bool) -> str:
        if self.llm_generate is None:
            return fallback
        try:
            raw = await self.llm_generate(sys_p, usr_p)
            if raw and raw.strip():
                return postprocess_telegram_markdown(raw, is_caption=is_caption, ensure_footer=True)
        except Exception as exc:
            logger.warning("Gemini avto-post xatoligi (fallback ishlatildi): %s", exc)
        return fallback

    async def generate_challenge_post_package(self, day_num: int) -> tuple[Path, str]:
        """Generate cover image + <=1024 Markdown caption for challenge `day_num`."""
        day = CHALLENGE_DAYS[day_num]
        cover_path = make_cover(day.day, day.cover_topic, output_dir=self.output_dir)
        fallback = build_challenge_day_fallback_markdown(day)
        sys_p, usr_p = build_challenge_day_prompt(day)
        caption = await self._generate_with_llm(sys_p, usr_p, fallback, is_caption=True)
        return cover_path, caption

    async def preview_next_post(self, *, now: Optional[datetime] = None) -> dict[str, Any]:
        """Build a preview package for the next scheduled post without sending or advancing state."""
        state = self.state_store.load()
        slot_kind = self.get_next_slot_kind(now)

        if slot_kind == "news":
            seen = set(state.get("seen_urls", []))
            entries = await fetch_curated_ai_news(hours=48, http_get=self.http_get)
            fresh = [e for e in entries if e.url not in seen]
            if fresh:
                top = fresh[0]
                fallback = build_morning_news_fallback_markdown(top)
                sys_p, usr_p = build_daily_news_prompt(
                    {
                        "title": top.title,
                        "source_name": top.source_name,
                        "url": top.url,
                        "summary": top.summary,
                    },
                    category_tag=top.default_tag,
                )
                text = await self._generate_with_llm(sys_p, usr_p, fallback, is_caption=False)
                return {"status": "ok", "slot_type": "news", "url": top.url, "title": top.title, "text": text}

        day_num = int(state.get("next_day", 1))
        if day_num not in CHALLENGE_DAYS:
            return {"status": "completed", "slot_type": "challenge", "day": day_num}
        cover_path, caption = await self.generate_challenge_post_package(day_num)
        return {
            "status": "ok",
            "slot_type": "challenge",
            "day": day_num,
            "topic": CHALLENGE_DAYS[day_num].topic,
            "cover_path": str(cover_path),
            "caption": caption,
        }

    async def publish_next_now(self, *, now: Optional[datetime] = None) -> dict[str, Any]:
        """Publish whichever slot comes next (`10:00` news if ready, else `20:00` challenge day)."""
        slot_kind = self.get_next_slot_kind(now)
        if slot_kind == "news":
            news_res = await self.publish_morning_news()
            if news_res.get("status") == "ok":
                return {**news_res, "slot_type": "news"}
        res = await self.publish_next_challenge_day()
        return {**res, "slot_type": "challenge"}

    async def publish_next_challenge_day(self, *, day_override: Optional[int] = None) -> dict[str, Any]:
        """20:00 job: generate `output/day_{n}.jpg` and send with `<=1024` Markdown caption."""
        state = self.state_store.load()
        day_num = day_override or int(state.get("next_day", 1))
        if day_num not in CHALLENGE_DAYS:
            return {"status": "completed", "day": day_num}

        cover_path, caption = await self.generate_challenge_post_package(day_num)
        if self.bot is not None:
            await self.bot.send_photo(
                chat_id=self._target_channel(),
                photo=FSInputFile(cover_path),
                caption=caption,
                parse_mode="Markdown",
            )
        if day_override is None:
            state["next_day"] = day_num + 1
            self.state_store.save(state)
        return {
            "status": "ok",
            "day": day_num,
            "topic": CHALLENGE_DAYS[day_num].topic,
            "cover_path": str(cover_path),
            "caption": caption,
        }

    async def publish_morning_news(self) -> dict[str, Any]:
        """10:00 job: pick 1 curated RSS story (24-48h) and send Markdown post."""
        state = self.state_store.load()
        seen = set(state.get("seen_urls", []))
        entries = await fetch_curated_ai_news(hours=48, http_get=self.http_get)
        fresh = [e for e in entries if e.url not in seen]
        if not fresh:
            return {"status": "no_fresh_news"}

        top = fresh[0]
        fallback = build_morning_news_fallback_markdown(top)
        sys_p, usr_p = build_daily_news_prompt(
            {
                "title": top.title,
                "source_name": top.source_name,
                "url": top.url,
                "summary": top.summary,
            },
            category_tag=top.default_tag,
        )
        text = await self._generate_with_llm(sys_p, usr_p, fallback, is_caption=False)

        if self.bot is not None:
            await self.bot.send_message(
                chat_id=self._target_channel(),
                text=text,
                parse_mode="Markdown",
                disable_web_page_preview=True,
            )
        seen.add(top.url)
        state["seen_urls"] = list(seen)[-200:]
        self.state_store.save(state)
        return {"status": "ok", "url": top.url, "title": top.title, "text": text}

    async def preview_saturday_github(self) -> dict[str, Any]:
        """Fetch and format a 10,000+ star GitHub spotlight preview without sending."""
        repo = await fetch_top_github_repo(min_stars=MIN_GITHUB_STARS, http_get=self.http_get)
        if not repo:
            return {"status": "not_found"}
        fallback = build_github_spotlight_fallback_markdown(repo)
        sys_p, usr_p = build_saturday_github_prompt(repo)
        text = await self._generate_with_llm(sys_p, usr_p, fallback, is_caption=False)
        return {"status": "ok", "repo": repo["full_name"], "stars": repo["stars"], "text": text}

    async def publish_saturday_feature(self) -> dict[str, Any]:
        """Saturday 12:00 job: alternate between 10,000+ star GitHub spotlight and Poll."""
        state = self.state_store.load()
        mode = state.get("saturday_mode", "poll")

        if mode == "github":
            preview = await self.preview_saturday_github()
            if preview.get("status") == "ok":
                if self.bot is not None:
                    await self.bot.send_message(
                        chat_id=self._target_channel(),
                        text=preview["text"],
                        parse_mode="Markdown",
                        disable_web_page_preview=True,
                    )
                state["saturday_mode"] = "poll"
                self.state_store.save(state)
                return {"status": "ok", "mode": "github", "repo": preview["repo"], "text": preview["text"]}

        question = "Qaysi AI Engineering mavzusi böyiça çuqurroq kod namunasini xohlaysiz?"
        options = [
            "Smart RAG & Vector Search",
            "Tool Calling & MCP Agentlar",
            "FastAPI & Audio AI",
            "Multi-Agent & Evals",
        ]
        if self.llm_generate is not None:
            week_num = int(state.get("week_num", 1))
            sys_p, usr_p = build_saturday_poll_prompt(week_num, f"{week_num}-hafta AI Engineering")
            try:
                raw = await self.llm_generate(sys_p, usr_p)
                parsed = json.loads(raw)
                if isinstance(parsed.get("question"), str) and isinstance(parsed.get("options"), list):
                    question = postprocess_telegram_markdown(parsed["question"], ensure_footer=False)
                    options = [
                        postprocess_telegram_markdown(str(o), ensure_footer=False)[:100]
                        for o in parsed["options"][:4]
                    ]
            except Exception:
                pass

        if self.bot is not None:
            await self.bot.send_poll(
                chat_id=self._target_channel(),
                question=question[:300],
                options=options,
                is_anonymous=True,
            )
        state["saturday_mode"] = "github"
        self.state_store.save(state)
        return {"status": "ok", "mode": "poll", "question": question, "options": options}

    async def preview_sunday_digest(self) -> dict[str, Any]:
        """Build a preview of Sunday 15:00 #dayjest without sending or incrementing week_num."""
        state = self.state_store.load()
        week_num = int(state.get("week_num", 1))
        entries = await fetch_curated_ai_news(hours=168, http_get=self.http_get)
        if not entries:
            return {"status": "no_weekly_items", "week_num": week_num}

        fallback = build_sunday_digest_fallback_markdown(entries, week_num=week_num)
        payload = [
            {"source_name": e.source_name, "title": e.title, "url": e.url}
            for e in entries[:6]
        ]
        sys_p, usr_p = build_sunday_digest_prompt(payload, week_num=week_num)
        text = await self._generate_with_llm(sys_p, usr_p, fallback, is_caption=False)
        return {"status": "ok", "week_num": week_num, "items_count": len(entries), "text": text}

    async def publish_sunday_digest(self) -> dict[str, Any]:
        """Sunday 15:00 job: publish compact Webmakon-style #dayjest."""
        preview = await self.preview_sunday_digest()
        if preview.get("status") != "ok":
            return preview

        state = self.state_store.load()
        week_num = int(preview["week_num"])
        text = preview["text"]
        if self.bot is not None:
            await self.bot.send_message(
                chat_id=self._target_channel(),
                text=text,
                parse_mode="Markdown",
                disable_web_page_preview=True,
            )
        state["week_num"] = week_num + 1
        self.state_store.save(state)
        return {"status": "ok", "week_num": week_num, "text": text}


def format_schedule_overview() -> str:
    """Return human-readable summary of weekly schedule and 30-day curriculum."""
    lines = ["=== HAFTALIK JADVAL (Asia/Tashkent, UTC+5) ==="]
    for slot in WEEKLY_SCHEDULE:
        lines.append(f"- {slot.title} [{slot.day_of_week} @ {slot.hour:02d}:{slot.minute:02d}]")
    lines.append("\n=== 30 KUNLIK CHALLENJ DASTURI ===")
    for day in sorted(CHALLENGE_DAYS):
        item = CHALLENGE_DAYS[day]
        rel = " [RELIZ]" if item.is_release_day else ""
        lines.append(f"Kun {item.day:02d}: {item.topic} ({item.phase}){rel}")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="JUMANAZAROV | AI ENGINEERING 30-day & weekly scheduler CLI.")
    parser.add_argument("--print-schedule", action="store_true", help="Print full weekly schedule and 30-day plan.")
    parser.add_argument("--preview-day", type=int, help="Generate cover + offline Markdown caption for day N (1-30).")
    args = parser.parse_args(argv)

    if args.print_schedule:
        print(format_schedule_overview())
        return 0

    if args.preview_day is not None:
        sched = ChallengeChannelScheduler()
        res = asyncio.run(sched.generate_challenge_post_package(args.preview_day))
        print(f"Muqova: {res[0]}")
        print(f"Uzunlik: {len(res[1])}/1024 belgi\n")
        print(res[1])
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
