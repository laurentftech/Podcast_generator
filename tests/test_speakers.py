"""Tests for the detection of speakers, in Python and in the web page."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from generate_podcast import GeminiTTS, find_speakers, parse_script_segments, validate_speakers

# (script, speakers that have a voice, expected speakers)
CASES = [
    # Colons inside the text
    ("John: Hello\nSam: He said: yes", [], {"John", "Sam"}),
    ("John: Hello\nIl a dit : bonjour", [], {"John"}),
    ("John: Hello\nVoici la liste : pain, lait", [], {"John"}),
    ("John: Hello\nPar exemple : un chat", [], {"John"}),
    ("John: Hello\nil répond : non", [], {"John"}),
    ("John: Hello\nAlors, Marie : viens", [], {"John"}),
    ("John: Hello\n10:30, il est parti", [], {"John"}),
    ("John: Hello\nÀ 10:30 il est parti", [], {"John"}),
    ("John: Hello\nhttps://example.com", [], {"John"}),
    ("John: Hello\nhttps://a.com\nhttps://b.com", [], {"John"}),
    # Names that have no voice yet must still be reported
    ("Marie Dupont: Bonjour", [], {"Marie Dupont"}),
    ("Jean-Pierre : Bonjour", [], {"Jean-Pierre"}),
    ("Dr. Who: Hi\nSpeaker 1: Hi", [], {"Dr. Who", "Speaker 1"}),
    ("Charles de Gaulle: Bonjour\nComte d'Artagnan: Ah", [], {"Charles de Gaulle", "Comte d'Artagnan"}),
    ("Le narrateur: Il était une fois", [], {"Le narrateur"}),
    ("Élodie: Salut\nŁukasz: Hej\n小明: 你好", [], {"Élodie", "Łukasz", "小明"}),
    ("**John**: Hi\nBob (angry): Hi", [], {"**John**", "Bob (angry)"}),
    # Labels that do not look like a name, but are used several times
    ("john: Hi\nsam: Hi\njohn: Bye\nsam: Bye", [], {"john", "sam"}),
    ("Chef cuisinier: Hi\nChef cuisinier: Bye", [], {"Chef cuisinier"}),
    # A name that has a voice is always a speaker
    ("le vieux fou du village: Hi", ["le vieux fou du village"], {"le vieux fou du village"}),
    ("john: Hi", ["John"], {"john"}),
    # Not a turn
    ("John:\n: Hello\n   \n", [], set()),
    ("", [], set()),
]


@pytest.mark.parametrize("script, known, expected", CASES)
def test_find_speakers(script, known, expected):
    assert find_speakers(script, known) == expected


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
def test_web_page_finds_the_same_speakers(tmp_path):
    source = (Path(__file__).parent.parent / "static" / "speakers.js").read_text(encoding="utf-8")
    program = tmp_path / "speakers.js"
    program.write_text(
        f"{source}\nconst cases = {json.dumps([case[:2] for case in CASES])};\n"
        "console.log(JSON.stringify(cases.map(([script, known]) => [...findSpeakers(script, known)])));",
        encoding="utf-8")
    result = subprocess.run(["node", str(program)], capture_output=True, encoding="utf-8", check=True)
    assert [set(speakers) for speakers in json.loads(result.stdout)] == [case[2] for case in CASES]


def test_colon_in_text_is_spoken_by_the_current_speaker():
    assert parse_script_segments("John: Hello\nIl a dit : bonjour\nSam: Hi") == [
        ("John", "Hello Il a dit : bonjour"), ("Sam", "Hi")]


def test_colon_in_text_does_not_block_the_generation():
    settings = {"tts_provider": "elevenlabs", "speaker_voices_elevenlabs": {"John": "id"}}
    assert validate_speakers("John: Hello\nIl a dit : bonjour", settings) == ([], ["John"])


def test_speaker_configured_only_for_the_other_provider_is_missing():
    settings = {"tts_provider": "elevenlabs", "speaker_voices": {"mon vieux voisin": "Puck"},
                "speaker_voices_elevenlabs": {"John": "id"}}
    assert validate_speakers("John: Hello\nmon vieux voisin: Hi", settings) == (["mon vieux voisin"], ["John"])


def test_gemini_keeps_instruction_with_colon():
    content, _ = GeminiTTS._build_request("Read it like this : slowly\nJohn: Hello", {"John": "Puck"})
    assert content == [{"type": "text", "text": "Hello",
                        "annotations": [{"type": "speech_metadata", "style": "Read it like this : slowly"}]}]


def test_long_lines_are_fast():
    find_speakers("9" + " " * 100_000 + "\n" + "[(" * 5_000 + ": a", [])
