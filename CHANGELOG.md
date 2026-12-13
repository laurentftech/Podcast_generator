# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

## [2.1.0] - 2026-12-13

### Added
- **Web Interface**: History of the generated podcasts. Each script is saved with its MP3 and its voices, and can be played, downloaded, reopened, regenerated with the same voices, or deleted
  - The script is saved before the generation starts, so it is not lost if the generation fails
- **Docker**: The history and the settings are stored in the mounted `config` folder (`PODCAST_DATA_DIR`) and survive container updates

### Changed
- **API**: `POST /api/generate_demo` takes a `podcast_id` instead of an `audio_filename`

### Fixed
- **Scripts**: A colon inside the text (`He said: yes`, `10:30`, `https://...`) is no longer taken for a speaker. Only a name at the start of a line is
- **Scripts**: A line with thousands of spaces no longer slows the server down
- **Web Interface**: A new speaker configured in the settings is accepted immediately, without reloading the page
- **Web Interface**: Generating the same script twice no longer overwrites the first MP3
- **Filenames**: When the first line contains only annotations or punctuation, the next line is used instead of a random name

## [2.0.3] - 2026-12-12

### Fixed
- **Web Interface**: Fixed a JavaScript syntax error introduced in 2.0.2 that disabled every button of the page
- **Docker**: An idle browser connection no longer freezes the server, which could also abort a running generation

## [2.0.2] - 2026-12-12

Version 2.0.1 was tagged but never released.

### Fixed
- **Gemini TTS**: Migrated to the Gemini 3.8 TTS models (`gemini-3.8-flash-tts`, then `gemini-3.8-flash-lite-tts`) through the Interactions API. The previous preview models are shut down by Google on 2026-12-18; if one is still set in `GEMINI_TTS_MODEL`, it is ignored
- **Gemini TTS**: A quota error (429) on one model no longer prevents the next model from being tried
- **Web Interface**: Voice settings can no longer be saved with an empty voice, and are kept when the voice list is unavailable
- **Command Line**: API keys set as environment variables are now used even without a `.env` file

### Security
- **Docker**: Added a `.dockerignore` so that a local `.env` file is never copied into the image

### Changed
- **Gemini annotations**: `[emotion]` annotations are now sent as style instructions instead of being converted to parentheses

## [2.0.0b27]

### Added
- **AI-Powered Script Analysis**: New web interface feature for generating DOCX documents with AI analysis
  - Generates comprehensive analysis including summaries, character lists, locations, and themes
  - Creates comprehension questions for multiple language levels (A1, A1+/A2, A2+/B1)
  - Perfect for language teachers and educational content creators
  - Configurable via `config/analysis_prompt.txt` file
  - Button appears automatically when both Gemini API key and prompt file are configured
  - Files are named based on script content instead of random UUIDs
- **Configuration Directory**: New `config/` directory for user-customizable settings
  - Analysis prompt templates stored in `config/analysis_prompt.txt`
  - Example file provided: `config/analysis_prompt.txt.example`
  - Priority order: config dir → app data dir → bundled assets
  - Fully compatible with Docker volume mounts
- **Dependencies**: Added `python-docx` for DOCX document generation

### Changed
- **Filename Generation**: Both podcast MP3 and analysis DOCX files now use the beginning of the first sentence as filename instead of random UUIDs
- **Environment Variables**: Added `GEMINI_ANALYSIS_MODEL` for configuring the Gemini model used for analysis (defaults to `gemini-2.5-flash`)

## [2.0.0b26]

### Changed
- **Voice Display Format**: Improved ElevenLabs voice display to match Gemini's tag-based format
  - Changed from `Name - Long Description` to `Name (gender, age, Accent, use_case)` format
  - Only accent is capitalized, other tags are lowercase for consistency with Gemini voices
  - Full descriptions remain available as tooltips in the web interface
- **Voice Classifications**: Enhanced Gemini voice catalog with enriched metadata
  - Voice guide now displays complete classification data (gender, age_group, accent, speaking_style)
  - Loads data from `voice_classifications.json` for detailed voice information
  - Improved voice selection experience with more informative descriptions

### Fixed
- **Desktop App - Voice Selection**: Fixed frozen ElevenLabs voice dropdown menus in settings window
  - Added "Loading..." placeholder to indicate when voices are being fetched
  - Improved `update_elevenlabs_comboboxes()` to properly refresh dropdown values
  - Dropdowns now respond immediately without requiring "Restore Defaults" workaround
  - Added comprehensive logging to track voice loading process
- **Web Interface**: Eliminated transient validation error message on initial page load
  - Deferred script preview validation until after settings are fully loaded
- **UI Alignment**: Left-aligned voice descriptions in voice guide for both providers

## [2.0.0b1-b25]

### Added
- **Web Interface**: Complete Flask-based web interface for podcast generation
  - Access the app from any browser (desktop and web share the same settings)
  - Stop generation in progress from the UI
  - Real-time generation status tracking
- **Docker Support**: Run as a containerized web service
  - Pre-built images available on Docker Hub (gandulf78/podcast_generator)
  - Simple deployment with Docker Compose
  - No installation required - runs on any platform with Docker
- **WhisperX Demo Generation**: Create interactive HTML demos with word-level highlighting
  - Karaoke-style synchronized transcript highlighting
  - Dark mode support
  - Mobile-responsive design
  - Optional feature: `pip install .[demo]`
- **Stop Generation**: Ability to cancel podcast generation in progress
  - Works in both desktop and web interface
  - Clean cancellation with file cleanup
- **Audio Feedback**: Sound notifications for generation results
  - Success "ding" when generation completes
  - Failure "gong" on errors
- **Voice Preview System**: Listen to voices before selecting them
  - Voice guide with play/pause controls for all voices
  - 30 Gemini voice samples included
  - Voice classifications showing gender, age, accent, and style
- **Voice Metadata**: Detailed voice information for better selection
  - Age group, accent, speaking style for all voices
  - Searchable and filterable voice catalog

### Changed
- **Modern UI**: Upgraded to CustomTkinter with dark mode support
- **Improved Demo Generation**: Switched from Montreal Forced Aligner to WhisperX for better accuracy
- **Better Voice Display**: More informative voice descriptions with metadata tags

### Fixed
- **Security**: Prevented sensitive API key information from appearing in logs
- **Windows**: Dark mode detection and better subprocess handling
- **macOS**: Improved menu bar integration
- **Voice Loading**: Fixed race conditions and improved error handling

## [1.4.8] - 2024-08-14

### Changed
- **Build System**: Finalized the build configuration by adding the auto-generated `_version.py` file to `.gitignore`. This prevents the version file, which changes with each commit, from being tracked in version control.
- **Documentation**: Added a warning in the README files (English and French) to emphasize that speaker names in the script must exactly match those in the voice settings.
- **macOS**: Fixing about dialog on macOS to ensure it displays correctly.

### Fixed
- **macOS**: Fixed a startup crash on systems with an older version of the Tcl/Tk library (common with pyenv) by providing a fallback for native menu roles.

## [1.4.7] - 2024-08-13

### Added
- **Command-Line Interface (CLI) Overhaul**:
  - The application can now be fully controlled from the command line.
  - Added the ability to pass a script file as a required argument.
  - Added an optional `-o` / `--output` flag to specify the output file or directory.
  - By default, the output is now saved in the same directory as the input script.
  - The CLI now intelligently handles directory paths, creating the output file with the correct name inside.
- **GUI Enhancements**:
  - Added a splash screen to improve user experience on startup.
  - Added a "Buy Me a Coffee" support link in the "About" window.
  - Added a clickable link to the Gemini API page in the welcome dialog to simplify key retrieval.
  - Added a clickable link to Flaticon in the "About" window for proper attribution.

### Changed
- **Dependency Management**:
  - Centralized all project dependencies in `pyproject.toml` and removed the redundant `requirements.txt` file.
- **Developer Workflow**:
  - Simplified the development setup to a single command: `pip install -e .[dev]`.
  - Completely rewrote `DEVELOPERS.md` and `DEVELOPERS-fr.md` to reflect the new, simpler process for contribution and release.
  - Improved the `release.yml` GitHub Actions workflow for better clarity and reliability.
- **Documentation**:
  - Improved `README.md` in English and `README-fr.md` in French.

### Fixed
- **GUI and UX**:
  - Removed the visual focus outline on buttons in dialog windows for a cleaner look.
- **CLI**:
  - Fixed a crash that occurred in CLI mode when the output file was in the root directory.
- **Cross-Platform**:
  - Improved the reliability of the "Open file location" feature on Windows, especially for paths with spaces.

## [1.4.4] - 2024-08-10

- Fixed a bug that displayed a development version (e.g., `.dev0+g...`) even after creating a Git tag, by adding a `.gitignore` file to ignore build artifacts.

## [1.4.3] - 2024-08-09

### Added
- Implemented an automatic versioning system based on Git tags using `setuptools-scm`.
- The application version is now displayed in the window title and the "About" dialog.

## [1.4.0] - 2024-08-09

### Added
- Added integrated audio playback via `ffplay` directly from the interface.
- Added an "Open file location" button to reveal the generated file in the system's file manager.
- Added a visual progress bar during audio generation.
- Added an "About" window and a link to the documentation in the menu.
### Changed
- Improved audio generation robustness with a fallback to a secondary model in case the primary one fails.

## [1.3.0] - 2024-08-09

### Added
- Implemented a secure API key management system using the native system keychain (`keyring`).
- The API key is requested only once and stored securely.
### Changed
- The `.env` file at the project root is now reserved for local development only.

## [1.2.0] - 2024-08-09

### Added
- Added a "Voice Settings" window allowing users to define and save their own speaker/voice pairs.
- Settings are saved to a `settings.json` file in the application's data directory.
- Added a button to restore default settings.

## [1.0.0] - 2024-08-09

### Added
- Initial version of Podcast Generator.
- Simple graphical interface built with Tkinter.
- Multi-speaker podcast generation via the Google Gemini API.
- Audio file export in MP3 and WAV formats.
- Display of generation logs in the interface.
- Ability to load a script from a text file.
