"""Tests verifying STYLE_AND_ALPHABET_RULES is wired into every Uzbek Gemini prompt builder."""

from __future__ import annotations

from assistant.prompts import (
    STYLE_AND_ALPHABET_RULES,
    build_channel_post_prompt,
    build_comment_reply_prompt,
    build_special_channel_post_prompt,
    build_system_prompt,
    build_weekly_digest_prompt,
)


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
        ("dm", dm_sys),
        ("channel", chan_sys),
        ("special", spec_sys),
        ("digest", digest_sys),
        ("comment", comment_sys),
    ):
        assert STYLE_AND_ALPHABET_RULES in prompt, f"{name} prompt missing STYLE_AND_ALPHABET_RULES"
