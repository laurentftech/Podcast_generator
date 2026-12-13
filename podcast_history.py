"""Keeps every generated podcast on disk: its script, audio file and voices.

Each podcast has its own folder, named after its ID:

    <root>/20261213-095457-1a2b3c4d/
        podcast.json    status, title, voices...
        script.txt      the full script, including the reading instructions
        <title>.mp3
"""
import json
import logging
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from utils import find_ffprobe_path

logger = logging.getLogger("PodcastGenerator")

ID_PATTERN = re.compile(r"\d{8}-\d{6}-[0-9a-f]{8}")
METADATA_FILE = "podcast.json"
SCRIPT_FILE = "script.txt"


def write_json(path: str, data: Any) -> None:
    """Writes a JSON file in one step, so that a crash never leaves it half-written."""
    temp_path = f"{path}.tmp"
    with open(temp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
    os.replace(temp_path, path)


class PodcastHistory:
    def __init__(self, root: str):
        self.root = os.path.abspath(root)

    def _dir(self, podcast_id: str) -> str:
        """Returns the folder of a podcast. Raises KeyError if the ID is malformed."""
        if not ID_PATTERN.fullmatch(podcast_id):
            raise KeyError(podcast_id)
        # The pattern already rules out any path separator; this makes it explicit.
        path = os.path.normpath(os.path.join(self.root, podcast_id))
        if not path.startswith(self.root + os.sep):
            raise KeyError(podcast_id)
        return path

    def create(self, script: str, instruction: str, title: str, filename: str,
               settings: Dict[str, Any], speakers: List[str]) -> Dict[str, Any]:
        """Saves the script before its generation starts."""
        now = datetime.now(timezone.utc)
        podcast_id = f"{now:%Y%m%d-%H%M%S}-{os.urandom(4).hex()}"
        podcast = {
            "id": podcast_id,
            "created_at": now.isoformat(timespec="milliseconds"),
            "title": title,
            "filename": filename,
            "status": "running",
            "error": None,
            "duration": None,
            "instruction": instruction,
            "speakers": speakers,
            "settings": settings,
        }
        folder = self._dir(podcast_id)
        os.makedirs(folder)
        with open(os.path.join(folder, SCRIPT_FILE), "w", encoding="utf-8") as f:
            f.write(script)
        write_json(os.path.join(folder, METADATA_FILE), podcast)
        return podcast

    def update(self, podcast_id: str, **changes) -> None:
        podcast = self.get(podcast_id)
        podcast.update(changes)
        write_json(os.path.join(self._dir(podcast_id), METADATA_FILE), podcast)

    def get(self, podcast_id: str) -> Dict[str, Any]:
        """Returns the metadata of a podcast. Raises KeyError if it does not exist."""
        try:
            with open(os.path.join(self._dir(podcast_id), METADATA_FILE), encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            raise KeyError(podcast_id)

    def get_script(self, podcast_id: str) -> str:
        try:
            with open(os.path.join(self._dir(podcast_id), SCRIPT_FILE), encoding="utf-8") as f:
                return f.read()
        except FileNotFoundError:
            raise KeyError(podcast_id)

    def audio_path(self, podcast: Dict[str, Any]) -> str:
        return os.path.join(self._dir(podcast["id"]), os.path.basename(podcast["filename"]))

    def list(self) -> List[Dict[str, Any]]:
        """Returns all podcasts, newest first. Unreadable entries are skipped."""
        try:
            names = os.listdir(self.root)
        except FileNotFoundError:
            return []
        podcasts = []
        for name in names:
            if not ID_PATTERN.fullmatch(name):
                continue
            try:
                podcasts.append(self.get(name))
            except (KeyError, OSError, ValueError) as e:
                logger.warning(f"Skipping unreadable podcast '{name}': {e}")
        return sorted(podcasts, key=lambda podcast: podcast["created_at"], reverse=True)

    def delete(self, podcast_id: str) -> None:
        self.get(podcast_id)  # Raises KeyError if it does not exist
        shutil.rmtree(self._dir(podcast_id))


def get_audio_duration(path: str) -> Optional[float]:
    """Returns the duration of an audio file in seconds, or None if it cannot be read."""
    ffprobe = find_ffprobe_path()
    if not ffprobe:
        return None
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=30, check=True)
        return round(float(result.stdout), 1)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        logger.warning(f"Could not read the duration of '{path}': {e}")
        return None
