"""
test_player_frames.py — Il monitor mostra il fotogramma anche col player fermo.

Bug: su un progetto appena aperto, dopo Stop o a fine video il QMediaPlayer è fermo
(StoppedState) e uno spostamento del playhead non produce fotogrammi: il monitor restava
nero (solo i sottotitoli) finché non si premeva Play. In pausa invece funzionava.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
from PySide6.QtWidgets import QApplication

_FFMPEG = shutil.which("ffmpeg")
pytestmark = pytest.mark.skipif(_FFMPEG is None, reason="ffmpeg non installato")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    path = tmp_path_factory.mktemp("clip") / "clip.mp4"
    subprocess.run([_FFMPEG, "-v", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10:duration=4",
                    "-f", "lavfi", "-i", "sine=duration=4",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    str(path)], check=True)
    return path


def _wait(ms: int) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _wait_until(cond, ms: int = 5000) -> bool:
    for _ in range(ms // 50):
        if cond():
            return True
        _wait(50)
    return cond()


def _player(clip):
    from core.audio_player import AudioPlayer
    p = AudioPlayer()
    p.set_volume(0.0)
    sink = QVideoSink()
    p._player.setVideoOutput(sink)
    frames = []
    sink.videoFrameChanged.connect(lambda f: frames.append(f.isValid()))
    p.load(str(clip))
    assert _wait_until(p.is_ready)
    _wait(300)
    return p, sink, frames


def _frame_after_seek(p, frames, ms: int) -> bool:
    frames.clear()
    p.seek(ms)
    return _wait_until(lambda: any(frames), 3000)


def test_seek_on_a_just_opened_video_shows_the_frame(app, clip):
    p, _sink, frames = _player(clip)
    assert p._player.playbackState() == QMediaPlayer.StoppedState
    assert _frame_after_seek(p, frames, 2000)
    assert p.position() == 2000
    assert not p.is_playing()
    p.unload()


def test_seek_after_stop_shows_the_frame(app, clip):
    p, _sink, frames = _player(clip)
    p.play()
    _wait(400)
    p.stop()
    _wait(200)
    assert _frame_after_seek(p, frames, 1500)
    assert not p.is_playing()
    p.unload()


def test_seek_after_the_end_shows_the_frame(app, clip):
    p, _sink, frames = _player(clip)
    p.seek(3500)
    p.play()
    assert _wait_until(lambda: p._player.mediaStatus() == QMediaPlayer.EndOfMedia, 4000)
    assert _frame_after_seek(p, frames, 1000)
    assert p.position() == 1000
    p.unload()
