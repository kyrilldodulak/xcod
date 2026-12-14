"""Розпізнавання мови: mlx-whisper зі словником термінів."""

import re
import threading

import numpy as np

WHISPER_MODELS = {
    "turbo": ("whisper turbo (точно)", "mlx-community/whisper-large-v3-turbo"),
    "small": ("whisper small (швидко)", "mlx-community/whisper-small-mlx"),
}
LANGUAGES = {"uk": "Українська", "en": "English", "ru": "Русский", None: "Авто"}

# типові галюцинації whisper на тиші й шумі (фрази з субтитрів YouTube), вирізаються будь-де в тексті
_JUNK_RE = re.compile(r"(дякую за (перегляд|увагу)|спасибо за (просмотр|внимание)|thanks? (you )?for watching"
                      r"|продовження (слідує|буде)|продолжение следует|субтитр[\w ]*?(зроблен|створен|сделал|автор)\w*[^.!?]*"
                      r"|редактор субтитрів[^.!?]*|подписывайтесь[^.!?]*|підписуйтесь[^.!?]*|amara\.org[^.!?]*)[.!?]*",
                      re.I)
_SPECIAL = re.compile(r"<\|[^|>]*\|>")  # службові токени: <|zh|>, <|en|>
# дозволені символи: кирилиця, латиниця, цифри, пробіли й звичайна пунктуація; решта (ієрогліфи...) це збій
_FOREIGN = re.compile(r"[^\w\s.,!?;:'\"()«»%+#/=*<>&@№$€-]|[^\W\d_A-Za-zА-Яа-яІіЇїЄєҐґЁёЫыЭэЪъ]")
# той самий шматок (1-4 слова) тричі й більше поспіль: "ріні, ріні, ріні"
_REPEAT = re.compile(r"\b(\w+(?:[\s,]+\w+){0,3}?)(?:[\s,.!?-]+\1\b){2,}", re.I)


def clean_segment(seg: dict) -> str:
    """Текст одного сегмента whisper або "", якщо це галюцинація."""
    text = seg.get("text", "")
    lp, nsp, cr = seg.get("avg_logprob", 0.0), seg.get("no_speech_prob", 0.0), seg.get("compression_ratio", 1.0)
    if cr > 2.4 or lp < -1.0 or (nsp > 0.6 and lp < -0.5):
        return ""  # зациклення, невпевнено або, найімовірніше, тиша
    if _SPECIAL.search(text):
        return ""  # whisper перескочив на іншу мову: весь сегмент ненадійний
    letters = re.findall(r"[^\W\d_]", text)
    foreign = _FOREIGN.findall(text)
    if letters and len(foreign) / len(letters) > 0.05:
        return ""
    text = _FOREIGN.sub("", text)
    text = _JUNK_RE.sub("", re.sub(r"\S*amara\.org\S*", "", text, flags=re.I))
    n_before = len(text.split())
    text = _REPEAT.sub(r"\1", text)
    if n_before >= 4 and len(text.split()) <= n_before / 2:
        return ""  # більша частина це повтор: петля, а не мова
    return re.sub(r"\s+", " ", text).strip(" ,")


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
                                       no_speech_threshold=0.5, temperature=0.0)  # без «гарячих» повторів: вони й дають сміття
        segs = r.get("segments") or [{"text": r.get("text", "")}]
        text = " ".join(t for t in (clean_segment(sg) for sg in segs) if t).strip()
        if len(re.findall(r"\w", text)) < 2:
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
