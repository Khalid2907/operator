"""Comprehensive unit & integration tests for Freefall-ported voice modules in Rivo."""

from __future__ import annotations

import array
import asyncio
import http.server
import json
import math
import socket
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Any

import pytest

from app.voice.asr import HybridASREngine, WhisperCppBackend
from app.voice.audio_pipeline import resample_pcm16_mono
from app.voice.commands import classify_interruption
from app.voice.freefall import (
    EarlyTranscriber,
    EnergyVAD,
    LocalURLError,
    LocalWhisperClient,
    LocalWhisperServer,
    MicrophoneAudioWatch,
    clean_transcript,
    heard_speech,
    is_stop,
    language_name,
    loopback_url,
    normalize_language,
    probe_local,
    read_wav,
    resample,
    rms_dbfs,
    safe_url,
    wav_chunks,
    write_wav,
)
from app.voice.stt import MacOSSpeechRecognizer
from app.voice.wake import WakeWordDaemon


def _sine_pcm16(duration_s: float, *, rate: int = 16000, freq_hz: float = 440.0, amplitude: int = 12000) -> bytes:
    n = int(rate * duration_s)
    samples = array.array(
        "h",
        (int(amplitude * math.sin(2.0 * math.pi * freq_hz * i / rate)) for i in range(n)),
    )
    return samples.tobytes()


def _silence_pcm16(duration_s: float, *, rate: int = 16000) -> bytes:
    return b"\x00\x00" * int(rate * duration_s)


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


# --- 1. EnergyVAD & Steady Noise Escape ---


def test_energy_vad_speech_pause_and_steady_noise_escape() -> None:
    vad = EnergyVAD(
        rate=16000,
        hangover_ms=300,
        start_ms=90,
        noise_escape_ms=300,
        noise_escape_db=10.0,
        noise_steady_db=6.0,
    )
    chunk_s = 0.03
    quiet = _sine_pcm16(chunk_s, amplitude=20)
    loud = _sine_pcm16(chunk_s, amplitude=14000)  # ~-10 dBFS
    steady_fan = _sine_pcm16(chunk_s, amplitude=1800)  # ~-28 dBFS (below peak by >10 dB, still above floor)

    # Establish quiet baseline
    for _ in range(10):
        evs = vad.feed(quiet)
        assert evs == []

    # Loud speech triggers start
    started_any = False
    for _ in range(6):
        evs = vad.feed(loud)
        if any(e.kind == "start" for e in evs):
            started_any = True
    assert started_any is True
    assert len(vad.utterance()) > 0

    # Sustained steady background noise triggers noise escape instead of locking open
    ended_any = False
    for _ in range(25):
        evs = vad.feed(steady_fan)
        if any(e.kind == "end" for e in evs):
            ended_any = True
            break
    assert ended_any is True
    assert vad.utterance() == b""
    assert vad.noise_db >= rms_dbfs(steady_fan) - 2.0


# --- 2. Pre-ASR Silence Gate, Transcript Cleaner & Multilingual Stop ---


def test_heard_speech_clean_transcript_and_multilingual_stop() -> None:
    assert heard_speech(_silence_pcm16(0.5)) is False
    assert heard_speech(_sine_pcm16(0.5, amplitude=10)) is False
    assert heard_speech(_sine_pcm16(0.5, amplitude=6000)) is True

    # Noise tags dropped; dictated parentheticals preserved
    assert clean_transcript("[BLANK_AUDIO]") == ""
    assert clean_transcript("(coughing) ♪") == ""
    assert clean_transcript("[music] open Safari (2024)") == "open Safari (2024)"
    assert clean_transcript("translate (hello) [silence]") == "translate (hello)"

    # Multilingual whole-utterance stops
    for phrase in ("Stop", "Hey Rivo, stop please", "توقف", "خلاص وقف", "arrête", "stopp", "[cough] stop", "止めて"):
        assert is_stop(phrase) is True, f"Expected stop for {phrase!r}"
        assert classify_interruption(phrase).kind == "cancel", f"Expected cancel for {phrase!r}"

    # Must NOT misfire on corrections, pauses, or normal commands containing 'stop'
    assert is_stop("Stop the timer") is False
    assert classify_interruption("Stop the timer").kind == "none"
    assert classify_interruption("Stop, change the plan").kind == "correction"
    assert classify_interruption("Stop, change the plan").replacement_command == "change the plan"
    assert classify_interruption("Wait").kind == "pause"
    assert classify_interruption("استنى").kind == "pause"


# --- 3. Strict WAV I/O, Truncation Rejection & Fast Resampling ---


def test_wav_io_truncation_rejection_and_fast_resample(tmp_path: Path) -> None:
    pcm = _sine_pcm16(0.3, rate=16000, amplitude=8000)
    wav_path = tmp_path / "good.wav"
    write_wav(wav_path, pcm, 16000)
    loaded, sr = read_wav(wav_path)
    assert sr == 16000
    assert loaded == pcm

    # Truncated WAV must be rejected before ASR
    trunc_path = tmp_path / "truncated.wav"
    raw_bytes = wav_path.read_bytes()
    trunc_path.write_bytes(raw_bytes[:-100])
    with pytest.raises(ValueError, match="truncated"):
        read_wav(trunc_path)

    # Fast exact 48k -> 16k (3:1 decimation) and 24k -> 16k (3:2 path)
    pcm48 = _sine_pcm16(0.25, rate=48000, amplitude=9000)
    r16_from_48 = resample(pcm48, 48000, 16000)
    assert len(r16_from_48) == 4000 * 2
    assert rms_dbfs(r16_from_48) > -20.0

    pcm24 = _sine_pcm16(0.25, rate=24000, amplitude=9000)
    r16_from_24 = resample(pcm24, 24000, 16000)
    assert len(r16_from_24) == 4000 * 2
    assert rms_dbfs(r16_from_24) > -20.0

    # Audio pipeline integration preserves stereo -> mono + fast resample
    stereo_48 = array.array("h", [5000, 5000] * 12000).tobytes()
    pipe_out = resample_pcm16_mono(stereo_48, 48000, 16000, src_channels=2)
    assert len(pipe_out) == 4000 * 2

    # Async chunk streaming
    async def _collect() -> bytes:
        buf = bytearray()
        async for chunk, c_rate in wav_chunks(wav_path, realtime=False, chunk_ms=30):
            assert c_rate == 16000
            buf.extend(chunk)
        return bytes(buf)

    assert asyncio.run(_collect()) == pcm


# --- 4. Language Normalization ---


def test_languages_normalization() -> None:
    assert normalize_language("bilingual") == ""
    assert normalize_language("auto") == ""
    assert normalize_language("ar-EG") == "ar"
    assert normalize_language("en_US") == "en"
    assert language_name("ar") == "Arabic"
    assert language_name("en") == "English"
    assert language_name("bilingual") == "Auto"
    with pytest.raises(ValueError):
        normalize_language("english")
    with pytest.raises(ValueError):
        normalize_language("123")


# --- 5. Speculative EarlyTranscriber (Sync + Async + Soft Resume Discard) ---


def test_early_transcriber_speculative_hit_and_soft_resume_discard() -> None:
    calls: list[int] = []

    def fake_stt(pcm: bytes, rate: int) -> str:
        calls.append(len(pcm))
        return "open downloads folder"

    voice = _sine_pcm16(0.03, amplitude=10000)
    quiet = _silence_pcm16(0.03)
    soft_voice = _sine_pcm16(0.03, amplitude=600)  # ~-35 dBFS (> +6 dB above -60 floor)

    # Case A: voice followed by 360 ms quiet pause -> early hit
    early = EarlyTranscriber(transcribe_sync=fake_stt, rate=16000, pause_ms=300)
    buf = bytearray()
    for _ in range(8):
        buf.extend(voice)
        early.feed(voice, buf)
    for _ in range(12):
        buf.extend(quiet)
        early.feed(quiet, buf)
    assert early.stats.started == 1
    result = early.take_sync(timeout_s=5.0)
    assert result == "open downloads folder"
    assert early.stats.used == 1
    assert early.stats.discarded == 0
    early.cancel()

    # Case B: speaker resumes softly after speculative start -> cleanly discarded
    early2 = EarlyTranscriber(transcribe_sync=fake_stt, rate=16000, pause_ms=300)
    buf2 = bytearray()
    for _ in range(8):
        buf2.extend(voice)
        early2.feed(voice, buf2)
    for _ in range(12):
        buf2.extend(quiet)
        early2.feed(quiet, buf2)
    assert early2.stats.started == 1
    buf2.extend(soft_voice)
    early2.feed(soft_voice, buf2)
    assert early2.stats.discarded == 1
    assert early2.take_sync(timeout_s=5.0) is None
    early2.cancel()

    # Case C: Async mode
    async def _run_async() -> str | None:
        async def async_stt(pcm: bytes, rate: int) -> str:
            await asyncio.sleep(0.01)
            return "async hit"

        ea = EarlyTranscriber(transcribe_async=async_stt, rate=16000, pause_ms=300)
        b = bytearray()
        for _ in range(6):
            b.extend(voice)
            ea.feed(voice, b)
        for _ in range(12):
            b.extend(quiet)
            ea.feed(quiet, b)
        return await ea.take()

    assert asyncio.run(_run_async()) == "async hit"

    # Case D: WakeWordDaemon factory
    daemon = WakeWordDaemon(MacOSSpeechRecognizer(), on_wake=lambda _m: None)
    et = daemon.create_early_transcriber(pause_ms=300)
    assert isinstance(et, EarlyTranscriber)
    et.cancel()


# --- 6. MicrophoneAudioWatch Stall & Recovery ---


def test_microphone_audio_watch_stall_and_recovery() -> None:
    watch = MicrophoneAudioWatch(timeout=3.0)
    watch.start(now=100.0)
    assert watch.check(now=102.5) is False
    assert watch.check(now=103.2) is True
    assert watch.check(now=104.0) is False  # only fires once per stall episode
    stalled_s = watch.stalled_for(now=105.0)
    assert stalled_s is not None and abs(stalled_s - 5.0) < 0.01
    # Audio resumes -> one-shot recovery notification
    assert watch.pcm(now=105.5) is True
    assert watch.pcm(now=105.6) is False
    assert watch.stalled_for(now=106.0) is None


# --- 7. Loopback URL Security & LocalWhisperClient HTTP Behavior ---


def test_loopback_url_security_and_client_redirect_refusal() -> None:
    assert loopback_url("http://127.0.0.1:8178/") == "http://127.0.0.1:8178"
    assert loopback_url("http://[::1]:8178") == "http://[::1]:8178"
    assert safe_url("http://127.0.0.1:8178/inference?secret=1") == "http://127.0.0.1:8178/inference"

    for bad in (
        "http://localhost:8178",
        "http://192.168.1.5:8178",
        "https://api.example.com/v1",
        "http://user:pass@127.0.0.1:8178",
        "ftp://127.0.0.1:8178",
    ):
        with pytest.raises(LocalURLError):
            loopback_url(bad)

    requests_seen: list[str] = []
    mode_box = {"redirect": False}

    class _Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            if mode_box["redirect"]:
                self.send_response(302)
                self.send_header("Location", "http://example.com/")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            requests_seen.append(self.path)
            if mode_box["redirect"]:
                self.send_response(302)
                self.send_header("Location", "http://example.com/steal")
                self.end_headers()
                return
            body = json.dumps({"text": " [BLANK_AUDIO] open Chrome (2024) ", "language": "en"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        ok, _msg = probe_local(base)
        assert ok is True

        client = LocalWhisperClient(base)
        # Silence skips HTTP POST completely
        text_s, _lang_s = client.transcribe_pcm(_silence_pcm16(0.4), 16000)
        assert text_s == ""
        assert len(requests_seen) == 0

        # Real audio calls /inference and strips noise tags while keeping (2024)
        text_v, lang_v = client.transcribe_pcm(_sine_pcm16(0.4, amplitude=9000), 16000)
        assert text_v == "open Chrome (2024)"
        assert lang_v == "en"
        assert requests_seen == ["/inference"]

        # HybridASREngine picks warm client first AND enforces silence gate
        engine = HybridASREngine(whisper_client=client)
        sil_res = engine.transcribe(_silence_pcm16(0.4), 16000)
        assert sil_res.backend == "silence-gate"
        assert sil_res.status == "incomplete"

        warm_res = engine.transcribe(_sine_pcm16(0.4, amplitude=9000), 16000)
        assert warm_res.status == "final"
        assert warm_res.backend == "whisper-server"
        assert warm_res.text == "open Chrome (2024)"

        # Redirects must be refused immediately
        mode_box["redirect"] = True
        ok_r, msg_r = probe_local(base)
        assert ok_r is False and "REFUSED" in msg_r
        with pytest.raises(RuntimeError, match="redirected"):
            client.transcribe_pcm(_sine_pcm16(0.4, amplitude=9000), 16000)
    finally:
        srv.shutdown()
        srv.server_close()


# --- 8. Real Warm LocalWhisperServer End-to-End Test (runs if whisper-server + model installed) ---


def test_real_warm_local_whisper_server_end_to_end(tmp_path: Path) -> None:
    wb = WhisperCppBackend()
    if not wb.is_available() or wb.model_path is None:
        pytest.skip("whisper.cpp model not installed")

    port = _free_loopback_port()
    server = LocalWhisperServer(wb.model_path, port=port, threads=4)
    if not server.is_supported():
        pytest.skip("whisper-server binary not installed")

    aiff = tmp_path / "warm_cmd.aiff"
    wav = tmp_path / "warm_cmd.wav"
    subprocess.run(
        ["say", "-v", "Samantha", "-o", str(aiff), "Rivo, open Downloads and organize my files."],
        check=True,
    )
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(aiff), "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    pcm, sr = read_wav(wav)

    try:
        assert server.start(wait_s=15.0) is True
        client = LocalWhisperClient(server.base_url)
        engine = HybridASREngine(whisper=wb, whisper_server=server, whisper_client=client)
        assert engine.status()["whisper_server_running"] is True

        t0 = time.perf_counter()
        res = engine.transcribe(pcm, sr, language_mode="bilingual")
        warm_ms = (time.perf_counter() - t0) * 1000.0

        assert res.status == "final"
        assert res.backend == "whisper-server"
        lower = res.text.lower()
        assert "downloads" in lower and "organize" in lower
        assert warm_ms < 5000.0
    finally:
        server.stop()
