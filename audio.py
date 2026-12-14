"""Звук: джерела, детектор мовлення (Silero VAD), нарізка на фрази, проміжне розпізнавання."""

import queue
import threading
import time

import numpy as np
import sounddevice as sd

from config import MODELS_DIR

SR = 16000
BLOCK = 512  # 32 мс, розмір вікна Silero VAD для 16 кГц


class SileroVAD:
    """Silero VAD v6 через onnxruntime (без torch). Повертає ймовірність мовлення для блоку 512."""

    def __init__(self):
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        self.sess = ort.InferenceSession(str(MODELS_DIR / "silero_vad.onnx"), sess_options=opts,
                                         providers=["CPUExecutionProvider"])
        self.sr = np.array(SR, dtype=np.int64)
        self.reset()

    def reset(self):
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.ctx = np.zeros(64, dtype=np.float32)

    def __call__(self, block: np.ndarray) -> float:
        x = np.concatenate([self.ctx, block]).astype(np.float32)[None, :]
        out, self.state = self.sess.run(None, {"input": x, "state": self.state, "sr": self.sr})
        self.ctx = x[0, -64:]
        return float(out[0, 0])


class EnergyVAD:
    """Запасний варіант: поріг гучності з адаптивним рівнем шуму (як у першій версії)."""

    def __init__(self):
        self.noise = 0.005

    def reset(self):
        pass

    def __call__(self, block: np.ndarray) -> float:
        rms = float(np.sqrt(np.mean(block * block)))
        thr = max(self.noise * 3.0, 0.008)
        if rms <= thr:
            self.noise = 0.98 * self.noise + 0.02 * rms
            return 0.0
        return 1.0


def make_vad():
    try:
        return SileroVAD(), "Silero"
    except Exception:  # noqa: BLE001
        return EnergyVAD(), "гучність"


class Segmenter:
    """Блоки звуку одного джерела -> події з текстом:
    partial (людина ще говорить), pause (коротка пауза, можливо кінець питання), final (фраза закінчилась).
    Детектор мовлення і розпізнавання працюють у різних потоках: детектор не чекає на whisper,
    тож кінець фрази видно вчасно, а розпізнавання бере лише найсвіжіший стан."""

    def __init__(self, label, asr, on_event, on_level, on_status):
        self.label, self.asr = label, asr
        self.on_event, self.on_level, self.on_status = on_event, on_level, on_status
        self.q: queue.Queue = queue.Queue()
        self.running = False
        self.vad, self.vad_name = make_vad()
        self.start_thr, self.end_thr = 0.5, 0.35
        self.end_sec = 0.45
        self.partials = True
        self.partial_every = 1.0
        self.pause_partial_sec = 0.25
        self.jobs: list[tuple[str, np.ndarray]] = []
        self.jobs_cv = threading.Condition()
        self.busy = False

    def start(self):
        if self.running:
            return
        self.running = True
        self.run_id = getattr(self, "run_id", 0) + 1  # старі потоки (швидке стоп-старт) побачать інший id і вийдуть
        threading.Thread(target=self._vad_loop, args=(self.run_id,), daemon=True).start()
        threading.Thread(target=self._asr_loop, args=(self.run_id,), daemon=True).start()

    def stop(self):
        self.running = False
        with self.jobs_cv:
            self.jobs.clear()
            self.jobs_cv.notify_all()

    def push(self, block: np.ndarray):
        self.q.put(block)

    def _post(self, kind: str, audio: np.ndarray):
        with self.jobs_cv:
            # проміжні завдання застарівають, щойно з'являється новіше: лишаємо тільки кінцеві
            self.jobs = [j for j in self.jobs if j[0] == "final"]
            self.jobs.append((kind, audio))
            self.jobs_cv.notify()

    def _idle(self) -> bool:
        with self.jobs_cv:
            return not self.busy and not self.jobs

    def _asr_loop(self, rid: int = 0):
        while self.running and rid == self.run_id:
            with self.jobs_cv:
                while self.running and rid == self.run_id and not self.jobs:
                    self.jobs_cv.wait(0.5)
                if not self.running or rid != self.run_id:
                    return
                kind, audio = self.jobs.pop(0)
                self.busy = True
            try:
                t0 = time.time()
                text = self.asr.transcribe(audio)
                if kind == "final":
                    self.on_status(f"слухаю (розпізнавання {time.time() - t0:.1f} с, VAD: {self.vad_name})")
                if text:
                    self.on_event(self.label, kind, text)
            finally:
                with self.jobs_cv:
                    self.busy = False

    def _vad_loop(self, rid: int = 0):
        bps = SR / BLOCK
        pre: list[np.ndarray] = []
        speech: list[np.ndarray] = []
        in_speech, silent, loud_run, last_partial, pause_done = False, 0, 0, 0.0, False
        buf = np.zeros(0, dtype=np.float32)
        while self.running and rid == self.run_id:
            try:
                chunk = self.q.get(timeout=0.2)
            except queue.Empty:
                continue
            buf = np.concatenate([buf, chunk])
            while len(buf) >= BLOCK:
                b, buf = buf[:BLOCK], buf[BLOCK:]
                p = self.vad(b)
                self.on_level(self.label, p)
                if not in_speech:
                    pre = (pre + [b])[-10:]
                    loud_run = loud_run + 1 if p > self.start_thr else 0
                    if loud_run >= 2:  # 64 мс мовлення поспіль, щоб не стріляти на клацання
                        in_speech, speech, silent, last_partial, pause_done = True, pre[:], 0, 0.0, False
                    continue
                speech.append(b)
                if p < self.end_thr:
                    silent += 1
                else:
                    silent, pause_done = 0, False
                dur = len(speech) / bps
                if silent > bps * self.end_sec or dur > 25:
                    audio = np.concatenate(speech)
                    in_speech, speech, loud_run = False, [], 0
                    self.vad.reset()
                    if len(audio) >= SR * 0.4:
                        self._post("final", audio)
                elif self.partials and dur >= 1.0:
                    if silent >= bps * self.pause_partial_sec and not pause_done:
                        pause_done = True  # коротка пауза: можливо, питання вже закінчилось
                        self._post("pause", np.concatenate(speech))
                    elif dur >= 1.5 and dur - last_partial >= self.partial_every and self._idle():
                        last_partial = dur
                        self._post("partial", np.concatenate(speech))


class MicSource:
    label = "mic"

    def __init__(self, segmenter: Segmenter):
        self.seg = segmenter
        self.stream = None

    def start(self, device):
        self.seg.start()
        self.stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=BLOCK,
                                     device=device, callback=lambda d, *_: self.seg.push(d[:, 0].copy()))
        self.stream.start()

    def stop(self):
        self.seg.stop()
        if self.stream:
            self.stream.stop()
            self.stream.close()
            self.stream = None


def input_devices() -> list[tuple[str, int]]:
    return [(d["name"], i) for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]
