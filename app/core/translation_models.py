"""
translation_models.py — Il modello di traduzione su disco: catalogo, file .gguf, spazio
libero e download con avanzamento.

Tre modelli Gemma 4 (licenza Apache 2.0), scelti in base alla memoria del computer
(``recommended_key``): E4B Q4_0, quello misurato nella fase 0
(``docs/plans/traduzione-fase0-risultati.md``), sotto i 16 GB; E4B Q8_0, lo stesso meno
compresso, da 16 GB; 26B-A4B Q4_0 (26 miliardi di parametri, 4 attivi per parola: velocità
vicina all'E4B) da 24 GB. Si usa il migliore già scaricato che sta nella memoria, se no
il consigliato (``current_key``). Stanno nella cache di Hugging Face, la stessa dei modelli
Whisper; un file ``.gguf`` scelto a mano ha la precedenza.
Nessun import pesante a livello di modulo: llama.cpp e huggingface_hub servono solo
dentro le funzioni.
"""

from __future__ import annotations

import hashlib
import importlib.util
import logging
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Dict, Optional, Union

import platform_support

from core.whisper_models import DownloadCancelled, hub_cache_dir, run_fetch

logger = logging.getLogger(__name__)

ModelInfo = Dict[str, Union[str, int, float]]

# Versione esatta del repository e impronta di ogni file: se su Hugging Face un file
# cambia, l'app non scarica di nascosto un modello diverso da quello previsto.
# "min_ram_gib": memoria del computer da cui il modello è consigliato (durante la
# traduzione Whisper è già stato liberato). "secs_per_cue": stima di partenza, poi conta
# la velocità misurata sul computer (``speed_key``)
MODELS: Dict[str, ModelInfo] = {
    "gemma-4-E4B-it-Q4_0": {
        "key": "gemma-4-E4B-it-Q4_0",
        "name": "Gemma 4 E4B",
        "repo": "ggml-org/gemma-4-E4B-it-GGUF",
        "file": "gemma-4-E4B-it-Q4_0.gguf",
        "revision": "8903cb408c7df39cde2ed15fac397e6d7be92951",
        "sha256": "a555b900214b477d8880e7832e0b8925e139b0159640036b09fe472b6f2097f2",
        "bytes": 4_590_807_392,
        "license": "Apache 2.0",
        "min_ram_gib": 0,
        # misurato su un M1 8 GB, codice delle fasi 1–5 (2 dicembre, a macchina libera)
        "secs_per_cue": 3.0,
    },
    "gemma-4-E4B-it-Q8_0": {
        "key": "gemma-4-E4B-it-Q8_0",
        "name": "Gemma 4 E4B (Q8)",
        "repo": "ggml-org/gemma-4-E4B-it-GGUF",
        "file": "gemma-4-E4B-it-Q8_0.gguf",
        "revision": "8903cb408c7df39cde2ed15fac397e6d7be92951",
        "sha256": "49008e7cc7edadf154c8748904a89ee86eb6905d220aac568f6b7b92ca6aa0c6",
        "bytes": 8_031_237_344,
        "license": "Apache 2.0",
        "min_ram_gib": 16,
        "secs_per_cue": 4.5,          # stima: file 1,75 volte più grande, non misurato
    },
    "gemma-4-26B-A4B-it-Q4_0": {
        "key": "gemma-4-26B-A4B-it-Q4_0",
        "name": "Gemma 4 26B",
        "repo": "ggml-org/gemma-4-26B-A4B-it-GGUF",
        "file": "gemma-4-26B-A4B-it-Q4_0.gguf",
        "revision": "1ca99aae748b4b01f609fa51eb23682ee5f00b85",
        "sha256": "d208665ab1cd3a69f7a9a4bc59430e8448c8093d9b06334f566ac59d6d504a03",
        "bytes": 14_618_145_824,
        "license": "Apache 2.0",
        "min_ram_gib": 24,
        "secs_per_cue": 4.0,          # stima: 4 miliardi di parametri attivi, non misurato
    },
}

# Il modello della fase 0, il solo per i computer sotto i 16 GB
MODEL: ModelInfo = MODELS["gemma-4-E4B-it-Q4_0"]

# Memoria del computer, letta una volta (i test la fissano)
_ram_cache: Dict[str, int] = {}

# Memoria dichiarata un po' sotto la nominale (16 GB → 15,8 GiB su alcuni sistemi)
_RAM_TOLERANCE = 0.95


def _ram() -> int:
    if "ram" not in _ram_cache:
        _ram_cache["ram"] = platform_support.total_ram_bytes()
    return _ram_cache["ram"]


def _fits(key: str, ram_bytes: int) -> bool:
    need = float(MODELS[key]["min_ram_gib"]) * 1024 ** 3 * _RAM_TOLERANCE
    return ram_bytes >= need


def recommended_key(ram_bytes: Optional[int] = None) -> str:
    """Il modello consigliato per un computer con ``ram_bytes`` di memoria: il più grande
    che ci sta."""
    ram = _ram() if ram_bytes is None else ram_bytes
    return [k for k in MODELS if _fits(k, ram)][-1]


def current_key() -> str:
    """Il modello da usare: il migliore già scaricato tra quelli che stanno nella memoria
    (niente download nuovo per chi ne ha già uno), altrimenti il consigliato."""
    ram = _ram()
    downloaded = [k for k in MODELS if _fits(k, ram) and cached_path(k) is not None]
    return downloaded[-1] if downloaded else recommended_key(ram)


def current_model() -> ModelInfo:
    return MODELS[current_key()]


def default_secs_per_cue(key: str) -> float:
    """Secondi per sottotitolo di partenza per il modello ``key`` (stem del file); un
    .gguf che non è nel catalogo prende quelli del modello della fase 0."""
    return float(MODELS.get(key, MODEL)["secs_per_cue"])


# Margine sullo spazio libero oltre la dimensione del file
SPACE_MARGIN = 1.10

# Preferenze: secondi per sottotitolo misurati su questo computer (+ chiave del modello)
# e file .gguf scelto a mano
SPEED_SETTINGS_KEY = "progress/translate_secs_per_cue/"
CUSTOM_PATH_SETTINGS_KEY = "translation/model_path"

# Secondi di audio per sottotitolo, in media (film, fase 0): per stimare quanti
# sottotitoli ci saranno da tradurre
SECS_PER_SUBTITLE = 4.8

__all__ = ["MODEL", "MODELS", "DownloadCancelled", "llama_unavailable_reason", "cached_path",
           "resolve_model", "free_bytes", "enough_space", "download", "translation_minutes",
           "recommended_key", "current_key", "current_model", "speed_key",
           "default_secs_per_cue"]


def speed_key(model_path: Optional[Path] = None) -> str:
    """Preferenza con i secondi per sottotitolo misurati: una per file di modello (il nome
    del file senza estensione, che per il catalogo è la chiave)."""
    return SPEED_SETTINGS_KEY + (Path(model_path).stem if model_path else current_key())


def translation_minutes(audio_minutes: float, secs_per_cue: float) -> float:
    """Minuti stimati per tradurre ``audio_minutes`` di audio: un sottotitolo ogni
    ``SECS_PER_SUBTITLE`` secondi, ``secs_per_cue`` secondi ciascuno."""
    cues = round(max(0.0, audio_minutes) * 60 / SECS_PER_SUBTITLE)
    return cues * secs_per_cue / 60


def llama_unavailable_reason() -> str:
    """Stringa vuota se llama.cpp si può usare, altrimenti il motivo in italiano. Cerca
    il pacchetto senza importarlo: la Home lo chiede a ogni cambio di lingua e caricare
    la libreria (Metal) costerebbe tempo e memoria."""
    missing = "llama-cpp-python non installato"
    if "llama_cpp" in sys.modules:
        return "" if sys.modules["llama_cpp"] is not None else missing
    try:
        found = importlib.util.find_spec("llama_cpp") is not None
    except (ImportError, ValueError):
        found = False
    return "" if found else missing


def _repo_dir(key: str) -> Path:
    return hub_cache_dir() / ("models--" + str(MODELS[key]["repo"]).replace("/", "--"))


def cached_path(key: Optional[str] = None) -> Optional[Path]:
    """Il file del modello ``key`` (None = quello da usare) nella cache di Hugging Face,
    se è già stato scaricato nella versione fissata (``"revision"``)."""
    if key is None:
        key = current_key()
    info = MODELS[key]
    f = _repo_dir(key) / "snapshots" / str(info["revision"]) / str(info["file"])
    return f if f.is_file() else None


def resolve_model(custom_path: str = "") -> Optional[Path]:
    """Il file da caricare: quello scelto a mano se è un ``.gguf`` che esiste, altrimenti
    quello nella cache; None se non c'è nessuno dei due."""
    if custom_path:
        p = Path(custom_path).expanduser()
        if p.suffix.lower() == ".gguf" and p.is_file():
            return p
    return cached_path()


def free_bytes(path: Path) -> int:
    """Byte liberi sul disco di ``path`` (o della prima cartella esistente sopra)."""
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    return shutil.disk_usage(p).free


def enough_space(path: Path, key: Optional[str] = None) -> bool:
    """Vero se sul disco di ``path`` c'è posto per il modello ``key`` (None = quello da
    usare), con il 10 % di margine."""
    info = MODELS[key or current_key()]
    return free_bytes(path) >= int(info["bytes"]) * SPACE_MARGIN


def _downloaded_bytes(since: float, key: str) -> int:
    """Byte arrivati dall'inizio del download: i file nuovi nei blob del modello e in
    quelli condivisi della cache (Xet scrive lì), per l'avanzamento."""
    total = 0
    for folder in (_repo_dir(key) / "blobs", hub_cache_dir() / "blobs"):
        try:
            files = list(folder.rglob("*"))
        except OSError:
            continue
        for f in files:
            try:
                if f.is_symlink() or not f.is_file():
                    continue
                st = f.stat()
                if st.st_mtime >= since:
                    total += st.st_size
            except OSError:
                pass
    return total


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fetch(key: str = str(MODEL["key"])) -> None:
    """Scarica nella cache la versione fissata del file ``key`` (riprende un download
    interrotto) e ne controlla l'impronta: se non corrisponde il file si toglie, così il
    tentativo successivo lo riscarica. Gira nel processo di download (``run_fetch``)."""
    from huggingface_hub import hf_hub_download
    info = MODELS[key]
    path = Path(hf_hub_download(repo_id=str(info["repo"]), filename=str(info["file"]),
                                revision=str(info["revision"])))
    if _sha256(path) != info["sha256"]:
        for p in {path, path.resolve()}:
            try:
                p.unlink()
            except OSError:
                pass
        raise RuntimeError("il file scaricato non corrisponde al modello atteso")


def _gb(n: float) -> str:
    return f"{n / 1e9:.1f}".replace(".", ",")


def download(key: Optional[str] = None, *,
             on_status: Optional[Callable[[str], None]] = None,
             on_progress: Optional[Callable[[float], None]] = None,
             cancel_event: Optional[threading.Event] = None,
             poll_s: float = 0.5) -> Path:
    """Scarica il modello ``key`` (None = quello da usare, ``current_key``) riportando
    stato e avanzamento (0–1, mai all'indietro) e restituisce il percorso del file.

    ``cancel_event`` ferma il download (``run_fetch``) con DownloadCancelled: i file
    parziali restano nella cache e il download successivo riparte da lì. Errori di rete →
    RuntimeError con un messaggio in italiano.
    """
    key = key or current_key()
    expected = int(MODELS[key]["bytes"])
    since = time.time() - 1
    state = {"last": 0.0, "shown": ""}

    def tick() -> None:
        got = _downloaded_bytes(since, key)
        frac = min(0.99, got / expected)
        if frac > state["last"]:
            state["last"] = frac
            if on_progress:
                on_progress(frac)
        text = f"Download del modello di traduzione: {_gb(got)} di ~{_gb(expected)} GB"
        if on_status and text != state["shown"]:
            state["shown"] = text
            on_status(text)

    logger.info("Download del modello di traduzione %s (~%s GB)", key, _gb(expected))
    error = run_fetch(_fetch, (key,), label=key, cancel_event=cancel_event,
                      poll_s=poll_s, on_tick=tick)
    path = cached_path(key)
    if error or path is None:
        cause = error or "file non trovato dopo il download"
        logger.warning("Download del modello di traduzione fallito: %s", cause)
        raise RuntimeError(
            f"Download del modello di traduzione non riuscito ({cause}). Controlla la "
            "connessione e riprova: il download riparte da dove si è fermato.")
    if on_progress:
        on_progress(1.0)
    if on_status:
        on_status("Modello di traduzione scaricato")
    return path
