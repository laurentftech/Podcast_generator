import argparse
import base64
import sys
import traceback
from dotenv import load_dotenv
from elevenlabs.client import ElevenLabs
from elevenlabs.core import ApiError
import os
import subprocess
import logging
import getpass
from collections import Counter
from typing import Optional, Any, Dict, Iterable, List, Set, Tuple
import tempfile
import threading

import json
import keyring  # For secure credential storage

import re
import requests
from config import get_gemini_tts_models
from utils import get_app_data_dir, find_ffmpeg_path, sanitize_app_settings_for_backend, sanitize_text

# Global logger instance - initialized once when module is imported
logger = logging.getLogger(__name__)

# The podcast script is now split into instruction and main script
DEFAULT_INSTRUCTION = "Read aloud in a warm, welcoming tone"
DEFAULT_SCRIPT = """John: [playful] Who am I? I am a little old lady. My hair is white. I have got a small crown and a black handbag. My dress is blue. My country's flag is red, white and blue. I am on many coins and stamps. I love dogs, my dogs' names are corgis! Who am I??
Samantha: [laughing] You're queen Elizabeth II!!
"""
PODCAST_SCRIPT = f"{DEFAULT_INSTRUCTION}\n{DEFAULT_SCRIPT}"


def setup_logging() -> logging.Logger:
    """
    Configures logging to write to a file and to the console.
    Uses LOG_DIR environment variable if set, otherwise falls back to the application's data directory.
    """
    if logger.hasHandlers():  # Avoids adding duplicate handlers
        return logger

    log_dir = os.getenv("LOG_DIR")
    if not log_dir:
        log_dir = get_app_data_dir()
    
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, 'app.log')

    logger.setLevel(logging.INFO)
    formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(module)s - %(message)s')

    # File handler
    file_handler = logging.FileHandler(log_file, 'w', 'utf-8')
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    # Console handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)
    
    return logger

def get_api_key(status_callback, logger: logging.Logger, parent_window=None, service: str = "gemini") -> Optional[str]:
    """
    Finds the API key securely for a given service ("gemini" or "elevenlabs").
    1. (Developer) Looks for GEMINI_API_KEY / ELEVENLABS_API_KEY in the environment or a local .env file.
    2. (User) Looks for the key in the system keychain.
    3. (Migration) Looks for an old, insecure .env file and migrates it to the keychain.
    4. (First launch) Asks the user for the key and saves it to the keychain.
    """
    SERVICE_NAME = "PodcastGenerator"
    if service == "elevenlabs":
        ACCOUNT_NAME = "elevenlabs_api_key"
        ENV_VAR = "ELEVENLABS_API_KEY"
    else:
        ACCOUNT_NAME = "gemini_api_key"
        ENV_VAR = "GEMINI_API_KEY"

    logger.info(f"Starting API key search for service '{service}'...")

    # --- 1. For developers: priority to local .env file ---
    if not getattr(sys, 'frozen', False):
        dev_dotenv_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
        if os.path.exists(dev_dotenv_path):
            logger.info(f"Development .env file found. Using this key if present.")
            load_dotenv(dotenv_path=dev_dotenv_path)
        dev_key = os.environ.get(ENV_VAR)
        if dev_key:
            return dev_key

    # --- 2. For users: search in the secure keychain ---
    api_key = keyring.get_password(SERVICE_NAME, ACCOUNT_NAME)
    if api_key:
        logger.info("API key found in the secure system keychain.")
        return api_key

    # --- 3. Migration from an old, insecure .env file ---
    app_data_dir = get_app_data_dir()
    old_dotenv_path = os.path.join(app_data_dir, '.env')
    if os.path.exists(old_dotenv_path):
        logger.info(f"Old .env file found at {old_dotenv_path}. Attempting migration.")
        load_dotenv(dotenv_path=old_dotenv_path)
        old_key = os.environ.get(ENV_VAR)
        if old_key:
            logger.info("Key found in old .env. Saving to keychain and deleting the old file.")
            keyring.set_password(SERVICE_NAME, ACCOUNT_NAME, old_key)
            try:
                os.remove(old_dotenv_path)
                logger.info(f"Old insecure .env file deleted.")
            except OSError as e:
                logger.error(f"Could not delete old .env file: {e}")
            return old_key

    # --- 4. If the key is still not found, ask the user ---
    if not api_key:
        if parent_window:
            logger.info("API key not found in storage. Returning None to GUI caller.")
            return None

        logger.info("API key not found, prompting user in console.")
        prompt_text = "Please paste your Google Gemini API key:" if service == "gemini" else "Please paste your ElevenLabs API key:"
        print(f"\n{prompt_text}")
        try:
            api_key_input = getpass.getpass(prompt="> ")
        except EOFError:
            api_key_input = None

        if api_key_input and api_key_input.strip():
            api_key = api_key_input.strip()
            logger.info("User provided an API key.")
            keyring.set_password(SERVICE_NAME, ACCOUNT_NAME, api_key)
            logger.info(f"New key saved to the secure system keychain.")
            status_callback("API key saved securely for future launches.")
        else:
            logger.info("User cancelled or provided empty API key entry.")
            status_callback("No API key provided. Cancelling.")
            return None

    logger.info("API key search finished.")
    return api_key


class TTSProvider:
    def synthesize(self, script_text: str, speaker_mapping: dict, output_filepath: str, status_callback=print, stop_event: Optional[threading.Event] = None) -> str:
        raise NotImplementedError


# Speaker detection. static/speakers.js does the same in the web page: keep them in sync.
NAME_PARTICLES = {"de", "du", "des", "la", "le", "les", "van", "von", "der", "den", "di", "da", "el", "of", "the", "and", "et"}
NAME_ARTICLES = {"le", "la", "les", "un", "une", "the", "el", "der", "die", "das"}
NOT_IN_NAMES = set(',;!?"«»…')


def _split_label(line: str) -> Optional[Tuple[str, str]]:
    """Splits 'label: text' into (label, text). Returns None if the colon cannot follow a name."""
    # No regular expression here: they are slow on lines with many spaces.
    label, _, text = line.partition(":")
    is_time = label[-1:].isdecimal() and text[:1].isdecimal()
    if not label.strip() or not text.strip() or is_time or text.strip().startswith("//"):
        return None
    return label.strip(), text.strip()


def _looks_like_name(label: str) -> bool:
    # Ignore what may surround a name: '**John**', 'John (angry)', '[happy] John'
    name = re.sub(r"\([^()]*\)|\[[^\[\]]*\]", " ", label).strip(" \t*_#-")
    words = name.split()
    if not 1 <= len(words) <= 4 or NOT_IN_NAMES & set(name):
        return False

    def starts_like_name(word: str) -> bool:
        return word[:1].isalpha() and not word[:1].islower()

    if not starts_like_name(words[0]):
        return False
    # 'Le narrateur', but not 'Il dit'
    if len(words) == 2 and words[0].lower() in NAME_ARTICLES:
        return True
    return all(starts_like_name(re.sub(r"^[dl]['’]", "", word)) or word[0].isdecimal() or word in NAME_PARTICLES
               for word in words[1:])


def find_speakers(script_text: str, known_speakers: Iterable[str] = ()) -> Set[str]:
    """
    Returns the speakers of a script: the labels before a colon, at the start of a line, that
    have a voice, look like a name or are used several times. Other colons belong to the text.
    """
    known_speakers = {name.lower() for name in known_speakers}  # 'john' is a typo for 'John', not text
    labels = Counter(parts[0] for parts in map(_split_label, script_text.splitlines()) if parts)

    def is_repeated(label: str) -> bool:
        return (labels[label] > 1 and len(label.split()) <= 3
                and label[0].isalpha() and not NOT_IN_NAMES & set(label))

    return {label for label in labels if label.lower() in known_speakers or _looks_like_name(label) or is_repeated(label)}


def split_speaker_line(line: str, speakers: Set[str]) -> Optional[Tuple[str, str]]:
    """Splits 'Speaker: text' into (speaker, text). Returns None if the line does not start with one of the speakers."""
    parts = _split_label(line)
    return parts if parts and parts[0] in speakers else None


def parse_script_segments(script_text: str, known_speakers: Iterable[str] = ()) -> List[Tuple[str, str]]:
    """Splits a script into (speaker, text) turns. Text before the first speaker is ignored."""
    speakers = find_speakers(script_text, known_speakers)
    segments = []
    current_speaker = None
    current_text_lines = []

    for raw_line in script_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        speaker_line = split_speaker_line(line, speakers)

        if speaker_line:
            # This is a new speaker line.
            # First, save the previous speaker's collected text if it exists.
            if current_speaker and current_text_lines:
                full_text = " ".join(current_text_lines)
                # Sanitize the joined text, then remove any newlines.
                sanitized_text = sanitize_text(full_text).replace('\n', ' ').replace('\r', '')
                if sanitized_text:
                    segments.append((current_speaker, sanitized_text))

            # Start the new speaker's block.
            current_speaker = speaker_line[0]
            current_text_lines = [speaker_line[1]]
        elif current_speaker:
            # This is a continuation of the current speaker's dialogue.
            current_text_lines.append(line)

    # After the loop, add the last speaker's segment if it exists.
    if current_speaker and current_text_lines:
        full_text = " ".join(current_text_lines)
        sanitized_text = sanitize_text(full_text).replace('\n', ' ').replace('\r', '')
        if sanitized_text:
            segments.append((current_speaker, sanitized_text))
    
    return segments


def _extract_script_instruction(script_text: str, known_speakers: Iterable[str] = ()) -> str:
    """Returns the reading instruction written before the first speaker line, if any."""
    speakers = find_speakers(script_text, known_speakers)
    instruction_lines = []
    for line in script_text.splitlines():
        if split_speaker_line(line, speakers):
            return " ".join(instruction_lines)
        if line.strip():
            instruction_lines.append(line.strip())
    return ""  # No speaker line: the whole text is meant to be read.


def _split_annotations(text: str) -> List[Tuple[str, str]]:
    """Splits '[sad] Hello. [happy] Hi!' into [('sad', 'Hello.'), ('happy', 'Hi!')]."""
    result = []
    pending = []
    pieces = re.split(r"\[([^\[\]]*)\]", text)
    for i, piece in enumerate(pieces):
        piece = piece.strip()
        if i % 2:
            if piece:
                pending.append(piece)
        elif re.search(r"\w", piece):
            result.append((", ".join(pending), piece))
            pending = []
        elif piece and result:
            # Punctuation alone cannot be spoken: keep it with the previous text.
            result[-1] = (result[-1][0], result[-1][1] + piece)
    return result


GEMINI_INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"


class GeminiAPIError(Exception):
    """An error returned by the Gemini API for a given model."""

    def __init__(self, message: str, code: Optional[int] = None):
        super().__init__(message)
        self.code = code


class GeminiTTS(TTSProvider):
    """
    Gemini TTS through the Interactions API.

    Gemini 3.8 TTS reads the text verbatim: the speaker and the delivery style must be
    sent as 'speech_metadata' annotations instead of being written in the prompt.
    """

    def __init__(self, api_key: str):
        self.api_key = api_key

    def synthesize(self, script_text: str, speaker_mapping: dict, output_filepath: str, status_callback=print, stop_event: Optional[threading.Event] = None) -> str:
        logger = logging.getLogger("PodcastGenerator")
        content, speech_config = self._build_request(script_text, speaker_mapping)

        last_error = None
        for model_name in get_gemini_tts_models():
            if stop_event and stop_event.is_set():
                raise Exception("Generation stopped by user.")
            if last_error:
                status_callback("Trying next model...")
            status_callback(f"\nAttempting generation with model: {model_name}...")
            try:
                audio_chunks, mime_type = self._stream_audio(model_name, content, speech_config, stop_event)
            except GeminiAPIError as e:
                # Quotas are set per model, so a 429 on one model does not rule out the next one.
                logger.warning(f"API error with model '{model_name}': {e}")
                last_error = e
                # An invalid or unauthorized key fails the same way for every model.
                if e.code in (401, 403):
                    break
                continue
            status_callback(f"Audio generated successfully via {model_name}.")
            return _ffmpeg_convert_inline_audio_chunks(audio_chunks, mime_type, output_filepath, status_callback)

        if last_error.code == 429:
            raise Exception(f"Gemini API Quota Exceeded (Resource Exhausted). Please try again later. Details: {last_error}")
        raise Exception(f"Gemini API Error: {last_error}")

    @staticmethod
    def _build_request(script_text: str, speaker_mapping: Dict[str, str]) -> Tuple[List[dict], Any]:
        """Converts the script into the 'content' and 'speech_config' of an Interactions API request."""
        segments = parse_script_segments(script_text, speaker_mapping)
        # The settings may define more voices than the script uses: only send the ones needed.
        used_speakers = list(dict.fromkeys(speaker for speaker, _ in segments))
        unmapped = [speaker for speaker in used_speakers if not speaker_mapping.get(speaker)]
        if unmapped:
            raise ValueError(f"No voice configured for speakers: {', '.join(unmapped)}")
        if not segments:
            # Plain text without any "Speaker:" line is read by the first configured voice.
            used_speakers = list(speaker_mapping)[:1]
            segments = [(speaker, sanitize_text(script_text)) for speaker in used_speakers]
        if not 1 <= len(used_speakers) <= 2:
            raise ValueError(f"Gemini TTS requires 1 or 2 speakers, but {len(used_speakers)} were provided.")

        multi_speaker = len(used_speakers) == 2
        instruction = _extract_script_instruction(script_text, speaker_mapping)
        content = []
        for speaker, text in segments:
            for annotation, spoken_text in _split_annotations(text):
                metadata = {"type": "speech_metadata"}
                if multi_speaker:
                    metadata["speaker"] = speaker
                style = ", ".join(filter(None, [instruction, annotation]))
                if style:
                    metadata["style"] = style
                part = {"type": "text", "text": spoken_text}
                if len(metadata) > 1:
                    part["annotations"] = [metadata]
                content.append(part)
        if not content:
            raise ValueError("The script does not contain any text to read.")

        if multi_speaker:
            speech_config = {"speakers": [{"speaker": name, "voice": speaker_mapping[name]} for name in used_speakers]}
        else:
            speech_config = [{"voice": speaker_mapping[used_speakers[0]]}]
        return content, speech_config

    def _stream_audio(self, model_name: str, content: List[dict], speech_config: Any, stop_event: Optional[threading.Event]) -> Tuple[List[bytes], str]:
        """Streams the audio of one request. Raises GeminiAPIError unless the audio is complete."""
        payload = {
            "model": model_name,
            "input": [{"type": "user_input", "content": content}],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": speech_config},
            "stream": True,
        }
        audio_chunks = []
        mime_type = ""
        status = None
        try:
            with requests.post(GEMINI_INTERACTIONS_URL, headers={"x-goog-api-key": self.api_key}, json=payload, stream=True, timeout=(10, 300)) as response:
                if not response.ok:
                    raise GeminiAPIError(self._error_message(response), response.status_code)
                for line in response.iter_lines():
                    if stop_event and stop_event.is_set():
                        raise Exception("Generation stopped by user during streaming.")
                    if not line.startswith(b"data:"):
                        continue
                    data = line[len(b"data:"):].strip()
                    if data == b"[DONE]":
                        break
                    event = json.loads(data)
                    if event.get("error"):
                        error = event["error"]
                        raise GeminiAPIError(error.get("message") or str(error), error.get("code"))
                    delta = event.get("delta") or {}
                    if delta.get("type") == "audio" and delta.get("data"):
                        audio_chunks.append(base64.b64decode(delta["data"]))
                        if not mime_type:
                            mime_type = f"{delta.get('mime_type', 'audio/l16')};rate={delta.get('sample_rate', 24000)}"
                    if event.get("event_type") == "interaction.completed":
                        status = (event.get("interaction") or {}).get("status")
        except (requests.RequestException, ValueError) as e:
            raise GeminiAPIError(f"Connection to the Gemini API failed: {e}")

        if status != "completed":
            raise GeminiAPIError(f"The audio stream ended before completion (status: {status}).")
        if not audio_chunks:
            raise GeminiAPIError("No audio data was generated by the model.")
        return audio_chunks, mime_type

    @staticmethod
    def _error_message(response: requests.Response) -> str:
        try:
            body = response.json()
            # Streaming requests may return the error wrapped in a list.
            if isinstance(body, list):
                body = body[0]
            return body["error"]["message"]
        except (ValueError, KeyError, IndexError, TypeError):
            return f"HTTP {response.status_code}"


class ElevenLabsTTS(TTSProvider):
    def __init__(self, api_key: str):
        self.api_key = api_key
        self.client = ElevenLabs(api_key=api_key)
        self.logger = logging.getLogger("PodcastGenerator")

    def synthesize(self, script_text: str, speaker_mapping: Dict[str, str], output_filepath: str, status_callback=print, stop_event: Optional[threading.Event] = None) -> str:
        segments = parse_script_segments(script_text, speaker_mapping)
        if not segments:
            raise ValueError("No valid dialogue segments found in the script. Ensure lines are in 'Speaker: Text' format.")

        dialogue_inputs = []
        for speaker, text in segments:
            voice_id = speaker_mapping.get(speaker)
            if not voice_id:
                self.logger.warning(f"No voice mapped for '{speaker}', skipping segment.")
                continue
            self.logger.info(f"ElevenLabs - Speaker '{speaker}' mapped to voice_id: '{voice_id}'")
            dialogue_inputs.append({"text": text, "voice_id": voice_id})

        if not dialogue_inputs:
            raise ValueError("No dialogue segments with mapped voices could be generated.")

        status_callback("[ElevenLabs] Generating full dialogue...")
        try:
            audio_generator = self.client.text_to_dialogue.convert(inputs=dialogue_inputs)
            output_ext = os.path.splitext(output_filepath)[1].lower()
            if output_ext not in [".mp3", ".wav"]:
                self.logger.warning(f"Unsupported file format: '{output_ext}'. Defaulting to '.mp3'.")
                output_filepath = os.path.splitext(output_filepath)[0] + ".mp3"
            
            with open(output_filepath, "wb") as f:
                for chunk in audio_generator:
                    if stop_event and stop_event.is_set():
                        raise Exception("Generation stopped by user during streaming.")
                    f.write(chunk)
            
            status_callback(f"File saved successfully: {output_filepath}")
            return output_filepath
        except ApiError as e:
            self.logger.error(f"ElevenLabs API error: {e}")
            try:
                # Extract the user-friendly message from the error body
                error_message = e.body['detail']['message']
                raise Exception(f"ElevenLabs API Error: {error_message}")
            except (KeyError, TypeError):
                # Fallback for unexpected error formats
                raise Exception(f"An unknown ElevenLabs API error occurred: {e}")
        except Exception as e:
            # Re-raise the stop exception to be caught by the task runner
            if "stopped by user" in str(e):
                raise e
            self.logger.error(f"ElevenLabs critical error: {e}", exc_info=True)
            raise Exception(f"An unexpected critical error occurred in ElevenLabs TTS: {e}")


def update_elevenlabs_quota(api_key: str, status_callback=print) -> Optional[str]:
    """
    Fetches the character quota from the ElevenLabs v1 API.
    Returns a formatted quota string (e.g., "Remaining: X / Y characters") or None if unavailable.
    """
    try:
        headers = {"xi-api-key": api_key}
        resp = requests.get("https://api.elevenlabs.io/v1/user", headers=headers, timeout=10)
        if resp.status_code != 200:
            return None
        data = resp.json()
        sub = data.get("subscription", {})
        used = sub.get("character_count", 0)
        limit = sub.get("character_limit", 0)
        if limit > 0:
            remaining = max(0, limit - used)
            return f"Remaining: {remaining} / {limit} characters" # Removed "TTS Provider: ElevenLabs v3 -"
        return "Quota info missing" # Removed "TTS Provider: ElevenLabs v3 -"
    except Exception as e:
        status_callback(f"Error fetching ElevenLabs quota: {e}")
        return "Network error" # Removed "TTS Provider: ElevenLabs v3 -"


def _ffmpeg_convert_inline_audio_chunks(audio_chunks: List[bytes], mime_type: str, output_filepath: str, status_callback=print) -> str:
    ffmpeg_path = find_ffmpeg_path()
    if not ffmpeg_path:
        raise FileNotFoundError("FFmpeg executable not found.")

    full_audio_data = b"".join(audio_chunks)
    parameters = parse_audio_mime_type(mime_type)
    command = [ffmpeg_path, "-y", "-f", "s16le", "-ar", str(parameters["rate"]), "-ac", "1", "-i", "pipe:0", output_filepath]
    status_callback(f"Converting with FFmpeg to {os.path.basename(output_filepath)}...")
    
    creation_flags = 0 if sys.platform != "win32" else subprocess.CREATE_NO_WINDOW
    process = subprocess.run(command, input=full_audio_data, capture_output=True, check=False, creationflags=creation_flags)
    
    if process.returncode != 0:
        ffmpeg_error = process.stderr.decode('utf-8', errors='ignore')
        raise Exception(f"FFmpeg error during audio conversion: {ffmpeg_error.strip().splitlines()[-1]}")
    return output_filepath


def validate_speakers(script_text: str, app_settings: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    # A name that has a voice for the other provider is a speaker too: it must be reported if it has none here
    known_speakers = {name for key in ("speaker_voices", "speaker_voices_elevenlabs") for name in app_settings.get(key) or {}}
    script_speakers = find_speakers(script_text, known_speakers)

    if not script_speakers:
        return [], []
    provider_name = app_settings.get("tts_provider", "gemini").lower()
    if provider_name == "gemini" and len(script_speakers) > 2:
        raise ValueError(f"Gemini TTS supports at most 2 speakers, but {len(script_speakers)} were found: {', '.join(sorted(script_speakers))}.")
    
    defined_speakers_key = "speaker_voices_elevenlabs" if provider_name == "elevenlabs" else "speaker_voices"
    defined_speakers = set(app_settings.get(defined_speakers_key, {}).keys())
    
    missing_speakers = sorted(list(script_speakers - defined_speakers))
    configured_speakers = sorted(list(script_speakers & defined_speakers))
    return missing_speakers, configured_speakers


def generate(script_text: str, app_settings: dict, output_filepath: str, status_callback=print, api_key: Optional[str] = None, parent_window=None, stop_event: Optional[threading.Event] = None) -> str:
    logger = logging.getLogger("PodcastGenerator")
    logger.info("Starting generation function.")
    status_callback("Starting podcast generation...")

    if stop_event and stop_event.is_set():
        raise Exception("Generation stopped by user before starting.")

    # Removed sanitize_script_text here
    if not find_ffmpeg_path():
        raise FileNotFoundError("FFmpeg executable not found.")

    output_dir = os.path.dirname(output_filepath)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)

    provider_name = app_settings.get("tts_provider", "elevenlabs").lower()
    if not api_key:
        api_key = get_api_key(status_callback, logger, parent_window=parent_window, service=provider_name)
        if not api_key:
            raise ValueError("API key is required but was not provided.")

    speaker_mapping_key = "speaker_voices_elevenlabs" if provider_name == "elevenlabs" else "speaker_voices"
    speaker_mapping = app_settings.get(speaker_mapping_key, {})
    
    ProviderClass = ElevenLabsTTS if provider_name == "elevenlabs" else GeminiTTS
    provider = ProviderClass(api_key=api_key)
    
    # Pass the original script_text to synthesize
    return provider.synthesize(script_text=script_text, speaker_mapping=speaker_mapping, output_filepath=output_filepath, status_callback=status_callback, stop_event=stop_event)


def parse_audio_mime_type(mime_type: str) -> Dict[str, int]:
    rate = 24000
    for param in mime_type.split(';'):
        if param.lower().strip().startswith("rate="):
            try:
                rate = int(param.split('=', 1)[1])
            except (ValueError, IndexError):
                pass
            break
    return {"bits_per_sample": 16, "rate": rate}


def sanitize_app_settings_for_backend(app_settings: Dict[str, Any]) -> Dict[str, Any]:
    clean_settings = {"tts_provider": app_settings.get("tts_provider")}
    
    gemini_voices = app_settings.get("speaker_voices", {})
    clean_gemini = {}
    for speaker, voice in gemini_voices.items():
        clean_gemini[speaker] = voice.split(" - ", 1)[0].strip() if isinstance(voice, str) and " - " in voice else voice
    clean_settings["speaker_voices"] = clean_gemini

    elevenlabs_voices = app_settings.get("speaker_voices_elevenlabs", {})
    clean_elevenlabs = {}
    for speaker, data in elevenlabs_voices.items():
        if isinstance(data, dict):
            clean_elevenlabs[speaker] = data.get('id', '')
        else:
            # Legacy format: use the string as-is
            clean_elevenlabs[speaker] = data
    clean_settings["speaker_voices_elevenlabs"] = clean_elevenlabs
    
    return clean_settings


if __name__ == "__main__":
    logger = setup_logging()
    parser = argparse.ArgumentParser(description="Generate a podcast from a script file or text.")
    parser.add_argument("script_filepath", nargs='?', default=None, help="Path to the podcast script file.")
    parser.add_argument("--script-text", help="The script text to generate.")
    parser.add_argument("-o", "--output", dest="output_filepath", help="Path to save the output audio file.")
    parser.add_argument("--provider", choices=["elevenlabs", "gemini"], default="elevenlabs", help="TTS provider to use.")
    parser.add_argument("--speaker", action="append", help='Assign a voice to a speaker. Format: "SpeakerName:VoiceNameOrID".')
    args = parser.parse_args()

    if not args.script_filepath and not args.script_text:
        parser.error("Either script_filepath or --script-text is required.")

    if args.script_text:
        script_text = args.script_text # Removed sanitize_text here
        output_filepath = args.output_filepath or "output.mp3"
    else:
        try:
            with open(args.script_filepath, 'r', encoding='utf-8') as f:
                script_text = f.read() # Removed sanitize_text here
            output_filepath = args.output_filepath or f"{os.path.splitext(args.script_filepath)[0]}.mp3"
        except FileNotFoundError:
            sys.exit(f"Error: The script file was not found at '{args.script_filepath}'")

    try:
        app_settings = {"tts_provider": args.provider}
        if args.speaker:
            speaker_mapping = {}
            for speaker_arg in args.speaker:
                name, voice = speaker_arg.split(":", 1)
                speaker_mapping[name.strip()] = voice.strip()
            if args.provider == "elevenlabs":
                app_settings["speaker_voices_elevenlabs"] = speaker_mapping
            else:
                app_settings["speaker_voices"] = speaker_mapping
        
        missing_speakers, _ = validate_speakers(script_text, app_settings)
        if missing_speakers:
            sys.exit(f"Error: Missing voice configuration for speakers: {', '.join(missing_speakers)}")

        api_key = get_api_key(print, logger, service=args.provider)
        if not api_key:
            sys.exit("API key is required. Exiting.")

        generate(script_text=script_text, app_settings=app_settings, output_filepath=output_filepath, status_callback=print, api_key=api_key)
    except Exception as e:
        sys.exit(f"\n--- A CRITICAL ERROR OCCURRED ---\n{e}")
