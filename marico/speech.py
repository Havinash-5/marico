"""On-device transcription of microphone clips from the browser."""
from functools import lru_cache
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from threading import Lock

from .language import CALL_LANGUAGE

MODEL_FILES = ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt")
AUDIO_TYPES = {"audio/webm", "audio/ogg", "audio/mp4", "audio/wav", "audio/x-wav"}
MAX_AUDIO_BYTES = 3 * 1024 * 1024
SETUP_MESSAGE = "Local voice is not set up. Run the voice setup commands in the README and restart the server."


class OfflineSpeech:
    def __init__(self, model_directory, model_name="base", backup=None):
        self.path = Path(model_directory)
        self.model_name = model_name
        self.backup = Path(backup) if backup else None
        self._model = None
        self._load_lock = Lock()

    def _complete(self, directory):
        return directory is not None and all((directory / name).is_file() for name in MODEL_FILES)

    @property
    def available(self):
        return find_spec("faster_whisper") is not None and (self._complete(self.path) or self._complete(self.backup))

    def prepare(self):
        """Download weights once and verify that this Python environment can load them."""
        if not self._complete(self.path):
            from faster_whisper.utils import download_model

            self.path.mkdir(parents=True, exist_ok=True)
            download_model(self.model_name, output_dir=str(self.path))
        return self._load()

    def _load(self):
        with self._load_lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                directory = self.path if self._complete(self.path) else self.backup
                if not self._complete(directory):
                    raise ValueError(SETUP_MESSAGE)
                self._model = WhisperModel(str(directory), device="cpu", compute_type="int8", cpu_threads=4)
            return self._model

    def transcribe(self, audio, *, hotwords=None):
        from av.error import FFmpegError

        model = self._load()
        try:
            segments, info = model.transcribe(
                BytesIO(audio), language=CALL_LANGUAGE, beam_size=5, temperature=0,
                vad_filter=True, vad_parameters={"min_speech_duration_ms": 100, "min_silence_duration_ms": 400},
                condition_on_previous_text=False, hotwords=hotwords,
            )
            if info.duration > 30:
                raise ValueError("Please keep each voice reply under 30 seconds.")
            if not info.duration_after_vad:
                return {"text": "", "silence": True}
            segments = list(segments)
        except (FFmpegError, IndexError) as exc:
            raise ValueError("The audio could not be read. Please record your reply again.") from exc

        text = " ".join(part.text.strip() for part in segments).strip()
        unclear = not text or len(text) > 2000 or any(part.avg_logprob < -1.0 for part in segments)
        confidence = min((part.avg_logprob for part in segments), default=float("-inf"))
        return {"text": text[:2000], "unclear": unclear, "logprob": confidence}


class LocalSpeaker:
    """Produce local WAV playback when eSpeak NG is installed."""

    def __init__(self):
        from ctypes.util import find_library

        self.library = find_library("espeak-ng")

    @property
    def available(self):
        return bool(self.library)

    def speak(self, text):
        if not self.library:
            return None
        with _espeak_lock:
            speaker = _espeak(self.library)
        return speaker.speak(text)


_espeak_lock = Lock()


@lru_cache(maxsize=1)
def _espeak(library):
    return ESpeakVoice(library)


class ESpeakVoice:
    def __init__(self, library):
        import ctypes as c

        self._c = c
        self._lock = Lock()
        self._samples = bytearray()
        self._lib = c.CDLL(library)
        self._lib.espeak_Initialize.argtypes = [c.c_int, c.c_int, c.c_char_p, c.c_int]
        self._lib.espeak_SetVoiceByName.argtypes = [c.c_char_p]
        self._lib.espeak_Synth.argtypes = [
            c.c_char_p, c.c_size_t, c.c_uint, c.c_int, c.c_uint, c.c_uint, c.c_void_p, c.c_void_p
        ]
        callback = c.CFUNCTYPE(c.c_int, c.POINTER(c.c_short), c.c_int, c.c_void_p)
        self._callback = callback(self._collect)
        self._lib.espeak_SetSynthCallback.argtypes = [callback]
        # AUDIO_OUTPUT_SYNCHRONOUS sends PCM to the callback without opening the system speaker.
        self._rate = self._lib.espeak_Initialize(2, 0, None, 0)
        if self._rate <= 0:
            raise RuntimeError("Could not initialise the local voice.")
        self._lib.espeak_SetSynthCallback(self._callback)
        if self._lib.espeak_SetVoiceByName(b"en-us") != 0:
            raise RuntimeError("Could not initialise the English voice.")

    def _collect(self, samples, count, _events):
        if samples and count:
            self._samples.extend(self._c.string_at(samples, count * 2))
        return 0

    def speak(self, text):
        import wave

        with self._lock:
            self._samples.clear()
            encoded = text.encode("utf-8")
            if self._lib.espeak_Synth(encoded, len(encoded) + 1, 0, 1, 0, 1, None, None) != 0:
                return None
            self._lib.espeak_Synchronize()
            if not self._samples:
                return None
            buffer = BytesIO()
            with wave.open(buffer, "wb") as wav:
                wav.setparams((1, 2, self._rate, 0, "NONE", "not compressed"))
                wav.writeframes(self._samples)
            return buffer.getvalue()
