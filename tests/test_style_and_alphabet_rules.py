"""Tests verifying STYLE_AND_ALPHABET_RULES and mandatory New Uzbek Latin post-processing."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from aiogram import Bot, Dispatcher
from aiogram.methods import SendMessage
from aiogram.types import Chat, Message, Update, User

from assistant.config import Settings
from assistant.handlers import build_router
from assistant.html_formatter import (
    check_new_uzbek_alphabet_issues,
    to_new_uzbek_alphabet,
)
from assistant.prompts import (
    DM_STYLE_AND_ALPHABET_RULES,
    STYLE_AND_ALPHABET_RULES,
    build_channel_post_prompt,
    build_comment_reply_prompt,
    build_special_channel_post_prompt,
    build_system_prompt,
    build_weekly_digest_prompt,
)
from assistant.service import Assistant, enforce_new_uzbek_post_processing
from tests.conftest import FakeGenerator, RecordingSession


class _MountedRecordingSession(RecordingSession):
    async def make_request(self, bot, method, timeout=None):
        res = await super().make_request(bot, method, timeout=timeout)
        if isinstance(res, Message):
            return res.as_(bot)
        return res


def test_style_and_alphabet_rules_contains_required_directives():
    for expected in (
        "oʻ/o' → ö",
        "gʻ/g' → ğ",
        "sh → ş",
        "ch → ç",
        "Ö ö, Ğ ğ, Ş ş, Ç ç, ʼ",
        "Aniqlik, Tuşunarlilik, Konkretlik, Uslub",
        '"siz"',
        "inqilobiy",
        "misli ko'rilmagan",
        "salohiyatni ochadi",
        "muhim qadam",
        "chuqur sho'ng'ish",
        "Bu X emas, bu Y",
        "Nafaqat X, balki Y ham",
        "Shuni ta'kidlash kerakki",
        "Xulosa qilib aytganda",
        "metaforalar",
        "röyxatbozlik",
        "@username",
        "/buyruqlar",
    ):
        assert expected in STYLE_AND_ALPHABET_RULES


def test_all_uzbek_prompt_builders_include_central_rules():
    dm_sys = build_system_prompt("Ism: Jaloliddin", "2026-12-17 23:20:00")
    chan_sys, _ = build_channel_post_prompt("Profil", "RAG asoslari", "2026-12-17 20:00:00")
    spec_sys, _ = build_special_channel_post_prompt("Profil", "Router", "code", "2026-12-18")
    digest_sys, _ = build_weekly_digest_prompt("Profil", 1, "Manba konteksti")
    comment_sys, _ = build_comment_reply_prompt("Profil", "Post", "Savol", "Ali")

    for name, prompt in (
        ("channel", chan_sys),
        ("special", spec_sys),
        ("digest", digest_sys),
        ("comment", comment_sys),
    ):
        assert STYLE_AND_ALPHABET_RULES in prompt, f"{name} prompt missing STYLE_AND_ALPHABET_RULES"
    assert DM_STYLE_AND_ALPHABET_RULES in dm_sys


def test_to_new_uzbek_alphabet_protects_code_urls_handles_and_commands():
    raw = (
        "Oʻzbekcha va o'qish, gʻoya hamda g'alaba, shuningdek chiroyli SHAHAR va CHOY. "
        "Botda /preview_post, /show_status va /check_bot ishlaydi; "
        "@shohruh_channel hamda #chorshanba_tech ga qarang: "
        "https://github.com/Jaloliddin2010/search_docs\n"
        "Inline kod: `check_status(\"o'zbekcha sh ch\")`\n"
        "```python\n"
        "def check_sh(msg='oʻzbekcha ch'):\n"
        "    return msg\n"
        "```"
    )
    # 1. Raw markdown preserved (for DM / plain text)
    plain_conv = to_new_uzbek_alphabet(raw, preserve_fenced_markdown=True)
    assert "Özbekça va öqiş" in plain_conv
    assert "ğoya hamda ğalaba" in plain_conv
    assert "şuningdek çiroyli ŞAHAR va ÇOY" in plain_conv
    assert "/preview_post" in plain_conv
    assert "/show_status" in plain_conv
    assert "/check_bot" in plain_conv
    assert "@shohruh_channel" in plain_conv
    assert "#chorshanba_tech" in plain_conv
    assert "https://github.com/Jaloliddin2010/search_docs" in plain_conv
    assert '`check_status("o\'zbekcha sh ch")`' in plain_conv
    assert "```python\ndef check_sh(msg='oʻzbekcha ch'):\n    return msg\n```" in plain_conv

    # 2. Channel HTML mode converts fenced block to <pre><code> while keeping code untouched
    html_conv = to_new_uzbek_alphabet(raw, preserve_fenced_markdown=False)
    assert '<pre><code class="language-python">' in html_conv
    assert "def check_sh(msg='oʻzbekcha ch'):" in html_conv
    assert "/show_status" in html_conv
    assert check_new_uzbek_alphabet_issues(html_conv) == []


@pytest.mark.asyncio
async def test_mandatory_post_processing_on_all_gemini_outputs_and_preview_post(tmp_path: Path):
    settings = Settings(
        owner_id=5405236345,
        bot_token="123456:ABC-DEF",
        data_dir=tmp_path,
        profile_path=tmp_path / "profile.md",
        channel_id="-1002343989996",
    )
    (tmp_path / "profile.md").write_text("Ism: Jaloliddin\n", encoding="utf-8")

    legacy_uz = (
        "Oʻzbekcha shahar boʻyicha gʻoya: /show_status va @shohruh_dev #chorshanba "
        "https://example.com/search\n"
        "```python\n"
        "print('oʻzbekcha sh ch')\n"
        "```"
    )
    legacy_comment = "Rahmat, o'rganishda davom eting! Yaxshi savol."
    russian_reply = "Здравствуйте! Расскажите подробнее о задаче."

    gen = FakeGenerator(
        responses=[
            legacy_uz,       # generate_channel_post
            legacy_uz,       # generate_special_channel_post
            legacy_uz,       # generate_weekly_digest
            legacy_comment,  # generate_comment_reply
            legacy_uz,       # /preview_post E2E
        ]
    )
    assistant = Assistant(settings, gen)

    p_chan = await assistant.generate_channel_post("Test")
    p_spec = await assistant.generate_special_channel_post("Test", "code", "2026-12-18")
    p_dig = await assistant.generate_weekly_digest(1, "ctx")
    p_com = await assistant.generate_comment_reply("Post", "Zo'r!", "Ali")

    for out in (p_chan, p_spec, p_dig):
        assert "Özbekça şahar böyiça ğoya" in out
        assert "/show_status" in out
        assert "@shohruh_dev" in out
        assert "#chorshanba" in out
        assert "https://example.com/search" in out
        assert "print('oʻzbekcha sh ch')" in out

    assert p_com == "Rahmat, örganişda davom eting! Yaxşi savol."

    # /preview_post E2E delivers post-processed New Uzbek Latin
    session = _MountedRecordingSession()
    bot = Bot(token=settings.bot_token, session=session)
    dp = Dispatcher()
    dp.include_router(build_router(assistant))
    await dp.feed_update(
        bot,
        Update(
            update_id=1,
            message=Message(
                message_id=10,
                date=datetime.now(),
                chat=Chat(id=settings.owner_id, type="private"),
                from_user=User(id=settings.owner_id, is_bot=False, first_name="Owner"),
                text="/preview_post Yangi mavzu",
            ),
        ),
    )
    sent_texts = [r.text for r in session.requests if isinstance(r, SendMessage)]
    assert any("Özbekça şahar böyiça ğoya" in t and "/show_status" in t for t in sent_texts)

    # Russian DM reply must NOT be transliterated to Latin, Uzbek Cyrillic IS converted
    assert enforce_new_uzbek_post_processing(russian_reply) == russian_reply
    assert enforce_new_uzbek_post_processing("Ўзбекча яхши жавоб") == "Özbekça yaxşi javob"


@pytest.mark.asyncio
async def test_channel_post_code_block_is_optional_for_analysis_and_auto_scheduler(tmp_path: Path):
    from unittest.mock import AsyncMock, MagicMock

    from assistant.db import ContentQueueDB
    from assistant.scheduler import DailyChannelScheduler

    chan_sys, chan_usr = build_channel_post_prompt(
        "Profil",
        "AI trendlar tahlili",
        "2026-12-18 20:00:00",
    )
    assert "kod bloki majburiy emas" in chan_sys.lower()
    assert "yangilik, tahlil, trend yoki nazariy" in chan_sys.lower()
    assert "sunʼiy kod qöşma" in chan_sys.lower()
    assert "Post turi: auto" in chan_usr
    assert "sunʼiy kod qöşma" in chan_usr
    assert "kod bloki bilan yoz" not in chan_usr.lower()

    article_sys, article_usr = build_special_channel_post_prompt(
        "Profil",
        "Context Engineering vs Prompt Engineering",
        "article",
        "2026-12-12",
    )
    assert "kod bloki majburiy emas" in article_sys.lower()
    assert "Post turi: article" in article_usr
    assert "post_type=code" not in article_usr

    code_sys, code_usr = build_special_channel_post_prompt(
        "Profil",
        ".env dan kalit öqiş",
        "code",
        "2026-12-10",
    )
    assert "kod bloki majburiy emas" in code_sys.lower()
    assert "post_type=code" in code_usr

    # Scheduler 20:00 publish_next() must accept a valid analysis post WITHOUT code block (source='gemini')
    db = ContentQueueDB(tmp_path / "optional_code.db")
    bot = MagicMock()
    sent_msg = MagicMock()
    sent_msg.message_id = 42
    bot.send_message = AsyncMock(return_value=sent_msg)

    analysis_post = (
        "⚡️ <b>AI bozorida agentlar yönaalişi</b>\n\n"
        "🧠 Qisqa muhandislik tahlili:\n"
        "— 📌 Biznes endi oddiy demo emas, barqaror natija talab qilyapti.\n"
        "— ⚙️ Xarajat va keçikişni nazorat qiliş asosiy mezonga aylandi.\n\n"
        "🚀 Sizningça, qaysi sohada avtomatlaştiriş eng tez samara beradi? 👇\n\n"
        "#ai_engineering #python #build_in_public"
    )
    assistant = MagicMock()
    assistant.channel_store.channel_id = "@Jumanazarov_Coder"
    assistant.generate_channel_post = AsyncMock(return_value=analysis_post)

    sched = DailyChannelScheduler(bot=bot, assistant=assistant, owner_id=123456, db=db)
    ok, msg, data = await sched.publish_next(use_ai=True)
    assert ok is True, msg
    assert data is not None
    assert data["source"] == "gemini"
    sent_html = bot.send_message.call_args_list[0].kwargs["text"]
    assert "<pre>" not in sent_html
    assert check_new_uzbek_alphabet_issues(sent_html) == []


def test_dm_system_prompt_understands_typos_slang_and_dialects():
    prompt = build_system_prompt("Ism: Jaloliddin", "2026-12-19 22:40:00")
    for sample in (
        "kn",
        "shudna",
        "yzoadi",
        "kk",
        "hm",
        "qvosz",
        "nm",
        "bosa",
        "qachon bosa",
        "salom qalesz",
        "bot kered",
        "nech pul",
    ):
        assert sample in prompt, f"Missing shorthand example: {sample}"
    assert "tushunmadim" in prompt.lower()
    assert "latin or cyrillic" in prompt.lower()
    assert "dialect" in prompt.lower()
    assert DM_STYLE_AND_ALPHABET_RULES in prompt


def test_dm_prompt_no_repeat_greeting_and_profile_warm_examples():
    profile_text = Path("profile.md").read_text(encoding="utf-8")
    prompt = build_system_prompt(profile_text, "2026-12-20 09:30:00")
    assert "chat history" in prompt.lower()
    assert "'Salom!'" in prompt
    assert "'Assalomu alaykum!'" in prompt
    assert "darhol savolga javob ber" in prompt
    assert (
        "Yaxşimisz! Albatta, biznesingiz uçun zor bot yoki CRM qilib beraman. "
        "Nima vazifani avtomatlaştirmoqçisiz? 😊"
    ) in prompt
    assert (
        "Avvalgi işlarimni Telegram kanalimdan (https://t.me/Jumanazarov_Coder) "
        "yoki GitHub profilimdan (https://github.com/jumanazarov-coder) "
        "körib çiqişingiz mumkin, bemalol yozavering! 🚀"
    ) in prompt


def test_dm_prompt_restricts_skip_and_replies_to_short_messages():
    profile_text = Path("profile.md").read_text(encoding="utf-8")
    prompt = build_system_prompt(profile_text, "2026-12-30 10:45:00")
    low = prompt.lower()

    assert "Òzi wun gòrmaka arinb durvadim" in prompt
    assert "erinib turuvdim" in prompt
    assert "never return [[ask_owner]] for casual everyday chat" in low
    assert "never return [skip] for normal or short text messages" in low
    for short_msg in ('"salom"', '"assalomu alaykum"', '"qalaysiz"', '"narxi?"'):
        assert short_msg in low, f"Missing short-message guard: {short_msg}"
    assert "spam" in low
    assert "emoji/sticker-only" in low
    assert '"rahmat" / "xayr"' in low

    # Gibberish / unintelligible text must ask to rephrase instead of [[ASK_OWNER]]
    assert '"aloo ef gr"' in low
    assert '"asdf"' in low
    assert "Uzr, xabaringizni yaxshi tushunmadim. Qaytadan aniqroq yozib yuborasizmi?" in prompt
    assert "do not disturb the owner" in low

    # Standard Uzbek Latin rules in DM system prompt (no Turkish letters outside profile/rules quote)
    dm_without_profile = build_system_prompt("Ism: Jaloliddin", "2026-12-30 10:45:00")
    instructions_part = dm_without_profile.split(DM_STYLE_AND_ALPHABET_RULES)[0]
    for bad in ("ş", "ç", "ğ", "ö", "ü", "ı", "Ş", "Ç", "Ğ", "Ö", "Ü", "İ"):
        assert bad not in instructions_part, f"Turkish letter {bad!r} found in DM instructions"
