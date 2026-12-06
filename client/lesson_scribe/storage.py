"""Daily, numbered classroom sessions in the user's configured save folder."""
import datetime as dt
from contextlib import contextmanager
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .engine import ROOT, RECOGNITION_MODELS
from . import runtime_paths
from .classroom import MODE_PRESETS

SHANGHAI = dt.timezone(dt.timedelta(hours=8), name="Asia/Shanghai")
SETTINGS = runtime_paths.runtime_root() / "settings.json"
CLASS_AUDIO_RETENTION_OPTIONS = {
    "keep": None,
    "1h": 3600,
    "24h": 86400,
    "7d": 604800,
}
_CLASS_AUDIO_RETENTION_KEY = "class_audio_retention"


def get_save_root():
    if SETTINGS.exists():
        settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig"))
        configured = settings.get("save_directory")
        if isinstance(configured, str) and configured and "\x00" not in configured:
            return Path(configured)
    if runtime_paths.is_frozen() or runtime_paths.runtime_root() != runtime_paths.resource_root():
        return runtime_paths.default_session_root()
    return ROOT / "sessions"


@contextmanager
def settings_transaction():
    """Hold through the entire read, modification and atomic write, across instances."""
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    with SETTINGS.with_suffix(".lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def initialize_release_settings():
    """Return the retained original's path if damaged settings needed recovery."""
    if not runtime_paths.is_frozen() and not SETTINGS.exists():
        return None
    with settings_transaction():
        backup = None
        try:
            original = SETTINGS.read_bytes()
        except FileNotFoundError:
            pass
        else:
            try:
                if isinstance(json.loads(original.decode("utf-8-sig")), dict):
                    return None
            except (ValueError, RecursionError):
                pass
            # Keep the bytes before atomic replacement. Never recover from an I/O
            # error as if it were invalid JSON, or restore an old user's settings.
            with NamedTemporaryFile(prefix="settings-damaged-", suffix=".bak",
                                    dir=SETTINGS.parent, delete=False) as stream:
                stream.write(original)
                backup = Path(stream.name)
        _write_settings(_initial_settings(recovered=backup is not None))
        return backup


def _initial_settings(*, recovered):
    clean = {
        "course_profiles": {},
        "course_vocabulary": {"keywords": [], "topic": ""},
        "delete_audio_after_transcription": not recovered,
        "class_audio_retention": "unset",
        "classroom_mode": "standard",
        "recognition_model": "",
        "onboarding_seen": False,
        "ai_companion": {"mode": "off", "style": "balanced"},
    }
    # A fresh competition package may preselect its free companion. Selection is
    # not consent: each lesson/import still requires explicit opt-in before sending.
    # Recovery must remain off even when a competition template is present.
    if not recovered and runtime_paths.is_frozen():
        try:
            template = json.loads((runtime_paths.resource_root() / "release-template" / "settings.json").read_text(encoding="utf-8"))
            mode = template.get("ai_companion", {}).get("mode")
            if mode == "contest":
                clean["ai_companion"]["mode"] = "contest"
        except (OSError, ValueError, AttributeError, TypeError):
            pass
    if recovered:
        clean["pause_audio_expiry_after_recovery"] = True
    # Some managed Windows PCs redirect/protect Documents. Prefer the
    # per-user data directory if the default cannot hold recordings.
    preferred = runtime_paths.default_session_root()
    try:
        preferred.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=preferred):
            pass
    except OSError:
        fallback = runtime_paths.runtime_root() / "sessions"
        fallback.mkdir(parents=True, exist_ok=True)
        clean["save_directory"] = str(fallback)
    return clean


def delete_audio_after_transcription():
    if SETTINGS.exists():
        settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig"))
        return settings.get("delete_audio_after_transcription", True) is True
    return True


def _class_audio_retention_settings():
    """Return a valid settings object, or None if unavailable or unreadable."""
    try:
        settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig"))
        return settings if isinstance(settings, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def get_class_audio_retention_choice():
    """An explicitly saved choice, or None for unconfigured/legacy settings."""
    settings = _class_audio_retention_settings()
    selected = settings.get(_CLASS_AUDIO_RETENTION_KEY) if settings is not None else None
    return selected if isinstance(selected, str) and selected in CLASS_AUDIO_RETENTION_OPTIONS else None


def get_class_audio_retention():
    """Legacy installations retain 1h; fresh or invalid settings never delete."""
    settings = _class_audio_retention_settings()
    if settings is None:
        return "keep"
    if _CLASS_AUDIO_RETENTION_KEY not in settings:
        return "1h"
    selected = settings[_CLASS_AUDIO_RETENTION_KEY]
    return selected if isinstance(selected, str) and selected in CLASS_AUDIO_RETENTION_OPTIONS else "keep"


@settings_transaction()
def set_class_audio_retention(selected, *, save_root=None):
    if not isinstance(selected, str) or selected not in CLASS_AUDIO_RETENTION_OPTIONS:
        raise ValueError("无效的课堂录音保存期限")
    settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig")) if SETTINGS.exists() else {}
    if not isinstance(settings, dict):
        raise ValueError("设置文件无效，无法安全保存录音保存期限")
    settings[_CLASS_AUDIO_RETENTION_KEY] = selected
    if selected != "keep":
        settings.pop("pause_audio_expiry_after_recovery", None)
    if save_root is not None:
        chosen = Path(save_root)
        if not chosen.is_absolute() or not chosen.is_dir():
            raise ValueError("请选择已存在的课堂记录文件夹。")
        chosen = chosen.resolve()
        install = runtime_paths.installation_root()
        if runtime_paths.is_frozen() and (chosen == install or install in chosen.parents):
            raise ValueError("请不要把课堂记录保存在软件安装目录。")
        # Test actual create/write access before persisting the preference.
        with NamedTemporaryFile(dir=chosen):
            pass
        previous = get_save_root().resolve()
        if chosen != previous:
            old_roots = settings.get("previous_save_directories", [])
            if not isinstance(old_roots, list):
                old_roots = []
            old_roots = [entry for entry in old_roots
                         if isinstance(entry, str) and Path(entry).is_absolute() and Path(entry) != chosen]
            settings["previous_save_directories"] = list(dict.fromkeys(old_roots + [str(previous)]))
            settings["save_directory"] = str(chosen)
    _write_settings(settings)


def get_save_roots(current=None):
    """Prior recording folders retain their original per-class cleanup rules."""
    current = get_save_root() if current is None else Path(current)
    roots = [current]
    try:
        settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig"))
        if settings.get("pause_audio_expiry_after_recovery") is True:
            return ()
        previous = settings.get("previous_save_directories", [])
        if isinstance(previous, list):
            for entry in previous:
                if isinstance(entry, str):
                    path = Path(entry)
                    if path.is_absolute() and path not in roots:
                        roots.append(path)
    except FileNotFoundError:
        # Installed builds initialize settings before any sweep. A missing
        # file during a later sweep can no longer establish consent.
        if runtime_paths.is_frozen():
            return ()
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return ()
    return tuple(roots)


def get_course_vocabulary():
    if not SETTINGS.exists():
        return "", ()
    settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig"))
    course = settings.get("course_vocabulary")
    if not isinstance(course, dict):
        return "", ()
    topic, keywords = course.get("topic"), course.get("keywords")
    return (topic if isinstance(topic, str) else "",
            tuple(word for word in keywords if isinstance(word, str)) if isinstance(keywords, list) else ())


@settings_transaction()
def set_course_vocabulary(topic, keywords):
    settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig")) if SETTINGS.exists() else {}
    settings["course_vocabulary"] = {"topic": topic, "keywords": list(keywords)}
    _write_settings(settings)


def _write_settings(settings):
    """Publish while the caller holds settings_transaction()."""
    if not SETTINGS.exists():
        # A fresh source install may not yet have copied the release template.
        # Saving an unrelated preference must not silently opt it into the
        # legacy one-hour retention rule.
        settings.setdefault(_CLASS_AUDIO_RETENTION_KEY, "unset")
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=SETTINGS.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(settings, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temporary.replace(SETTINGS)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def local_now():
    return dt.datetime.now().astimezone() if runtime_paths.is_frozen() else dt.datetime.now(SHANGHAI)


def local_time(value):
    return value.astimezone() if runtime_paths.is_frozen() else value.astimezone(SHANGHAI)


def new_session_directory(base=None, now=None):
    today = now or local_now()
    day = (Path(base) if base is not None else get_save_root()) / today.strftime("%Y-%m-%d")
    day.mkdir(parents=True, exist_ok=True)
    numbers = [int(item.name) for item in day.iterdir() if item.is_dir() and item.name.isdecimal()]
    number = max(numbers, default=0) + 1
    while True:
        directory = day / "{:03d}".format(number)
        try:
            directory.mkdir()
            return directory
        except FileExistsError:
            number += 1
def get_selected_model():
    settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig")) if SETTINGS.exists() else {}
    model = settings.get("recognition_model", "")
    return model if model in RECOGNITION_MODELS else ""


@settings_transaction()
def set_selected_model(model):
    if model not in RECOGNITION_MODELS:
        raise ValueError("Unknown recognition model")
    settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig")) if SETTINGS.exists() else {}
    settings["recognition_model"] = model
    settings.pop("default_model", None)
    _write_settings(settings)


def get_onboarding_seen():
    """Only a clean first launch should show the optional welcome wizard."""
    try:
        settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig")) if SETTINGS.exists() else {}
        if not isinstance(settings, dict):
            return False
        seen = settings.get("onboarding_seen")
        if type(seen) is bool:
            return seen
        # Older installations with an explicit model choice are already in use.
        return settings.get("recognition_model") in RECOGNITION_MODELS
    except (OSError, ValueError, TypeError):
        return False


@settings_transaction()
def mark_onboarding_seen():
    settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig")) if SETTINGS.exists() else {}
    if not isinstance(settings, dict):
        settings = {}
    if settings.get("onboarding_seen") is True:
        return
    settings["onboarding_seen"] = True
    _write_settings(settings)


def get_recording_preferences():
    """Remember a user's input choices, but always fall back to system defaults."""
    try:
        settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig")) if SETTINGS.exists() else {}
        raw = settings.get("recording_preferences", {})
        if not isinstance(raw, dict):
            raw = {}
        source = raw.get("source")
        if source not in ("microphone", "loopback"):
            source = "microphone"
        names = raw.get("devices", {})
        devices = {key: value for key, value in names.items()
                   if key in ("microphone", "loopback") and isinstance(value, str)} if isinstance(names, dict) else {}
        return source, devices
    except (OSError, ValueError, TypeError, AttributeError):
        return "microphone", {}


@settings_transaction()
def set_recording_preferences(source, *, device=None):
    if source not in ("microphone", "loopback"):
        raise ValueError("Unknown audio source")
    settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig")) if SETTINGS.exists() else {}
    if not isinstance(settings, dict):
        settings = {}
    _, devices = get_recording_preferences()
    if isinstance(device, str):
        if device:
            devices[source] = device
        else:
            devices.pop(source, None)
    value = {"source": source, "devices": devices}
    if settings.get("recording_preferences") == value:
        return
    settings["recording_preferences"] = value
    _write_settings(settings)


def get_classroom_mode():
    settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig")) if SETTINGS.exists() else {}
    mode = settings.get("classroom_mode", "standard")
    return mode if isinstance(mode, str) and mode in MODE_PRESETS else "standard"


@settings_transaction()
def set_classroom_mode(mode):
    if not isinstance(mode, str) or mode not in MODE_PRESETS:
        raise ValueError("Unknown classroom mode")
    settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig")) if SETTINGS.exists() else {}
    settings["classroom_mode"] = mode
    _write_settings(settings)


def get_course_profiles():
    settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig")) if SETTINGS.exists() else {}
    raw = settings.get("course_profiles", {})
    profiles = {}
    if isinstance(raw, dict):
        for topic, entries in raw.items():
            if isinstance(topic, str) and isinstance(entries, dict):
                glossary = entries.get("glossary", [])
                if isinstance(glossary, list):
                    profiles[topic] = tuple((entry["term"], entry.get("translation", "")) for entry in glossary
                        if isinstance(entry, dict) and isinstance(entry.get("term"), str)
                        and isinstance(entry.get("translation", ""), str))
    current, legacy = get_course_vocabulary()
    if current not in profiles and (current or legacy):
        profiles[current] = tuple((term, "") for term in legacy)
    return current, profiles


@settings_transaction()
def set_course_profile(topic, glossary):
    settings = json.loads(SETTINGS.read_text(encoding="utf-8-sig")) if SETTINGS.exists() else {}
    _, profiles = get_course_profiles()
    profiles[topic] = tuple(glossary)
    settings["course_profiles"] = {name: {"glossary": [
        {"term": term, "translation": translation} for term, translation in terms]}
        for name, terms in profiles.items()}
    # Maintain the old recognition settings contract for existing code and previous sessions.
    settings["course_vocabulary"] = {"topic": topic, "keywords": [term for term, _ in glossary]}
    _write_settings(settings)
