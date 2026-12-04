"""
burn_in.py — Video con i sottotitoli impressi nell'immagine ("burn-in").

I sottotitoli sono disegnati con Qt da ``core.subtitle_render`` (lo stesso disegno
dell'anteprima dell'editor) in PNG trasparenti grandi quanto il fotogramma; ffmpeg li sovrappone al video con il filtro
``overlay``, leggendoli come una sequenza di immagini con le loro durate (concat demuxer).
Così non serve un ffmpeg con libass o freetype: quello di Homebrew non li ha.

L'uscita è sempre MP4 (H.264 + AAC), adatta a reel e social.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

from PySide6.QtCore import QThread, Signal

import platform_support
from core.subtitle_model import WordTiming
from core.subtitle_render import CaptionStyle, render_subtitle

logger = logging.getLogger(__name__)

_POLL_S = 0.2
_MIN_SEGMENT_S = 0.001      # le durate più brevi vengono saltate (concat non le accetta)


class BurnInError(RuntimeError):
    """Esportazione del video non riuscita (messaggio in italiano)."""


class BurnInCancelled(Exception):
    """Esportazione annullata dall'utente."""


# ── Informazioni sul video ───────────────────────────────────────────────────

@dataclass(frozen=True)
class VideoInfo:
    width: int           # dimensioni come si vede il video (rotazione già applicata)
    height: int
    duration: float      # secondi
    has_audio: bool
    bitrate_kbps: int = 0   # bitrate complessivo dichiarato dal file (0 = sconosciuto)
    video_codec: str = ""   # es. "h264", "hevc"
    audio_codecs: Tuple[str, ...] = ()   # una voce per traccia audio
    # Colori dichiarati dal file ("" = non dichiarato): matrice, primari, trasferimento
    color_space: str = ""
    color_primaries: str = ""
    color_trc: str = ""

    @property
    def hdr(self) -> bool:
        """True per i video HDR (HLG dell'iPhone, PQ/HDR10)."""
        return self.color_trc in _HDR_TRC


# Trasferimenti HDR e bianco di riferimento di ognuno (frazione del valore massimo):
# un sottotitolo bianco "pieno" in HDR sarebbe al picco di luminosità e abbaglierebbe
_HDR_TRC = {"arib-std-b67": 0.75, "smpte2084": 0.58}

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VIDEO_RE = re.compile(r"Stream #\S+.*?: Video: (\w+).*?(\d{2,5})x(\d{2,5})")
_PIX_FMT_RE = re.compile(r", (\w+)(?:\(([^)]*)\))?, \d{2,5}x\d{2,5}")
_AUDIO_RE = re.compile(r"Stream #\S+.*?: Audio: (\w+)")
_ROTATION_RE = re.compile(r"rotation of (-?\d+(?:\.\d+)?) degrees")
_BITRATE_RE = re.compile(r"Duration:.*?bitrate:\s*(\d+)\s*kb/s")
# Valori che ffmpeg scrive da soli quando matrice, primari e trasferimento coincidono
_COLOR_NAMES = {"bt709", "bt2020nc", "bt2020", "smpte170m", "bt470bg", "smpte240m"}


def _colors(details: str) -> Tuple[str, str, str]:
    """(matrice, primari, trasferimento) dalle parentesi dopo il formato dei pixel:
    "tv, bt2020nc/bt2020/arib-std-b67" oppure "tv, bt709" quando sono uguali (allora il
    trasferimento non si deduce: per un nome di matrice non è un trasferimento valido)."""
    for item in (x.strip() for x in details.split(",")):
        parts = item.split("/")
        if len(parts) == 3:
            return parts[0], parts[1], "" if parts[2] == "unknown" else parts[2]
        if item in _COLOR_NAMES:
            return item, item, ""
    return "", "", ""


def parse_probe(stderr: str) -> Optional[VideoInfo]:
    """VideoInfo dall'output di ``ffmpeg -i`` (None se non c'è una traccia video)."""
    video = _VIDEO_RE.search(stderr)
    if not video:
        return None
    width, height = int(video.group(2)), int(video.group(3))
    rotation = _ROTATION_RE.search(stderr[video.start():])
    if rotation and round(abs(float(rotation.group(1)))) % 180 == 90:
        width, height = height, width          # video del telefono girato di 90°
    duration = 0.0
    m = _DURATION_RE.search(stderr)
    if m:
        duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    audio = tuple(_AUDIO_RE.findall(stderr))
    rate = _BITRATE_RE.search(stderr)
    line_end = stderr.find("\n", video.start())
    pix = _PIX_FMT_RE.search(stderr[video.start():line_end if line_end >= 0 else None])
    space, primaries, trc = _colors(pix.group(2) or "") if pix else ("", "", "")
    return VideoInfo(width, height, duration, bool(audio), int(rate.group(1)) if rate else 0,
                     video.group(1), audio, space, primaries, trc)


def ffmpeg_path() -> Optional[str]:
    """ffmpeg incluso nell'app o nel PATH (None se manca)."""
    try:
        from engine import get_bundled_ffmpeg
        bundled = get_bundled_ffmpeg()
    except Exception:  # noqa: BLE001 — motore non importabile: si cerca nel PATH
        bundled = None
    return bundled or shutil.which(platform_support.ffmpeg_executable_name())


def probe(ffmpeg: str, path: str) -> VideoInfo:
    """Dimensioni, durata e audio del video ``path``."""
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-i", path],
                             capture_output=True, text=True, errors="replace", timeout=60,
                             **platform_support.subprocess_kwargs())
    except (OSError, subprocess.SubprocessError) as e:
        raise BurnInError(f"Impossibile leggere il video ({e}).") from e
    info = parse_probe(out.stderr)
    if info is None:
        raise BurnInError("Il file non contiene una traccia video.")
    return info


# ── Sequenza delle immagini ──────────────────────────────────────────────────

Cue = Tuple[float, float, str]
# Immagine da mostrare: (inizio, fine, testo, parola evidenziata o -1)
Frame = Tuple[float, float, str, int]


def caption_frames(cues: Sequence[Cue], caption: Optional[CaptionStyle] = None,
                   words: Optional[Sequence[Sequence[WordTiming]]] = None) -> List[Frame]:
    """Le immagini da sovrapporre. Senza evidenziazione una per sottotitolo; con lo stile
    "parola evidenziata" e i tempi delle parole (``words[i]`` per ``cues[i]``, come da
    ``core.word_timing.word_spans``) una per parola: dall'inizio della parola all'inizio
    della successiva (la prima dall'inizio del sottotitolo, l'ultima fino alla fine)."""
    frames: List[Frame] = []
    for i, (start, end, text) in enumerate(cues):
        spans = list(words[i]) if words is not None and i < len(words) else []
        if not (caption and caption.highlight and spans):
            frames.append((start, end, text, -1))
            continue
        for k, (a, _b, _t) in enumerate(spans):
            s = start if k == 0 else max(start, a)
            e = end if k == len(spans) - 1 else min(end, spans[k + 1][0])
            if e > s:
                frames.append((s, e, text, k))
    return frames


def overlay_timeline(cues: Sequence[Cue], duration: float) -> List[Tuple[Optional[int], float]]:
    """Sequenza ``(indice del sottotitolo o None = vuoto, durata)`` che copre 0–``duration``.

    I sottotitoli sono in ordine di inizio; uno che si sovrappone al precedente comincia
    dove l'altro finisce, e niente va oltre la fine del video.
    """
    order = sorted(range(len(cues)), key=lambda i: cues[i][0])
    out: List[Tuple[Optional[int], float]] = []
    t = 0.0
    for i in order:
        start, end, text = cues[i][:3]
        start = max(t, float(start))
        end = min(float(end), duration) if duration > 0 else float(end)
        if not text.strip() or end - start < _MIN_SEGMENT_S:
            continue
        if start - t >= _MIN_SEGMENT_S:
            out.append((None, start - t))
        out.append((i, end - start))
        t = end
    tail = (duration - t) if duration > 0 else 0.0
    out.append((None, max(tail, 0.04)))
    return out


def _concat_quote(path: Path) -> str:
    # barre in avanti anche su Windows: ffmpeg le accetta e non vanno interpretate
    return "'" + path.as_posix().replace("'", "'\\''") + "'"


def write_overlay_sequence(cues: Sequence[Cue], info: VideoInfo, folder: Path,
                           cancel_event: Optional[threading.Event] = None,
                           caption: Optional[CaptionStyle] = None) -> Path:
    """Disegna i sottotitoli in ``folder`` e scrive l'elenco per il concat demuxer.
    ``cues`` sono ``(inizio, fine, testo)`` o le immagini di ``caption_frames``."""
    blank = folder / "vuoto.png"
    render_subtitle("", info.width, info.height).save(str(blank), "PNG")
    lines = ["ffconcat version 1.0"]
    last = blank
    for idx, dur in overlay_timeline(cues, info.duration):
        if cancel_event is not None and cancel_event.is_set():
            raise BurnInCancelled()
        if idx is None:
            path = blank
        else:
            path = folder / f"sub_{idx:05d}.png"
            if not path.exists():
                cue = cues[idx]
                img = render_subtitle(cue[2], info.width, info.height, caption,
                                      cue[3] if len(cue) > 3 else -1)
                if not img.save(str(path), "PNG"):
                    raise BurnInError("Impossibile preparare le immagini dei sottotitoli.")
        lines += [f"file {_concat_quote(path)}", f"duration {dur:.3f}"]
        last = path
    lines.append(f"file {_concat_quote(last)}")   # l'ultima durata vale solo se si ripete
    listing = folder / "sottotitoli.ffconcat"
    listing.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return listing


# ── Comando ffmpeg ───────────────────────────────────────────────────────────

# Minimo per un Full HD (sotto, l'encoder hardware perde dettaglio); per i video più piccoli
# scende in proporzione ai pixel (un 360p non ha bisogno di 4 Mbps), mai sotto _ABS_MIN_KBPS
_HW_MIN_KBPS = 4000
_FULL_HD_PIXELS = 1920 * 1080
_ABS_MIN_KBPS = 300
_HW_MAX_KBPS = 80000
# L'H.264 ha bisogno di circa una volta e mezza il bitrate di HEVC, VP9 e AV1 per la
# stessa qualità
_H264_FROM_EFFICIENT = 1.5
_EFFICIENT_CODECS = {"hevc", "vp9", "av1"}


def _kbps(info: VideoInfo, codec: str) -> int:
    """Bitrate per l'encoder ``codec`` ("h264" o "hevc"): quello della sorgente, di più
    se si passa a un codec meno efficiente, entro limiti ragionevoli."""
    kbps = info.bitrate_kbps or 10000
    if codec == "h264" and info.video_codec in _EFFICIENT_CODECS:
        kbps = int(kbps * _H264_FROM_EFFICIENT)
    pixels = max(1, info.width * info.height)
    floor = max(_ABS_MIN_KBPS, min(_HW_MIN_KBPS, round(_HW_MIN_KBPS * pixels / _FULL_HD_PIXELS)))
    return min(_HW_MAX_KBPS, max(floor, kbps))


def video_encoders(ffmpeg: str, info: VideoInfo) -> List[List[str]]:
    """Encoder da provare in ordine, tra quelli dell'ffmpeg disponibile.

    Un video HDR (iPhone) resta HDR: HEVC a 10 bit, prima quello hardware del Mac poi
    libx265. Poi, e per tutti gli altri video, H.264: prima quello hardware del Mac
    (VideoToolbox: ~6 volte più veloce; bitrate pari a quello della sorgente, così il file
    non pesa più dell'originale), poi libx264, poi quello di Windows; mpeg4 come ultima
    risorsa. Se uno fallisce si passa al successivo.
    """
    try:
        out = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-encoders"],
                             capture_output=True, text=True, errors="replace", timeout=30,
                             **platform_support.subprocess_kwargs()).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    names = set(re.findall(r"^\s*V\S*\s+(\S+)", out, re.MULTILINE))
    candidates: List[List[str]] = []
    if info.hdr:
        hevc = f"{_kbps(info, 'hevc')}k"
        if "hevc_videotoolbox" in names:
            candidates.append(["-c:v", "hevc_videotoolbox", "-profile:v", "main10",
                               "-b:v", hevc, "-pix_fmt", "p010le", "-tag:v", "hvc1"])
        if "libx265" in names:
            # libx265 scrive i colori nel flusso solo se glieli si passa così
            x265 = (f"log-level=error:colorprim={info.color_primaries or 'bt2020'}"
                    f":transfer={info.color_trc}"
                    f":colormatrix={info.color_space or 'bt2020nc'}")
            candidates.append(["-c:v", "libx265", "-preset", "fast", "-crf", "20",
                               "-x265-params", x265, "-pix_fmt", "yuv420p10le",
                               "-tag:v", "hvc1"])
    h264 = f"{_kbps(info, 'h264')}k"
    if "h264_videotoolbox" in names:
        candidates.append(["-c:v", "h264_videotoolbox", "-b:v", h264, "-pix_fmt", "yuv420p"])
    if "libx264" in names:
        candidates.append(["-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                           "-pix_fmt", "yuv420p"])
    if "h264_mf" in names:
        candidates.append(["-c:v", "h264_mf", "-b:v", h264, "-pix_fmt", "yuv420p"])
    candidates.append(["-c:v", "mpeg4", "-q:v", "2", "-pix_fmt", "yuv420p"])
    return candidates


def build_command(ffmpeg: str, source: str, listing: Path, output: str, info: VideoInfo,
                  encoder_args: Sequence[str]) -> List[str]:
    """Il comando ffmpeg: sottotitoli sovrapposti, colori dichiarati della sorgente
    (senza, un video HDR esce slavato), audio copiato se è già AAC, tutte le tracce."""
    sub = "[1:v]format=rgba"
    white = _HDR_TRC.get(info.color_trc)
    if white is not None:
        sub += f",colorchannelmixer=rr={white}:gg={white}:bb={white}"
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y",
           "-i", source,
           "-f", "concat", "-safe", "0", "-i", str(listing),
           "-filter_complex",
           f"{sub}[sub];[0:v][sub]overlay=0:0:eof_action=pass:format=auto[v]",
           "-map", "[v]"]
    if info.has_audio:
        cmd += ["-map", "0:a"]
        if info.audio_codecs and all(c == "aac" for c in info.audio_codecs):
            cmd += ["-c:a", "copy"]
        else:
            cmd += ["-c:a", "aac", "-b:a", "192k"]
    cmd += list(encoder_args)
    for flag, value in (("-colorspace", info.color_space),
                        ("-color_primaries", info.color_primaries),
                        ("-color_trc", info.color_trc)):
        if value:
            cmd += [flag, value]
    cmd += ["-movflags", "+faststart", "-progress", "pipe:1", "-nostats", output]
    return cmd


def _stop(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def burn_in(source: str, cues: Sequence[Cue], output: str, *,
            ffmpeg: Optional[str] = None,
            on_progress: Optional[Callable[[float], None]] = None,
            cancel_event: Optional[threading.Event] = None,
            caption: Optional[CaptionStyle] = None,
            words: Optional[Sequence[Sequence[WordTiming]]] = None) -> None:
    """Scrive in ``output`` (MP4) il video ``source`` con i sottotitoli ``cues`` impressi.

    ``cues`` = ``(inizio, fine, testo)`` in secondi; ``caption`` lo stile (predefinito se
    None) e ``words`` i tempi delle parole di ogni sottotitolo, per lo stile con la parola
    evidenziata (``caption_frames``). ``on_progress`` riceve 0–1.
    Annullabile con ``cancel_event`` (BurnInCancelled; il file parziale viene rimosso).
    """
    ffmpeg = ffmpeg or ffmpeg_path()
    if not ffmpeg:
        raise BurnInError("ffmpeg non trovato: serve per esportare il video.")
    if os.path.abspath(source) == os.path.abspath(output):
        raise BurnInError("Il video esportato non può sostituire quello originale.")
    info = probe(ffmpeg, source)

    shown = [0.0]

    def progress(value: float) -> None:
        value = max(shown[0], min(1.0, value))     # mai all'indietro
        shown[0] = value
        if on_progress:
            on_progress(value)

    progress(0.0)
    with tempfile.TemporaryDirectory(prefix="videosrt_burn_") as tmp:
        tmp_dir = Path(tmp)
        listing = write_overlay_sequence(caption_frames(cues, caption, words), info, tmp_dir,
                                         cancel_event, caption)
        progress(0.02)
        encoders = video_encoders(ffmpeg, info)
        for n, encoder in enumerate(encoders):
            cmd = build_command(ffmpeg, source, listing, output, info, encoder)
            try:
                _run_ffmpeg(cmd, info.duration, tmp_dir / f"ffmpeg_{n}.log", output,
                            progress, cancel_event)
                break
            except BurnInError as e:
                if n == len(encoders) - 1:
                    raise
                logger.warning("Encoder %s non riuscito, provo il successivo: %s",
                               encoder[1], e)
    progress(1.0)


def _run_ffmpeg(cmd: List[str], duration: float, err_path: Path, output: str,
                progress: Callable[[float], None],
                cancel_event: Optional[threading.Event]) -> None:
    """Esegue ffmpeg riportando l'avanzamento; file parziale rimosso se non riesce."""
    logger.info("Esportazione video con sottotitoli: %s", " ".join(cmd))
    ok = False
    with open(err_path, "w", encoding="utf-8", errors="replace") as err:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True,
                                errors="replace", bufsize=1,
                                **platform_support.subprocess_kwargs())
        reader = threading.Thread(target=_read_progress, args=(proc, duration, progress),
                                  daemon=True)
        reader.start()
        try:
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    _stop(proc)
                    raise BurnInCancelled()
                time.sleep(_POLL_S)
            reader.join(2)
            ok = proc.returncode == 0
        finally:
            if proc.poll() is None:
                _stop(proc)
            if not ok:
                _remove(output)
    if not ok:
        tail = err_path.read_text(encoding="utf-8", errors="replace").strip()
        tail = "\n".join(tail.splitlines()[-6:])
        logger.warning("ffmpeg (burn-in) fallito, codice %s:\n%s", proc.returncode, tail)
        raise BurnInError(f"ffmpeg non è riuscito a creare il video.\n\n{tail}")


def _read_progress(proc: subprocess.Popen, duration: float,
                   progress: Callable[[float], None]) -> None:
    """Legge ``-progress pipe:1`` (``out_time_us=…``) e riporta l'avanzamento 2–99 %."""
    if proc.stdout is None:
        return
    for line in proc.stdout:
        key, _, value = line.strip().partition("=")
        if key in ("out_time_us", "out_time_ms") and duration > 0:
            try:
                seconds = int(value) / 1e6
            except ValueError:
                continue
            progress(0.02 + 0.97 * min(1.0, seconds / duration))


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


# ── Thread per la UI ─────────────────────────────────────────────────────────

class BurnInWorker(QThread):
    """Esegue ``burn_in`` fuori dal thread della UI.

    Segnali: ``progress(float)`` 0–1, ``done(str)`` percorso del video, ``failed(str)``,
    ``cancelled()``.
    """

    progress = Signal(float)
    done = Signal(str)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, source: str, cues: Sequence[Cue], output: str, parent=None, *,
                 caption: Optional[CaptionStyle] = None,
                 words: Optional[Sequence[Sequence[WordTiming]]] = None):
        super().__init__(parent)
        self.source = source
        self.cues = list(cues)
        self.output = output
        self.caption = caption
        self.words = [list(w) for w in words] if words is not None else None
        self._cancel = threading.Event()

    def request_cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:  # noqa: D401 — override QThread
        try:
            burn_in(self.source, self.cues, self.output,
                    on_progress=self.progress.emit, cancel_event=self._cancel,
                    caption=self.caption, words=self.words)
        except BurnInCancelled:
            self.cancelled.emit()
        except BurnInError as e:
            self.failed.emit(str(e))
        except Exception as e:  # noqa: BLE001 — qualsiasi errore va mostrato all'utente
            logger.exception("Esportazione video non riuscita")
            self.failed.emit(str(e) or type(e).__name__)
        else:
            self.done.emit(self.output)
