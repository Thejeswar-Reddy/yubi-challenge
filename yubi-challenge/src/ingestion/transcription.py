"""Pluggable speech-to-text interface.

Text transcripts are the primary input. Audio is supported through the `Transcriber` interface:
  * SidecarTranscriber  - reads an ASR transcript that already sits next to the audio file
                          (call.wav -> call.json | call.txt). Fully offline, no API keys.
  * FasterWhisperTranscriber - optional local ASR; needs `pip install faster-whisper` (not pinned
                          in the default image to keep the build inside the 3-minute budget).
"""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from pathlib import Path

from src.ingestion.parsing import normalize_speaker, parse_transcript_text
from src.models.domain import Turn


class TranscriptionError(RuntimeError):
    pass


class Transcriber(ABC):
    @abstractmethod
    def transcribe(self, audio_path: str) -> list[Turn]:
        """Return speaker-attributed turns for an audio file."""


class SidecarTranscriber(Transcriber):
    def transcribe(self, audio_path: str) -> list[Turn]:
        base = Path(audio_path)
        if not base.exists():
            raise TranscriptionError(f"audio file not found: {audio_path}")
        json_path, txt_path = base.with_suffix(".json"), base.with_suffix(".txt")
        if json_path.exists():
            data = json.loads(json_path.read_text(encoding="utf-8"))
            items = data.get("turns", data) if isinstance(data, dict) else data
            return [
                Turn(speaker=normalize_speaker(i.get("speaker"))[0], text=str(i.get("text", "")).strip())
                for i in items if isinstance(i, dict) and str(i.get("text", "")).strip()
            ]
        if txt_path.exists():
            return parse_transcript_text(txt_path.read_text(encoding="utf-8"))
        raise TranscriptionError(f"no sidecar transcript (.json/.txt) found next to {audio_path}")


class FasterWhisperTranscriber(Transcriber):
    def __init__(self, model_size: str = "tiny"):
        try:
            from faster_whisper import WhisperModel  # type: ignore
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise TranscriptionError("faster-whisper is not installed") from exc
        self._model = WhisperModel(model_size, compute_type="int8")

    def transcribe(self, audio_path: str) -> list[Turn]:  # pragma: no cover - optional dependency
        segments, _ = self._model.transcribe(audio_path)
        text = " ".join(s.text.strip() for s in segments).strip()
        # Plain ASR has no diarisation: speaker is 'unknown', which detectors treat conservatively.
        return [Turn(speaker="unknown", text=text)] if text else []
