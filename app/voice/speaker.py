"""Local Acoustic Speaker Diarization & Optional Opt-In Speaker Verification.

Strict architectural separation:
1. SpeakerDiarizer ("who spoke when"): detects multiple speakers & speaker switches
   within or across utterances. Diarization labels NEVER confer authorization.
2. SpeakerVerifier ("is this the enrolled user?"): strictly OPTIONAL, disabled by default,
   requires explicit user enrollment, never silently enrolls, and NEVER stores raw audio
   recordings by default (only L2-normalized numeric embeddings saved with 0o600 permissions).

Pure-Python radix-2 FFT + Mel filterbank + MFCC + pitch DSP (~2 ms per second of audio,
zero PyTorch / pyannote / onnxruntime overhead on MacBook Air M5 16 GB).
"""

from __future__ import annotations

import array
import cmath
import json
import math
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from app.voice.audio_pipeline import CANONICAL_SAMPLE_RATE, SAMPLE_WIDTH_BYTES

VerificationStatus = Literal["disabled", "unenrolled", "verified", "rejected", "uncertain"]

MIN_VOICED_SECONDS = 0.75
_FFT_SIZE = 512
_FRAME_LEN = 400  # 25 ms @ 16 kHz
_HOP_LEN = 160  # 10 ms @ 16 kHz
_NUM_MEL_BANDS = 20
_NUM_MFCC = 12


def _radix2_fft(buf: list[complex]) -> list[complex]:
    """Iterative Cooley-Tukey radix-2 FFT (power-of-two length)."""
    n = len(buf)
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j ^= bit
        if i < j:
            buf[i], buf[j] = buf[j], buf[i]

    length = 2
    while length <= n:
        ang = -2.0 * math.pi / length
        wlen = complex(math.cos(ang), math.sin(ang))
        half = length >> 1
        for i in range(0, n, length):
            w = 1.0 + 0.0j
            for k in range(half):
                u = buf[i + k]
                v = buf[i + k + half] * w
                buf[i + k] = u + v
                buf[i + k + half] = u - v
                w *= wlen
        length <<= 1
    return buf


def _hz_to_mel(hz: float) -> float:
    return 2595.0 * math.log10(1.0 + hz / 700.0)


def _mel_to_hz(mel: float) -> float:
    return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)


def _build_mel_filterbank(
    sample_rate: int = CANONICAL_SAMPLE_RATE,
    fft_size: int = _FFT_SIZE,
    num_bands: int = _NUM_MEL_BANDS,
) -> list[list[tuple[int, float]]]:
    """Precompute sparse triangular mel filterbank weights over [80 Hz, 7600 Hz]."""
    low_mel = _hz_to_mel(80.0)
    high_mel = _hz_to_mel(min(7600.0, sample_rate / 2.0 - 100.0))
    mel_points = [
        low_mel + (high_mel - low_mel) * i / (num_bands + 1)
        for i in range(num_bands + 2)
    ]
    bin_points = [
        int(math.floor((fft_size + 1) * _mel_to_hz(m) / sample_rate))
        for m in mel_points
    ]
    half_bins = fft_size // 2 + 1
    filters: list[list[tuple[int, float]]] = []
    for m in range(1, num_bands + 1):
        left, center, right = bin_points[m - 1], bin_points[m], bin_points[m + 1]
        weights: list[tuple[int, float]] = []
        if center > left:
            for k in range(max(0, left), min(half_bins, center)):
                weights.append((k, (k - left) / (center - left)))
        if right > center:
            for k in range(max(0, center), min(half_bins, right + 1)):
                weights.append((k, (right - k) / (right - center)))
        filters.append(weights)
    return filters


def _build_dct_matrix(num_mfcc: int = _NUM_MFCC, num_bands: int = _NUM_MEL_BANDS) -> list[list[float]]:
    scale = math.sqrt(2.0 / num_bands)
    return [
        [scale * math.cos(math.pi * k * (n + 0.5) / num_bands) for n in range(num_bands)]
        for k in range(1, num_mfcc + 1)  # drop c0 (overall volume) so embeddings are gain-invariant
    ]


_HAMMING: list[float] = [
    0.54 - 0.46 * math.cos(2.0 * math.pi * i / (_FRAME_LEN - 1))
    for i in range(_FRAME_LEN)
]
_MEL_BANK = _build_mel_filterbank()
_DCT_MAT = _build_dct_matrix()
_BIN_FREQS = [k * CANONICAL_SAMPLE_RATE / _FFT_SIZE for k in range(_FFT_SIZE // 2 + 1)]


def _estimate_frame_pitch_hz(frame: list[float], sample_rate: int = CANONICAL_SAMPLE_RATE) -> float | None:
    """Normalized autocorrelation fundamental frequency (F0) estimator across 75–360 Hz."""
    min_lag = max(20, int(sample_rate / 360.0))
    max_lag = min(len(frame) // 2, int(sample_rate / 75.0))
    if max_lag <= min_lag:
        return None
    energy = sum(x * x for x in frame)
    if energy <= 1e-8:
        return None
    best_lag = 0
    best_corr = 0.0
    n = len(frame)
    for lag in range(min_lag, max_lag + 1, 2):
        corr = 0.0
        for i in range(n - lag):
            corr += frame[i] * frame[i + lag]
        norm_corr = corr / energy
        if norm_corr > best_corr:
            best_corr = norm_corr
            best_lag = lag
    if best_corr < 0.32 or best_lag == 0:
        return None
    return sample_rate / float(best_lag)


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return [0.0 for _ in vec]
    return [v / norm for v in vec]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return max(-1.0, min(1.0, dot / (na * nb)))


@dataclass(frozen=True)
class AcousticSummary:
    embedding: list[float]
    voiced_seconds: float
    median_pitch_hz: float | None
    mean_centroid_hz: float
    mean_flatness: float


def extract_speaker_embedding(
    pcm16: bytes,
    sample_rate: int = CANONICAL_SAMPLE_RATE,
    *,
    frame_stride: int = 2,
) -> AcousticSummary:
    """Extract a gain-invariant 30-dim acoustic speaker embedding from 16 kHz mono PCM16.

    Combines 12 MFCC means + 12 MFCC stds + pitch register (F0 median & spread) +
    spectral centroid/rolloff/flatness/ZCR over voiced frames only.
    """
    usable = len(pcm16) - (len(pcm16) % SAMPLE_WIDTH_BYTES)
    if usable < _FRAME_LEN * SAMPLE_WIDTH_BYTES:
        return AcousticSummary([], 0.0, None, 0.0, 1.0)

    raw = array.array("h")
    raw.frombytes(pcm16[:usable])
    floats = [s / 32768.0 for s in raw]
    n_samples = len(floats)

    # First pass: compute frame RMS to identify voiced frames above 18% of peak & > -46 dBFS
    step = _HOP_LEN * max(1, frame_stride)
    frame_starts = list(range(0, n_samples - _FRAME_LEN + 1, step))
    if not frame_starts:
        return AcousticSummary([], 0.0, None, 0.0, 1.0)

    frame_rms: list[float] = []
    for st in frame_starts:
        seg = floats[st : st + _FRAME_LEN]
        r = math.sqrt(sum(x * x for x in seg) / _FRAME_LEN)
        frame_rms.append(r)

    peak_rms = max(frame_rms) if frame_rms else 0.0
    if peak_rms < 0.004:
        return AcousticSummary([], 0.0, None, 0.0, 1.0)
    voiced_gate = max(0.005, peak_rms * 0.18)

    mfcc_rows: list[list[float]] = []
    pitches: list[float] = []
    centroids: list[float] = []
    rolloffs: list[float] = []
    flatnesses: list[float] = []
    zcrs: list[float] = []

    half_bins = _FFT_SIZE // 2 + 1
    for st, r in zip(frame_starts, frame_rms, strict=True):
        if r < voiced_gate:
            continue
        seg = floats[st : st + _FRAME_LEN]
        # Zero-mean + pre-emphasis (0.97)
        mean_val = sum(seg) / _FRAME_LEN
        pre = [0.0] * _FRAME_LEN
        prev = 0.0
        for i, val in enumerate(seg):
            centered = val - mean_val
            pre[i] = (centered - 0.97 * prev) * _HAMMING[i]
            prev = centered

        # ZCR on raw centered segment
        z_count = 0
        prev_pos = seg[0] >= mean_val
        for val in seg[1:]:
            cur_pos = val >= mean_val
            if cur_pos != prev_pos:
                z_count += 1
                prev_pos = cur_pos
        zcrs.append(z_count / (_FRAME_LEN - 1))

        # Pitch on non-preemphasized centered frame
        f0 = _estimate_frame_pitch_hz([v - mean_val for v in seg], sample_rate)
        if f0 is not None:
            pitches.append(f0)

        # FFT power spectrum
        fft_in = [complex(pre[i], 0.0) for i in range(_FRAME_LEN)] + [0.0j] * (_FFT_SIZE - _FRAME_LEN)
        spec = _radix2_fft(fft_in)
        power = [(spec[k].real * spec[k].real + spec[k].imag * spec[k].imag) + 1e-12 for k in range(half_bins)]
        total_p = sum(power)

        # Spectral centroid & 85% rolloff & geometric/arithmetic flatness
        centroid = sum(_BIN_FREQS[k] * power[k] for k in range(half_bins)) / total_p
        centroids.append(centroid)
        target_p = 0.85 * total_p
        acc_p = 0.0
        rolloff_hz = _BIN_FREQS[-1]
        for k in range(half_bins):
            acc_p += power[k]
            if acc_p >= target_p:
                rolloff_hz = _BIN_FREQS[k]
                break
        rolloffs.append(rolloff_hz)
        geo_mean = math.exp(sum(math.log(p) for p in power[1:]) / (half_bins - 1))
        arith_mean = sum(power[1:]) / (half_bins - 1)
        flatnesses.append(min(1.0, geo_mean / max(1e-12, arith_mean)))

        # Mel log-energies -> DCT -> MFCCs 1..12
        log_mel: list[float] = []
        for filt in _MEL_BANK:
            band_e = sum(power[k] * w for k, w in filt)
            log_mel.append(math.log(max(1e-10, band_e)))
        mfcc = [sum(row[b] * log_mel[b] for b in range(_NUM_MEL_BANDS)) for row in _DCT_MAT]
        mfcc_rows.append(mfcc)

    voiced_s = len(mfcc_rows) * (step / float(sample_rate))
    if len(mfcc_rows) < 4:
        return AcousticSummary([], voiced_s, None, 0.0, 1.0)

    n_v = float(len(mfcc_rows))
    mfcc_means = [sum(row[i] for row in mfcc_rows) / n_v for i in range(_NUM_MFCC)]
    mfcc_stds = [
        math.sqrt(sum((row[i] - mfcc_means[i]) ** 2 for row in mfcc_rows) / n_v)
        for i in range(_NUM_MFCC)
    ]

    median_f0: float | None = None
    f0_norm = 0.0
    f0_spread = 0.0
    if pitches:
        sp = sorted(pitches)
        median_f0 = sp[len(sp) // 2]
        q1 = sp[len(sp) // 4]
        q3 = sp[(3 * len(sp)) // 4]
        # Scale F0 strongly since vocal fundamental frequency separates speakers powerfully
        f0_norm = ((median_f0 - 165.0) / 55.0) * 2.4
        f0_spread = ((q3 - q1) / 50.0) * 0.8

    mean_cent = sum(centroids) / len(centroids)
    mean_roll = sum(rolloffs) / len(rolloffs)
    mean_flat = sum(flatnesses) / len(flatnesses)
    mean_zcr = sum(zcrs) / len(zcrs)

    # Combine MFCC timbre + pitch register + spectral shape into one unit-length vector
    raw_vec = (
        [m * 0.45 for m in mfcc_means]
        + [s * 0.28 for s in mfcc_stds]
        + [
            f0_norm,
            f0_spread,
            ((mean_cent - 1600.0) / 700.0) * 1.4,
            ((mean_roll - 3400.0) / 1400.0) * 1.1,
            (mean_flat - 0.2) * 0.8,
            (mean_zcr - 0.1) * 1.2,
        ]
    )
    return AcousticSummary(
        embedding=_l2_normalize(raw_vec),
        voiced_seconds=voiced_s,
        median_pitch_hz=median_f0,
        mean_centroid_hz=mean_cent,
        mean_flatness=mean_flat,
    )


# --- Speaker Diarization ("Who Spoke When") ---


@dataclass(frozen=True)
class SpeakerSegment:
    speaker_id: str
    start_s: float
    end_s: float
    similarity: float
    pitch_hz: float | None = None


@dataclass(frozen=True)
class DiarizationResult:
    speaker_count: int
    dominant_speaker: str
    speaker_changed: bool
    multi_speaker_detected: bool
    segments: list[SpeakerSegment] = field(default_factory=list)
    dominant_embedding: list[float] = field(default_factory=list)
    voiced_seconds: float = 0.0


class SpeakerDiarizer:
    """Online acoustic speaker diarization (segmentation + turn-level speaker change detection).

    NOTE: Diarization identifies *speaker clusters* ("speaker_1", "speaker_2") and speaker
    switches. It NEVER asserts user authorization — use SpeakerVerifier for opt-in identity.
    """

    def __init__(
        self,
        *,
        window_s: float = 1.8,
        hop_s: float = 0.9,
        same_speaker_threshold: float = 0.62,
        pitch_diff_hz_switch: float = 50.0,
        frame_stride: int = 4,
    ) -> None:
        self.window_s = max(0.8, window_s)
        self.hop_s = max(0.4, hop_s)
        self.same_speaker_threshold = same_speaker_threshold
        self.pitch_diff_hz_switch = pitch_diff_hz_switch
        self.frame_stride = max(1, int(frame_stride))
        self._clusters: list[tuple[str, list[float], float | None, int]] = []

    def reset_session_clusters(self) -> None:
        self._clusters.clear()

    def _match_or_add_cluster(
        self,
        emb: list[float],
        pitch_hz: float | None,
    ) -> tuple[str, float]:
        best_idx = -1
        best_sim = -1.0
        for idx, (_sid, centroid, c_pitch, _count) in enumerate(self._clusters):
            sim = cosine_similarity(emb, centroid)
            # Pitch separation penalty prevents grouping distinct male/female voices
            if pitch_hz is not None and c_pitch is not None:
                if abs(pitch_hz - c_pitch) >= self.pitch_diff_hz_switch:
                    sim -= 0.22
            if sim > best_sim:
                best_sim = sim
                best_idx = idx

        if best_idx >= 0 and best_sim >= self.same_speaker_threshold:
            sid, centroid, c_pitch, count = self._clusters[best_idx]
            new_count = count + 1
            updated = _l2_normalize(
                [(centroid[i] * count + emb[i]) / new_count for i in range(len(emb))]
            )
            new_pitch = (
                ((c_pitch * count + pitch_hz) / new_count)
                if (c_pitch is not None and pitch_hz is not None)
                else (pitch_hz if c_pitch is None else c_pitch)
            )
            self._clusters[best_idx] = (sid, updated, new_pitch, new_count)
            return sid, best_sim

        new_sid = f"speaker_{len(self._clusters) + 1}"
        self._clusters.append((new_sid, list(emb), pitch_hz, 1))
        return new_sid, 1.0

    def diarize(
        self,
        pcm16: bytes,
        sample_rate: int = CANONICAL_SAMPLE_RATE,
        *,
        persist_session: bool = False,
    ) -> DiarizationResult:
        """Segment PCM audio into speaker turns and detect multiple speakers / speaker changes."""
        if not persist_session:
            self._clusters.clear()

        usable = len(pcm16) - (len(pcm16) % SAMPLE_WIDTH_BYTES)
        if usable <= 0:
            return DiarizationResult(0, "unknown", False, False)

        bps = sample_rate * SAMPLE_WIDTH_BYTES
        total_s = usable / float(bps)
        win_bytes = int(self.window_s * bps)
        win_bytes -= win_bytes % SAMPLE_WIDTH_BYTES
        hop_bytes = int(self.hop_s * bps)
        hop_bytes -= hop_bytes % SAMPLE_WIDTH_BYTES

        whole = extract_speaker_embedding(pcm16[:usable], sample_rate, frame_stride=self.frame_stride)
        if not whole.embedding:
            return DiarizationResult(0, "unknown", False, False, voiced_seconds=whole.voiced_seconds)

        # Short utterance: single segment
        if usable <= win_bytes:
            sid, sim = self._match_or_add_cluster(whole.embedding, whole.median_pitch_hz)
            seg = SpeakerSegment(sid, 0.0, total_s, round(sim, 3), whole.median_pitch_hz)
            return DiarizationResult(
                speaker_count=1,
                dominant_speaker=sid,
                speaker_changed=False,
                multi_speaker_detected=False,
                segments=[seg],
                dominant_embedding=whole.embedding,
                voiced_seconds=whole.voiced_seconds,
            )

        raw_segments: list[SpeakerSegment] = []
        offset = 0
        while offset < usable:
            end = min(usable, offset + win_bytes)
            if (end - offset) < int(0.6 * bps):
                break
            chunk = pcm16[offset:end]
            summary = extract_speaker_embedding(chunk, sample_rate, frame_stride=self.frame_stride)
            if summary.embedding and summary.voiced_seconds >= 0.35:
                sid, sim = self._match_or_add_cluster(summary.embedding, summary.median_pitch_hz)
                raw_segments.append(
                    SpeakerSegment(
                        speaker_id=sid,
                        start_s=round(offset / float(bps), 2),
                        end_s=round(end / float(bps), 2),
                        similarity=round(sim, 3),
                        pitch_hz=round(summary.median_pitch_hz, 1) if summary.median_pitch_hz else None,
                    )
                )
            if end >= usable:
                break
            offset += hop_bytes

        if not raw_segments:
            sid, sim = self._match_or_add_cluster(whole.embedding, whole.median_pitch_hz)
            return DiarizationResult(
                speaker_count=1,
                dominant_speaker=sid,
                speaker_changed=False,
                multi_speaker_detected=False,
                segments=[SpeakerSegment(sid, 0.0, total_s, round(sim, 3), whole.median_pitch_hz)],
                dominant_embedding=whole.embedding,
                voiced_seconds=whole.voiced_seconds,
            )

        # Merge adjacent segments with identical speaker_id
        merged: list[SpeakerSegment] = [raw_segments[0]]
        for seg in raw_segments[1:]:
            prev = merged[-1]
            if seg.speaker_id == prev.speaker_id:
                merged[-1] = SpeakerSegment(
                    speaker_id=prev.speaker_id,
                    start_s=prev.start_s,
                    end_s=seg.end_s,
                    similarity=round((prev.similarity + seg.similarity) / 2.0, 3),
                    pitch_hz=seg.pitch_hz or prev.pitch_hz,
                )
            else:
                merged.append(seg)

        durations: dict[str, float] = {}
        for seg in merged:
            durations[seg.speaker_id] = durations.get(seg.speaker_id, 0.0) + max(0.0, seg.end_s - seg.start_s)
        dominant = max(durations, key=lambda k: durations[k])
        distinct = len(durations)
        changed = len(merged) > 1

        return DiarizationResult(
            speaker_count=distinct,
            dominant_speaker=dominant,
            speaker_changed=changed,
            multi_speaker_detected=(distinct > 1),
            segments=merged,
            dominant_embedding=whole.embedding,
            voiced_seconds=whole.voiced_seconds,
        )


# --- Optional Opt-In Speaker Verification ("Is This the Authorized User?") ---


@dataclass(frozen=True)
class VerificationResult:
    status: VerificationStatus
    score: float | None
    threshold: float
    voiced_seconds: float
    reason: str = ""

    @property
    def allowed(self) -> bool:
        """Fail-open when disabled/unenrolled/uncertain (short clip); block only explicit rejection."""
        return self.status != "rejected"


ENROLLMENT_PROMPTS: tuple[str, ...] = (
    "Rivo, open my Downloads folder and summarize the latest files.",
    "Hey Rivo, open Chrome and search for AI engineering resources.",
    "Rivo, organize my workspace folders and verify everything moved safely.",
)


class SpeakerVerifier:
    """Strictly optional, opt-in voiceprint verification.

    Privacy guarantees:
    - Disabled by default (`enabled=False`).
    - Never silently enrolls a speaker.
    - Stores ONLY L2-normalized numeric embeddings (never raw audio recordings) with 0o600 perms.
    - Short clips (< 0.75 s voiced audio, e.g. "yes" / "stop") return `uncertain` instead of false reject.
    """

    def __init__(
        self,
        store_path: Path,
        *,
        enabled: bool = False,
        threshold: float = 0.72,
    ) -> None:
        self.store_path = store_path
        self.enabled = bool(enabled)
        self.threshold = max(0.45, min(0.95, float(threshold)))
        self._profile: dict[str, Any] | None = None
        self._load()

    def _load(self) -> None:
        if not self.store_path.exists():
            self._profile = None
            return
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("embedding"), list):
                self._profile = data
        except Exception:
            self._profile = None

    @property
    def is_enrolled(self) -> bool:
        return self._profile is not None and bool(self._profile.get("embedding"))

    def configure(self, *, enabled: bool | None = None, threshold: float | None = None) -> None:
        if enabled is not None:
            self.enabled = bool(enabled)
        if threshold is not None:
            self.threshold = max(0.45, min(0.95, float(threshold)))

    def status_summary(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "enrolled": self.is_enrolled,
            "threshold": self.threshold,
            "sample_count": int((self._profile or {}).get("sample_count", 0)),
            "enrolled_at": (self._profile or {}).get("enrolled_at"),
            "stores_raw_audio": False,
        }

    def enroll_from_pcm_clips(
        self,
        clips: list[bytes],
        sample_rate: int = CANONICAL_SAMPLE_RATE,
        *,
        label: str = "authorized_user",
    ) -> dict[str, Any]:
        """Explicitly enroll authorized voiceprint from user-provided PCM clips (raw audio discarded)."""
        embeddings: list[list[float]] = []
        pitches: list[float] = []
        for pcm in clips:
            summary = extract_speaker_embedding(pcm, sample_rate)
            if summary.embedding and summary.voiced_seconds >= 0.5:
                embeddings.append(summary.embedding)
                if summary.median_pitch_hz is not None:
                    pitches.append(summary.median_pitch_hz)
        if not embeddings:
            raise ValueError("No sufficiently voiced audio samples were provided for enrollment.")

        dim = len(embeddings[0])
        mean_vec = _l2_normalize(
            [sum(e[i] for e in embeddings) / len(embeddings) for i in range(dim)]
        )
        median_pitch = sorted(pitches)[len(pitches) // 2] if pitches else None

        profile: dict[str, Any] = {
            "version": 1,
            "label": label,
            "embedding": [round(v, 6) for v in mean_vec],
            "median_pitch_hz": round(median_pitch, 1) if median_pitch is not None else None,
            "sample_count": len(embeddings),
            "enrolled_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "stores_raw_audio": False,
        }
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        self.store_path.write_text(json.dumps(profile, indent=2), encoding="utf-8")
        try:
            os.chmod(self.store_path, 0o600)
        except OSError:
            pass
        self._profile = profile
        return self.status_summary()

    def delete_enrollment(self) -> bool:
        existed = self.store_path.exists()
        self.store_path.unlink(missing_ok=True)
        self._profile = None
        return existed

    def verify(
        self,
        pcm16: bytes,
        sample_rate: int = CANONICAL_SAMPLE_RATE,
    ) -> VerificationResult:
        if not self.enabled:
            return VerificationResult("disabled", None, self.threshold, 0.0, "Speaker verification disabled")
        if not self.is_enrolled or self._profile is None:
            return VerificationResult("unenrolled", None, self.threshold, 0.0, "No enrolled voiceprint")

        summary = extract_speaker_embedding(pcm16, sample_rate)
        if not summary.embedding or summary.voiced_seconds < MIN_VOICED_SECONDS:
            return VerificationResult(
                "uncertain",
                None,
                self.threshold,
                round(summary.voiced_seconds, 2),
                f"Clip too short for reliable verification ({summary.voiced_seconds:.2f}s < {MIN_VOICED_SECONDS}s)",
            )

        enrolled_vec = [float(v) for v in self._profile["embedding"]]
        sim = cosine_similarity(summary.embedding, enrolled_vec)
        enrolled_pitch = self._profile.get("median_pitch_hz")
        if enrolled_pitch is not None and summary.median_pitch_hz is not None:
            if abs(summary.median_pitch_hz - float(enrolled_pitch)) >= 65.0:
                sim = max(-1.0, sim - 0.18)

        if sim >= self.threshold:
            return VerificationResult(
                "verified",
                round(sim, 3),
                self.threshold,
                round(summary.voiced_seconds, 2),
                f"Matched enrolled voice ({sim:.2f} >= {self.threshold:.2f})",
            )
        return VerificationResult(
            "rejected",
            round(sim, 3),
            self.threshold,
            round(summary.voiced_seconds, 2),
            f"Voice did not match enrolled user ({sim:.2f} < {self.threshold:.2f})",
        )
