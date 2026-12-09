"""Розпізнавання мови: mlx-whisper зі словником термінів."""

import re
import threading

import numpy as np

WHISPER_MODELS = {
    "turbo": ("whisper turbo (точно)", "mlx-community/whisper-large-v3-turbo"),
    "small": ("whisper small (швидко)", "mlx-community/whisper-small-mlx"),
}
LANGUAGES = {"uk": "Українська", "en": "English", "ru": "Русский", None: "Авто"}

_JUNK = {"дякую за перегляд", "продовження слідує", "субтитри", "субтитри зроблені", "thank you",
         "thanks for watching", "спасибо за просмотр", "редактор субтитрів"}


class Whisper:
    """Заміри (10 фраз, uk+en з термінами): автомова 16% помилок, 2/14 термінів;
    мова + словник 5.9% помилок, 11/14 термінів, ~0.25 с на фразу."""

    def __init__(self):
        self.key = "turbo"
        self.language: str | None = "uk"
        self.terms: list[str] = []
        self.use_vocab = True
        self.lock = threading.Lock()  # mlx з кількох потоків одночасно не кличемо

    @property
    def repo(self):
        return WHISPER_MODELS[self.key][1]

    def prompt(self) -> str | None:
        if not (self.use_vocab and self.terms):
            return None
        return ", ".join(self.terms) + "."

    def transcribe(self, audio: np.ndarray) -> str:
        import mlx_whisper
        prompt = self.prompt()
        with self.lock:
            r = mlx_whisper.transcribe(audio, path_or_hf_repo=self.repo, language=self.language,
                                       condition_on_previous_text=False, initial_prompt=prompt,
                                       no_speech_threshold=0.5)
        text = r.get("text", "").strip()
        if len(text) < 2 or text.lower().strip(" .!?") in _JUNK:
            return ""
        if prompt and self._is_prompt_echo(text):
            return ""  # на тиші whisper інколи просто повторює підказку
        return text

    def _is_prompt_echo(self, text: str) -> bool:
        words = re.findall(r"[\w+#.-]+", text)
        if len(words) < 3:
            return False
        terms = {t.lower() for t in self.terms}
        return sum(w.lower().strip(".") in terms for w in words) / len(words) >= 0.7

    def warmup(self):
        self.transcribe(np.zeros(16000, dtype=np.float32))
