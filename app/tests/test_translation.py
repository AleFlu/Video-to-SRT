"""
test_translation.py — Traduzione a blocchi (``core.translation``): limite di caratteri,
prompt numerato, lettura della risposta del modello, dimezzamento dei blocchi e
condensazione. Il modello è sempre finto.
"""

from __future__ import annotations

import pytest

from core.transcription_config import ReadabilityLimits
from core.translation import build_prompt, char_budget, parse_numbered, translate_cues


def test_char_budget_takes_the_tighter_limit():
    film = ReadabilityLimits()                          # 2 × 42, max_cps 20
    assert char_budget(2.0, film) == 40                 # 2 s × 20 cps
    assert char_budget(5.0, film) == 84                 # 2 righe × 42
    assert char_budget(5.0, film.with_format("reel")) == 32
    assert char_budget(0.0, film) == 1                  # mai zero


def test_prompt_numbers_lines_with_limits_and_context():
    p = build_prompt(["Hello there.", "♪"], [40, 12], "en", "it",
                     context=["Ciao."], glossary=["Netflix"])
    assert "1. [max 40] Hello there." in p and "2. [max 12] ♪" in p
    assert "from English to Italian" in p and "Netflix" in p and "Ciao." in p


def test_prompt_flattens_dialogue_lines_and_skips_empty_sections():
    p = build_prompt(["- Hi.\n- Hey."], [40], "en", "it")
    assert "1. [max 40] - Hi. - Hey." in p
    assert "unchanged" not in p and "Previous subtitles" not in p


def test_parse_ignores_chatter_and_echoed_limits():
    reply = "Here are the translations:\n1. [max 40] Ciao a tutti.\n2) ♪\nHope this helps!"
    assert parse_numbered(reply, 2) == ["Ciao a tutti.", "♪"]


@pytest.mark.parametrize("reply", [
    "11. Ciao.\n12. ♪",                 # numerazione che continua il contesto
    "1. Ciao.",                          # ne manca uno
    "1. Ciao.\n1. Di nuovo.\n2. ♪",      # numero doppio
])
def test_parse_rejects_wrong_numbering(reply):
    assert parse_numbered(reply, 2) is None


def test_parse_joins_wrapped_lines_to_the_previous_number():
    """Una riga a capo tra due numerate (dialogo, risposta spezzata) resta nella stessa
    traduzione; si tolgono solo le righe prima della prima e dopo l'ultima."""
    reply = "Ecco:\n1. - Ciao.\n- Ehi.\n2. Ciao a\ntutti\n3. x\nFine."
    assert parse_numbered(reply, 3) == ["- Ciao. - Ehi.", "Ciao a tutti", "x"]


@pytest.mark.parametrize("reply, expected", [
    ("11. Ciao.", "Ciao."),                       # numero sbagliato, una sola riga
    ("1. Ciao.\n2. Extra", "Ciao."),              # continuazione inventata
    ("[max 40] Ciao.", "Ciao."),                  # limite ripetuto senza numero
    ("Ciao\na tutti", "Ciao a tutti"),            # niente numeri: tutta la risposta
])
def test_single_line_fallback_strips_numbers_and_limits(reply, expected):
    lines, _ = translate_cues(["hi"], [40], lambda p: reply, source_lang="en",
                              target_lang="it")
    assert lines == [expected]


@pytest.mark.parametrize("reply", [
    "Here is the shortened subtitle:\n1. breve",
    "1. Subtitle: breve",
    "1. \"breve\"",
])
def test_condense_skips_preamble_label_and_quotes(reply):
    def complete(prompt):
        return "1. " + "x" * 30 if prompt.startswith("Translate") else reply

    lines, stats = translate_cues(["hi"], [20], complete, source_lang="en",
                                  target_lang="it")
    assert lines == ["breve"] and stats.over_budget == 0


def test_wrong_count_splits_the_block_and_keeps_order():
    calls = []

    def complete(prompt):
        calls.append(prompt)
        n = prompt.count("[max ")
        if n > 1 and len(calls) == 1:
            return "1. solo una riga"                    # primo tentativo sbagliato
        first = prompt.split("Subtitles:\n", 1)[1].splitlines()[0].split("] ", 1)[1]
        return "\n".join(f"{i}. it_{first}{i}" for i in range(1, n + 1))

    lines, stats = translate_cues(["a", "b", "c", "d"], [40] * 4, complete,
                                  source_lang="en", target_lang="it", block_size=4)
    assert lines == ["it_a1", "it_a2", "it_c1", "it_c2"]
    assert stats.splits == 1 and stats.blocks_ok_first == 0 and stats.blocks == 1


def test_single_line_fallback_takes_whole_reply():
    lines, _ = translate_cues(["hi"], [40], lambda p: "Ciao\na tutti", source_lang="en",
                              target_lang="it")
    assert lines == ["Ciao a tutti"]


def test_too_long_line_is_condensed_once_then_kept():
    def complete(prompt):
        if prompt.startswith("Translate"):
            return "1. " + "x" * 30
        return "1. " + "y" * 25                          # condensata, ancora troppo lunga

    lines, stats = translate_cues(["hi"], [20], complete, source_lang="en",
                                  target_lang="it")
    assert lines == ["y" * 25] and stats.condense_requests == 1 and stats.over_budget == 1


def test_condensed_line_replaces_only_if_shorter():
    def complete(prompt):
        return "1. " + "x" * 30 if prompt.startswith("Translate") else "\n1. breve\n"

    lines, stats = translate_cues(["hi"], [20], complete, source_lang="en",
                                  target_lang="it")
    assert lines == ["breve"] and stats.over_budget == 0


def test_context_is_last_ten_translated_lines():
    seen = []

    def complete(prompt):
        seen.append(prompt)
        n = prompt.count("[max ")
        return "\n".join(f"{i}. t{len(seen)}_{i}" for i in range(1, n + 1))

    blocks = []
    translate_cues([str(i) for i in range(30)], [40] * 30, complete,
                   source_lang="en", target_lang="it", block_size=15,
                   on_block=lambda done, total: blocks.append((done, total)))
    assert "t1_6" in seen[1] and "t1_5\n" not in seen[1]   # solo le ultime 10 del blocco 1
    assert blocks == [(15, 30), (30, 30)]


def test_prompt_has_middle_way_rules():
    p = build_prompt(["Hi."], [40], "en", "it")
    assert "never censor words with asterisks" in p
    assert "Characters who know each other use informal 'tu'." in p
    assert p.index("informal 'tu'") < p.index("- Output only the numbered lines.")


def test_long_lines_are_condensed_in_one_numbered_request():
    calls = []

    def complete(prompt):
        calls.append(prompt)
        if prompt.startswith("Translate"):
            return "1. " + "x" * 30 + "\n2. corto\n3. " + "y" * 30
        return "1. xx\n2. yy"                      # due righe, nell'ordine chiesto

    lines, stats = translate_cues(["a", "b", "c"], [20, 20, 20], complete,
                                  source_lang="en", target_lang="it")
    assert lines == ["xx", "corto", "yy"] and stats.condense_requests == 1
    assert len(calls) == 2


def test_condense_with_wrong_count_keeps_long_lines():
    def complete(prompt):
        if prompt.startswith("Translate"):
            return "1. " + "x" * 30 + "\n2. " + "y" * 30
        return "1. xx"                              # ne manca una: si tengono le lunghe

    lines, stats = translate_cues(["a", "b"], [20, 20], complete,
                                  source_lang="en", target_lang="it")
    assert lines == ["x" * 30, "y" * 30] and stats.over_budget == 2


def test_line_just_over_the_limit_is_condensed():
    # l'editor segna come errore ogni riga oltre il limite: si accorcia anche di poco
    def complete(prompt):
        return "1. " + ("x" * 22 if prompt.startswith("Translate") else "y" * 20)

    lines, stats = translate_cues(["a"], [20], complete, source_lang="en",
                                  target_lang="it")
    assert lines == ["y" * 20] and stats.condense_requests == 1 and stats.over_budget == 0


def test_line_exactly_at_the_limit_is_not_condensed():
    lines, stats = translate_cues(["a"], [20], lambda p: "1. " + "x" * 20,
                                  source_lang="en", target_lang="it")
    assert lines == ["x" * 20] and stats.condense_requests == 0


def test_dialogue_goes_as_two_items_and_comes_back_as_dialogue():
    seen = []

    def complete(prompt):
        seen.append(prompt)
        return "1. - Ciao.\n2. - Ehi."

    lines, _ = translate_cues(["- Hi.\n- Hey."], [84], complete,
                              source_lang="en", target_lang="it")
    assert "1. [max 42] Hi." in seen[0] and "2. [max 42] Hey." in seen[0]
    assert lines == ["- Ciao.\n- Ehi."]


def test_on_lines_reports_whole_cues_after_each_block():
    seen = []

    def reply(prompt):
        n = prompt.count("[max")
        return "\n".join(f"{i}. t{i}" for i in range(1, n + 1))

    texts = ["a", "- b\n- c", "d"]
    translate_cues(texts, [40, 40, 40], reply, source_lang="en", target_lang="it",
                   block_size=2, on_lines=lambda first, lines: seen.append((first, lines)))
    # il dialogo è a cavallo dei blocchi: arriva intero con il secondo
    assert seen == [(0, ["t1"]), (1, ["- t2\n- t1", "t2"])]


def test_prompt_for_a_video_in_several_languages_keeps_lines_already_in_italian():
    prompt = build_prompt(["Hello.", "Ciao."], [40, 40], "mul", "it")
    assert "from the original languages to Italian" in prompt
    assert "already in Italian, return it unchanged" in prompt
    assert "unchanged" not in build_prompt(["Hello."], [40], "en", "it")


def test_prompt_names_any_whisper_language_not_just_five():
    assert "from Japanese to Italian" in build_prompt(["こんにちは"], [40], "ja", "it")
    assert "from Russian to Italian" in build_prompt(["Привет"], [40], "ru", "it")


def test_prompt_with_unknown_source_language_says_original_language():
    prompt = build_prompt(["Hola."], [40], "auto", "it")
    assert "from the original language to Italian" in prompt
