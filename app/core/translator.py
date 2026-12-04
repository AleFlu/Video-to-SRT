"""
translator.py — Il motore che traduce: una funzione ``complete(prompt) -> risposta``.

``LlamaTranslator`` carica il file .gguf con llama.cpp (Metal sui Mac Apple Silicon, tutti
gli strati sulla GPU) e lo libera con ``close()``, perché su un Mac da 8 GB non può stare
in memoria insieme a Whisper. ``FakeTranslator`` risponde con una funzione data, per i test.
"""

from __future__ import annotations

import gc
import logging
from pathlib import Path
from typing import Any, Callable, Optional, Protocol

logger = logging.getLogger(__name__)

# Contesto e lunghezza della risposta: un blocco di 25 sottotitoli con 10 righe di
# contesto sta largo in 4096 token
N_CTX = 4096
MAX_TOKENS = 1024

# Architettura scritta nel .gguf di Gemma 4 (general.architecture)
GEMMA4_ARCHITECTURE = "gemma4"


class TranslationStopped(Exception):
    """La risposta si è fermata a metà perché ``should_stop`` lo ha chiesto (Interrompi)."""


class Translator(Protocol):
    """Quello che serve alla traduzione: completare un prompt e liberare il modello."""

    def complete(self, prompt: str) -> str: ...

    def stop_when(self, should_stop: Optional[Callable[[], bool]]) -> None: ...

    def close(self) -> None: ...


def gemma4_turn(prompt: str) -> str:
    """Il prompt nel formato di conversazione di Gemma 4 (ragionamento spento)."""
    return f"<|turn>user\n{prompt}<turn|>\n<|turn>model\n"


class LlamaTranslator:
    """Gemma 4 (o un altro .gguf scelto a mano) su llama.cpp. Il caricamento richiede qualche secondo e circa 4 GB."""

    def __init__(self, path: Path):
        from llama_cpp import Llama

        logger.info("Carico il modello di traduzione %s", path)
        # flash attention: su un M1 da 8 GB circa il 12 % più veloce a testo identico
        # (docs/plans/traduzione-fase0-risultati.md, "Ricerca del 4 dicembre")
        self._llm: Optional[Any] = Llama(model_path=str(path), n_gpu_layers=-1,
                                         n_ctx=N_CTX, flash_attn=True, verbose=False)
        # Gemma 4 con i suoi turni scritti a mano (ragionamento spento); un altro .gguf
        # scelto dall'utente con il modello di chat che porta nel file
        metadata = getattr(self._llm, "metadata", None) or {}
        self._gemma4 = metadata.get("general.architecture") == GEMMA4_ARCHITECTURE
        self._should_stop: Optional[Callable[[], bool]] = None

    def stop_when(self, should_stop: Optional[Callable[[], bool]]) -> None:
        """``should_stop()`` vero = la risposta in corso si ferma al token successivo
        (un blocco di 25 sottotitoli dura fino a ~40 s su 8 GB) e ``complete`` solleva
        TranslationStopped."""
        self._should_stop = should_stop

    def _stopping(self) -> bool:
        return self._should_stop is not None and bool(self._should_stop())

    def complete(self, prompt: str) -> str:
        if self._llm is None:
            raise RuntimeError("Modello di traduzione già chiuso")
        if not self._gemma4:
            # il modello di chat di llama-cpp-python non accetta un criterio di arresto:
            # si ferma a fine risposta
            out = self._llm.create_chat_completion(
                [{"role": "user", "content": prompt}], temperature=0, max_tokens=MAX_TOKENS)
            text = out["choices"][0]["message"]["content"] or ""
        else:
            out = self._llm.create_completion(
                gemma4_turn(prompt), temperature=0, max_tokens=MAX_TOKENS,
                stopping_criteria=lambda _ids, _logits: self._stopping())
            text = out["choices"][0]["text"]
        if self._stopping():
            raise TranslationStopped()            # risposta a metà: non si usa
        return text

    def close(self) -> None:
        """Libera il modello (memoria della GPU compresa)."""
        if self._llm is not None:
            llm = self._llm
            self._llm = None
            try:
                llm.close()
            except Exception:  # noqa: BLE001 — versioni senza close()
                pass
            del llm
            gc.collect()


class FakeTranslator:
    """Traduttore finto: ``reply(prompt)`` dà la risposta. Per i test."""

    def __init__(self, reply: Callable[[str], str]):
        self._reply = reply
        self.closed = False
        self.should_stop: Optional[Callable[[], bool]] = None

    def stop_when(self, should_stop: Optional[Callable[[], bool]]) -> None:
        self.should_stop = should_stop

    def complete(self, prompt: str) -> str:
        return self._reply(prompt)

    def close(self) -> None:
        self.closed = True
