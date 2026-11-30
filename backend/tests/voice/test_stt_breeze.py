"""Tests for BreezeSTTService.run_stt()."""

import asyncio
import io
import wave
from unittest.mock import AsyncMock, MagicMock, patch

from pipecat.frames.frames import TranscriptionFrame, TTSSpeakFrame

from voice.stt_breeze import BreezeSTTService


def _make_wav(sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(b"\x00\x00" * 160)
    return buf.getvalue()


async def _collect(gen):
    return [f async for f in gen]


def test_run_stt_returns_transcription_frame():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"text": "測試"}

    with (
        patch("voice.stt_breeze.get_asr_config", return_value=("http://localhost", "breeze", None)),
        patch("voice.stt_breeze.post_asr_audio", new=AsyncMock(return_value=mock_resp)),
    ):
        svc = BreezeSTTService()
        frames = asyncio.run(_collect(svc.run_stt(_make_wav())))

    assert len(frames) == 1
    assert isinstance(frames[0], TranscriptionFrame)
    assert frames[0].text == "測試"


def test_run_stt_non_200_yields_user_facing_apology():
    """Regression test for finding 4: a failed ASR call must not leave the
    user in dead silence — run_stt now yields a TTSSpeakFrame apology so the
    agent still speaks something instead of silently dropping the turn."""
    mock_resp = MagicMock()
    mock_resp.status_code = 500
    mock_resp.text = "error"

    with (
        patch("voice.stt_breeze.get_asr_config", return_value=("http://localhost", "breeze", None)),
        patch("voice.stt_breeze.post_asr_audio", new=AsyncMock(return_value=mock_resp)),
    ):
        svc = BreezeSTTService()
        frames = asyncio.run(_collect(svc.run_stt(_make_wav())))

    assert len(frames) == 1
    assert isinstance(frames[0], TTSSpeakFrame)
    assert frames[0].text


def test_run_stt_config_missing_yields_user_facing_apology():
    with patch("voice.stt_breeze.get_asr_config", side_effect=Exception("missing env")):
        svc = BreezeSTTService()
        frames = asyncio.run(_collect(svc.run_stt(_make_wav())))

    assert len(frames) == 1
    assert isinstance(frames[0], TTSSpeakFrame)
    assert frames[0].text


def test_run_stt_request_exception_yields_user_facing_apology():
    """ASR raises (network error, timeout, etc.) — the exact scenario cited in
    finding 4: run_stt's broad `except Exception` used to just log and return,
    leaving the user with no transcript, no reply, and no clue the mic didn't
    catch it."""
    with (
        patch("voice.stt_breeze.get_asr_config", return_value=("http://localhost", "breeze", None)),
        patch("voice.stt_breeze.post_asr_audio", new=AsyncMock(side_effect=TimeoutError("upstream timed out"))),
    ):
        svc = BreezeSTTService()
        frames = asyncio.run(_collect(svc.run_stt(_make_wav())))

    assert len(frames) == 1
    assert isinstance(frames[0], TTSSpeakFrame)
    assert frames[0].text


def test_run_stt_response_format_error_yields_user_facing_apology():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.side_effect = ValueError("not JSON")

    with (
        patch("voice.stt_breeze.get_asr_config", return_value=("http://localhost", "breeze", None)),
        patch("voice.stt_breeze.post_asr_audio", new=AsyncMock(return_value=mock_resp)),
    ):
        svc = BreezeSTTService()
        frames = asyncio.run(_collect(svc.run_stt(_make_wav())))

    assert len(frames) == 1
    assert isinstance(frames[0], TTSSpeakFrame)
    assert frames[0].text


def test_run_stt_empty_transcript_yields_nothing():
    """Successful ASR call that heard no speech (silence/noise) is not a
    failure — must stay silent rather than apologizing on every trailing
    silence segment."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"text": "   "}

    with (
        patch("voice.stt_breeze.get_asr_config", return_value=("http://localhost", "breeze", None)),
        patch("voice.stt_breeze.post_asr_audio", new=AsyncMock(return_value=mock_resp)),
    ):
        svc = BreezeSTTService()
        frames = asyncio.run(_collect(svc.run_stt(_make_wav())))

    assert frames == []


class _FakeTurn:
    """Smart Turn stand-in: `verdicts` answers each analyze_end_of_turn call;
    `silence_complete` flips append_audio to COMPLETE (the silence fallback)."""

    def __init__(self, *args, verdicts=(), **kwargs):
        self.verdicts = list(verdicts)
        self.silence_complete = False

    def set_sample_rate(self, rate):
        pass

    def update_vad_start_secs(self, secs):
        pass

    def append_audio(self, buffer, is_speech):
        from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState

        if self.silence_complete and not is_speech:
            self.silence_complete = False
            return EndOfTurnState.COMPLETE
        return EndOfTurnState.INCOMPLETE

    async def analyze_end_of_turn(self):
        return self.verdicts.pop(0), None


def _turn_service(turn):
    events: list[dict] = []
    with patch("voice.stt_breeze.LocalSmartTurnAnalyzerV3", return_value=turn):
        svc = BreezeSTTService(send_event=events.append)
    svc._sample_rate = 16000  # normally set by start()
    svc._audio_buffer_size_1s = 32000
    segments: list[bytes] = []

    async def fake_run_stt(audio):
        segments.append(audio)
        return
        yield  # pragma: no cover

    svc.run_stt = fake_run_stt
    pushed: list = []

    async def fake_push(frame, direction=None):
        pushed.append(frame)

    svc.push_frame = fake_push
    svc.pushed = pushed
    return svc, segments, events


def _pcm(tag: int) -> bytes:
    return bytes([tag, 0]) * 1600  # 0.1 s of 16 kHz int16


async def _speak(svc, tag: int, frames: int = 1):
    """Mirror pipecat's dispatch: STTService's VAD handler runs before
    SegmentedSTTService's, and both touch the shared `_user_speaking`."""
    from pipecat.frames.frames import InputAudioRawFrame, VADUserStartedSpeakingFrame

    frame = VADUserStartedSpeakingFrame(start_secs=0.2)
    await svc._handle_vad_user_started_speaking(frame)
    await svc._handle_user_started_speaking(frame)
    for _ in range(frames):
        await svc.process_audio_frame(InputAudioRawFrame(_pcm(tag), 16000, 1), None)


async def _pause(svc, frames: int = 1):
    from pipecat.frames.frames import InputAudioRawFrame, VADUserStoppedSpeakingFrame

    frame = VADUserStoppedSpeakingFrame(stop_secs=0.0)  # 0.0 skips TTFB metrics
    await svc._handle_vad_user_stopped_speaking(frame)
    await svc._handle_user_stopped_speaking(frame)
    for _ in range(frames):
        await svc.process_audio_frame(InputAudioRawFrame(_pcm(9), 16000, 1), None)


def test_long_pause_keeps_head_of_sentence():
    """Regression: STTService clears the shared `_user_speaking` on every VAD
    stop, which made the parent trim the buffer to its last 1 s during a
    mid-sentence pause — "我想要去台電大樓" reached ASR as "電大樓", and a
    silence-timeout turn sent ASR 1 s of pure silence."""
    from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState

    turn = _FakeTurn(verdicts=[EndOfTurnState.INCOMPLETE, EndOfTurnState.COMPLETE])
    svc, segments, _ = _turn_service(turn)

    async def run():
        await _speak(svc, 1, frames=15)
        await _pause(svc, frames=15)
        await _speak(svc, 2, frames=5)
        await _pause(svc)

    asyncio.run(run())
    assert len(segments) == 1
    assert segments[0].count(_pcm(1)) == 15


def test_silence_timeout_sends_the_speech_not_the_silence():
    from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState

    turn = _FakeTurn(verdicts=[EndOfTurnState.INCOMPLETE])
    svc, segments, _ = _turn_service(turn)

    async def run():
        await _speak(svc, 1, frames=15)
        await _pause(svc, frames=19)
        turn.silence_complete = True
        await _pause_audio(svc)

    asyncio.run(run())
    assert len(segments) == 1
    assert segments[0].count(_pcm(1)) == 15


async def _pause_audio(svc):
    from pipecat.frames.frames import InputAudioRawFrame

    await svc.process_audio_frame(InputAudioRawFrame(_pcm(9), 16000, 1), None)


def test_pause_judged_incomplete_keeps_one_segment_for_whole_sentence():
    """ "我欲去……斗六車站": the mid-sentence pause must not send ASR a half
    sentence; both halves go out in one segment once Smart Turn says done."""
    from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState

    turn = _FakeTurn(verdicts=[EndOfTurnState.INCOMPLETE, EndOfTurnState.COMPLETE])
    svc, segments, events = _turn_service(turn)

    async def run():
        await _speak(svc, 1)
        await _pause(svc)
        assert segments == []
        assert events == []
        await _speak(svc, 2)
        await _pause(svc)

    asyncio.run(run())
    assert len(segments) == 1
    pcm = segments[0]
    assert _pcm(1) in pcm and _pcm(2) in pcm
    assert events == [{"type": "user_silent"}]


def test_complete_turn_sends_segment_right_away():
    from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState

    svc, segments, events = _turn_service(_FakeTurn(verdicts=[EndOfTurnState.COMPLETE]))

    async def run():
        await _speak(svc, 1)
        await _pause(svc)

    asyncio.run(run())
    assert len(segments) == 1
    assert events == [{"type": "user_silent"}]
    from pipecat.frames.frames import UserStoppedSpeakingFrame

    assert [type(f) for f in svc.pushed] == [UserStoppedSpeakingFrame]


def test_silence_fallback_ends_turn_judged_incomplete():
    """Smart Turn said "not done" but the user never continued: the silence
    timeout must still send the audio instead of waiting forever."""
    from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState

    turn = _FakeTurn(verdicts=[EndOfTurnState.INCOMPLETE])
    svc, segments, events = _turn_service(turn)

    async def run():
        await _speak(svc, 1)
        await _pause(svc)
        assert segments == []
        turn.silence_complete = True
        from pipecat.frames.frames import InputAudioRawFrame

        await svc.process_audio_frame(InputAudioRawFrame(_pcm(9), 16000, 1), None)

    asyncio.run(run())
    assert len(segments) == 1
    assert _pcm(1) in segments[0]
    assert events == [{"type": "user_silent"}]
