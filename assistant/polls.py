"""Interactive Telegram Polls and Quizzes (`bot.send_poll`) for @Jumanazarov_Coder.

Provides:
- Curated Python & AI Engineering Quizzes (`type="quiz"`, 4 options, `correct_option_id`, `explanation` <= 200 chars)
- Curated Community Surveys / Jamoa Sörovnomalari (`type="regular"`, 4 options)
- Strict New Uzbek Latin enforcement and Telegram Poll API limit validation
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any, List, Optional, Tuple

from assistant.html_formatter import (
    check_new_uzbek_alphabet_issues,
    to_new_uzbek_alphabet,
)

POLL_QUESTION_LIMIT = 300
POLL_OPTION_LIMIT = 100
POLL_EXPLANATION_LIMIT = 200


@dataclass(frozen=True)
class PollItem:
    poll_key: str
    poll_type: str  # "quiz" or "regular"
    question: str
    options: Tuple[str, ...]
    correct_option_id: Optional[int] = None
    explanation: Optional[str] = None
    code_snippet_html: Optional[str] = None
    category: str = ""


QUIZ_BANK: Tuple[PollItem, ...] = (
    PollItem(
        poll_key="quiz_py_mutable_default",
        poll_type="quiz",
        category="python",
        question=(
            "🧠 Python: `def add(x, buf=[]): buf.append(x); return buf` "
            "funksiyasi `add(1)` va `add(2)` deb çaqirilsa, 2-natija nima böladi?"
        ),
        options=("[2]", "[1, 2]", "TypeError beradi", "None qaytaradi"),
        correct_option_id=1,
        explanation="Standart `[]` röyxati funksiya taʼriflanganda 1 marta yaratiladi va barça çaqiruvlarda umumiy saqlanadi.",
    ),
    PollItem(
        poll_key="quiz_py_dict_get",
        poll_type="quiz",
        category="python",
        question="🐍 Pythonʼda mavjud bölmagan kalitni xatosiz (KeyError bermasdan) öqiş uçun qaysi usul işlatiladi?",
        options=("data[key]", "data.get(key, None)", "data.pop(key)", "data.find(key)"),
        correct_option_id=1,
        explanation="`dict.get(key, default)` kalit topilmasa xato bermasdan standart qiymatni (masalan `None`) qaytaradi.",
    ),
    PollItem(
        poll_key="quiz_py_async_await",
        poll_type="quiz",
        category="python",
        question="⚡️ Python `asyncio` içida `time.sleep(5)` işlatilsa nima sodir böladi?",
        options=(
            "Faqat bitta vazifa kutadi",
            "Butun event loop 5 soniyaga bloklanadi",
            "Python avtomatik thread oçadi",
            "SyntaxError çiqadi",
        ),
        correct_option_id=1,
        explanation="`time.sleep()` sinxron bloklaydi; `async` kodda `await asyncio.sleep(5)` işlatiş kerak.",
    ),
    PollItem(
        poll_key="quiz_py_gil_io",
        poll_type="quiz",
        category="python",
        question="⚙️ Python GIL asosan qaysi turdagi vazifalarni bir vaqtda parallel bajarişni çeklaydi?",
        options=(
            "Telegram API va HTTP sörovlari",
            "SQLite fayl öqiş",
            "CPU-bound (hisob-kitob) threadlar",
            "async/await korutinalar",
        ),
        correct_option_id=2,
        explanation="GIL CPU-bound Python bytecode bajarilişini çeklaydi; I/O va HTTP kutuş vaqtida böşatiladi.",
    ),
    PollItem(
        poll_key="quiz_py_typing_optional",
        poll_type="quiz",
        category="python",
        question="📌 Python 3.10+ da `Optional[str]` öqilişini qaysi qisqa sintaksis almaştirdi?",
        options=("str | None", "str & None", "str?", "Maybe[str]"),
        correct_option_id=0,
        explanation="Python 3.10 dan beri `str | None` union sintaksisi `Optional[str]` bilan bir xil maʼnoda işlatiladi.",
    ),
    PollItem(
        poll_key="quiz_db_sqlite_sql_injection",
        poll_type="quiz",
        category="sqlite",
        question="🛡 SQLite sörovida SQL Injectionʼdan himoyalaniş uçun qaysi usul töğri?",
        options=(
            "f-string bilan matn qöşiş",
            "Parametrlangan söröv (`?` va tuple)",
            "Satrni `.lower()` qiliş",
            "Baza nomini yaşiriş",
        ),
        correct_option_id=1,
        explanation="Parametrlangan `execute('... WHERE id = ?', (uid,))` kiritmani maʼlumot sifatida ajratadi.",
    ),
    PollItem(
        poll_key="quiz_ai_context_window",
        poll_type="quiz",
        category="ai_engineering",
        question="🧠 `LLM` tizimlarida `Context Window` nimani anglatadi?",
        options=(
            "GPU xotira harorati",
            "Model bir sörövda qabul qila oladigan maksimal token soni",
            "Telegram bot token uzunligi",
            "API javob beriş tezligi (ms)",
        ),
        correct_option_id=1,
        explanation="Context Window — model bir vaqtda öqiy va yarata oladigan kiriş + çiqiş tokenlar çegarasi.",
    ),
    PollItem(
        poll_key="quiz_ai_rag_chunking",
        poll_type="quiz",
        category="ai_engineering",
        question="📚 `RAG` da `chunk_overlap` (qismlar ustma-ust tuşişi) nima uçun kerak?",
        options=(
            "Token narxini nolga tuşiriş",
            "Kesilgan gap va fikr kontekstini yöqotmaslik",
            "Model vaznlarini özgartiriş",
            "Embedding öçiriş",
        ),
        correct_option_id=1,
        explanation="Overlap qöşni qismlar örtasidagi mazmun uzilmasligini taʼminlaydi va qidiruv sifatini oşiradi.",
    ),
    PollItem(
        poll_key="quiz_ai_temperature_zero",
        poll_type="quiz",
        category="ai_engineering",
        question="🎯 Klassifikatsiya yoki JSON çiqarişda `temperature=0` qöyilganda nima böladi?",
        options=(
            "Javob ijodiyroq va tasodifiy böladi",
            "Javob izçilroq va ehtimoli eng yuqori tokenga tayanadi",
            "API bepul işlaydi",
            "Kontekst oynasi 2 barobar oşadi",
        ),
        correct_option_id=1,
        explanation="Past `temperature` tasodifiylikni kamaytirib, aniq format va barqaror javoblarni beradi.",
    ),
    PollItem(
        poll_key="quiz_ai_json_schema",
        poll_type="quiz",
        category="ai_engineering",
        question="🔌 AI javobini regex bilan tozalamasdan qatʼiy tuzilmada olişning eng işonçli yöli qaysi?",
        options=(
            "Uzunroq salomlaşiş yozış",
            "Structured Outputs (`JSON Schema` / `Pydantic`)",
            "Temperatureʼni 2.0 qiliş",
            "Bitta promptni 3 marta yuboriş",
        ),
        correct_option_id=1,
        explanation="Structured Outputs model javobini berilgan `JSON Schema` ga majburan moslab qaytaradi.",
    ),
    PollItem(
        poll_key="quiz_ai_tokens_vs_words",
        poll_type="quiz",
        category="ai_engineering",
        question="⚡️ Özbekça matnlar inglizça matnga nisbatan odatda nega köproq token sarflaydi?",
        options=(
            "Harflari köp bölganda har doim şunday",
            "Köpinça tokenizer inglizça corpusʼda öqitilgan va qöşimçalar bölaklanadi",
            "Unicode taqiqlangani uçun",
            "Server tezligi pastligi sabab",
        ),
        correct_option_id=1,
        explanation="Tokenizer qisqa inglizça ildizlarga moslaşgani sabab özbekça uzun qöşimçali sözlar köp tokenga bölinadi.",
    ),
    PollItem(
        poll_key="quiz_ai_fallback_model",
        poll_type="quiz",
        category="ai_engineering",
        question="🚀 24/7 işlaydigan AI botda asosiy model `429` yoki timeout bersa, eng töğri arxitektura qaysi?",
        options=(
            "Botni töxtatib qöyiş",
            "Retry + timeout + zaxira (Fallback) modelga ötiş",
            "Çeksiz while loop qiliş",
            "API kalitni logga yoziş",
        ),
        correct_option_id=1,
        explanation="Qadam çegaralangan retry va fallback model xizmat uzilişisiz barqaror işlaşni taʼminlaydi.",
    ),
)


REGULAR_POLL_BANK: Tuple[PollItem, ...] = (
    PollItem(
        poll_key="poll_next_code_topic",
        poll_type="regular",
        category="community",
        question="📊 Keyingi amaliy kod posti qaysi mavzuda bölsin?",
        options=(
            "RAG + Qdrant / SQLite",
            "AI Agent + Tool Calling",
            "MCP Server yozış",
            "FastAPI + aiogram deployment",
        ),
    ),
    PollItem(
        poll_key="poll_local_llm_tool",
        poll_type="regular",
        category="community",
        question="💻 Lokal (Open-Weight) model işlatişda qaysi vositadan foydalanasiz?",
        options=(
            "Ollama",
            "LM Studio",
            "vLLM",
            "Faqat Pullik API",
        ),
    ),
    PollItem(
        poll_key="poll_vector_db_choice",
        poll_type="regular",
        category="community",
        question="📚 RAG loyihalarida qaysi vektor qidiruv yeçimini afzal körasiz?",
        options=(
            "Qdrant",
            "pgvector (PostgreSQL)",
            "Chroma / SQLite VSS",
            "Hali RAG qilmadim",
        ),
    ),
    PollItem(
        poll_key="poll_deploy_platform",
        poll_type="regular",
        category="community",
        question="🚀 Telegram bot va FastAPI servislarini qayerda deploy qilasiz?",
        options=(
            "Railway / Render",
            "VPS (Ubuntu + Docker)",
            "Cloudflare / Serverless",
            "Hozirça faqat localhost",
        ),
    ),
    PollItem(
        poll_key="poll_ai_coding_tool",
        poll_type="regular",
        category="community",
        question="🛠 Kundalik dasturlaşda eng köp işlatadigan AI vositangiz?",
        options=(
            "Cursor",
            "VS Code + Copilot / agentlar",
            "Terminal CLI agentlari",
            "Asosan qölda yozaman",
        ),
    ),
    PollItem(
        poll_key="poll_primary_api_provider",
        poll_type="regular",
        category="community",
        question="⚡️ AI loyihangizda qaysi LLM API provayderdan köproq foydalanasiz?",
        options=(
            "Google Gemini API",
            "OpenAI / GPT",
            "Anthropic Claude",
            "Open-Weight / OpenRouter",
        ),
    ),
    PollItem(
        poll_key="poll_content_format_pref",
        poll_type="regular",
        category="community",
        question="📌 Kanalda sizga qaysi format köproq foydali?",
        options=(
            "Qisqa Python kod bloklari",
            "Arxitektura va RAG tahlili",
            "Haftalik AI Dayjest",
            "Interaktiv Quiz va sörovnomalar",
        ),
    ),
    PollItem(
        poll_key="poll_biggest_ai_bottleneck",
        poll_type="regular",
        category="community",
        question="⚙️ AI botlarni Productionʼga çiqarişda siz uçun eng qiyin qism nima?",
        options=(
            "Javob sifati va hallucination",
            "Latency va API xarajati",
            "Xavfsizlik (Prompt Injection)",
            "24/7 monitoring va loglar",
        ),
    ),
)


def _format_plain_poll_text(text: str) -> str:
    """Apply New Uzbek Latin transliteration while protecting inline backtick code, then remove backticks."""
    converted = to_new_uzbek_alphabet(text or "")
    # Remove markdown backticks because Telegram send_poll uses plain text
    cleaned = re.sub(r"`([^`\n]+)`", r"\1", converted)
    return re.sub(r"\s+", " ", cleaned).strip()


def normalize_poll_item(item: PollItem) -> PollItem:
    """Return a copy of PollItem normalized to strict New Uzbek Latin plain text."""
    return PollItem(
        poll_key=item.poll_key,
        poll_type=item.poll_type,
        question=_format_plain_poll_text(item.question),
        options=tuple(_format_plain_poll_text(opt) for opt in item.options),
        correct_option_id=item.correct_option_id,
        explanation=_format_plain_poll_text(item.explanation) if item.explanation else None,
        code_snippet_html=item.code_snippet_html,
        category=item.category,
    )


def _check_poll_text_alphabet(raw_text: str) -> List[str]:
    """Check Uzbek alphabet while masking inline backtick code expressions (e.g. `dict.get()`)."""
    masked = re.sub(r"`[^`\n]+`", " ", raw_text or "")
    return check_new_uzbek_alphabet_issues(masked)


def validate_poll_item(item: PollItem) -> Tuple[bool, List[str]]:
    """Validate Telegram Bot API constraints and New Uzbek Latin orthography for a poll/quiz."""
    issues: List[str] = []

    if item.poll_type not in ("quiz", "regular"):
        issues.append(f"Notöğri poll turi: {item.poll_type}")

    normalized = normalize_poll_item(item)

    if not normalized.question:
        issues.append("Savol matni böş")
    elif len(normalized.question) > POLL_QUESTION_LIMIT:
        issues.append(f"Savol {POLL_QUESTION_LIMIT} belgilik limitdan oşib ketdi ({len(normalized.question)})")

    if item.poll_type == "quiz" and len(normalized.options) != 4:
        issues.append(f"Quizda aniq 4 ta variant bölişi kerak (hozir {len(normalized.options)})")
    elif not (2 <= len(normalized.options) <= 10):
        issues.append(f"Variantlar soni 2..10 oraliğida bölişi kerak (hozir {len(normalized.options)})")

    seen_opts: set[str] = set()
    for idx, opt in enumerate(normalized.options):
        if not opt:
            issues.append(f"{idx}-variant böş")
        elif len(opt) > POLL_OPTION_LIMIT:
            issues.append(f"{idx}-variant {POLL_OPTION_LIMIT} belgilik limitdan oşdi ({len(opt)})")
        low = opt.lower()
        if low in seen_opts:
            issues.append(f"Takroriy variant topildi: {opt}")
        seen_opts.add(low)

    if item.poll_type == "quiz":
        if item.correct_option_id is None or not (0 <= item.correct_option_id < len(normalized.options)):
            issues.append("Quiz uçun correct_option_id 0..3 oraliğida bölişi kerak")
        if not normalized.explanation:
            issues.append("Quiz uçun explanation matni majburiy")
        elif len(normalized.explanation) > POLL_EXPLANATION_LIMIT:
            issues.append(
                f"Quiz explanation {POLL_EXPLANATION_LIMIT} belgilik limitdan oşdi ({len(normalized.explanation)})"
            )

    # New Uzbek Latin check on original backtick-masked prose so inline code doesn't false-positive
    for field_name, raw_val in (
        ("question", item.question),
        *[("option", o) for o in item.options],
        *((("explanation", item.explanation),) if item.explanation else ()),
    ):
        for alpha_err in _check_poll_text_alphabet(raw_val):
            issues.append(f"{field_name}: {alpha_err}")

    return len(issues) == 0, issues


def get_poll_bank(poll_type: str) -> Tuple[PollItem, ...]:
    """Return the curated bank for 'quiz' or 'regular' polls."""
    if poll_type == "quiz":
        return QUIZ_BANK
    if poll_type == "regular":
        return REGULAR_POLL_BANK
    raise ValueError(f"Unsupported poll_type: {poll_type}")


def pick_next_unsent_poll(
    poll_type: str,
    sent_keys: set[str],
    sent_questions: set[str],
) -> Optional[PollItem]:
    """Select the next unsent poll/quiz item from the bank, never repeating sent items."""
    for raw_item in get_poll_bank(poll_type):
        normalized = normalize_poll_item(raw_item)
        if raw_item.poll_key in sent_keys:
            continue
        if normalized.question.strip().lower() in sent_questions:
            continue
        return normalized
    return None


def format_poll_preview_html(item: PollItem) -> str:
    """Format a clean owner preview message showing question, options, answer, and explanation."""
    normalized = normalize_poll_item(item)
    header = "🧩 <b>Quiz Preview (<code>type=&quot;quiz&quot;</code>)</b>" if normalized.poll_type == "quiz" else (
        "📊 <b>Jamoa Sörovnomasi Preview (<code>type=&quot;regular&quot;</code>)</b>"
    )
    lines = [
        header,
        f"🔑 <b>ID:</b> <code>{html.escape(normalized.poll_key)}</code>",
        "",
        f"❓ <b>Savol:</b> {html.escape(normalized.question)}",
        "",
    ]
    for idx, opt in enumerate(normalized.options):
        marker = "✅" if (normalized.poll_type == "quiz" and idx == normalized.correct_option_id) else "▫️"
        lines.append(f"{marker} {idx + 1}. {html.escape(opt)}")
    if normalized.poll_type == "quiz" and normalized.explanation:
        lines.append("")
        lines.append(f"💡 <b>Izoh ({len(normalized.explanation)}/{POLL_EXPLANATION_LIMIT}):</b> {html.escape(normalized.explanation)}")
    return "\n".join(lines)


def format_poll_results_html(summary: Optional[dict[str, Any]]) -> str:
    """Format Saturday regular poll vote counts, percentages, and winner in New Uzbek Latin HTML."""
    if not summary:
        return "⚠️ Hali kanalga yuborilgan Şanba sörovnomasi topilmadi."

    lines = [
        "📊 <b>Şanba Sörovnomasi Natijalari</b>",
        f"❓ <b>Savol:</b> {html.escape(str(summary['question']))}",
        f"👥 <b>Jami ovoz berganlar:</b> <code>{int(summary['total_voters'])}</code>",
        "",
    ]

    winner_indices = {w["index"] for w in summary.get("winners", [])}
    for row in summary.get("rows", []):
        marker = "🏆" if row["index"] in winner_indices else "▫️"
        lines.append(
            f"{marker} {html.escape(str(row['text']))} — "
            f"<b>{int(row['votes'])}</b> ovoz (<code>{float(row['percent']):.1f}%</code>)"
        )

    lines.append("")
    winners = summary.get("winners", [])
    if not winners:
        lines.append("ℹ️ Hozirça ovozlar qayd etilmagan (<code>@dp.poll()</code> update kelganda yangilanadi).")
    elif summary.get("is_tie"):
        names = ", ".join(html.escape(str(w["text"])) for w in winners)
        pct = float(winners[0]["percent"])
        lines.append(
            f"🤝 <b>Durang:</b> {names} (har biri {int(winners[0]['votes'])} ovoz, <code>{pct:.1f}%</code>)"
        )
    else:
        win = winners[0]
        lines.append(
            f"🥇 <b>Ğolib mavzu:</b> <b>{html.escape(str(win['text']))}</b> "
            f"({int(win['votes'])} ovoz, <code>{float(win['percent']):.1f}%</code>)"
        )
    return "\n".join(lines)


async def send_poll_to_channel(
    bot: Any,
    chat_id: Any,
    item: PollItem,
) -> Any:
    """Send a Telegram Poll or Quiz to a channel (`is_anonymous=True` required for channels)."""
    normalized = normalize_poll_item(item)
    ok, issues = validate_poll_item(item)
    if not ok:
        raise ValueError(f"Poll validatsiyadan ötmadi: {', '.join(issues)}")

    if normalized.code_snippet_html:
        await bot.send_message(
            chat_id=chat_id,
            text=normalized.code_snippet_html,
            parse_mode="HTML",
        )

    kwargs: dict[str, Any] = {
        "chat_id": chat_id,
        "question": normalized.question,
        "options": list(normalized.options),
        "type": normalized.poll_type,
        "is_anonymous": True,
    }
    if normalized.poll_type == "quiz":
        kwargs["correct_option_id"] = normalized.correct_option_id
        kwargs["explanation"] = normalized.explanation

    return await bot.send_poll(**kwargs)
