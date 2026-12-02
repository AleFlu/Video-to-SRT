"""
test_translation_cache.py — La cache delle traduzioni su disco: chiave con il limite,
un file per modello e lingua, pulizia dopo 30 giorni, file rotto = cache vuota.
"""

from __future__ import annotations

import time

from core.translation_cache import TranslationCache


def test_roundtrip_and_key_includes_budget(tmp_path):
    c = TranslationCache(tmp_path, "m", "it")
    c.put_many([("Hello  there.", 40, "Ciao.")])
    c2 = TranslationCache(tmp_path, "m", "it")            # rilettura dal disco
    assert c2.get("Hello there.", 40) == "Ciao."
    assert c2.get("Hello there.", 32) is None
    assert TranslationCache(tmp_path, "m", "fr").get("Hello there.", 40) is None
    assert (tmp_path / "m__it.json").is_file()


def test_prune_drops_entries_older_than_30_days(tmp_path):
    c = TranslationCache(tmp_path, "m", "it")
    c.put_many([("a", 1, "x")])
    c.prune(now=time.time() + 29 * 86400)
    assert TranslationCache(tmp_path, "m", "it").get("a", 1) == "x"
    c.prune(now=time.time() + 31 * 86400)
    assert TranslationCache(tmp_path, "m", "it").get("a", 1) is None


def test_corrupt_file_is_empty_cache(tmp_path):
    (tmp_path / "m__it.json").write_text("{rotto", encoding="utf-8")
    c = TranslationCache(tmp_path, "m", "it")
    assert c.get("a", 1) is None
    c.put_many([("a", 1, "x")])                            # e si riscrive
    assert TranslationCache(tmp_path, "m", "it").get("a", 1) == "x"


def test_missing_folder_is_created_on_write(tmp_path):
    c = TranslationCache(tmp_path / "nuova", "m", "it")
    assert c.get("a", 1) is None
    c.put_many([("a", 1, "x")])
    assert TranslationCache(tmp_path / "nuova", "m", "it").get("a", 1) == "x"
