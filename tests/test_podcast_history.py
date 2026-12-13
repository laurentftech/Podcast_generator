"""Tests for the podcast history of the web interface."""
import json
import os
from unittest.mock import patch

import pytest

import app as flask_app

SETTINGS = {
    "tts_provider": "elevenlabs",
    "speaker_voices": {"John": "Puck - Upbeat"},
    "speaker_voices_elevenlabs": {
        "John": {"id": "id_john", "display_name": "Charlie - Deep"},
        "Unused": {"id": "id_unused", "display_name": "Jessica - Warm"},
    },
}


@pytest.fixture
def client(temp_settings_dir, monkeypatch):
    monkeypatch.delenv("PODCAST_DATA_DIR", raising=False)
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test_key")
    monkeypatch.setenv("GEMINI_API_KEY", "test_key")
    monkeypatch.setattr(flask_app, "tasks", {})
    monkeypatch.setattr(flask_app, "get_audio_duration", lambda path: 12.5)
    flask_app.save_settings(SETTINGS)
    return flask_app.app.test_client()


def fake_generate(output_filepath, **kwargs):
    with open(output_filepath, "wb") as f:
        f.write(b"audio")
    return output_filepath


def run(client, url="/generate", generate=fake_generate, **form):
    """Starts a generation, waits for its end and returns (podcast ID, mock of generate)."""
    with patch("app.generate", side_effect=generate) as mock:
        response = client.post(url, data=form)
        assert response.status_code == 200, response.json
        podcast_id = response.json["task_id"]
        flask_app.tasks[podcast_id]["thread"].join(10)
    return podcast_id, mock


def entries(client):
    return client.get("/api/podcasts").json["podcasts"]


def test_generated_podcast_is_kept(client, temp_settings_dir):
    podcast_id, _ = run(client, script="John: [happy] Hello world! How are you?")

    status = client.get(f"/api/generation_status/{podcast_id}").json
    assert status["status"] == "completed"
    assert client.get(status["result"]["download_url"]).data == b"audio"

    [entry] = entries(client)
    assert entry["id"] == podcast_id
    assert entry["title"] == "Hello world"
    assert entry["filename"] == "Hello_world.mp3"
    assert entry["duration"] == 12.5
    assert entry["voices"] == {"John": "Charlie"}

    folder = temp_settings_dir / "podcasts" / podcast_id
    assert sorted(os.listdir(folder)) == ["Hello_world.mp3", "podcast.json", "script.txt"]
    assert "test_key" not in (folder / "podcast.json").read_text()


def test_same_script_does_not_overwrite_previous_podcast(client):
    first, _ = run(client, script="John: Hello")
    second, _ = run(client, script="John: Hello")
    assert [entry["id"] for entry in entries(client)] == [second, first]


def test_open_script_separates_instruction(client):
    podcast_id, _ = run(client, script="Read slowly.\nJohn: Hello", instruction="Read slowly.")
    podcast = client.get(f"/api/podcasts/{podcast_id}").json
    assert podcast["instruction"] == "Read slowly."
    assert podcast["script"] == "John: Hello"
    # Only the voices of the script, so that restoring them leaves the others alone
    assert podcast["settings"] == {
        "tts_provider": "elevenlabs",
        "speaker_voices_elevenlabs": {"John": SETTINGS["speaker_voices_elevenlabs"]["John"]},
    }


def test_regenerate_uses_original_script_and_voices(client):
    podcast_id, _ = run(client, script="Read slowly.\nJohn: Hello", instruction="Read slowly.")
    flask_app.save_settings({"tts_provider": "gemini", "speaker_voices": {}, "speaker_voices_elevenlabs": {}})

    new_id, generate = run(client, url=f"/api/podcasts/{podcast_id}/regenerate")

    assert new_id != podcast_id
    kwargs = generate.call_args.kwargs
    assert kwargs["script_text"] == "Read slowly.\nJohn: Hello"
    assert kwargs["app_settings"]["tts_provider"] == "elevenlabs"
    assert kwargs["app_settings"]["speaker_voices_elevenlabs"]["John"] == "id_john"
    assert len(entries(client)) == 2
    # The settings of the page are not changed
    assert flask_app.load_settings()["tts_provider"] == "gemini"


@pytest.mark.parametrize("message, status", [("Quota exceeded", "failed"), ("Generation stopped by user.", "cancelled")])
def test_script_is_kept_when_generation_does_not_complete(client, temp_settings_dir, message, status):
    def failing_generate(output_filepath, **kwargs):
        fake_generate(output_filepath)
        raise Exception(message)

    podcast_id, _ = run(client, script="John: Hello", generate=failing_generate)

    [entry] = entries(client)
    assert entry["status"] == status
    assert entry["audio_url"] is None
    assert client.get(f"/api/podcasts/{podcast_id}").json["script"] == "John: Hello"
    assert not (temp_settings_dir / "podcasts" / podcast_id / "Hello.mp3").exists()


def test_generation_interrupted_by_restart_is_reported(client):
    podcast_id, _ = run(client, script="John: Hello")
    flask_app.get_history().update(podcast_id, status="running")
    flask_app.tasks.clear()

    assert entries(client)[0]["status"] == "failed"
    status = client.get(f"/api/generation_status/{podcast_id}").json
    assert status["status"] == "failed"
    assert "restarted" in status["error"]


def test_status_of_completed_podcast_survives_restart(client):
    podcast_id, _ = run(client, script="John: Hello")
    flask_app.tasks.clear()
    status = client.get(f"/api/generation_status/{podcast_id}").json
    assert client.get(status["result"]["download_url"]).data == b"audio"


def test_delete(client, temp_settings_dir):
    podcast_id, _ = run(client, script="John: Hello")
    assert client.delete(f"/api/podcasts/{podcast_id}").status_code == 200
    assert entries(client) == []
    assert os.listdir(temp_settings_dir / "podcasts") == []
    assert client.delete(f"/api/podcasts/{podcast_id}").status_code == 404


def test_running_podcast_cannot_be_deleted(client):
    podcast_id, _ = run(client, script="John: Hello")
    flask_app.tasks[podcast_id]["status"] = "running"
    assert client.delete(f"/api/podcasts/{podcast_id}").status_code == 409
    assert len(entries(client)) == 1


@pytest.mark.parametrize("podcast_id", ["..", "%2e%2e", "podcasts", "20260101-000000-00000000", "..%5c.."])
def test_unknown_or_malformed_id(client, temp_settings_dir, podcast_id):
    assert client.delete(f"/api/podcasts/{podcast_id}").status_code in (404, 405)
    assert client.get(f"/api/podcasts/{podcast_id}/audio").status_code == 404
    assert (temp_settings_dir / "settings.json").exists()


def test_unreadable_entry_does_not_hide_the_others(client, temp_settings_dir):
    podcast_id, _ = run(client, script="John: Hello")
    broken = temp_settings_dir / "podcasts" / "20260101-000000-00000000"
    broken.mkdir()
    (broken / "podcast.json").write_text("{")
    assert [entry["id"] for entry in entries(client)] == [podcast_id]


def test_data_dir_from_environment(client, temp_settings_dir, tmp_path, monkeypatch):
    data_dir = tmp_path / "volume"
    monkeypatch.setenv("PODCAST_DATA_DIR", str(data_dir))
    # Settings saved by a previous version are still read...
    assert flask_app.load_settings()["speaker_voices_elevenlabs"]["John"]["id"] == "id_john"
    # ...and new ones are written to the new location
    client.post("/api/settings", json={"tts_provider": "gemini"})
    assert json.loads((data_dir / "settings.json").read_text())["tts_provider"] == "gemini"
    assert flask_app.load_settings()["tts_provider"] == "gemini"


def test_unusable_data_dir_falls_back(client, temp_settings_dir, tmp_path, monkeypatch):
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("PODCAST_DATA_DIR", str(tmp_path / "file" / "data"))
    assert flask_app.get_data_dir() == str(temp_settings_dir)


def test_default_settings_are_not_modified(client, temp_settings_dir):
    (temp_settings_dir / "settings.json").unlink()
    client.get("/api/settings")
    assert "has_gemini_key" not in flask_app.DEFAULT_APP_SETTINGS


def test_title_skips_lines_without_text():
    script = "Read slowly.\nJohn: [sighs]\nSam: ...\nJohn: ... Well, hello. Bye."
    assert flask_app.extract_filename_from_script(script, "mp3") == "Well_hello_Bye.mp3"
