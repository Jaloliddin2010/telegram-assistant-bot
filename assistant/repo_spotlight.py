"""Weekly '1 daqiqalik GitHub topilmasi' spotlight selector & formatter (Friday 19:00).

Fetches trending Python / AI Engineering repositories via the GitHub Search API
with graceful fallback to a curated bank of real open-source repositories.
Never invents repositories or star counts.
"""

from __future__ import annotations

import html
import json
import logging
from dataclasses import dataclass
from typing import Awaitable, Callable, List, Optional, Tuple

import aiohttp

from assistant.html_formatter import (
    REPO_HASHTAGS,
    SPECIAL_FOOTER_HTML,
    format_code_block,
    to_new_uzbek_alphabet,
    validate_repo_spotlight_html,
)

logger = logging.getLogger("repo_spotlight")

GITHUB_SEARCH_API_URL = (
    "https://api.github.com/search/repositories"
    "?q=topic:llm+language:python+stars:>500&sort=updated&order=desc&per_page=10"
)
DEFAULT_GITHUB_HEADERS = {
    "Accept": "application/vnd.github+json",
    "User-Agent": "JumanazarovAIEngineeringBot/1.0 (+https://t.me/Jumanazarov_Coder)",
}

RepoUrlFetcher = Callable[[str, float], Awaitable[Tuple[int, str]]]


@dataclass(frozen=True)
class RepoSpotlight:
    repo_full_name: str
    bullets_uz: Tuple[str, ...]
    install_cmd: str
    python_code: str
    stars: Optional[int] = None
    source_mode: str = "curated"

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repo_full_name}"


CURATED_REPOS: Tuple[RepoSpotlight, ...] = (
    RepoSpotlight(
        repo_full_name="pydantic/pydantic",
        bullets_uz=(
            "AI va API javoblarini qatʼiy schema asosida tekşiradi",
            "Notöğri tiplarni darhol aniq xato bilan töxtatadi",
            "FastAPI va Structured Outputs bilan mukammal işlaydi",
        ),
        install_cmd="pip install pydantic",
        python_code=(
            "from pydantic import BaseModel\n\n"
            "class ReplySchema(BaseModel):\n"
            "    topic: str\n"
            "    confidence: float\n\n"
            "item = ReplySchema(topic='RAG', confidence=0.92)\n"
            "print(item.model_dump_json())"
        ),
    ),
    RepoSpotlight(
        repo_full_name="encode/httpx",
        bullets_uz=(
            "Telegram bot va AI API uçun asinxron HTTP mijoz beradi",
            "Timeout, retry va ulanişlar pulini tartibli boşqaradi",
            "Testlarda MockTransport bilan oson tekşiriladi",
        ),
        install_cmd="pip install httpx",
        python_code=(
            "import httpx\n\n"
            "def fetch_status(url: str) -> int:\n"
            "    with httpx.Client(timeout=5.0) as client:\n"
            "        resp = client.get(url)\n"
            "        return resp.status_code\n\n"
            "print(fetch_status('https://api.github.com'))"
        ),
    ),
    RepoSpotlight(
        repo_full_name="Textualize/rich",
        bullets_uz=(
            "Terminal loglari, jadvallar va xatolarni öqiladigan qiladi",
            "Traceback köriņişini rangli va aniq ajratib beradi",
            "CLI asboblar va skriptlarga progress panel qöşadi",
        ),
        install_cmd="pip install rich",
        python_code=(
            "from rich.console import Console\n"
            "from rich.table import Table\n\n"
            "table = Table(title='AI Stack')\n"
            "table.add_column('Tool')\n"
            "table.add_row('FastAPI')\n"
            "Console().print(table)"
        ),
    ),
    RepoSpotlight(
        repo_full_name="jd/tenacity",
        bullets_uz=(
            "API vaqtinça timeout yoki 429 bersa, aqlli retry bajaradi",
            "Exponential backoff bilan serverga bosimni kamaytiradi",
            "Qadam çegarasi bilan çeksiz loop xavfini yöqotadi",
        ),
        install_cmd="pip install tenacity",
        python_code=(
            "from tenacity import retry, stop_after_attempt, wait_fixed\n\n"
            "@retry(stop=stop_after_attempt(3), wait=wait_fixed(1))\n"
            "def call_api() -> str:\n"
            "    return 'ok'\n\n"
            "print(call_api())"
        ),
    ),
    RepoSpotlight(
        repo_full_name="openai/tiktoken",
        bullets_uz=(
            "Prompt uzunligi va token sarfini yuborişdan oldin sanaydi",
            "Context Window çegarasidan oşişni oldindan töxtatadi",
            "API byudjetini nazorat qilişda tez işlaydi",
        ),
        install_cmd="pip install tiktoken",
        python_code=(
            "import tiktoken\n\n"
            "enc = tiktoken.get_encoding('cl100k_base')\n"
            "text = 'Salom, AI Engineering!'\n"
            "tokens = enc.encode(text)\n"
            "print('Token soni:', len(tokens))"
        ),
    ),
    RepoSpotlight(
        repo_full_name="fastapi/typer",
        bullets_uz=(
            "Type hint asosida toza Python CLI buyruqlari yaratadi",
            "--help hujjati va validatsiyani avtomatik tuzadi",
            "Skriptlarni jamoa işlatadigan vositaga aylantiradi",
        ),
        install_cmd="pip install typer",
        python_code=(
            "import typer\n\n"
            "app = typer.Typer()\n\n"
            "@app.command()\n"
            "def hello(name: str = 'dev') -> None:\n"
            "    typer.echo(f'Salom, {name}!')"
        ),
    ),
    RepoSpotlight(
        repo_full_name="qdrant/qdrant-client",
        bullets_uz=(
            "RAG uçun vektor qidiruvini xotira yoki serverda işlatadi",
            "Metadata filtrlari bilan aniq hujjatlarni topadi",
            "Lokal testdan Production serverga oson köçadi",
        ),
        install_cmd="pip install qdrant-client",
        python_code=(
            "from qdrant_client import QdrantClient\n"
            "from qdrant_client.models import Distance, VectorParams\n\n"
            "client = QdrantClient(':memory:')\n"
            "client.create_collection(\n"
            "    'docs', vectors_config=VectorParams(size=4, distance=Distance.COSINE)\n"
            ")"
        ),
    ),
    RepoSpotlight(
        repo_full_name="BerriAI/litellm",
        bullets_uz=(
            "Turli LLM API provayderlarini bitta interfeysga birlaştiradi",
            "Zaxira (fallback) modelga ötişni soddalaştiradi",
            "Token narxi va latency kuzatuvini qöllab-quvvatlaydi",
        ),
        install_cmd="pip install litellm",
        python_code=(
            "from litellm import completion\n\n"
            "resp = completion(\n"
            "    model='gemini/gemini-2.5-flash',\n"
            "    messages=[{'role': 'user', 'content': 'Salom!'}],\n"
            ")\n"
            "print(resp.choices[0].message.content)"
        ),
    ),
    RepoSpotlight(
        repo_full_name="langchain-ai/langgraph",
        bullets_uz=(
            "Köp qadamli AI agent oqimlarini graf sifatida boşqaradi",
            "Holat (state) va qadam çegaralarini aniq nazorat qiladi",
            "Checkpoint yordamida jarayonni töxtagan joydan davom ettiradi",
        ),
        install_cmd="pip install langgraph",
        python_code=(
            "from typing import TypedDict\n"
            "from langgraph.graph import StateGraph, END\n\n"
            "class State(TypedDict):\n"
            "    msg: str\n\n"
            "g = StateGraph(State)\n"
            "g.add_node('step', lambda s: {'msg': s['msg'].upper()})"
        ),
    ),
    RepoSpotlight(
        repo_full_name="instructor-ai/instructor",
        bullets_uz=(
            "LLM javobini Pydantic modelga majburan moslab oladi",
            "Schema xatosi bölsa, avtomatik qayta sörov yuboradi",
            "Regex bilan JSON tozalaş ehtiyojini yöqotadi",
        ),
        install_cmd="pip install instructor",
        python_code=(
            "from pydantic import BaseModel\n\n"
            "class Lead(BaseModel):\n"
            "    name: str\n"
            "    intent: str\n\n"
            "lead = Lead(name='Ali', intent='bot')\n"
            "print(lead.model_dump())"
        ),
    ),
)

_CURATED_BY_NAME = {r.repo_full_name.lower(): r for r in CURATED_REPOS}


async def _default_repo_get(url: str, timeout_seconds: float) -> Tuple[int, str]:
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    async with aiohttp.ClientSession(headers=DEFAULT_GITHUB_HEADERS) as session:
        async with session.get(url, timeout=timeout, allow_redirects=True) as resp:
            return resp.status, await resp.text(errors="replace")


def _spotlight_from_api_item(item: dict) -> Optional[RepoSpotlight]:
    full_name = str(item.get("full_name") or "").strip()
    if not full_name or "/" not in full_name:
        return None
    stars_raw = item.get("stargazers_count")
    stars = int(stars_raw) if isinstance(stars_raw, int) else None

    curated = _CURATED_BY_NAME.get(full_name.lower())
    if curated is not None:
        return RepoSpotlight(
            repo_full_name=curated.repo_full_name,
            bullets_uz=curated.bullets_uz,
            install_cmd=curated.install_cmd,
            python_code=curated.python_code,
            stars=stars,
            source_mode="github_api",
        )

    raw_desc = str(item.get("description") or "").strip()
    clean_desc = raw_desc[:140].strip() if raw_desc else "Oçiq kodli Python / LLM vositasi"
    safe_desc = html.escape(clean_desc, quote=False)
    bullets = (
        f"GitHubʼdagi tavsifi: <code>{safe_desc}</code>",
        "Oçiq kodli Python / AI Engineering ekotizimiga tegişli",
        "Kod bazasini mahalliy muhitda oson sinab köriş mumkin",
    )
    install_cmd = f"pip install git+https://github.com/{full_name}.git"
    python_code = (
        "import json, urllib.request\n\n"
        f"url = 'https://api.github.com/repos/{full_name}'\n"
        "req = urllib.request.Request(url, headers={'User-Agent': 'py-check'})\n"
        "with urllib.request.urlopen(req, timeout=10) as r:\n"
        "    data = json.loads(r.read().decode())\n"
        "print(data['full_name'], data['stargazers_count'])"
    )
    return RepoSpotlight(
        repo_full_name=full_name,
        bullets_uz=bullets,
        install_cmd=install_cmd,
        python_code=python_code,
        stars=stars,
        source_mode="github_api",
    )


async def select_next_repo_spotlight(
    sent_repos: set[str],
    *,
    use_github_api: bool = True,
    url_fetcher: Optional[RepoUrlFetcher] = None,
    timeout_seconds: float = 10.0,
) -> Optional[RepoSpotlight]:
    """Select 1 unsent real open-source repository via GitHub Search API or curated bank."""
    sent_low = {r.strip().lower() for r in sent_repos if r}

    if use_github_api:
        fetcher = url_fetcher or _default_repo_get
        try:
            status, body = await fetcher(GITHUB_SEARCH_API_URL, timeout_seconds)
            if 200 <= status < 300 and body:
                payload = json.loads(body)
                items = payload.get("items") if isinstance(payload, dict) else None
                if isinstance(items, list):
                    # Prefer curated match first, otherwise highest-starred unsent repo from API
                    api_ranked = sorted(
                        (i for i in items if isinstance(i, dict)),
                        key=lambda x: int(x.get("stargazers_count") or 0),
                        reverse=True,
                    )
                    for item in api_ranked:
                        fname = str(item.get("full_name") or "").strip().lower()
                        if fname and fname not in sent_low and fname in _CURATED_BY_NAME:
                            chosen = _spotlight_from_api_item(item)
                            if chosen:
                                return chosen
                    for item in api_ranked:
                        fname = str(item.get("full_name") or "").strip().lower()
                        if fname and fname not in sent_low:
                            chosen = _spotlight_from_api_item(item)
                            if chosen:
                                return chosen
            else:
                logger.warning(f"GitHub Search API returned HTTP {status}; using curated repo bank.")
        except Exception as exc:
            logger.warning(f"GitHub Search API unavailable ({exc}); using curated repo bank.")

    for repo in CURATED_REPOS:
        if repo.repo_full_name.lower() not in sent_low:
            return repo
    return None


def format_repo_spotlight_html(repo: RepoSpotlight) -> str:
    """Format a RepoSpotlight into a validated Telegram HTML post under New Uzbek Latin rules."""
    bullet_emojis = ("🧠", "⚡️", "🛠")
    lines: List[str] = [
        f"📦 <b>1 daqiqalik GitHub topilmasi:</b> <code>{html.escape(repo.repo_full_name)}</code>",
    ]
    if repo.stars is not None:
        lines.append(f"⭐️ <b>Yulduzlar:</b> <code>{repo.stars:,}</code>")
    lines.append("")
    for idx, bullet in enumerate(repo.bullets_uz[:3]):
        em = bullet_emojis[idx % len(bullet_emojis)]
        # Preserve inline <code>...</code> spans while transliterating Uzbek prose
        lines.append(f"{em} {to_new_uzbek_alphabet(bullet)}")

    lines.extend([
        "",
        "💻 <b>Örnatiş:</b>",
        format_code_block(repo.install_cmd, language="bash"),
        "",
        "🚀 <b>Sinab köriş (Python):</b>",
        format_code_block(repo.python_code, language="python"),
        "",
        f'🔗 <b>GitHub:</b> <a href="{html.escape(repo.url, quote=True)}">github.com/{html.escape(repo.repo_full_name)}</a>',
        "",
        REPO_HASHTAGS,
        "",
        SPECIAL_FOOTER_HTML,
    ])
    raw_html = "\n".join(lines)
    _, validated, _ = validate_repo_spotlight_html(raw_html)
    return validated
