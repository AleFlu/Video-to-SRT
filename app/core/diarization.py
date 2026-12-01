"""
diarization.py — Chi parla e quando (diarizzazione) e assegnazione delle parole alle voci.

Modulo senza Qt e senza ``engine``. La diarizzazione usa sherpa-onnx (importato solo dentro
``diarize``) con la pipeline pyannote: segmentazione ``pyannote-segmentation-3.0`` →
impronta della voce ``3dspeaker campplus`` → raggruppamento (numero di persone dato, oppure
soglia). I modelli stanno in una cartella passata da chi chiama (``engine``: inclusi
nell'app, o ``_build_speakers/`` durante lo sviluppo).

Whisper e diarizzazione restano indipendenti: si incontrano solo in ``assign_speakers``,
che dà a ogni parola la voce del turno con cui si sovrappone di più.
"""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
SEGMENTATION_MODEL = "pyannote-segmentation-3-0/model.onnx"
EMBEDDING_MODEL = "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
MODEL_FILES = (SEGMENTATION_MODEL, EMBEDDING_MODEL)

# Soglia del raggruppamento quando il numero di persone non è noto (distanza coseno tra le
# impronte: più bassa = più persone). Valore di sherpa-onnx, da rivedere con le prove.
AUTO_THRESHOLD = 0.5
# Turni più corti di così non si considerano (rumori, colpi di tosse); pause più corte di
# così dentro la stessa voce si chiudono.
MIN_DURATION_ON = 0.3
MIN_DURATION_OFF = 0.5
# Una parola che non cade in nessun turno prende la voce del turno più vicino entro questa
# distanza; oltre resta senza voce.
NEAREST_TURN_S = 0.5


@dataclass(frozen=True)
class Turn:
    """Un tratto in cui parla una voce. ``speaker`` è "1", "2", … in ordine di apparizione."""

    start: float
    end: float
    speaker: str


class DiarizationUnavailable(RuntimeError):
    """sherpa-onnx o i modelli non ci sono: la trascrizione prosegue senza voci."""


def missing_models(models_dir: Optional[str]) -> List[str]:
    """File dei modelli che mancano in ``models_dir`` (tutti se la cartella è None)."""
    if not models_dir:
        return list(MODEL_FILES)
    return [f for f in MODEL_FILES if not (Path(models_dir) / f).is_file()]


def available(models_dir: Optional[str]) -> bool:
    """True se sherpa-onnx è importabile e i modelli ci sono."""
    if missing_models(models_dir):
        return False
    import importlib.util
    try:
        return importlib.util.find_spec("sherpa_onnx") is not None
    except (ImportError, ValueError):
        return False


def _num_threads() -> int:
    return max(1, min(4, (os.cpu_count() or 2) // 2))


def diarize(samples, *, num_speakers: Optional[int] = None, models_dir: Optional[str],
            cancel_event: Optional[threading.Event] = None,
            on_progress: Optional[Callable[[float], None]] = None) -> List[Turn]:
    """Turni di parola di ``samples`` (audio mono float32 a 16 kHz).

    ``num_speakers`` None = numero di persone stimato (``AUTO_THRESHOLD``). Con
    ``cancel_event`` impostato si interrompe e ritorna ``[]`` (chi chiama controlla
    l'annullamento). ``on_progress(frazione)`` riceve l'avanzamento 0–1.
    Solleva ``DiarizationUnavailable`` se mancano sherpa-onnx o i modelli.
    """
    missing = missing_models(models_dir)
    if missing:
        raise DiarizationUnavailable("modelli mancanti: " + ", ".join(missing))
    try:
        import sherpa_onnx
    except ImportError as e:
        raise DiarizationUnavailable(f"sherpa-onnx non disponibile: {e}") from e

    base = Path(models_dir)
    threads = _num_threads()
    config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                model=str(base / SEGMENTATION_MODEL)),
            num_threads=threads),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=str(base / EMBEDDING_MODEL), num_threads=threads),
        clustering=sherpa_onnx.FastClusteringConfig(
            num_clusters=num_speakers if num_speakers and num_speakers > 0 else -1,
            threshold=AUTO_THRESHOLD),
        min_duration_on=MIN_DURATION_ON,
        min_duration_off=MIN_DURATION_OFF,
    )
    if not config.validate():
        raise DiarizationUnavailable("configurazione dei modelli non valida")
    engine = sherpa_onnx.OfflineSpeakerDiarization(config)

    def callback(done: int, total: int) -> int:
        if on_progress and total:
            on_progress(done / total)
        return 1 if cancel_event is not None and cancel_event.is_set() else 0

    result = engine.process(samples, callback=callback)
    if cancel_event is not None and cancel_event.is_set():
        return []
    raw = [(float(s.start), float(s.end), int(s.speaker)) for s in result.sort_by_start_time()]
    return _relabel(raw)


def _relabel(raw: Sequence) -> List[Turn]:
    """Voci rinumerate "1", "2", … nell'ordine in cui parlano per la prima volta."""
    names: Dict[int, str] = {}
    turns = []
    for start, end, spk in sorted(raw, key=lambda t: (t[0], t[1])):
        if end <= start:
            continue
        if spk not in names:
            names[spk] = str(len(names) + 1)
        turns.append(Turn(round(start, 3), round(end, 3), names[spk]))
    return turns


def speaker_at(start: float, end: float, turns: Sequence[Turn],
               nearest_s: float = NEAREST_TURN_S) -> Optional[str]:
    """Voce del turno che si sovrappone di più a ``[start, end]``; senza sovrapposizione
    quella del turno più vicino entro ``nearest_s``; altrimenti None."""
    best, best_overlap = None, 0.0
    for t in turns:
        overlap = min(end, t.end) - max(start, t.start)
        if overlap > best_overlap or (overlap == best_overlap and best is None and overlap > 0):
            best, best_overlap = t.speaker, overlap
    if best is not None:
        return best
    near, near_dist = None, nearest_s
    mid = (start + end) / 2
    for t in turns:
        dist = 0.0 if t.start <= mid <= t.end else min(abs(mid - t.start), abs(mid - t.end))
        if dist <= near_dist:
            near, near_dist = t.speaker, dist
    return near


def assign_speakers(words: Sequence, turns: Sequence[Turn]) -> None:
    """Imposta ``speaker`` su ogni parola (``core.subtitle_layout.Word``) secondo i turni.

    Le parole sintetiche (testo di un segmento senza tempi per parola) prendono la voce
    dell'intero segmento. Senza turni non cambia nulla.
    """
    if not turns:
        return
    for w in words:
        w.speaker = speaker_at(float(w.start), float(w.end), turns)
