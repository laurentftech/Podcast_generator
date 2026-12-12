"""Tests for Gemini TTS model selection, request building and streaming."""
import base64
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Add parent directory to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from config import get_gemini_tts_models
from generate_podcast import GeminiTTS

VOICES = {"John": "Schedar", "Samantha": "Zephyr"}
SCRIPT = "John: [playful] Hello\nSamantha: Hi"
PCM = b"\x01\x00" * 100


def fake_response(status_code=200, events=None, error=None):
    response = MagicMock()
    response.__enter__.return_value = response
    response.status_code = status_code
    response.ok = status_code < 400
    response.json.return_value = {"error": {"code": status_code, "message": error}}
    lines = [b"data: " + json.dumps(e).encode() for e in events or []]
    response.iter_lines.return_value = lines + [b"", b"data: [DONE]"]
    return response


def audio_event():
    return {"event_type": "step.delta", "delta": {
        "type": "audio", "mime_type": "audio/l16", "sample_rate": 24000, "data": base64.b64encode(PCM).decode()}}


def completed_event(status="completed"):
    return {"event_type": "interaction.completed", "interaction": {"status": status}}


def synthesize(responses, **kwargs):
    """Runs synthesize() against fake responses. Returns (requested models, convert mock)."""
    with patch("generate_podcast.requests.post", side_effect=responses) as post, \
            patch("generate_podcast._ffmpeg_convert_inline_audio_chunks", return_value="out.mp3") as convert:
        try:
            GeminiTTS("key").synthesize(SCRIPT, VOICES, "out.mp3", status_callback=lambda _: None, **kwargs)
        finally:
            synthesize.models = [call.kwargs["json"]["model"] for call in post.call_args_list]
    return synthesize.models, convert


class TestGeminiModelSelection:
    def test_default_models(self, monkeypatch):
        monkeypatch.delenv("GEMINI_TTS_MODEL", raising=False)
        assert get_gemini_tts_models() == ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"]

    def test_custom_model_is_tried_first(self, monkeypatch):
        monkeypatch.setenv("GEMINI_TTS_MODEL", "custom-tts")
        assert get_gemini_tts_models() == ["custom-tts", "gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"]

    def test_no_duplicates(self, monkeypatch):
        monkeypatch.setenv("GEMINI_TTS_MODEL", "gemini-3.8-flash-lite-tts")
        assert get_gemini_tts_models() == ["gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts"]

    def test_retired_model_is_ignored(self, monkeypatch):
        monkeypatch.setenv("GEMINI_TTS_MODEL", "gemini-2.5-pro-preview-tts")
        assert get_gemini_tts_models()[0] == "gemini-3.8-flash-tts"


class TestGeminiRequest:
    def test_annotations_become_styles(self):
        content, speech_config = GeminiTTS._build_request(
            "Read warmly\nJohn: [sad] Bye. [happy] Hi!\nSamantha: Hello", VOICES)
        assert [(p["text"], p["annotations"][0]["speaker"], p["annotations"][0]["style"]) for p in content] == [
            ("Bye.", "John", "Read warmly, sad"),
            ("Hi!", "John", "Read warmly, happy"),
            ("Hello", "Samantha", "Read warmly"),
        ]
        assert speech_config == {"speakers": [
            {"speaker": "John", "voice": "Schedar"}, {"speaker": "Samantha", "voice": "Zephyr"}]}

    def test_only_voices_used_by_the_script_are_sent(self):
        content, speech_config = GeminiTTS._build_request("John: Hello", {**VOICES, "Bob": "Puck"})
        assert content == [{"type": "text", "text": "Hello"}]
        assert speech_config == [{"voice": "Schedar"}]

    def test_text_without_speaker(self):
        content, speech_config = GeminiTTS._build_request("Hello world", VOICES)
        assert content == [{"type": "text", "text": "Hello world"}]
        assert speech_config == [{"voice": "Schedar"}]

    @pytest.mark.parametrize("script", ["John: a\nSamantha: b\nBob: c", "Alice: a", "John: [sad]"])
    def test_invalid_scripts(self, script):
        with pytest.raises(ValueError):
            GeminiTTS._build_request(script, {**VOICES, "Bob": "Puck"})


class TestGeminiStreaming:
    @pytest.fixture(autouse=True)
    def default_models(self, monkeypatch):
        monkeypatch.delenv("GEMINI_TTS_MODEL", raising=False)

    def test_success(self):
        models, convert = synthesize([fake_response(events=[audio_event(), audio_event(), completed_event()])])
        assert models == ["gemini-3.8-flash-tts"]
        assert convert.call_args.args[:2] == ([PCM, PCM], "audio/l16;rate=24000")

    @pytest.mark.parametrize("failure", [
        dict(status_code=429, error="quota"),
        dict(events=[audio_event()]),  # Stream cut before the end
        dict(events=[audio_event(), completed_event("incomplete")]),
        dict(events=[completed_event()]),  # No audio
        dict(events=[{"event_type": "error", "error": {"message": "boom"}}]),
    ])
    def test_falls_back_to_next_model(self, failure):
        success = fake_response(events=[audio_event(), completed_event()])
        models, convert = synthesize([fake_response(**failure), success])
        assert models == ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts"]
        assert convert.call_args.args[0] == [PCM]

    def test_quota_exceeded_on_all_models(self):
        with pytest.raises(Exception, match="Quota Exceeded"):
            synthesize([fake_response(429, error="quota")] * 2)

    def test_unauthorized_key_is_not_retried(self):
        with pytest.raises(Exception, match="bad key"):
            synthesize([fake_response(403, error="bad key")])
        assert len(synthesize.models) == 1

    def test_stop_during_streaming(self):
        stop_event = MagicMock()
        stop_event.is_set.side_effect = [False, True]
        with pytest.raises(Exception, match="stopped by user"):
            synthesize([fake_response(events=[audio_event()])], stop_event=stop_event)

    def test_error_wrapped_in_a_list(self):
        response = fake_response(400)
        response.json.return_value = [{"error": {"code": 400, "message": "API key not valid"}}]
        with pytest.raises(Exception, match="API key not valid"):
            synthesize([response, response])
