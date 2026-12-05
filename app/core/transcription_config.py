"""
transcription_config.py — Configurazione dei parametri di trascrizione (file .vsrtconfig).

Raccoglie in un unico oggetto immutabile tutto ciò che decide il risultato di una
trascrizione:
  - le scelte della schermata iniziale (modello, lingua, filtro VAD, alta precisione,
    beam, riduzione rumore);
  - i parametri di decodifica di faster-whisper (prompt iniziale, temperature, soglie);
  - i parametri del VAD Silero;
  - i limiti di leggibilità dei sottotitoli (caratteri per riga, CPS, durate).

I valori predefiniti di decodifica e VAD sono quelli storici dell'app, tranne il prompt
italiano (vedi ``ITALIAN_PROMPT``). ``engine`` riprende da qui
``ITALIAN_PROMPT`` e ``VAD_PARAMS``; i limiti di leggibilità predefiniti (guida Netflix
italiana) restano in ``core.constants``.

Formato del file (JSON UTF-8):

    {
      "format": "videosrt-config",
      "version": 1,
      "transcription": {"model_size": "large-v3", "language": "it", "vad_filter": true,
                        "high_accuracy": false, "beam_size": 5, "denoise": true,
                        "speakers": "off", "target_language": "it"},
      "decoding": {"initial_prompts": {"it": "..."}, "glossary": ["machine learning", ...],
                   "temperature": [0.0, 0.2, 0.4, 0.6], "patience": 1.0,
                   "no_speech_threshold": 0.5, "log_prob_threshold": -1.2,
                   "compression_ratio_threshold": 2.4, "condition_on_previous_text": false},
      "vad": {"threshold": 0.5, "min_silence_duration_ms": 150, "speech_pad_ms": 100},
      "readability": {"max_chars_per_line": 42, "max_lines": 2, "max_cps": 20.0,
                      "warn_cps": 17.0, "min_duration_s": 0.833, "max_duration_s": 7.0,
                      "min_gap_s": 0.083, "keep_low_confidence_words": true}
    }

Lettura tollerante: campi sconosciuti ignorati, campi mancanti = valori predefiniti.
Un file con ``version`` più recente di quella supportata viene rifiutato. Ogni errore
(file illeggibile, JSON malformato, valore fuori intervallo) è un ``ValueError`` con
messaggio in italiano.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from dataclasses import dataclass, field, fields, replace
from typing import Any, Dict, Iterable, Mapping, Optional, Tuple

from core.constants import (
    MAX_CHARS_PER_LINE, MAX_CPS, MAX_SUBTITLE_DURATION, MIN_GAP_BETWEEN_SUBS,
    MIN_SUBTITLE_DURATION, MIXED_LANGUAGE, WARN_CPS, normalize_language,
)
from core.subtitle_layout import LayoutRules

log = logging.getLogger(__name__)

CONFIG_FORMAT = "videosrt-config"
CONFIG_VERSION = 1
EXTENSION = ".vsrtconfig"
FILE_FILTER = f"Configurazione Video → SRT (*{EXTENSION});;Tutti i file (*.*)"

# Un file di configurazione è piccolo: oltre questa soglia non lo si legge nemmeno
# (evita di caricare in memoria un video scelto per sbaglio).
MAX_FILE_BYTES = 1024 * 1024
MAX_PROMPT_CHARS = 2000
MAX_GLOSSARY_TERMS = 100
MAX_GLOSSARY_TERM_CHARS = 100
AUTO_LANGUAGE = "auto"

# Prompt iniziale per l'italiano. Whisper non segue istruzioni: continua il testo che lo
# precede imitandone lo stile. Per questo il prompt è un esempio di trascrizione scritta come
# la vogliamo (punteggiatura, apostrofi, accenti, "Sì", nomi propri, anglicismi lasciati in
# inglese) e non un elenco di regole. Il prompt precedente, scritto come istruzioni («Trascrizione
# fedele in italiano…»), su audio rumoroso faceva inventare a Whisper la dicitura «Sottotitoli e
# revisione a cura di QTSS» al posto del parlato; misurato con ``tools/benchmark.py --prompt``:
# su FLEURS stesso WER e stessa punteggiatura, sulle clip reali WER 8,8% → 6,9%. Senza prompt
# Whisper traduceva in italiano i tratti in francese.
ITALIAN_PROMPT = (
    "Sì, c'è un'altra cosa da dire. L'uomo è arrivato ieri sera e Marco l'ha cercato su "
    "Google. Com'è andata? Bene, abbiamo parlato del deploy, del framework e dei trend sui "
    "social media. Perché no? È un'idea che può funzionare, però serve più tempo!"
)

# Glossario predefinito: anglicismi e marchi da lasciare in inglese. Passato a
# faster-whisper come ``hotwords``, che (a differenza di initial_prompt) vale per ogni
# finestra di 30 s e non solo per la prima.
DEFAULT_GLOSSARY = (
    "machine learning", "deploy", "framework", "backend", "feature", "ok", "trend",
    "social media", "iPhone", "Google", "npm", "git",
)

# Distanza minima tra due sottotitoli (secondi)
DEFAULT_MIN_GAP_S = MIN_GAP_BETWEEN_SUBS

_LANGUAGE_RE = re.compile(r"^[a-z]{2,3}$")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


# ── Validazione dei singoli valori ────────────────────────────────────────────

def _show(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= 60 else text[:57] + "..."


def _invalid(path: str, expected: str, value: Any) -> ValueError:
    return ValueError(f"Valore non valido per '{path}': {expected} (trovato: {_show(value)})")


def _num(x: float) -> str:
    return f"{x:g}"


def _check_bool(path: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise _invalid(path, "deve essere true o false", value)
    return value


def _check_int(path: str, value: Any, lo: int, hi: int) -> int:
    expected = f"deve essere un numero intero tra {lo} e {hi}"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(path, expected, value)
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise _invalid(path, expected, value)
        value = int(value)
    if not lo <= value <= hi:
        raise _invalid(path, expected, value)
    return value


def _check_float(path: str, value: Any, lo: float, hi: float) -> float:
    expected = f"deve essere un numero tra {_num(lo)} e {_num(hi)}"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(path, expected, value)
    try:
        value = float(value)
    except OverflowError:
        raise _invalid(path, expected, value) from None
    if not math.isfinite(value) or not lo <= value <= hi:
        raise _invalid(path, expected, value)
    return value


def _check_language_code(path: str, value: Any) -> str:
    if not isinstance(value, str) or not _LANGUAGE_RE.match(value.strip().lower()):
        raise _invalid(path, "deve essere un codice lingua di 2-3 lettere (es. \"it\")", value)
    return value.strip().lower()


def _check_prompts(path: str, value: Any) -> Tuple[Tuple[str, str], ...]:
    """Prompt per lingua: oggetto {codice: testo} → coppie ordinate per codice."""
    if isinstance(value, Mapping):
        items: Iterable = value.items()
    elif isinstance(value, (list, tuple)):
        items = value
    else:
        raise _invalid(path, "deve essere un oggetto {codice lingua: testo}", value)
    prompts: Dict[str, str] = {}
    for item in items:
        if not (isinstance(item, (list, tuple)) and len(item) == 2):
            raise _invalid(path, "deve essere un oggetto {codice lingua: testo}", value)
        code = _check_language_code(f"{path} (chiave)", item[0])
        text = item[1]
        if not isinstance(text, str) or len(text) > MAX_PROMPT_CHARS:
            raise _invalid(f"{path}.{code}",
                           f"deve essere un testo di al massimo {MAX_PROMPT_CHARS} caratteri",
                           text)
        prompts[code] = text
    return tuple(sorted(prompts.items()))


# Frase del glossario nella lingua del video: (frase con {} al posto dei termini,
# congiunzione prima dell'ultimo). Le altre lingue, e la lingua incerta, hanno l'elenco con
# la punteggiatura: una frase in un'altra lingua Whisper la ricopia nei sottotitoli.
_GLOSSARY_SENTENCES: Dict[str, Tuple[str, str]] = {
    "it": ("Parliamo di {}.", " e "),
    "en": ("We talk about {}.", " and "),
    "es": ("Hablamos de {}.", " y "),
    "fr": ("Nous parlons de {}.", " et "),
    "de": ("Wir sprechen über {}.", " und "),
    "pt": ("Falamos de {}.", " e "),
}


def glossary_sentence(terms, language: Optional[str]) -> Optional[str]:
    """Frase con punteggiatura, nella lingua ``language``, che contiene i termini del
    glossario (None se vuoto)."""
    terms = [t for t in terms if t]
    if not terms:
        return None
    template, last = _GLOSSARY_SENTENCES.get(language or "", ("{}.", ", "))
    body = terms[0] if len(terms) == 1 else ", ".join(terms[:-1]) + last + terms[-1]
    return template.format(body)


def parse_glossary(text: str) -> Tuple[str, ...]:
    """Termini separati da virgola (o a capo) → tupla senza vuoti né duplicati."""
    terms = []
    for raw in str(text).replace("\n", ",").split(","):
        term = " ".join(raw.split())
        if term and term not in terms:
            terms.append(term)
    return tuple(terms)


def _check_glossary(path: str, value: Any) -> Tuple[str, ...]:
    expected = (f"deve essere un elenco di al massimo {MAX_GLOSSARY_TERMS} termini "
                f"(testi di al massimo {MAX_GLOSSARY_TERM_CHARS} caratteri)")
    if not isinstance(value, (list, tuple)) or len(value) > MAX_GLOSSARY_TERMS:
        raise _invalid(path, expected, value)
    terms = []
    for i, term in enumerate(value):
        if not isinstance(term, str):
            raise _invalid(f"{path}[{i}]", expected, term)
        term = " ".join(term.split())
        if len(term) > MAX_GLOSSARY_TERM_CHARS or "," in term:
            raise _invalid(f"{path}[{i}]", "deve essere un termine senza virgole di al "
                           f"massimo {MAX_GLOSSARY_TERM_CHARS} caratteri", term)
        if term and term not in terms:
            terms.append(term)
    return tuple(terms)


def _check_temperature(path: str, value: Any) -> Tuple[float, ...]:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = [value]
    if not isinstance(value, (list, tuple)) or not 1 <= len(value) <= 10:
        raise _invalid(path, "deve essere un elenco da 1 a 10 numeri tra 0 e 1", value)
    return tuple(_check_float(f"{path}[{i}]", v, 0.0, 1.0) for i, v in enumerate(value))


def _set(obj: Any, name: str, value: Any) -> None:
    """Normalizza un campo di una dataclass immutabile (solo dentro __post_init__)."""
    object.__setattr__(obj, name, value)


# ── Sezioni della configurazione ──────────────────────────────────────────────

@dataclass(frozen=True)
class DecodingOptions:
    """Parametri di decodifica di faster-whisper (backend standard).

    ``glossary`` (termini inglesi, marchi, nomi propri) arriva a faster-whisper come
    ``hotwords``. Con "Alta precisione" (WhisperX) si applica solo il prompt iniziale:
    WhisperX usa i propri valori per glossario, temperature e soglie.
    """

    initial_prompts: Tuple[Tuple[str, str], ...] = (("it", ITALIAN_PROMPT),)
    glossary: Tuple[str, ...] = DEFAULT_GLOSSARY
    temperature: Tuple[float, ...] = (0.0, 0.2, 0.4, 0.6)
    patience: float = 1.0
    no_speech_threshold: float = 0.5
    log_prob_threshold: float = -1.2
    compression_ratio_threshold: float = 2.4
    condition_on_previous_text: bool = False

    SECTION = "decoding"

    def __post_init__(self) -> None:
        p = self.SECTION
        _set(self, "initial_prompts", _check_prompts(f"{p}.initial_prompts", self.initial_prompts))
        _set(self, "glossary", _check_glossary(f"{p}.glossary", self.glossary))
        _set(self, "temperature", _check_temperature(f"{p}.temperature", self.temperature))
        _set(self, "patience", _check_float(f"{p}.patience", self.patience, 0.1, 10.0))
        _set(self, "no_speech_threshold",
             _check_float(f"{p}.no_speech_threshold", self.no_speech_threshold, 0.0, 1.0))
        _set(self, "log_prob_threshold",
             _check_float(f"{p}.log_prob_threshold", self.log_prob_threshold, -20.0, 0.0))
        _set(self, "compression_ratio_threshold",
             _check_float(f"{p}.compression_ratio_threshold",
                          self.compression_ratio_threshold, 1.0, 10.0))
        _check_bool(f"{p}.condition_on_previous_text", self.condition_on_previous_text)

    def prompt_for(self, language: Optional[str]) -> Optional[str]:
        """Prompt iniziale per la lingua richiesta; None con il rilevamento automatico
        (``language`` None) o se per quella lingua non c'è un prompt."""
        if not language:
            return None
        return dict(self.initial_prompts).get(language) or None

    def hotwords(self, language: Optional[str]) -> Optional[str]:
        """Glossario nel formato di ``hotwords`` di faster-whisper (None se vuoto).

        Gli hotwords vengono ripassati al modello a ogni finestra di 30 s e Whisper ne
        imita lo stile: un semplice elenco separato da virgole gli fa perdere la
        punteggiatura nelle finestre successive alla prima (verificato su audio reale).
        Per questo il glossario diventa una frase con punteggiatura nella lingua del video:
        con una frase italiana fissa, nei video in altre lingue Whisper scriveva "È così."
        e ricopiava l'elenco dei termini (misurato su clip inglesi).
        """
        return glossary_sentence(self.glossary, language)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "initial_prompts": dict(self.initial_prompts),
            "glossary": list(self.glossary),
            "temperature": list(self.temperature),
            "patience": self.patience,
            "no_speech_threshold": self.no_speech_threshold,
            "log_prob_threshold": self.log_prob_threshold,
            "compression_ratio_threshold": self.compression_ratio_threshold,
            "condition_on_previous_text": self.condition_on_previous_text,
        }


@dataclass(frozen=True)
class VadOptions:
    """Parametri del VAD Silero (stessi nomi di ``vad_parameters`` di faster-whisper)."""

    threshold: float = 0.50
    min_silence_duration_ms: int = 150
    speech_pad_ms: int = 100

    SECTION = "vad"

    def __post_init__(self) -> None:
        p = self.SECTION
        _set(self, "threshold", _check_float(f"{p}.threshold", self.threshold, 0.01, 0.99))
        _set(self, "min_silence_duration_ms",
             _check_int(f"{p}.min_silence_duration_ms", self.min_silence_duration_ms, 0, 10000))
        _set(self, "speech_pad_ms", _check_int(f"{p}.speech_pad_ms", self.speech_pad_ms, 0, 5000))

    def as_dict(self) -> Dict[str, Any]:
        """Dict pronto per ``vad_parameters`` di faster-whisper."""
        return dict(min_silence_duration_ms=self.min_silence_duration_ms,
                    speech_pad_ms=self.speech_pad_ms, threshold=self.threshold)

    def to_dict(self) -> Dict[str, Any]:
        return {"threshold": self.threshold,
                "min_silence_duration_ms": self.min_silence_duration_ms,
                "speech_pad_ms": self.speech_pad_ms}


# ── Formati dei sottotitoli ───────────────────────────────────────────────────
# "film": guida Netflix italiana (2 righe da 42 caratteri, punteggiatura completa).
# "reel": video verticali e social (1 riga corta, sottotitoli brevi, niente punto o
# virgola in fondo al sottotitolo; restano ? ! …).
# "dinamico": reel a ritmo veloce, 2–3 parole per volta su una riga (stile delle didascalie
# animate dei social); stessa punteggiatura leggera del reel.
SUBTITLE_FORMATS: Tuple[str, ...] = ("film", "reel", "dinamico")
FORMAT_PRESETS: Dict[str, Dict[str, Any]] = {
    "film": {"max_lines": 2, "max_chars_per_line": MAX_CHARS_PER_LINE,
             "max_duration_s": MAX_SUBTITLE_DURATION, "max_words": 0},
    "reel": {"max_lines": 1, "max_chars_per_line": 32, "max_duration_s": 4.0,
             "max_words": 0},
    "dinamico": {"max_lines": 1, "max_chars_per_line": 24, "max_duration_s": 2.5,
                 "max_words": 3},
}
# Formati per video verticali e social (punteggiatura leggera)
SOCIAL_FORMATS: Tuple[str, ...] = ("reel", "dinamico")


def _check_format(path: str, value: Any) -> str:
    if value not in SUBTITLE_FORMATS:
        raise _invalid(path, "deve essere " + " o ".join(f'"{f}"' for f in SUBTITLE_FORMATS),
                       value)
    return value


@dataclass(frozen=True)
class ReadabilityLimits:
    """Limiti di leggibilità e opzioni di segmentazione dei sottotitoli.

    Li usano la composizione dei sottotitoli nel motore (``layout_rules``), i controlli
    dell'editor (``max_cps``, ``warn_cps``, ``min_duration_s``) e l'a capo in
    esportazione (``max_chars_per_line``, ``max_lines``). ``max_cps`` è la soglia di errore
    dell'editor; ``warn_cps`` è l'obiettivo di lettura che il motore cerca di rispettare.
    """

    subtitle_format: str = "film"
    max_chars_per_line: int = MAX_CHARS_PER_LINE
    max_lines: int = 2
    max_cps: float = MAX_CPS
    warn_cps: float = WARN_CPS
    min_duration_s: float = MIN_SUBTITLE_DURATION
    max_duration_s: float = MAX_SUBTITLE_DURATION
    min_gap_s: float = DEFAULT_MIN_GAP_S
    keep_low_confidence_words: bool = True
    max_words: int = 0          # parole al massimo per sottotitolo (0 = senza limite)

    SECTION = "readability"

    def __post_init__(self) -> None:
        p = self.SECTION
        _check_format(f"{p}.subtitle_format", self.subtitle_format)
        _set(self, "max_chars_per_line",
             _check_int(f"{p}.max_chars_per_line", self.max_chars_per_line, 10, 100))
        _set(self, "max_lines", _check_int(f"{p}.max_lines", self.max_lines, 1, 3))
        _set(self, "max_cps", _check_float(f"{p}.max_cps", self.max_cps, 5.0, 60.0))
        _set(self, "warn_cps", _check_float(f"{p}.warn_cps", self.warn_cps, 5.0, 60.0))
        _set(self, "min_duration_s",
             _check_float(f"{p}.min_duration_s", self.min_duration_s, 0.1, 10.0))
        _set(self, "max_duration_s",
             _check_float(f"{p}.max_duration_s", self.max_duration_s, 1.0, 60.0))
        _set(self, "min_gap_s", _check_float(f"{p}.min_gap_s", self.min_gap_s, 0.0, 2.0))
        _check_bool(f"{p}.keep_low_confidence_words", self.keep_low_confidence_words)
        _set(self, "max_words", _check_int(f"{p}.max_words", self.max_words, 0, 20))
        if self.warn_cps > self.max_cps:
            raise ValueError(f"Valore non valido per '{p}.warn_cps': non può superare "
                             f"'{p}.max_cps' ({_num(self.warn_cps)} > {_num(self.max_cps)})")
        if self.min_duration_s >= self.max_duration_s:
            raise ValueError(f"Valore non valido per '{p}.min_duration_s': deve essere minore "
                             f"di '{p}.max_duration_s' ({_num(self.min_duration_s)} ≥ "
                             f"{_num(self.max_duration_s)})")

    def to_dict(self) -> Dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    def with_format(self, subtitle_format: str) -> "ReadabilityLimits":
        """Gli stessi limiti con il formato indicato e i suoi valori (righe, caratteri per
        riga, durata massima, parole per sottotitolo); gli altri restano quelli attuali."""
        _check_format("readability.subtitle_format", subtitle_format)
        values = dict(FORMAT_PRESETS[subtitle_format], subtitle_format=subtitle_format)
        if self.min_duration_s >= values["max_duration_s"]:
            values["min_duration_s"] = ReadabilityLimits.min_duration_s
        return replace(self, **values)

    @property
    def light_punctuation(self) -> bool:
        """True per i reel: niente punto né virgola in fondo ai sottotitoli."""
        return self.subtitle_format in SOCIAL_FORMATS

    def layout_rules(self) -> LayoutRules:
        """Regole per ``core.subtitle_layout``: i tempi puntano a ``warn_cps`` (obiettivo
        di lettura), non a ``max_cps`` (soglia d'errore dell'editor)."""
        return LayoutRules(
            max_chars_per_line=self.max_chars_per_line, max_lines=self.max_lines,
            max_cps=self.warn_cps, min_duration_s=self.min_duration_s,
            max_duration_s=self.max_duration_s, min_gap_s=self.min_gap_s,
            keep_low_confidence_words=self.keep_low_confidence_words,
            max_words=self.max_words,
        )


_SECTIONS = {
    DecodingOptions.SECTION: DecodingOptions,
    VadOptions.SECTION: VadOptions,
    ReadabilityLimits.SECTION: ReadabilityLimits,
}
_BASIC_SECTION = "transcription"

# Persone che parlano: "off" = una sola (niente riconoscimento delle voci), "auto" = numero
# stimato, "2"…"6" = numero noto (``core.diarization``).
SPEAKERS_OFF = "off"
SPEAKERS_AUTO = "auto"
SPEAKER_CHOICES: Tuple[str, ...] = (SPEAKERS_OFF, SPEAKERS_AUTO, "2", "3", "4", "5", "6")

_FORMAT_NAMES = {"film": "Film", "reel": "Reel", "dinamico": "Reel dinamico"}


def format_name(subtitle_format: str) -> str:
    """Nome del formato da mostrare ("Film", "Reel", "Reel dinamico"); "" se non noto."""
    return _FORMAT_NAMES.get(subtitle_format or "", subtitle_format or "")


def speakers_name(speakers: str) -> str:
    """Voci scelte in parole ("1 voce", "voci automatiche", "2 voci"); "" se non note."""
    if not speakers:
        return ""
    if speakers == SPEAKERS_OFF:
        return "1 voce"
    if speakers == SPEAKERS_AUTO:
        return "voci automatiche"
    return f"{speakers} voci"


def project_summary(subtitle_format: str, speakers: str, source_lang: str = "",
                    target_lang: str = "") -> str:
    """Come è stato trascritto un progetto ("Film · 2 voci", "Film · en → it" se
    tradotto); "" se non si sa (SRT importato, progetto vecchio)."""
    parts = ([format_name(subtitle_format), speakers_name(speakers)]
             if subtitle_format else [])
    if source_lang and target_lang:
        source = "più lingue" if source_lang == MIXED_LANGUAGE else source_lang
        parts.append(f"{source} → {target_lang}")
    return " · ".join(p for p in parts if p)


# ── Configurazione completa ───────────────────────────────────────────────────

@dataclass(frozen=True)
class TranscriptionConfig:
    """Configurazione completa di una trascrizione (immutabile, sempre valida).

    ``language`` è un codice ISO ("it") o "auto" per il rilevamento automatico.
    """

    model_size: str = "large-v3"
    language: str = "it"
    vad_filter: bool = True
    high_accuracy: bool = False
    beam_size: int = 5
    denoise: bool = True
    speakers: str = SPEAKERS_OFF
    # Lingua dei sottotitoli: "it" = tradurre in italiano se il video è in un'altra lingua;
    # "" = come il video (nessuna traduzione)
    target_language: str = ""
    decoding: DecodingOptions = field(default_factory=DecodingOptions)
    vad: VadOptions = field(default_factory=VadOptions)
    readability: ReadabilityLimits = field(default_factory=ReadabilityLimits)

    def __post_init__(self) -> None:
        p = _BASIC_SECTION
        if not isinstance(self.model_size, str) or not _MODEL_RE.match(self.model_size):
            raise _invalid(f"{p}.model_size", "deve essere il nome di un modello Whisper "
                           "(es. \"large-v3\")", self.model_size)
        language = AUTO_LANGUAGE if self.language is None else self.language
        if isinstance(language, str) and language.strip().lower() in ("", AUTO_LANGUAGE):
            language = AUTO_LANGUAGE
        else:
            language = _check_language_code(f"{p}.language", language)
        _set(self, "language", language)
        for name in ("vad_filter", "high_accuracy", "denoise"):
            _check_bool(f"{p}.{name}", getattr(self, name))
        _set(self, "beam_size", _check_int(f"{p}.beam_size", self.beam_size, 1, 15))
        speakers = str(self.speakers).strip().lower() if isinstance(
            self.speakers, (str, int)) and not isinstance(self.speakers, bool) else None
        if speakers not in SPEAKER_CHOICES:
            raise _invalid(f"{p}.speakers", "deve essere " + ", ".join(
                f'"{c}"' for c in SPEAKER_CHOICES), self.speakers)
        _set(self, "speakers", speakers)
        target = self.target_language
        if isinstance(target, str) and not target.strip():
            target = ""
        else:
            target = _check_language_code(f"{p}.target_language", target)
        _set(self, "target_language", target)
        for name, klass in _SECTIONS.items():
            if not isinstance(getattr(self, name), klass):
                raise _invalid(name, f"deve essere un {klass.__name__}", getattr(self, name))

    @property
    def whisper_language(self) -> Optional[str]:
        """Codice lingua per Whisper: None = rilevamento automatico."""
        return normalize_language(self.language)

    def is_default(self) -> bool:
        return self == TranscriptionConfig()

    def needs_translation(self, detected: Optional[str] = None) -> bool:
        """True se i sottotitoli vanno tradotti: c'è una lingua di arrivo e quella del
        video (scelta, o ``detected`` con "Automatica") è nota e diversa."""
        if not self.target_language:
            return False
        source = self.whisper_language or normalize_language(detected)
        return bool(source) and source != self.target_language

    @property
    def find_speakers(self) -> bool:
        """True se va riconosciuto chi parla."""
        return self.speakers != SPEAKERS_OFF

    @property
    def num_speakers(self) -> Optional[int]:
        """Numero di persone indicato; None se da stimare (o se non si riconoscono)."""
        return int(self.speakers) if self.speakers.isdigit() else None

    # ── Serializzazione ──────────────────────────────────────────────────────

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "format": CONFIG_FORMAT,
            "version": CONFIG_VERSION,
            _BASIC_SECTION: {
                "model_size": self.model_size,
                "language": self.language,
                "vad_filter": self.vad_filter,
                "high_accuracy": self.high_accuracy,
                "beam_size": self.beam_size,
                "denoise": self.denoise,
                "speakers": self.speakers,
                "target_language": self.target_language,
            },
        }
        for name in _SECTIONS:
            data[name] = getattr(self, name).to_dict()
        return data

    @classmethod
    def from_dict(cls, data: Any) -> "TranscriptionConfig":
        """Crea la configurazione da un dict letto dal file (vedi docstring del modulo)."""
        if not isinstance(data, dict):
            raise ValueError("Il file non contiene una configurazione (atteso un oggetto JSON)")
        if data.get("format") != CONFIG_FORMAT:
            raise ValueError("Il file non è una configurazione di Video → SRT "
                             f"(campo \"format\" diverso da \"{CONFIG_FORMAT}\")")
        version = data.get("version")
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise ValueError("Configurazione non valida: campo \"version\" mancante o non valido")
        if version > CONFIG_VERSION:
            raise ValueError(
                f"Configurazione creata da una versione più recente dell'app (formato {version}, "
                f"questa versione legge fino al {CONFIG_VERSION}): aggiorna l'applicazione "
                "per importarla"
            )
        kwargs = _known_fields(cls, _section(data, _BASIC_SECTION), _BASIC_SECTION,
                               exclude=_SECTIONS)
        for name, klass in _SECTIONS.items():
            kwargs[name] = klass(**_known_fields(klass, _section(data, name), name))
        ignored = sorted(set(data) - {"format", "version", _BASIC_SECTION, *_SECTIONS})
        if ignored:
            log.info("Configurazione: sezioni sconosciute ignorate: %s", ", ".join(ignored))
        return cls(**kwargs)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n"

    @classmethod
    def from_json(cls, text: str) -> "TranscriptionConfig":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise ValueError(f"File di configurazione non valido: JSON malformato "
                             f"(riga {e.lineno}, colonna {e.colno})") from e
        except RecursionError as e:
            raise ValueError("File di configurazione non valido: struttura troppo annidata") from e
        return cls.from_dict(data)


def _section(data: Dict[str, Any], name: str) -> Dict[str, Any]:
    value = data.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"Configurazione non valida: la sezione \"{name}\" deve essere un "
                         "oggetto JSON")
    return value


def _known_fields(klass, values: Dict[str, Any], section: str,
                  exclude: Iterable[str] = ()) -> Dict[str, Any]:
    """Solo i campi della dataclass: quelli sconosciuti vengono ignorati (e annotati)."""
    names = {f.name for f in fields(klass)} - set(exclude)
    ignored = sorted(set(values) - names)
    if ignored:
        log.info("Configurazione: campi sconosciuti ignorati in \"%s\": %s",
                 section, ", ".join(ignored))
    return {k: v for k, v in values.items() if k in names}


# ── File ──────────────────────────────────────────────────────────────────────

def load_config(path: str) -> TranscriptionConfig:
    """Legge un file .vsrtconfig. ``ValueError`` (in italiano) se non è utilizzabile."""
    try:
        size = os.path.getsize(path)
        if size > MAX_FILE_BYTES:
            raise ValueError("Il file è troppo grande per essere una configurazione "
                             f"(massimo {MAX_FILE_BYTES // 1024} KB)")
        with open(path, "rb") as f:
            raw = f.read(MAX_FILE_BYTES + 1)
    except OSError as e:
        raise ValueError(f"Impossibile leggere il file: {e.strerror or e}") from e
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ValueError("Il file non è un testo UTF-8: non è una configurazione valida") from e
    return TranscriptionConfig.from_json(text)


def save_config(config: TranscriptionConfig, path: str) -> None:
    """Scrive la configurazione in ``path`` (scrittura atomica; ``OSError`` se fallisce)."""
    # Import locale: srt_io legge i limiti attivi da questo modulo.
    from core.srt_io import _write_text
    _write_text(path, config.to_json())


# ── Limiti di leggibilità attivi nell'editor ──────────────────────────────────
# I controlli dell'editor (CPS, durata minima) e l'a capo in esportazione leggono i
# limiti della configurazione corrente da qui. La trascrizione invece riceve i limiti
# esplicitamente con la configurazione (il worker gira in un altro thread).

_active_readability = ReadabilityLimits()


def active_readability() -> ReadabilityLimits:
    """Limiti di leggibilità della configurazione corrente."""
    return _active_readability


def set_active_readability(limits: Optional[ReadabilityLimits]) -> None:
    """Imposta i limiti correnti (None = predefiniti)."""
    global _active_readability
    _active_readability = limits if limits is not None else ReadabilityLimits()

