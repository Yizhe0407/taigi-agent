"""Breeze ASR / Qwen3 ASR Pipecat Service.

Wraps the shared HTTP proxy logic from `providers/asr.py` (also used by the
REST `/api/asr` endpoint) into a Pipecat SegmentedSTTService. The base class
maintains a 1-second pre-speech rolling buffer, so the Silero VAD
confirmation delay (~200-400ms) no longer silently drops utterance heads.

The parent cuts a segment at every VAD stop. Here a VAD stop is only a pause:
Smart Turn v3 (bundled with pipecat) listens to the audio so far and decides
whether the sentence is over. If not, audio keeps accumulating into the same
segment; if the user stays silent past the Smart Turn timeout, the turn ends
anyway.
"""

import logging
from collections.abc import AsyncGenerator, Callable
from typing import Any

from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState
from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.frames.frames import (
    AudioRawFrame,
    Frame,
    StartFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
    UserStoppedSpeakingFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.settings import STTSettings
from pipecat.services.stt_service import SegmentedSTTService

from providers.asr import build_asr_headers, get_asr_config, post_asr_audio
from telemetry import get_telemetry

_log = logging.getLogger(__name__)

# Yielded (instead of silently returning) whenever a segment fails to
# transcribe — config missing, upstream request/timeout error, non-200, or an
# unparsable response body. TTSSpeakFrame is pipecat's standalone-utterance
# frame (also used for the pipeline's welcome greeting, see voice/pipeline.py)
# and is handled generically by TaigiTTSService regardless of where it
# originates, so this flows straight through TaigiBusAgentProcessor's frame
# pass-through (it only special-cases TranscriptionFrame/InterruptionFrame)
# into TTS. Without this, a failed ASR call silently drops the user's turn —
# they get no transcript and no reply, and are left wondering if the mic is
# still listening.
_ASR_FAILURE_APOLOGY = "歹勢，我無聽清楚，請閣講一擺。"


class BreezeSTTService(SegmentedSTTService):
    """Breeze-ASR-26 / Qwen3-ASR STT via HTTP proxy."""

    def __init__(
        self,
        sample_rate: int = 16000,
        send_event: Callable[[Any], None] | None = None,
        **kwargs,
    ):
        super().__init__(
            sample_rate=sample_rate,
            settings=STTSettings(model=None, language=None),
            audio_passthrough=False,  # ponytail: downstream needs text only
            **kwargs,
        )
        self._send_event = send_event
        self._turn = LocalSmartTurnAnalyzerV3(params=SmartTurnParams(stop_secs=2.0))
        self._vad_speaking = False
        self._pending_stop: VADUserStoppedSpeakingFrame | None = None

    async def start(self, frame: StartFrame):
        await super().start(frame)
        self._turn.set_sample_rate(self.sample_rate)

    async def cleanup(self):
        await super().cleanup()
        await self._turn.cleanup()

    async def process_audio_frame(self, frame: AudioRawFrame, direction: FrameDirection):
        await super().process_audio_frame(frame, direction)
        state = self._turn.append_audio(frame.audio, self._vad_speaking)
        if state == EndOfTurnState.COMPLETE and self._pending_stop is not None:
            await self._end_turn()

    async def _handle_user_started_speaking(self, frame: VADUserStartedSpeakingFrame):
        self._turn.update_vad_start_secs(frame.start_secs)
        self._vad_speaking = True
        await super()._handle_user_started_speaking(frame)

    async def _handle_user_stopped_speaking(self, frame: VADUserStoppedSpeakingFrame):
        self._vad_speaking = False
        self._pending_stop = frame
        # STTService just cleared the `_user_speaking` flag it shares with the
        # parent; with it False the parent trims the buffer to the last 1 s,
        # dropping the head of the sentence during this pause. _end_turn
        # clears it for real.
        self._user_speaking = True
        state, _ = await self._turn.analyze_end_of_turn()
        if state == EndOfTurnState.COMPLETE:
            await self._end_turn()

    async def _end_turn(self):
        frame, self._pending_stop = self._pending_stop, None
        if frame is None:
            return
        if self._send_event:
            self._send_event({"type": "user_silent"})
        # Tells the agent the user is done, so a held reply may start.
        await self.push_frame(UserStoppedSpeakingFrame())
        await super()._handle_user_stopped_speaking(frame)

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame | None, None]:  # pyright: ignore[reportIncompatibleMethodOverride]
        """Transcribe a complete WAV segment (packaged by SegmentedSTTService)."""
        try:
            base_url, model, api_key = get_asr_config()
        except Exception as exc:
            _log.error("ASR config error (check ASR_BASE_URL / ASR_MODEL): %s", exc)
            yield TTSSpeakFrame(text=_ASR_FAILURE_APOLOGY)
            return

        get_telemetry().record_asr_audio_bytes(len(audio))

        headers = build_asr_headers(api_key)

        try:
            response = await post_asr_audio(
                url=f"{base_url}/v1/audio/transcriptions",
                headers=headers,
                filename="audio.wav",
                audio_bytes=audio,
                content_type="audio/wav",
                model=model,
            )
        except Exception:
            _log.exception("ASR request failed")
            yield TTSSpeakFrame(text=_ASR_FAILURE_APOLOGY)
            return

        if response.status_code != 200:
            _log.error("ASR error %d: %s", response.status_code, response.text)
            yield TTSSpeakFrame(text=_ASR_FAILURE_APOLOGY)
            return

        try:
            text = response.json().get("text", "").strip()
        except Exception as exc:
            _log.error("ASR response format error: %s", exc)
            yield TTSSpeakFrame(text=_ASR_FAILURE_APOLOGY)
            return

        if text:
            _log.debug("STT Transcription: %s", text)
            get_telemetry().set_current_content("asr.transcript", text)
            yield TranscriptionFrame(text=text, user_id="", timestamp="")
