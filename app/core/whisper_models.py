"""
whisper_models.py — Catalogo dei modelli Whisper, modello consigliato per il computer,
modelli già scaricati e download con avanzamento.

I modelli stanno nella cache di Hugging Face (la stessa che usa faster-whisper):
``$HF_HUB_CACHE``, altrimenti ``$HF_HOME/hub``, altrimenti ``~/.cache/huggingface/hub``.
Nessun import pesante a livello di modulo: faster-whisper serve solo per scaricare.
"""

from __future__ import annotations

import logging
import os
import pickle
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence

logger = logging.getLogger(__name__)

GIB = 1024 ** 3

# label/ram/quality: mostrati nella Home. download_gb: dimensione del download.
MODELS: Dict[str, Dict] = {
    "tiny":           {"label": "tiny — Test rapidi",               "ram": "~1 GB",
                       "quality": "★☆☆☆☆", "download_gb": 0.08},
    "base":           {"label": "base — Qualità base",              "ram": "~1 GB",
                       "quality": "★★☆☆☆", "download_gb": 0.15},
    "small":          {"label": "small — Discreta per italiano",    "ram": "~2 GB",
                       "quality": "★★★☆☆", "download_gb": 0.48},
    "medium":         {"label": "medium — Buona qualità",           "ram": "~5 GB",
                       "quality": "★★★★☆", "download_gb": 1.5},
    "large-v3":       {"label": "large-v3 — Massima qualità",       "ram": "~6 GB",
                       "quality": "★★★★★", "download_gb": 3.1},
    "large-v3-turbo": {"label": "large-v3-turbo — Ottima e veloce", "ram": "~4 GB",
                       "quality": "★★★★½", "download_gb": 1.6},
}
DEFAULT_MODEL = "large-v3"

# Repository Hugging Face (come faster_whisper.utils._MODELS)
_REPOS = {
    "tiny": "Systran/faster-whisper-tiny",
    "base": "Systran/faster-whisper-base",
    "small": "Systran/faster-whisper-small",
    "medium": "Systran/faster-whisper-medium",
    "large-v3": "Systran/faster-whisper-large-v3",
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
}


class DownloadCancelled(Exception):
    """Download interrotto dall'utente (riprende da dove era arrivato la volta dopo)."""


# ── Consiglio in base all'hardware ───────────────────────────────────────────

def recommend_model(ram_bytes: int, has_cuda: bool) -> str:
    """Modello consigliato: il migliore che il computer usa senza fatica.

    GPU NVIDIA o almeno 16 GB di RAM → large-v3; 8 GB → large-v3-turbo (quasi la stessa
    qualità, metà memoria, molto più veloce); 4 GB → small; meno → base. RAM sconosciuta
    (0) → large-v3-turbo. Le soglie tollerano la RAM "vista" un po' sotto quella dichiarata.
    """
    if has_cuda:
        return "large-v3"
    if ram_bytes <= 0:
        return "large-v3-turbo"
    gib = ram_bytes / GIB
    if gib >= 15:
        return "large-v3"
    if gib >= 7:
        return "large-v3-turbo"
    if gib >= 3.5:
        return "small"
    return "base"


# ── Cache di Hugging Face ────────────────────────────────────────────────────

def model_repo(key: str) -> str:
    return _REPOS[key]


def hub_cache_dir() -> Path:
    env = os.environ.get("HF_HUB_CACHE")
    if env:
        return Path(env)
    home = os.environ.get("HF_HOME")
    if home:
        return Path(home) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def _repo_dir(key: str) -> Path:
    return hub_cache_dir() / ("models--" + model_repo(key).replace("/", "--"))


def is_downloaded(key: str) -> bool:
    """True se nella cache c'è una copia completa del modello (pesi e configurazione)."""
    if key not in _REPOS:
        return False
    snapshots = _repo_dir(key) / "snapshots"
    try:
        return any((s / "model.bin").is_file() and (s / "config.json").is_file()
                   for s in snapshots.iterdir())
    except OSError:
        return False


def _downloaded_bytes(key: str) -> int:
    """Byte già arrivati (file completi e parziali), per l'avanzamento."""
    blobs = _repo_dir(key) / "blobs"
    total = 0
    try:
        for f in blobs.iterdir():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    except OSError:
        pass
    return total


# ── Download ─────────────────────────────────────────────────────────────────

def _child(fetch: Callable[..., None], args: Sequence[Any], conn) -> None:
    """Corpo del processo di download: manda indietro None o il messaggio d'errore."""
    try:
        fetch(*args)
    except BaseException as e:  # noqa: BLE001 — riportato al processo dell'app
        conn.send(f"{type(e).__name__}: {e}" if not str(e) else str(e))
    else:
        conn.send(None)
    finally:
        conn.close()


def _in_process(fetch: Callable[..., None]) -> bool:
    """True se ``fetch`` si può eseguire in un altro processo: una funzione a livello di
    modulo che il figlio ritrova importando quel modulo (non una sostituita a runtime)."""
    module = sys.modules.get(getattr(fetch, "__module__", ""), None)
    if module is None or getattr(module, getattr(fetch, "__qualname__", ""), None) is not fetch:
        return False
    try:
        pickle.dumps(fetch)
    except Exception:  # noqa: BLE001 — lambda, funzioni annidate
        return False
    return True


def run_fetch(fetch: Callable[..., None], args: Sequence[Any] = (), *, label: str,
              cancel_event: Optional[threading.Event] = None, poll_s: float = 0.5,
              on_tick: Optional[Callable[[], None]] = None) -> Optional[str]:
    """Esegue ``fetch(*args)`` in un processo a parte e aspetta, chiamando ``on_tick``
    ogni ``poll_s`` secondi (avanzamento). Restituisce None se è andato bene, altrimenti
    il messaggio d'errore.

    In un processo perché "Annulla" lo deve fermare davvero: un thread non si può
    interrompere e il download continuava in sottofondo (e un secondo tentativo ne
    faceva partire un altro). Annullato: il processo viene terminato e si solleva
    DownloadCancelled; i file parziali restano e il download successivo riparte da lì.
    Una funzione che non si può passare a un altro processo (sostituita nei test) gira
    in un thread.
    """
    if not _in_process(fetch):
        return _run_in_thread(fetch, args, label, cancel_event, poll_s, on_tick)
    import multiprocessing
    ctx = multiprocessing.get_context("spawn")
    receiver, sender = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_child, args=(fetch, tuple(args), sender),
                       name=f"download-{label}", daemon=True)
    proc.start()
    sender.close()
    try:
        while True:
            proc.join(poll_s)
            if cancel_event is not None and cancel_event.is_set():
                raise DownloadCancelled(label)
            if not proc.is_alive():
                break
            if on_tick:
                on_tick()
        message: Optional[str] = None
        got = False
        if receiver.poll(1):
            try:
                message, got = receiver.recv(), True
            except EOFError:
                pass
        if not got:
            message = f"il processo di download si è fermato (codice {proc.exitcode})"
        return message
    finally:
        if proc.is_alive():
            proc.terminate()
            proc.join(5)
            if proc.is_alive():
                proc.kill()
                proc.join(5)
        receiver.close()


def _run_in_thread(fetch: Callable[..., None], args: Sequence[Any], label: str,
                   cancel_event: Optional[threading.Event], poll_s: float,
                   on_tick: Optional[Callable[[], None]]) -> Optional[str]:
    errors: list = []

    def run():
        try:
            fetch(*args)
        except BaseException as e:  # noqa: BLE001 — riportato al chiamante
            errors.append(e)

    worker = threading.Thread(target=run, name=f"download-{label}", daemon=True)
    worker.start()
    while True:
        worker.join(poll_s)
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelled(label)
        if not worker.is_alive():
            break
        if on_tick:
            on_tick()
    return str(errors[0]) if errors else None


def _fetch(key: str) -> None:
    """Scarica il modello nella cache (riprende un download interrotto)."""
    from faster_whisper.utils import download_model
    download_model(key)


def _gb(n: float) -> str:
    return f"{n / 1e9:.1f}".replace(".", ",")


def download(key: str, *, on_status: Optional[Callable[[str], None]] = None,
             on_progress: Optional[Callable[[float], None]] = None,
             cancel_event: Optional[threading.Event] = None, poll_s: float = 0.5) -> None:
    """Scarica ``key`` riportando stato e avanzamento (0–1, mai all'indietro).

    ``cancel_event`` ferma il download (``run_fetch``) con DownloadCancelled: i file
    parziali restano nella cache e il download successivo riparte da lì. Errori di rete
    → RuntimeError con un messaggio in italiano.
    """
    expected = max(1, int(MODELS[key]["download_gb"] * 1e9))
    state = {"last": 0.0, "shown": ""}

    def tick() -> None:
        got = _downloaded_bytes(key)
        frac = min(0.99, got / expected)
        if frac > state["last"]:
            state["last"] = frac
            if on_progress:
                on_progress(frac)
        text = f"Download del modello {key}: {_gb(got)} di ~{_gb(expected)} GB"
        if on_status and text != state["shown"]:   # una riga ogni 0,1 GB
            state["shown"] = text
            on_status(text)

    logger.info("Download del modello %s (~%s GB)", key, _gb(expected))
    error = run_fetch(_fetch, (key,), label=key, cancel_event=cancel_event, poll_s=poll_s,
                      on_tick=tick)
    if error:
        logger.warning("Download del modello %s fallito: %s", key, error)
        raise RuntimeError(
            f"Download del modello {key} non riuscito ({error}). Controlla la "
            "connessione e riprova: il download riparte da dove si è fermato.")
    if on_progress:
        on_progress(1.0)
    if on_status:
        on_status(f"Modello {key} scaricato")

