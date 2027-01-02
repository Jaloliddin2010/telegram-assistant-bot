"""Configuration, curated RSS feeds, weekly schedule, and 30-day curriculum
for JUMANAZAROV | AI ENGINEERING (@Jumanazarov_Coder).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Tuple

CHANNEL_HANDLE = "@Jumanazarov_Coder"
CHANNEL_BRAND = "JUMANAZAROV | AI ENGINEERING"
TIMEZONE_NAME = "Asia/Tashkent"

TELEGRAM_CAPTION_LIMIT = 1024
TELEGRAM_MESSAGE_LIMIT = 4096

MIN_EMOJIS = 3
MAX_EMOJIS = 4
ALLOWED_EMOJIS: Tuple[str, ...] = ("⚡️", "🚀", "🎯", "💻", "🔥")

REQUIRED_FOOTER = "#AIEngineering | @Jumanazarov_Coder | [Aloqa](https://t.me/ltzz_999)"

NEWS_CATEGORY_TAGS: Tuple[str, ...] = ("#Modellar", "#AIEngineering", "#VibeCoding")
DIGEST_HASHTAGS = "#dayjest #AIEngineering"


@dataclass(frozen=True)
class CuratedRssSource:
    key: str
    name: str
    url: str
    fallback_url: str | None = None
    default_tag: str = "#AIEngineering"


# Strictly limited to the 5 curated AI engineering sources
CURATED_RSS_SOURCES: Tuple[CuratedRssSource, ...] = (
    CuratedRssSource(
        key="openai_news",
        name="OpenAI News",
        url="https://openai.com/news/rss.xml",
        default_tag="#Modellar",
    ),
    CuratedRssSource(
        key="anthropic_news",
        name="Anthropic News & Engineering",
        url="https://www.anthropic.com/rss.xml",
        fallback_url="https://raw.githubusercontent.com/Olshansk/rss-feeds/main/feeds/feed_anthropic_news.xml",
        default_tag="#AIEngineering",
    ),
    CuratedRssSource(
        key="google_ai_blog",
        name="Google AI Blog",
        url="https://blog.google/innovation-and-ai/technology/ai/rss/",
        fallback_url="https://deepmind.google/blog/rss.xml",
        default_tag="#Modellar",
    ),
    CuratedRssSource(
        key="simon_willison_tldr",
        name="Simon Willison / TLDR AI",
        url="https://simonwillison.net/atom/everything/",
        fallback_url="https://tldr.tech/api/rss/ai",
        default_tag="#AIEngineering",
    ),
    CuratedRssSource(
        key="cursor_github_blog",
        name="Cursor / GitHub Blog",
        url="https://github.blog/ai-and-ml/feed/",
        fallback_url="https://cursor.com/rss.xml",
        default_tag="#VibeCoding",
    ),
)


@dataclass(frozen=True)
class ScheduleSlot:
    job_id: str
    day_of_week: str  # APScheduler cron syntax: "*" | "sat" | "sun"
    hour: int
    minute: int
    title: str
    description: str


WEEKLY_SCHEDULE: Tuple[ScheduleSlot, ...] = (
    ScheduleSlot(
        job_id="daily_curated_ai_news_1000",
        day_of_week="*",
        hour=10,
        minute=0,
        title="Har kuni 10:00 — AI Yangiliklari",
        description=(
            "5 ta sara RSS manbadan oxirgi 24–48 soatdagi 1 ta eng muhim AI yangiligi "
            "(#Modellar, #AIEngineering yoki #VibeCoding)."
        ),
    ),
    ScheduleSlot(
        job_id="daily_challenge_30_2000",
        day_of_week="*",
        hour=20,
        minute=0,
        title="Har kuni 20:00 — '30 kun: Noldan AI Engineer'gaça'",
        description="make_cover.py muqovasi + <=1024 belgili Markdown chellenj posti.",
    ),
    ScheduleSlot(
        job_id="saturday_poll_or_github_1200",
        day_of_week="sat",
        hour=12,
        minute=0,
        title="Şanba 12:00 — Poll yoki 10 000+ star GitHub topilmasi",
        description="Qisqa sörovnoma (Poll) yoki kamida 10 000 star yiğgan mashhur GitHub loyihasi.",
    ),
    ScheduleSlot(
        job_id="sunday_weekly_digest_1500",
        day_of_week="sun",
        hour=15,
        minute=0,
        title="Yakşanba 15:00 — #dayjest (Webmakon uslubida)",
        description="Hafta davomidagi muhim yangiliklarning bitta ixçam, yaširin havolali röyxati.",
    ),
)


@dataclass(frozen=True)
class ChallengeDay:
    day: int
    week: int
    phase: str
    topic: str
    cover_topic: str
    summary: str
    mini_task: str
    key_terms: Tuple[str, ...]
    is_release_day: bool = False


CHALLENGE_CURRICULUM: Tuple[ChallengeDay, ...] = (
    # 1–3-kunlar: 0 dan kirayotganlar uchun asosiy terminlar va qisqartmalar
    ChallengeDay(
        day=1,
        week=0,
        phase="Poydevor (0 dan boshlovçilar uçun)",
        topic="AI, LLM va Token nima?",
        cover_topic="AI, LLM VA TOKEN NIMA?",
        summary="Sunʼiy intellekt, katta til modellari (LLM) va matnni qayta işlaş birligi — token tushunçalari.",
        mini_task="Bugun öz sohangizda AI bilan tezlashtirsa böladigan 1 ta kundalik vazifani yozib oling.",
        key_terms=("AI", "LLM", "Token"),
    ),
    ChallengeDay(
        day=2,
        week=0,
        phase="Poydevor (0 dan boshlovçilar uçun)",
        topic="API, SDK, RAG va Embedding",
        cover_topic="API, SDK VA RAG ASOSLARI",
        summary="Modelga kod orqali ulaniş (API/SDK) va şaxsiy hujjatlardan aniq javob oliş (Embedding + RAG).",
        mini_task="Bitta PDF yoki matnli faylingizdan RAG qidiruv nima uçun kerakligini 2 gapda izohlang.",
        key_terms=("API", "SDK", "RAG", "Embedding"),
    ),
    ChallengeDay(
        day=3,
        week=0,
        phase="Poydevor (0 dan boshlovçilar uçun)",
        topic="Agent, MCP, Vibe Coding va Deploy",
        cover_topic="AGENT, MCP VA VIBE CODING",
        summary="Mustaqil qaror qiluvçi Agent, MCP protokoli, Vibe Coding tezkor yondašuvi va loyihani Deploy qiliş.",
        mini_task="Ertaga boşlanadigan 1-haftalik Smart RAG bot uçun Python muhitini tayyorlab qöying.",
        key_terms=("Agent", "MCP", "Vibe Coding", "Deploy"),
    ),
    # 4–10-kunlar: 1-hafta — "Smart RAG Telegram Bot"
    ChallengeDay(
        day=4,
        week=1,
        phase="1-hafta: Smart RAG Telegram Bot",
        topic="Telegram Bot va LLM API ulanişi",
        cover_topic="API VA BOT POYDEVORI",
        summary="aiogram va Gemini/OpenAI SDK orqali birinçi işlaydigan javob beruvçi bot skeletini quriş.",
        mini_task=".env faylga API kalitlarini joylab, /start buyruğiga AI javobini ulang.",
        key_terms=("aiogram", "API", ".env"),
    ),
    ChallengeDay(
        day=5,
        week=1,
        phase="1-hafta: Smart RAG Telegram Bot",
        topic="Aniq System Prompt muhandisligi",
        cover_topic="SYSTEM PROMPT QOIDALARI",
        summary="Botning roli, ohangi, çegaralari va xato javoblarni taqiqlovçi qatʼiy tizim körsatmasini yoziş.",
        mini_task="Bot uçun 3 ta qatʼiy taqiq va aniq rol belgilangan system prompt yozing.",
        key_terms=("System Prompt", "Role", "Guardrails"),
    ),
    ChallengeDay(
        day=6,
        week=1,
        phase="1-hafta: Smart RAG Telegram Bot",
        topic="Structured Output va qatʼiy JSON",
        cover_topic="STRUCTURED JSON OUTPUT",
        summary="Erkin matn örniga Pydantic sxema asosida ishonçli JSON javob oliş va xatolarni kamaytiş.",
        mini_task="Savol turini (savol/buyurtma/spam) ajratuvçi JSON javob sxemasini tuzing.",
        key_terms=("JSON", "Pydantic", "Schema"),
    ),
    ChallengeDay(
        day=7,
        week=1,
        phase="1-hafta: Smart RAG Telegram Bot",
        topic="Suhbat Xotirasi (SQLite Memory)",
        cover_topic="SQLITE SUHBAT XOTIRASI",
        summary="Har bir foydalanuvçining oxirgi 10–20 ta xabarini SQLite bazada saqlaş va kontekstga qöşiş.",
        mini_task="chat_messages jadvalini yarating va oxirgi 10 xabarni promptga uzating.",
        key_terms=("SQLite", "Memory", "Context"),
    ),
    ChallengeDay(
        day=8,
        week=1,
        phase="1-hafta: Smart RAG Telegram Bot",
        topic="Hujjatlarni Chunking va Embedding qiliş",
        cover_topic="CHUNKING VA EMBEDDING",
        summary="Katta matnlarni 400–600 belgili bölimlarga (chunk) ajratiş va vektorlarga ögiriş.",
        mini_task="1 ta FAQ hujjatini overlap bilan bölaklarga ajratib vektor bazaga yuklang.",
        key_terms=("Chunking", "Embedding", "Overlap"),
    ),
    ChallengeDay(
        day=9,
        week=1,
        phase="1-hafta: Smart RAG Telegram Bot",
        topic="Vektorli qidiruv va javob sintezi",
        cover_topic="VEKTORLI QIDIRUV (RAG)",
        summary="Cosine similarity orqali eng yaqin 3 ta parça topiş va faqat şu faktlar asosida javob yoziş.",
        mini_task="Top-3 qidiruv natijasini manba nomi bilan birga bot javobiga çiqaring.",
        key_terms=("Vector Search", "Top-K", "RAG"),
    ),
    ChallengeDay(
        day=10,
        week=1,
        phase="1-hafta: Smart RAG Telegram Bot",
        topic="1-hafta RELIZ: Smart RAG Bot v1",
        cover_topic="RELIZ: SMART RAG BOT",
        summary="API, System Prompt, JSON, Xotira va RAG bölimlarini yagona botga birlaştirib sinovdan ötkaziş.",
        mini_task="Botni ishga tüşirib, 5 ta real savol bilan tekşiring va natijani portfelga qöşing.",
        key_terms=("Release", "RAG Bot", "Testing"),
        is_release_day=True,
    ),
    # 11–17-kunlar: 2-hafta — "Avtonom AI Ishchi Agent"
    ChallengeDay(
        day=11,
        week=2,
        phase="2-hafta: Avtonom AI İşçi Agent",
        topic="Tool Calling — Agentga qöl beriş",
        cover_topic="TOOL CALLING ASOSLARI",
        summary="Modelga Python funksiyalarini (kalkulyator, vaqt, valyuta) mustaqil çağiriş huquqini beriş.",
        mini_task="LLM çağira oladigan 2 ta aniq Python tool funksiyasini yozib ulang.",
        key_terms=("Tool Calling", "Function", "Agent"),
    ),
    ChallengeDay(
        day=12,
        week=2,
        phase="2-hafta: Avtonom AI İşçi Agent",
        topic="Agentga jonli Web Search ulaş",
        cover_topic="JONLI WEB SEARCH TOOL",
        summary="Eski model bilimlaridan taşqariga çiqib, internetdan sönggi faktlarni qidiriş vositasi qöşiş.",
        mini_task="Agentga real vaqtli qidiruv toolini ulab, bugungi yangilik böyiça javob oling.",
        key_terms=("Web Search", "Freshness", "Tool"),
    ),
    ChallengeDay(
        day=13,
        week=2,
        phase="2-hafta: Avtonom AI İşçi Agent",
        topic="DB va Google Sheets bilan işlaş",
        cover_topic="DB VA SHEETS INTEGRATSIYA",
        summary="Agent buyurtma yoki murojaatlarni SQLite bazaga va Google Sheets jadvaliga töğridan-töğri yozadi.",
        mini_task="Yangi mijoz malumotini jadvalga saqlovçi insert tool funksiyasini yarating.",
        key_terms=("Database", "Google Sheets", "CRUD"),
    ),
    ChallengeDay(
        day=14,
        week=2,
        phase="2-hafta: Avtonom AI İşçi Agent",
        topic="MCP — Model Context Protocol",
        cover_topic="MCP STANDARTI BILAN IŞLAŞ",
        summary="Tashqi xizmatlar (GitHub, Fayllar, DB) ni yagona MCP interfeysi orqali agentga ulash.",
        mini_task="Bitta mahalliy MCP serverni ulab, fayl tizimini agent orqali öqib köriş.",
        key_terms=("MCP", "Protocol", "Tools"),
    ),
    ChallengeDay(
        day=15,
        week=2,
        phase="2-hafta: Avtonom AI İşçi Agent",
        topic="Long-term Memory (Uzoq Xotira)",
        cover_topic="LONG-TERM AGENT MEMORY",
        summary="Foydalanuvçi afzalliklari va muhim faktlarni sessiyalararo doimiy xotirada saqlaş.",
        mini_task="Mijoz ismi va yoqtirgan xizmatini alohida facts jadvalida eslab qolişni qöşing.",
        key_terms=("Long-term Memory", "Preferences", "SQLite"),
    ),
    ChallengeDay(
        day=16,
        week=2,
        phase="2-hafta: Avtonom AI İşçi Agent",
        topic="Retry, Fallback va Router himoyasi",
        cover_topic="RETRY, FALLBACK VA ROUTER",
        summary="API limiti (429) yoki timeout bölganida zaxira modelga ötiş va qayta uriniş mexanizmi.",
        mini_task="Exponential backoff retry va zaxira model fallback mantiqini yozing.",
        key_terms=("Retry", "Fallback", "Router"),
    ),
    ChallengeDay(
        day=17,
        week=2,
        phase="2-hafta: Avtonom AI İşçi Agent",
        topic="2-hafta RELIZ: Avtonom İşçi Agent",
        cover_topic="RELIZ: IŞÇI AI AGENT",
        summary="Tool Calling, Web Search, DB/Sheets, MCP va Fallback bilan töliq işlaydigan agent relizi.",
        mini_task="Agentga 3 bosqiçli vazifa berib, oxirigaca mustaqil bajarişini test qiling.",
        key_terms=("Release", "Autonomous Agent", "MCP"),
        is_release_day=True,
    ),
    # 18–24-kunlar: 3-hafta — "AI Ovozli Yordamchi & CRM Dashboard"
    ChallengeDay(
        day=18,
        week=3,
        phase="3-hafta: AI Ovozli Yordamçi & CRM",
        topic="Vibe Coding va aniq PRD yoziş",
        cover_topic="VIBE CODING VA PRD YOZIŞ",
        summary="Kodni tartibsiz yozmašdan oldin AI uçun aniq PRD (talablar hujjati) va maʼlumotlar modelini tuziş.",
        mini_task="CRM Dashboard uçun 1 sahifalik aniq PRD va endpoint röyxatini yozing.",
        key_terms=("Vibe Coding", "PRD", "Architecture"),
    ),
    ChallengeDay(
        day=19,
        week=3,
        phase="3-hafta: AI Ovozli Yordamçi & CRM",
        topic="FastAPI Backend poydevori",
        cover_topic="FASTAPI BACKEND API",
        summary="Tezkor async REST API, Pydantic validatsiya va SQLite/Postgres boğlanişini quriş.",
        mini_task="/leads va /calls endpointlarini FastAPI da yozib Swagger da sinab köring.",
        key_terms=("FastAPI", "REST API", "Async"),
    ),
    ChallengeDay(
        day=20,
        week=3,
        phase="3-hafta: AI Ovozli Yordamçi & CRM",
        topic="Audio-to-Text ovozli tahlil",
        cover_topic="AUDIO-TO-TEXT VA OVOZ AI",
        summary="Ovozli xabarlarni matnga ögiriş (STT) va suhbatdan avtomatik buyurtma ajratib oliş.",
        mini_task="Telegram ovozli xabarini matnga aylantirib CRM ga lid sifatida saqlang.",
        key_terms=("Audio-to-Text", "STT", "Voice AI"),
    ),
    ChallengeDay(
        day=21,
        week=3,
        phase="3-hafta: AI Ovozli Yordamçi & CRM",
        topic="Zamonaviy CRM Dashboard Frontend",
        cover_topic="CRM DASHBOARD FRONTEND",
        summary="Qöngiroqlar, lidlar holati va AI xulosalarini körsatuwçi toza dark-mode boshqaruv paneli.",
        mini_task="Asosiy jadval, holat filtrlari va jonli statistika kartalarini yasang.",
        key_terms=("Dashboard", "Frontend", "UI"),
    ),
    ChallengeDay(
        day=22,
        week=3,
        phase="3-hafta: AI Ovozli Yordamçi & CRM",
        topic="Auth va Xavfsizlik qatlami",
        cover_topic="AUTH VA XAVFSIZLIK",
        summary="JWT / Session autentifikatsiya, rollar nazorati va API kalitlarni himoya qiliş.",
        mini_task="Admin kirishi uçun parol heşlaş va himoyalangan route qöşing.",
        key_terms=("Auth", "JWT", "Security"),
    ),
    ChallengeDay(
        day=23,
        week=3,
        phase="3-hafta: AI Ovozli Yordamçi & CRM",
        topic="Docker va Serverga Deploy qiliş",
        cover_topic="DOCKER VA DEPLOYMENT",
        summary="Dockerfile tayyorlaş, muhit özgaruvçilarini ulash va tizimni 24/7 ishga tüşiriş.",
        mini_task="Loyihani konteynerga joylab /healthz endpointidan 200 OK javob oling.",
        key_terms=("Docker", "Deploy", "Healthcheck"),
    ),
    ChallengeDay(
        day=24,
        week=3,
        phase="3-hafta: AI Ovozli Yordamçi & CRM",
        topic="3-hafta RELIZ: Ovozli CRM Panel",
        cover_topic="RELIZ: OVOZLI CRM PANEL",
        summary="Ovozli xabardan FastAPI va himoyalangan CRM paneligaca töliq ishlaydigan mahsulot relizi.",
        mini_task="Real ovozli xabar yuborib, dashboardda yangi lid paydo bölişini tasdiqlang.",
        key_terms=("Release", "Voice CRM", "Production"),
        is_release_day=True,
    ),
    # 25–30-kunlar: 4-hafta — "Multi-Agent Kontent Studiyasi" va Final
    ChallengeDay(
        day=25,
        week=4,
        phase="4-hafta: Multi-Agent Kontent Studiyasi",
        topic="Multi-Agent tizim arxitekturasi",
        cover_topic="MULTI-AGENT ARXITEKTURA",
        summary="Bitta ulkan prompt örniga Tadqiqotçi, Yozuvçi va Muharrir agentlarini bölib taşlaş.",
        mini_task="3 ta ixtisoslaşgan agentning kiriş-çiqiş sxemasini çizib çiqing.",
        key_terms=("Multi-Agent", "Orchestration", "Workflow"),
    ),
    ChallengeDay(
        day=26,
        week=4,
        phase="4-hafta: Multi-Agent Kontent Studiyasi",
        topic="Agentlararo Handoff mexanizmi",
        cover_topic="AGENT HANDOFF MEXANIZMI",
        summary="Bir agent ishini tugatgaç, kontekstni yöqotmasdan navbatdagi agentga topshiriş tartibi.",
        mini_task="Researcher -> Writer ötişini yagona Pydantic payload orqali ulang.",
        key_terms=("Handoff", "State", "Pipeline"),
    ),
    ChallengeDay(
        day=27,
        week=4,
        phase="4-hafta: Multi-Agent Kontent Studiyasi",
        topic="Critic Agent — Sifat nazorati",
        cover_topic="CRITIC AGENT NAZORATI",
        summary="Yozilgan kontentdagi xato fakt, alifbo va format buzilişlarini avtomatik qaytaruvçi tekşiruvçi.",
        mini_task="Fakt va alifbo qoidalarini tekşirib qayta yozdiruvçi Critic loop qöşing.",
        key_terms=("Critic Agent", "Verification", "Loop"),
    ),
    ChallengeDay(
        day=28,
        week=4,
        phase="4-hafta: Multi-Agent Kontent Studiyasi",
        topic="Latency va Token Cost optimizatsiyasi",
        cover_topic="LATENCY VA TOKEN COST",
        summary="Tezkor Flash modellarni tasnifga, kuchli modellarni tahlilga qöyib xarajatlarni qisqartiriş.",
        mini_task="Har bir agent qadami uçun sarflangan token va millisekundni logga yozing.",
        key_terms=("Latency", "Token Cost", "Routing"),
    ),
    ChallengeDay(
        day=29,
        week=4,
        phase="4-hafta: Multi-Agent Kontent Studiyasi",
        topic="Evals — AI tizimini baholash",
        cover_topic="AI EVALS VA SIFAT OLÇOVI",
        summary="Tasodifiy emas, 20 ta test savoli bilan prompt va agent özgarişlarini ölçab tekşiriş.",
        mini_task="5 ta standart test kirishi uçun avtomatik eval skriptini yozing.",
        key_terms=("Evals", "Benchmarks", "Regression"),
    ),
    ChallengeDay(
        day=30,
        week=4,
        phase="4-hafta: Multi-Agent Kontent Studiyasi",
        topic="FINAL RELIZ: AI Engineer Portfeli",
        cover_topic="FINAL: AI ENGINEER PORTFELI",
        summary="30 kunlik 4 ta tayyor AI loyihani GitHub, jonli demo va portfel sahifasida birlaştiriş.",
        mini_task="4 ta loyiha havolasini yagona GitHub README portfeliga jamlab reliz qiling.",
        key_terms=("Portfolio", "GitHub", "Final Release"),
        is_release_day=True,
    ),
)

CHALLENGE_DAYS: Dict[int, ChallengeDay] = {item.day: item for item in CHALLENGE_CURRICULUM}
