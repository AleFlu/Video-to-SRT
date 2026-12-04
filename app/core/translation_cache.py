"""
translation_cache.py — Le traduzioni già fatte, su disco, per riprendere dopo un crash o
un annullamento senza ritradurre.

Un file JSON per coppia modello e lingua d'arrivo, ``<cartella>/<modello>__<lingua>.json``,
``{chiave: [traduzione, quando]}``. La chiave è lo SHA-1 del testo originale su una riga,
del limite di caratteri e del contesto (lingua d'origine, glossario, versione del prompt):
se uno di questi cambia la traduzione cambia. La cartella la
sceglie chi chiama (``platform_support.app_cache_dir() / "translations"``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

DAY_S = 86400


def _key(source: str, budget: int, context: str = "") -> str:
    flat = " ".join(source.split())
    return hashlib.sha1(f"{flat}\0{budget}\0{context}".encode("utf-8")).hexdigest()


class TranslationCache:
    """Traduzioni di un modello verso una lingua, lette una volta e scritte a ogni blocco."""

    def __init__(self, folder: Path, model: str, target_lang: str):
        self.path = Path(folder) / f"{model}__{target_lang}.json"
        self._data: Dict[str, List] = self._load()

    def _load(self) -> Dict[str, List]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            logger.warning("Cache delle traduzioni illeggibile (%s): riparto da vuota", e)
            return {}
        if not isinstance(raw, dict):
            logger.warning("Cache delle traduzioni in un formato inatteso: riparto da vuota")
            return {}
        return {k: v for k, v in raw.items()
                if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str)}

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # temporaneo con un nome suo: due scritture insieme non si pestano
            fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".tmp_",
                                       suffix=".json")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(json.dumps(self._data, ensure_ascii=False))
                os.replace(tmp, self.path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except OSError as e:
            logger.warning("Non riesco a scrivere la cache delle traduzioni: %s", e)

    def get(self, source: str, budget: int, context: str = "") -> Optional[str]:
        """La traduzione salvata di ``source`` con quel limite e contesto, se c'è."""
        entry = self._data.get(_key(source, budget, context))
        return entry[0] if entry else None

    def put_many(self, items: Iterable[Tuple[str, int, str]], context: str = "") -> None:
        """Salva ``(originale, limite, traduzione)`` e riscrive il file una volta."""
        now = time.time()
        added = False
        for source, budget, text in items:
            self._data[_key(source, budget, context)] = [text, now]
            added = True
        if added:
            self._save()

    def prune(self, max_age_days: int = 30, now: Optional[float] = None) -> None:
        """Toglie le traduzioni più vecchie di ``max_age_days`` giorni."""
        limit = (time.time() if now is None else now) - max_age_days * DAY_S
        kept = {k: v for k, v in self._data.items()
                if isinstance(v[1], (int, float)) and v[1] >= limit}
        if len(kept) != len(self._data):
            self._data = kept
            self._save()
