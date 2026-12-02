"""
translation_models.py — Il modello di traduzione su disco: catalogo, file .gguf, spazio
libero e download con avanzamento.

Un solo modello, scelto nella fase 0 (``docs/plans/traduzione-fase0-risultati.md``):
Gemma 4 E4B, quantizzazione Q4_0, licenza Apache 2.0. Sta nella cache di Hugging Face,
la stessa dei modelli Whisper; un file ``.gguf`` scelto a mano ha la precedenza.
Nessun import pesante a livello di modulo: llama.cpp e huggingface_hub servono solo
dentro le funzioni.
"""

from __future__ import annotations

import importlib.util
import logging
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Dict, Optional, Union

from core.whisper_models import DownloadCancelled, hub_cache_dir

logger = logging.getLogger(__name__)

MODEL: Dict[str, Union[str, int, float]] = {
    "key": "gemma-4-E4B-it-Q4_0",
    "repo": "ggml-org/gemma-4-E4B-it-GGUF",
    "file": "gemma-4-E4B-it-Q4_0.gguf",
    "bytes": 4_590_000_000,
    "license": "Apache 2.0",
    # s per sottotitolo su un M1 8 GB, codice delle fasi 1–5 (2 dicembre, a macchina
    # libera); poi conta la velocità misurata sul computer (SPEED_SETTINGS_KEY)
    "secs_per_cue": 3.0,
}

# Margine sullo spazio libero oltre la dimensione del file
SPACE_MARGIN = 1.10

# Preferenze: secondi per sottotitolo misurati su questo computer (+ chiave del modello)
# e file .gguf scelto a mano
SPEED_SETTINGS_KEY = "progress/translate_secs_per_cue/"
CUSTOM_PATH_SETTINGS_KEY = "translation/model_path"

# Secondi di audio per sottotitolo, in media (film, fase 0): per stimare quanti
# sottotitoli ci saranno da tradurre
SECS_PER_SUBTITLE = 4.8

__all__ = ["MODEL", "DownloadCancelled", "llama_unavailable_reason", "cached_path",
           "resolve_model", "free_bytes", "enough_space", "download", "translation_minutes"]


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


def _repo_dir() -> Path:
    return hub_cache_dir() / ("models--" + str(MODEL["repo"]).replace("/", "--"))


def cached_path() -> Optional[Path]:
    """Il file del modello nella cache di Hugging Face, se è già stato scaricato."""
    for snap in sorted((_repo_dir() / "snapshots").glob("*")):
        f = snap / str(MODEL["file"])
        if f.is_file():
            return f
    return None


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


def enough_space(path: Path) -> bool:
    """Vero se sul disco di ``path`` c'è posto per il modello, con il 10 % di margine."""
    return free_bytes(path) >= int(MODEL["bytes"]) * SPACE_MARGIN


def _downloaded_bytes(since: float) -> int:
    """Byte arrivati dall'inizio del download: i file nuovi nei blob del modello e in
    quelli condivisi della cache (Xet scrive lì), per l'avanzamento."""
    total = 0
    for folder in (_repo_dir() / "blobs", hub_cache_dir() / "blobs"):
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


def _fetch() -> None:
    """Scarica il file nella cache (riprende un download interrotto)."""
    from huggingface_hub import hf_hub_download
    hf_hub_download(repo_id=str(MODEL["repo"]), filename=str(MODEL["file"]))


def _gb(n: float) -> str:
    return f"{n / 1e9:.1f}".replace(".", ",")


def download(*, on_status: Optional[Callable[[str], None]] = None,
             on_progress: Optional[Callable[[float], None]] = None,
             cancel_event: Optional[threading.Event] = None,
             poll_s: float = 0.5) -> Path:
    """Scarica il modello riportando stato e avanzamento (0–1, mai all'indietro) e
    restituisce il percorso del file.

    ``cancel_event`` interrompe l'attesa con DownloadCancelled: i file parziali restano
    nella cache e il download successivo riparte da lì. Errori di rete → RuntimeError
    con un messaggio in italiano.
    """
    expected = int(MODEL["bytes"])
    errors: list = []
    since = time.time() - 1

    def run():
        try:
            _fetch()
        except BaseException as e:  # noqa: BLE001 — riportato al chiamante
            errors.append(e)

    worker = threading.Thread(target=run, name="download-traduzione", daemon=True)
    worker.start()
    last = 0.0
    shown = ""
    logger.info("Download del modello di traduzione (~%s GB)", _gb(expected))
    while True:
        worker.join(poll_s)
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled(str(MODEL["key"]))
        if not worker.is_alive():
            break
        got = _downloaded_bytes(since)
        frac = min(0.99, got / expected)
        if frac > last:
            last = frac
            if on_progress:
                on_progress(frac)
        text = (f"Download del modello di traduzione: {_gb(got)} di ~{_gb(expected)} GB")
        if on_status and text != shown:
            shown = text
            on_status(text)
    path = cached_path()
    if errors or path is None:
        cause = errors[0] if errors else "file non trovato dopo il download"
        logger.warning("Download del modello di traduzione fallito: %s", cause)
        raise RuntimeError(
            f"Download del modello di traduzione non riuscito ({cause}). Controlla la "
            "connessione e riprova: il download riparte da dove si è fermato.")
    if on_progress:
        on_progress(1.0)
    if on_status:
        on_status("Modello di traduzione scaricato")
    return path
