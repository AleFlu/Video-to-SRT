"""
translation.py — Traduzione dei sottotitoli a blocchi, indipendente dal modello.

Design in ``docs/superpowers/specs/2026-12-01-traduzione-design.md``. I tempi vengono dai
sottotitoli nella lingua originale e non cambiano mai: ogni sottotitolo tradotto eredita
inizio e fine del suo originale. Qui c'è solo la parte che non dipende dal motore:

- il limite di caratteri di ogni sottotitolo (``char_budget``);
- il prompt con le righe numerate e quello per accorciare una riga;
- la lettura della risposta (``parse_numbered``): valida solo con i numeri 1..N esatti;
- il ciclo a blocchi (``translate_cues``): se il numero di righe non torna il blocco si
  dimezza; le righe troppo lunghe si richiedono una volta, più corte.

Il motore è una funzione ``complete(prompt) -> risposta``: llama.cpp nell'app, una
funzione finta nei test. Il prompt è in inglese, perché Gemma segue meglio le istruzioni
in inglese.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from PySide6.QtCore import QLocale

from core.constants import MIXED_LANGUAGE
from core.subtitle_layout import dialogue_text, is_dialogue
from core.transcription_config import ReadabilityLimits

LANGUAGE_NAMES: Dict[str, str] = {
    "en": "English", "it": "Italian", "es": "Spanish", "fr": "French", "de": "German",
}

# Versione delle istruzioni: cambiandole, le traduzioni in cache fatte con quelle vecchie
# non si riusano (core.translate_project.cache_context). 3: si accorcia ogni riga oltre il
# limite e nei film le frasi spezzate si traducono intere
PROMPT_VERSION = 3

# Righe già tradotte passate come contesto a ogni blocco
CONTEXT_LINES = 10

# Si accorcia ogni riga oltre il limite: l'editor le segna tutte come errore (con il 10 % di
# tolleranza 6 righe su 50 di un dialogo restavano segnate senza essere mai accorciate).
# Le richieste sono comunque una per blocco
CONDENSE_TOLERANCE = 1.0

# Regole "via di mezzo" scelte dall'utente dopo la prova a orecchio (fase 0): senso dei
# modi di dire, parolacce solo dove l'originale le ha e suonano naturali, "tu" tra amici
STYLE_RULES: Tuple[str, ...] = (
    "- Translate the meaning, not word for word: render idioms, slang and figures of speech "
    "with the natural expression an Italian speaker would use.",
    "- Keep the tone of each line. Where the original swears, decide by the meaning: if a "
    "natural Italian swear word fits the sentence, use it; if not, use a strong but "
    "non-vulgar expression with the same meaning. Never add swear words the original does "
    "not have, and never censor words with asterisks.",
    "- Characters who know each other use informal 'tu'.",
)

_NUMBERED = re.compile(r"^\s*(\d+)[.)]\s*(?:\[max \d+\]\s*)?(.*?)\s*$")
_LEADING_NUMBER = re.compile(r"^\s*(?:\d+[.)]\s*)?(?:\[max \d+\]\s*)?")
_LABEL = re.compile(r"^(?:shortened\s+)?subtitle\s*:\s*", re.IGNORECASE)


@dataclass
class TranslationStats:
    """Conti di una traduzione, per le misure della prova e per il log."""
    blocks: int = 0               # blocchi richiesti (prima di eventuali dimezzamenti)
    blocks_ok_first: int = 0      # blocchi con il numero di righe giusto al primo colpo
    splits: int = 0               # dimezzamenti per numero di righe sbagliato
    condense_requests: int = 0    # richieste di accorciare (una per blocco)
    over_budget: int = 0          # righe rimaste più lunghe del limite


def _name(code: str) -> str:
    """Nome inglese della lingua (qualunque lingua di Whisper che Qt conosce); "auto"
    (lingua dell'originale non nota: SRT importato tradotto con "Automatica") diventa
    "the original language", un video in più lingue "the original languages"."""
    if code == "auto":
        return "the original language"
    if code == MIXED_LANGUAGE:
        return "the original languages"
    if code in LANGUAGE_NAMES:
        return LANGUAGE_NAMES[code]
    language = QLocale(code).language()
    if language == QLocale.Language.C:
        return code
    return QLocale.languageToString(language)


def _flat(text: str) -> str:
    """Una riga sola: gli a capo (dialoghi, righe del sottotitolo) diventano spazi."""
    return " ".join(text.split())


def char_budget(duration: float, limits: ReadabilityLimits) -> int:
    """Caratteri al massimo per un sottotitolo di ``duration`` secondi: il più stretto tra
    lo spazio del formato (righe × caratteri per riga) e la velocità di lettura massima."""
    space = limits.max_lines * limits.max_chars_per_line
    reading = math.floor(max(0.0, duration) * limits.max_cps)
    return max(1, min(space, reading))


def build_prompt(lines: Sequence[str], budgets: Sequence[int], source_lang: str,
                 target_lang: str, context: Sequence[str] = (),
                 glossary: Sequence[str] = ()) -> str:
    """Prompt per tradurre un blocco di sottotitoli numerati, con il limite di ognuno."""
    n = len(lines)
    rules = [
        f"- Return exactly {n} lines, numbered 1 to {n}, one per subtitle, in the same order.",
        "- Never merge or split subtitles. If a sentence continues in the next subtitle, "
        "translate it so it continues there too.",
        "- Keep each line within the character limit shown in brackets; condense like a "
        "professional subtitler when needed.",
    ]
    rules.extend(STYLE_RULES)
    if source_lang in ("auto", MIXED_LANGUAGE):
        rules.append(f"- If a subtitle is already in {_name(target_lang)}, return it "
                     "unchanged.")
    if glossary:
        rules.append(f"- Keep these terms unchanged: {', '.join(glossary)}")
    rules.append("- Output only the numbered lines.")
    parts = [f"Translate these {n} numbered subtitles from {_name(source_lang)} to "
             f"{_name(target_lang)}.", "Rules:", *rules, ""]
    if context:
        parts += ["Previous subtitles, already translated (context only, do not output them):",
                  *(_flat(c) for c in context), ""]
    parts.append("Subtitles:")
    parts += [f"{i}. [max {b}] {_flat(t)}" for i, (t, b) in enumerate(zip(lines, budgets), 1)]
    return "\n".join(parts)


def build_condense_block_prompt(sources: Sequence[str], translations: Sequence[str],
                                budgets: Sequence[int], target_lang: str) -> str:
    """Prompt per accorciare in una sola richiesta le righe tradotte di un blocco che
    superano il loro limite, ognuna con il suo originale."""
    n = len(translations)
    parts = [f"Shorten these {n} {_name(target_lang)} subtitles, each to the character limit "
             "in brackets, keeping the meaning and the tone of the original."]
    for i, (src, tr, b) in enumerate(zip(sources, translations, budgets), 1):
        parts.append(f"{i}. [max {b}] {_flat(tr)}")
        parts.append(f"   Original: {_flat(src)}")
    parts.append(f"Return exactly {n} numbered lines. Output only the numbered lines.")
    return "\n".join(parts)


def _entries(reply: str) -> List[Tuple[int, str]]:
    """Le righe numerate della risposta, in ordine, come (numero, testo). Una riga non
    numerata tra due numerate (dialogo, risposta andata a capo) si unisce a quella prima;
    quelle prima della prima numerata e dopo l'ultima (preamboli, saluti) si scartano.
    Un "[max N]" ripetuto dal modello si toglie."""
    entries: List[Tuple[int, str]] = []
    pending: List[str] = []
    for line in reply.splitlines():
        m = _NUMBERED.match(line)
        if m:
            if entries and pending:
                k, text = entries[-1]
                entries[-1] = (k, _flat(" ".join([text, *pending])))
            pending = []
            entries.append((int(m.group(1)), m.group(2)))
        elif line.strip():
            pending.append(line.strip())
    return entries


def parse_numbered(reply: str, n: int) -> Optional[List[str]]:
    """Le ``n`` righe tradotte di una risposta, in ordine, oppure None se i numeri non
    sono esattamente 1..n, ognuno una volta."""
    entries = _entries(reply)
    if sorted(k for k, _ in entries) != list(range(1, n + 1)):
        return None
    found = dict(entries)
    return [found[k] for k in range(1, n + 1)]


def _single_line(reply: str) -> str:
    """Ultima risorsa per un blocco da un solo sottotitolo con la numerazione sbagliata:
    la riga 1 se c'è, l'unica riga numerata se è una sola, altrimenti tutta la risposta
    su una riga, senza numero iniziale né "[max N]"."""
    entries = _entries(reply)
    found = dict(reversed(entries))           # a parità di numero vince la prima
    if 1 in found:
        return found[1]
    if len(entries) == 1:
        return entries[0][1]
    return _LEADING_NUMBER.sub("", _flat(reply))


def _clean(line: str) -> str:
    """Una riga accorciata senza l'etichetta "Subtitle:" e senza virgolette intorno."""
    return _LABEL.sub("", line).strip().strip("\"'“”«»").strip()


def _expand(texts: Sequence[str], budgets: Sequence[int]
            ) -> Tuple[List[str], List[int], List[int]]:
    """Le voci da tradurre: un sottotitolo è una voce, un dialogo ("- a\\n- b") una voce
    per battuta, ognuna con metà del limite. Restituisce voci, limiti e, per ogni voce,
    l'indice del sottotitolo a cui appartiene."""
    items: List[str] = []
    limits: List[int] = []
    owner: List[int] = []
    for i, (text, budget) in enumerate(zip(texts, budgets)):
        if is_dialogue(text):
            lines = [ln.strip().lstrip("-–").strip() for ln in text.split("\n") if ln.strip()]
            for line in lines:
                items.append(line)
                limits.append(max(1, budget // len(lines)))
                owner.append(i)
        else:
            items.append(text)
            limits.append(budget)
            owner.append(i)
    return items, limits, owner


def _collapse(texts: Sequence[str], lines: Sequence[str], owner: Sequence[int],
              lo: int = 0, hi: Optional[int] = None) -> List[str]:
    """Le voci tradotte rimesse insieme per sottotitolo (``texts[lo:hi]``): i dialoghi
    con trattino e a capo."""
    hi = len(texts) if hi is None else hi
    parts: Dict[int, List[str]] = {i: [] for i in range(lo, hi)}
    for line, o in zip(lines, owner):
        if lo <= o < hi:
            parts[o].append(line)
    return [dialogue_text(parts[i]) if is_dialogue(texts[i])
            else (parts[i][0] if parts[i] else "") for i in range(lo, hi)]


def translate_cues(texts: Sequence[str], budgets: Sequence[int],
                   complete: Callable[[str], str], *, source_lang: str, target_lang: str,
                   block_size: int = 25, glossary: Sequence[str] = (),
                   on_block: Optional[Callable[[int, int], None]] = None,
                   on_lines: Optional[Callable[[int, List[str]], None]] = None,
                   ) -> Tuple[List[str], TranslationStats]:
    """Traduce ``texts`` a blocchi di ``block_size`` voci: una riga tradotta per
    sottotitolo, nello stesso ordine. Le righe oltre il limite si accorciano con una sola
    richiesta per blocco. Dopo ogni blocco ``on_block(fatti,
    totale)``, in sottotitoli, e ``on_lines(primo, righe)`` con i sottotitoli completati
    da quel blocco (per salvarli subito); un dialogo a cavallo di due blocchi arriva con
    il secondo."""
    items, limits, owner = _expand(texts, budgets)
    total = len(items)
    out: List[str] = []
    stats = TranslationStats()

    def condense(lo: int, lines: List[str]) -> List[str]:
        long = [k for k, line in enumerate(lines)
                if len(line) > limits[lo + k] * CONDENSE_TOLERANCE]
        if long:
            stats.condense_requests += 1
            reply = complete(build_condense_block_prompt(
                [items[lo + k] for k in long], [lines[k] for k in long],
                [limits[lo + k] for k in long], target_lang))
            shorter = parse_numbered(reply, len(long))
            for pos, k in enumerate(long):
                candidate = _clean(shorter[pos]) if shorter else ""
                if candidate and len(candidate) < len(lines[k]):
                    lines[k] = candidate
        stats.over_budget += sum(1 for k, line in enumerate(lines)
                                 if len(line) > limits[lo + k] * CONDENSE_TOLERANCE)
        return lines

    def run(lo: int, hi: int, first: bool) -> None:
        prompt = build_prompt(items[lo:hi], limits[lo:hi], source_lang, target_lang,
                              context=out[-CONTEXT_LINES:], glossary=glossary)
        reply = complete(prompt)
        lines = parse_numbered(reply, hi - lo)
        if lines is None and hi - lo > 1:
            stats.splits += 1
            mid = (lo + hi) // 2
            run(lo, mid, False)
            run(mid, hi, False)
            return
        if lines is None:
            lines = [_single_line(reply)]
        elif first:
            stats.blocks_ok_first += 1
        out.extend(condense(lo, list(lines)))

    reported = 0
    for lo in range(0, total, max(1, block_size)):
        hi = min(total, lo + max(1, block_size))
        stats.blocks += 1
        run(lo, hi, True)
        done = owner[len(out)] if len(out) < total else len(texts)
        if on_lines and done > reported:
            on_lines(reported, _collapse(texts, out, owner, reported, done))
        reported = max(reported, done)
        if on_block:
            on_block(done, len(texts))
    return _collapse(texts, out, owner), stats
