from flask import Flask, render_template, request, jsonify, send_from_directory
from generate_podcast import generate, DEFAULT_INSTRUCTION, DEFAULT_SCRIPT, setup_logging, parse_script_segments, validate_speakers, update_elevenlabs_quota
from utils import sanitize_text, get_asset_path, get_app_data_dir, sanitize_app_settings_for_backend
from podcast_history import PodcastHistory, get_audio_duration, write_json
from config import AVAILABLE_VOICES, DEFAULT_APP_SETTINGS, DEMO_AVAILABLE, get_gemini_tts_models
from create_demo import create_html_demo_whisperx
from transcript_analyzer import generate_analysis_docx, get_analysis_prompt_path
import copy
import os
import tempfile
import json
import requests
import zipfile
import shutil
from elevenlabs.core import ApiError
import re
import threading
import json
from flask import jsonify

# --- App Initialization ---
app = Flask(__name__)
logger = setup_logging()

# --- In-Memory Task Manager ---
tasks = {}

# --- Version & License ---
try:
    from _version import __version__
except ImportError:
    __version__ = "0.0.0-dev"

LICENSE_TEXT = "MIT License..."
try:
    with open('LICENSE', 'r') as f:
        LICENSE_TEXT = f.read()
except FileNotFoundError:
    logger.warning("LICENSE file not found.")


# --- Configuration ---
TEMP_DIR = tempfile.mkdtemp(prefix="podcast_generator_")
DEMOS_DIR = os.path.join(app.instance_path, 'demos')
os.makedirs(DEMOS_DIR, exist_ok=True)
app.config['TEMP_DIR'] = TEMP_DIR
app.config['DEMOS_DIR'] = DEMOS_DIR


def get_data_dir():
    """
    Returns the folder where the settings and the podcast history are stored.
    PODCAST_DATA_DIR is set in the Docker image so that they survive container updates.
    """
    data_dir = os.environ.get("PODCAST_DATA_DIR")
    if data_dir:
        try:
            os.makedirs(data_dir, exist_ok=True)
            if os.access(data_dir, os.W_OK):
                return data_dir
        except OSError:
            pass
        logger.warning(f"Cannot write to '{data_dir}': using '{get_app_data_dir()}' instead.")
    return get_app_data_dir()

def get_history():
    return PodcastHistory(os.path.join(get_data_dir(), "podcasts"))

def get_settings_path():
    return os.path.join(get_data_dir(), "settings.json")

def load_settings():
    # Before 2.1, the settings were always stored in the application data directory.
    for path in (get_settings_path(), os.path.join(get_app_data_dir(), "settings.json")):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            continue
    return copy.deepcopy(DEFAULT_APP_SETTINGS)

def save_settings(settings):
    path = get_settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_json(path, settings)

def extract_title_from_script(script_text, max_length=50):
    """Returns the beginning of the first spoken sentence of a script, or "" if there is none."""
    for _, text in parse_script_segments(script_text):
        # Remove any bracketed annotations like [playful], [laughing], etc.
        text = re.sub(r'\[[^\[\]]*\]', '', text).strip()
        # Keep the first sentence, unless the text starts with punctuation ("... Hello")
        sentence_match = re.match(r'^[^.!?]+', text)
        title = (sentence_match.group(0) if sentence_match else text)[:max_length].strip()
        title = re.sub(r'\s+', ' ', title)
        if re.search(r'[^\W_]', title):
            return title
    return ""

def extract_filename_from_script(script_text, extension, max_length=50):
    """
    Returns a safe filename made from the first spoken sentence of a script.
    Instruction lines (before the first speaker) are ignored.
    """
    # Remove or replace characters that are unsafe for filenames
    # Keep alphanumeric, spaces, hyphens, and underscores
    safe_name = re.sub(r'[^\w\s\-]', '', extract_title_from_script(script_text, max_length))
    # Replace multiple spaces/hyphens with single underscore
    safe_name = re.sub(r'[\s\-]+', '_', safe_name).strip('_')
    return f"{safe_name or 'podcast_' + os.urandom(4).hex()}.{extension}"

# --- Routes ---
@app.route('/')
def index():
    return render_template('index.html', 
                           default_instruction=DEFAULT_INSTRUCTION, 
                           default_script=DEFAULT_SCRIPT, 
                           demo_available=DEMO_AVAILABLE)

@app.route('/assets/<path:filename>')
def get_asset(filename):
    assets_dir = get_asset_path('.')
    if not assets_dir:
        return "Assets directory not found", 404
    return send_from_directory(assets_dir, filename)

@app.route('/api/about', methods=['GET'])
def get_about_info():
    return jsonify({'version': version(), 'license': LICENSE_TEXT})

def version():
    try:
        with open("version.json") as f:
            data = json.load(f)
            return data.get("version", "unknown")
    except Exception:
        return "unknown"

@app.route('/api/status', methods=['GET'])
def get_status():
    """Returns the current TTS provider and quota info."""
    settings = load_settings()
    provider = settings.get("tts_provider", "elevenlabs")
    quota_text = None
    model_name = None

    if provider == "elevenlabs":
        api_key = os.environ.get("ELEVENLABS_API_KEY")
        if api_key:
            quota_text = update_elevenlabs_quota(api_key)
        else:
            quota_text = "ElevenLabs API Key not set."
        # ElevenLabs uses Eleven v3 for text-to-dialogue
        model_name = "Eleven v3"
    elif provider == "gemini":
        # Get the Gemini model name from environment or use default
        model_name = get_gemini_tts_models()[0]

    provider_display = "ElevenLabs" if provider == "elevenlabs" else "Gemini"

    return jsonify({
        'provider_name': provider_display,
        'quota_text': quota_text,
        'model_name': model_name
    })

@app.route('/api/settings', methods=['GET'])
def get_settings():
    settings = load_settings()
    settings['has_elevenlabs_key'] = bool(os.environ.get("ELEVENLABS_API_KEY"))
    settings['has_gemini_key'] = bool(os.environ.get("GEMINI_API_KEY"))
    settings['has_analysis_prompt'] = bool(get_analysis_prompt_path())
    return jsonify(settings)

@app.route('/api/settings', methods=['POST'])
def update_settings():
    new_settings = request.json
    if not new_settings:
        return jsonify({'error': 'Invalid settings format.'}), 400
    new_settings.pop('has_elevenlabs_key', None)
    new_settings.pop('has_gemini_key', None)
    new_settings.pop('has_analysis_prompt', None)
    current_settings = load_settings()
    current_settings.update(new_settings)
    save_settings(current_settings)
    return jsonify({'status': 'success'})

@app.route('/api/voices', methods=['GET'])
def get_voices():
    gemini_voices = AVAILABLE_VOICES
    elevenlabs_voices = []
    api_key = os.environ.get("ELEVENLABS_API_KEY")
    if api_key:
        try:
            headers = {"xi-api-key": api_key}
            response = requests.get("https://api.elevenlabs.io/v1/voices", headers=headers, timeout=10)
            if response.ok:
                elevenlabs_voices = response.json().get('voices', [])
        except requests.RequestException as e:
            logger.error(f"Could not fetch ElevenLabs voices: {e}")
    return jsonify({'gemini': gemini_voices, 'elevenlabs': elevenlabs_voices})

@app.route('/api/gemini_sample/<voice_name>')
def get_gemini_sample(voice_name):
    sample_path = get_asset_path(os.path.join("samples", "gemini_voices"))
    if not sample_path:
        return "Sample directory not found", 404
    return send_from_directory(sample_path, f"{voice_name}.mp3")

@app.route('/api/voice_classifications', methods=['GET'])
def get_voice_classifications():
    """Returns voice classifications for Gemini voices."""
    classifications_path = get_asset_path(os.path.join("samples", "gemini_voices", "voice_classifications.json"))
    if not classifications_path:
        return jsonify({'error': 'Classifications file not found'}), 404
    try:
        with open(classifications_path, 'r', encoding='utf-8') as f:
            classifications = json.load(f)
        # Filter out entries with errors and create a lookup dictionary
        classifications_dict = {}
        for entry in classifications:
            if 'error' not in entry and 'filename' in entry:
                classifications_dict[entry['filename']] = {
                    'gender': entry.get('gender', 'unknown'),
                    'age_group': entry.get('age_group', 'unknown'),
                    'accent': entry.get('accent', 'unknown'),
                    'speaking_style': entry.get('speaking_style', 'unknown')
                }
        return jsonify(classifications_dict)
    except Exception as e:
        logger.error(f"Error loading voice classifications: {e}")
        return jsonify({'error': 'Could not load classifications'}), 500

@app.route('/api/elevenlabs_voice_classifications', methods=['GET'])
def get_elevenlabs_voice_classifications():
    """Returns voice classifications for ElevenLabs voices."""
    classifications_path = get_asset_path(os.path.join("samples", "elevenlabs_voices", "voice_classifications.json"))
    if not classifications_path:
        return jsonify({'error': 'Classifications file not found'}), 404
    try:
        with open(classifications_path, 'r', encoding='utf-8') as f:
            classifications = json.load(f)
        # Filter out entries with errors and create a lookup dictionary by voice_name
        classifications_dict = {}
        for entry in classifications:
            if 'error' not in entry and 'voice_name' in entry:
                # Exclude gender since it's already provided by ElevenLabs API
                classifications_dict[entry['voice_name']] = {
                    'age_group': entry.get('age_group', 'unknown'),
                    'accent': entry.get('accent', 'unknown'),
                    'speaking_style': entry.get('speaking_style', 'unknown')
                }
        return jsonify(classifications_dict)
    except Exception as e:
        logger.error(f"Error loading ElevenLabs voice classifications: {e}")
        return jsonify({'error': 'Could not load classifications'}), 500

def run_generation_task(podcast_id, script_text, app_settings, output_filepath, api_key):
    """The target function for the generation thread."""
    task = tasks[podcast_id]
    history = get_history()
    try:
        generated_file = generate(
            script_text=script_text,
            app_settings=app_settings,
            output_filepath=output_filepath,
            api_key=api_key,
            status_callback=logger.info,
            stop_event=task['stop_event']
        )
        if not generated_file:
            raise RuntimeError("No audio file was generated.")
        history.update(podcast_id, status='completed', duration=get_audio_duration(generated_file))
        task['result'] = {'download_url': f'/api/podcasts/{podcast_id}/audio', 'filename': os.path.basename(generated_file)}
        task['status'] = 'completed'
    except Exception as e:
        # If the exception is due to the stop event, set a specific status
        if "stopped by user" in str(e):
            status, error = 'cancelled', 'Generation cancelled by user.'
        else:
            logger.error(f"Error during generation of podcast {podcast_id}: {e}", exc_info=True)
            status, error = 'failed', str(e)
        # The script stays in the history, without the partially created file
        try:
            if os.path.exists(output_filepath):
                os.remove(output_filepath)
            history.update(podcast_id, status=status, error=error)
        except (KeyError, OSError) as err:
            logger.error(f"Could not update podcast {podcast_id}: {err}")
        task['error'] = error
        task['status'] = status

def start_generation(script_text, instruction, app_settings):
    """Saves a sanitized script in the history and starts its generation. Returns a Flask response."""
    try:
        missing_speakers, speakers = validate_speakers(script_text, app_settings)
        if missing_speakers:
            return jsonify({'error': f"Missing voice configuration for speakers: {', '.join(missing_speakers)}"}), 400
    except ValueError as e:
        return jsonify({'error': str(e)}), 400

    provider = app_settings.get("tts_provider", "elevenlabs")
    api_key_env_var = "ELEVENLABS_API_KEY" if provider == "elevenlabs" else "GEMINI_API_KEY"
    api_key = os.environ.get(api_key_env_var)
    if not api_key:
        return jsonify({'error': f'API key ({api_key_env_var}) not found in environment variables.'}), 500

    history = get_history()
    voices_key = get_voices_key(provider)
    try:
        podcast = history.create(
            script=script_text,
            instruction=instruction,
            title=extract_title_from_script(script_text),
            filename=extract_filename_from_script(script_text, 'mp3'),
            settings={"tts_provider": provider, voices_key: app_settings.get(voices_key, {})},
            speakers=speakers
        )
    except OSError as e:
        logger.error(f"Could not save the script: {e}", exc_info=True)
        return jsonify({'error': 'Could not save the script on the server. Check the disk space and the folder permissions.'}), 500

    podcast_id = podcast['id']
    thread = threading.Thread(target=run_generation_task, args=(
        podcast_id, script_text, sanitize_app_settings_for_backend(app_settings), history.audio_path(podcast), api_key))
    tasks[podcast_id] = {'thread': thread, 'stop_event': threading.Event(), 'status': 'running'}
    thread.start()

    return jsonify({'task_id': podcast_id})

@app.route('/generate', methods=['POST'])
def handle_generate():
    script_text = sanitize_text(request.form.get('script', ''))
    if not script_text:
        return jsonify({'error': 'Script text is required.'}), 400
    # The reading instructions are already included in the script. They are also sent
    # separately so that both can be put back in their own field later.
    instruction = sanitize_text(request.form.get('instruction', ''))
    return start_generation(script_text, instruction, load_settings())

# --- Podcast History ---
def get_voices_key(provider):
    return "speaker_voices_elevenlabs" if provider == "elevenlabs" else "speaker_voices"

def is_running(podcast_id):
    return tasks.get(podcast_id, {}).get('status') in ('running', 'stopping')

def describe_podcast(podcast):
    """Returns what the web page needs to show a podcast."""
    status, error = podcast['status'], podcast['error']
    if status == 'running' and not is_running(podcast['id']):
        # The task may have just ended: only the file on disk can tell.
        podcast = get_history().get(podcast['id'])
        status, error = podcast['status'], podcast['error']
        if status == 'running':
            status, error = 'failed', 'The server was restarted during the generation.'
    provider = podcast['settings']['tts_provider']
    all_voices = podcast['settings'].get(get_voices_key(provider), {})
    voices = {}
    for speaker in podcast['speakers']:
        voice = all_voices.get(speaker, '')
        voices[speaker] = (voice.get('display_name', '') if isinstance(voice, dict) else voice).split(' - ')[0]
    completed = status == 'completed'
    return {
        'id': podcast['id'],
        'title': podcast['title'],
        'created_at': podcast['created_at'],
        'status': status,
        'error': error,
        'duration': podcast['duration'],
        'provider_name': "ElevenLabs" if provider == "elevenlabs" else "Gemini",
        'voices': voices,
        'filename': podcast['filename'] if completed else None,
        'audio_url': f"/api/podcasts/{podcast['id']}/audio" if completed else None
    }

@app.route('/api/podcasts', methods=['GET'])
def list_podcasts():
    podcasts = []
    for podcast in get_history().list():
        try:
            podcasts.append(describe_podcast(podcast))
        except KeyError:
            continue  # Deleted in the meantime
    return jsonify({'podcasts': podcasts})

@app.route('/api/podcasts/<podcast_id>', methods=['GET'])
def get_podcast(podcast_id):
    """Returns a podcast with its script and the voices of its speakers."""
    history = get_history()
    try:
        podcast = history.get(podcast_id)
        script = history.get_script(podcast_id)
        description = describe_podcast(podcast)
    except KeyError:
        return jsonify({'error': 'Podcast not found'}), 404
    instruction = podcast['instruction']
    if instruction and script.startswith(instruction):
        script = script[len(instruction):].lstrip()
    else:
        instruction = ''
    provider = podcast['settings']['tts_provider']
    voices_key = get_voices_key(provider)
    all_voices = podcast['settings'].get(voices_key, {})
    return jsonify({
        **description,
        'script': script,
        'instruction': instruction,
        'settings': {
            'tts_provider': provider,
            voices_key: {s: all_voices[s] for s in podcast['speakers'] if s in all_voices}
        }
    })

@app.route('/api/podcasts/<podcast_id>/audio', methods=['GET'])
def get_podcast_audio(podcast_id):
    history = get_history()
    try:
        path = history.audio_path(history.get(podcast_id))
    except KeyError:
        return jsonify({'error': 'Podcast not found'}), 404
    return send_from_directory(os.path.abspath(os.path.dirname(path)), os.path.basename(path))

@app.route('/api/podcasts/<podcast_id>/regenerate', methods=['POST'])
def regenerate_podcast(podcast_id):
    """Generates the same script again, with the same voices, as a new podcast."""
    history = get_history()
    try:
        podcast = history.get(podcast_id)
        script = history.get_script(podcast_id)
    except KeyError:
        return jsonify({'error': 'Podcast not found'}), 404
    return start_generation(script, podcast['instruction'], podcast['settings'])

@app.route('/api/podcasts/<podcast_id>', methods=['DELETE'])
def delete_podcast(podcast_id):
    if is_running(podcast_id):
        return jsonify({'error': 'This podcast is still being generated.'}), 409
    try:
        get_history().delete(podcast_id)
    except KeyError:
        return jsonify({'error': 'Podcast not found'}), 404
    except OSError as e:
        logger.error(f"Could not delete podcast {podcast_id}: {e}", exc_info=True)
        return jsonify({'error': 'Could not delete this podcast from the server.'}), 500
    tasks.pop(podcast_id, None)
    return jsonify({'status': 'success'})

@app.route('/api/generation_status/<task_id>', methods=['GET'])
def get_generation_status(task_id):
    task = tasks.get(task_id)
    if not task:
        # Unknown task: the server may have been restarted since the generation started.
        try:
            podcast = describe_podcast(get_history().get(task_id))
        except KeyError:
            return jsonify({'error': 'Task not found'}), 404
        task = {
            'status': podcast['status'],
            'error': podcast['error'],
            'result': {'download_url': podcast['audio_url'], 'filename': podcast['filename']}
        }

    response = {'status': task['status']}
    if task['status'] == 'completed':
        response['result'] = task['result']
    elif task['status'] in ['failed', 'cancelled']:
        response['error'] = task.get('error', 'An unknown error occurred.')
        
    return jsonify(response)

@app.route('/api/stop_generation/<task_id>', methods=['POST'])
def stop_generation(task_id):
    task = tasks.get(task_id)
    if not task:
        return jsonify({'error': 'Task not found'}), 404
    
    if task['status'] == 'running':
        task['stop_event'].set()
        task['status'] = 'stopping'
        return jsonify({'status': 'Stop signal sent.'})
    
    return jsonify({'status': 'Task was not running.'})

@app.route('/api/generate_demo', methods=['POST'])
def handle_generate_demo():
    # If DEMO_AVAILABLE is not set to "1", return an error
    if not DEMO_AVAILABLE:
        return jsonify({'error': 'Demo generation is not available.'}), 403

    data = request.json
    script_text, podcast_id = data.get('script'), data.get('podcast_id')
    title, subtitle = data.get('title', 'Podcast Demo'), data.get('subtitle', '')
    show_credits = data.get('show_credits', True)

    if not script_text or not podcast_id:
        return jsonify({'error': 'Script and podcast ID are required.'}), 400

    history = get_history()
    try:
        audio_filepath = history.audio_path(history.get(podcast_id))
    except KeyError:
        return jsonify({'error': 'Podcast not found.'}), 404
    if not os.path.exists(audio_filepath):
        return jsonify({'error': 'Audio file not found on server.'}), 404

    demo_id = os.urandom(8).hex()
    demo_output_dir = os.path.join(app.config['DEMOS_DIR'], demo_id)
    
    try:
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix=".txt", encoding='utf-8') as f:
            f.write(script_text)
            temp_script_file = f.name

        create_html_demo_whisperx(
            script_filepath=temp_script_file,
            audio_filepath=audio_filepath,
            title=title,
            subtitle=subtitle,
            output_dir=demo_output_dir,
            status_callback=logger.info,
            show_credits=show_credits
        )
        
        return jsonify({
            'view_url': f'/demos/{demo_id}/index.html',
            'download_url': f'/api/download_demo/{demo_id}'
        })
    except Exception as e:
        logger.error(f"Error during demo generation: {e}", exc_info=True)
        return jsonify({'error': 'An unexpected error occurred during demo generation.'}), 500
    finally:
        if 'temp_script_file' in locals() and os.path.exists(temp_script_file):
            os.remove(temp_script_file)

@app.route('/demos/<demo_id>/<path:filename>')
def serve_demo_file(demo_id, filename):
    demo_dir = os.path.join(app.config['DEMOS_DIR'], demo_id)
    # Validate demo_dir is inside DEMOS_DIR
    normalized_demo_dir = os.path.normpath(os.path.abspath(demo_dir))
    demos_base = os.path.abspath(app.config['DEMOS_DIR'])
    if not normalized_demo_dir.startswith(demos_base + os.sep):
        return "Invalid demo ID", 400
    return send_from_directory(normalized_demo_dir, filename)

@app.route('/api/download_demo/<demo_id>')
def download_demo_zip(demo_id):
    demo_dir = os.path.join(app.config['DEMOS_DIR'], demo_id)
    # Normalize and validate that demo_dir is within DEMOS_DIR
    normalized_demo_dir = os.path.normpath(os.path.abspath(demo_dir))
    demos_base = os.path.abspath(app.config['DEMOS_DIR'])
    if not normalized_demo_dir.startswith(demos_base + os.sep):
        return "Invalid demo ID", 400
    if not os.path.isdir(normalized_demo_dir):
        return "Demo not found", 404
    
    zip_filename = f"demo_{demo_id}.zip"
    zip_filepath = os.path.join(app.config['TEMP_DIR'], zip_filename)
    
    with zipfile.ZipFile(zip_filepath, 'w', zipfile.ZIP_DEFLATED) as zipf:
        for root, _, files in os.walk(normalized_demo_dir):
            for file in files:
                full_path = os.path.join(root, file)
                arcname = os.path.relpath(full_path, normalized_demo_dir)
                zipf.write(full_path, arcname)
    
    return send_from_directory(app.config['TEMP_DIR'], zip_filename, as_attachment=True)

@app.route('/temp/<filename>')
def get_temp_file(filename):
    return send_from_directory(app.config['TEMP_DIR'], filename)

@app.route('/api/generate_analysis', methods=['POST'])
def handle_generate_analysis():
    """Generates a DOCX analysis document from a transcript using Gemini API."""
    data = request.json
    transcript = data.get('transcript', '')

    if not transcript:
        return jsonify({'error': 'Transcript is required.'}), 400

    # Check if Gemini API key is available
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return jsonify({'error': 'Gemini API key not configured.'}), 403

    try:
        # Generate the analysis DOCX
        docx_filename = extract_filename_from_script(transcript, 'docx')
        docx_path = os.path.join(app.config['TEMP_DIR'], docx_filename)

        generate_analysis_docx(
            transcript=transcript,
            output_path=docx_path,
            api_key=api_key
        )

        return jsonify({
            'download_url': f'/temp/{docx_filename}',
            'filename': docx_filename
        })

    except ValueError as e:
        logger.error(f"Validation error during analysis generation: {e}")
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        logger.error(f"Error during analysis generation: {e}", exc_info=True)
        return jsonify({'error': 'An unexpected error occurred during analysis generation.'}), 500

if __name__ == '__main__':
    from dotenv import load_dotenv
    load_dotenv()
    app.run(debug=False, port=5001)
