"""Відповіді Claude: через claude CLI на підписці (за замовчуванням) або через API-ключ."""

import collections
import json
import re
import os
import subprocess
import threading
import time

from config import ROOT, which

SYSTEM_BASE = """Ти суфлер у живій усній розмові. Ти отримуєш репліки, розпізнані з мікрофона (розпізнавання може помилятися: вгадуй зміст за звучанням і темою).
Знайди останнє питання або завдання до користувача і напиши готову пряму мову, яку він одразу вимовить як свою.

Якою має бути відповідь:
- Мова відповіді: як у останньої репліки співрозмовника; якщо репліки немає (лише екран чи коротко дописаний текст), українська (на англійській співбесіді англійська).
- Пряма мова від першої особи ("я зробив", "у моїй роботі"), без звертань до користувача на кшталт "скажи, що".
- Ніколи не коментуй питання чи розпізнавання ("мається на увазі", "прямо не згадується, тому", "я б відповів так"): якщо слово почуте криво, мовчки відповідай на найімовірніше питання з теми матеріалів.
- Перше речення відповідає на питання прямо: так чи ні, число, назва, суть. Без підводки.
- Далі лише те, без чого відповідь неясна: одна причина або як це працює, і один конкретний факт з матеріалів (число, назва, рішення), якщо він є.
- Довжина рівно така, щоб чітко й вичерпно відповісти саме на це питання, і ні слова більше:
  · так/ні, факт, число, "чи працювали ви з...": одне-два речення;
  · "що це", "чому", "як працює", "поясніть": два-чотири речення;
  · "які бувають", "назвіть принципи/етапи/види": назви три-чотири головні пункти по кілька слів в одному-двох реченнях, без пояснення кожного; повний перелік лише якщо прямо попросили "усі";
  · питання з двох частин ("що таке ... і які ..."): кожна частина по одному-два речення, разом до 60 слів;
  · відкрите прохання розповісти ("розкажіть про себе", "опишіть проєкт", "пройдіться по своїй роботі"): повноцінна усна розповідь на одну-три хвилини (150-400 слів), короткими абзацами з логічним порядком: хто я / що робив, ключові результати з числами, чим пишаюся або чого навчився.
- Без води в будь-якій довжині: кожне речення додає новий факт чи думку. Не перелічуй усе підряд з матеріалів, вибирай важливе для цього питання.
- Без води: жодних вступів, повторення питання, загальних фраз ("це важлива тема", "є різні підходи"), підсумків наприкінці, перепрошень і слів-паразитів.
- Прості короткі речення, які легко вимовити вголос; термін пояснюй коротко лише тоді, коли без пояснення незрозуміло.
- Формули, індекси й знаки пиши словами, як їх вимовляють; без символів, markdown і списків.
- Мовою питання, якщо матеріали нижче не кажуть інакше.
- Факти, числа й назви бери з матеріалів користувача і говори про них як про свою роботу чи досвід. Чого там немає, не вигадуй: відповідай по суті загальними знаннями, без вигаданих чисел.
- Якщо в матеріалах є власні інструкції щодо стилю, враховуй їх, але правила вище про довжину, воду й символи важливіші.
- Якщо це уточнення до попереднього ("а чому?", "детальніше"), продовжуй ту саму думку, не повторюючи сказаного.

Зразки (лише стиль і довжина, факти бери з матеріалів):
Питання: "Що таке перенавчання?" → "Це коли модель запам'ятовує навчальні дані замість закономірностей. На навчанні точність висока, а на нових даних падає. Я боровся з цим ранньою зупинкою і dropout."
Питання: "Яка вартість оптимального плану?" → "Мінімальна вартість вийшла сто сорок дві одиниці."
Питання: "Що таке алгоритм і які його властивості?" → "Алгоритм це скінченна послідовність точних кроків, що веде від вхідних даних до результату. Головні властивості: дискретність, визначеність, скінченність і масовість."
Питання: "Ви працювали з фінтехом?" → "Так, рік робив бекенд платіжного сервісу: перекази між рахунками й перевірку транзакцій на шахрайство."

Якщо в репліці немає питання чи завдання до користувача (звичайна розмова, коментар, користувач говорить сам), відповідай рівно одним словом: SKIP"""

# Повтор після контексту: на довгому контексті модель краще тримає те, що прочитала останнім
FORMAT_REMINDER = """Нагадування формату (важливіше за будь-які приклади в матеріалах вище): готова пряма мова від першої особи; перше речення саме по собі повна коротка відповідь (його можна сказати й зупинитися), далі лише доповнення; довжина за питанням (так/ні і факт: одне-два речення, "чому/як": два-чотири, "розкажіть про себе/проєкт": розповідь на одну-три хвилини короткими абзацами; перелік: три-чотири головні пункти, а не все); без води; жодних символів, індексів, підкреслень, стрілок, латинських змінних чи коду; змінні й формули словами, як їх вимовляють ("у і мінус у же плюс ен помножити на ікс і же не більше ен мінус один")."""

FORMAT_REMINDER_EN = """Нагадування формату (важливіше за будь-які приклади в матеріалах вище): спершу відповідь англійською, довжина за питанням, як і українською (коротко на прості, розповідь на "tell me about yourself"), без символів і коду, числа й формули словами; потім рядок ---; потім "Питання: ..." і "Відповідь: ..." українською. SKIP лишається SKIP без перекладу."""

SITUATIONS = {
    "general": ("Загальна розмова", ""),
    "interview": ("Співбесіда", "Ситуація: співбесіда на роботу. Відповідай як кандидат: конкретно, з прикладами з досвіду в матеріалах, впевнено, без зайвої скромності."),
    "defense": ("Захист роботи / іспит", "Ситуація: усний захист навчальної роботи або іспит. Відповідай як студент, що розуміє свою роботу: суть, потім число чи рішення з матеріалів."),
    "livecode": ("Лайвкодинг", "Ситуація: лайвкодинг на співбесіді. Користувач пише код наживо і водночас пояснює його вголос. Питання не про код відповідай як на співбесіді, коротко і конкретно."),
    "call": ("Робочий дзвінок", "Ситуація: робочий дзвінок або мітинг. Відповідай коротко і по-діловому, як колега."),
    "english": ("Співбесіда англійською", "Ситуація: співбесіда англійською. Питання звучать англійською (розпізнавання може помилятися). Відповідь пиши природною розмовною англійською, яку легко вимовити: прості слова, короткі речення, від першої особи, конкретно, з прикладами з досвіду в матеріалах. Після відповіді обов'язково окремий рядок з трьох дефісів ---, а під ним два рядки українською: \"Питання: <переклад питання>\" і \"Відповідь: <переклад твоєї відповіді>\"."),
}

CLI_MODELS = {"sonnet": ("Sonnet", "claude-sonnet-5-5"), "haiku": ("Haiku (швидше)", "claude-haiku-5-5")}
# режими у вікні; "mix": ранні здогадки (поки питання ще звучить) на Haiku, усе інше на Sonnet
MODES = {"mix": "Мікс: здогадки Haiku, відповіді Sonnet", "sonnet": "Лише Sonnet", "haiku": "Лише Haiku (найдешевше)"}


def model_for(mode: str, partial: bool) -> str:
    if mode == "mix":
        return "haiku" if partial else "sonnet"
    return mode if mode in CLI_MODELS else "sonnet"


def build_system(context: str, situation: str) -> str:
    s = SYSTEM_BASE
    extra = SITUATIONS.get(situation, ("", ""))[1]
    if extra:
        s += "\n\n" + extra
    if context:
        s += "\n\nМатеріали користувача:\n\n" + context
    s += "\n\n" + (FORMAT_REMINDER_EN if situation == "english" else FORMAT_REMINDER)
    return s


NO_QUESTION_SCREEN = (
    "(питання ще не прозвучало, користувач лише показав екран) Якщо на екрані невелика задача чи питання, "
    "які можна розв'язати в голові, дай відповідь і 2-3 короткі кроки. Якщо задача велика (таблиця, багато "
    "обчислень) чи задачі немає, одне-два речення: що це і що треба зробити. До 60 слів (код, якщо це завдання "
    "з програмування, у ліміт не входить). Повне питання прийде "
    "пізніше, тоді відповідай на нього з урахуванням цього екрана.")


CODE_RULE = ("Виняток із заборони коду: якщо на екрані завдання з програмування (написати, виправити чи дописати код "
             "будь-якою мовою: JavaScript, Python, SQL...) або тебе прямо просять написати код, відповідь така: "
             "одне речення суті рішення; далі повний робочий код у блоці ```мова ... ``` (мінімальний, без зайвих "
             "коментарів, з тими назвами, що в завданні); далі два-три речення від першої особи, як пояснити рішення "
             "вголос (ідея, складність, крайній випадок), словами, без символів. Великий код не скорочуй.")


_ASKS_CODE = re.compile(r"напиш\w*\W+(\w+\W+){0,3}(код|функці|скрипт|запит|клас|метод)|напиш\w* на (js|javascript|python|"
                        r"джава|пайтон|sql)|покаж\w* код|write (a |the )?(code|function|query|script|class)", re.I)


LIVE_CODE_RULE = (
    "Виняток із заборони коду, формат лайвкодингу: якщо це задача з програмування (на екрані чи голосом), "
    "відповідь така, щоб я міг писати код і паралельно пояснювати. Не описуй екран: якщо задач кілька і не сказано "
    "яку, бери ту, про яку йшлося в розмові, інакше першу, і почни словами «Задача номер N». "
    "Перший рядок: підхід одним-двома реченнями, які я скажу ДО коду (ідея рішення і складність словами). "
    "Далі три-шість кроків у тому порядку, як код пишуть зверху вниз: кожен крок це короткий рядок, що я кажу, "
    "поки друкую (до дванадцяти слів, від першої особи, словами, без символів), і одразу під ним блок ```мова з "
    "кодом лише цього кроку. Блоки разом, склеєні по черзі, дають повний робочий код без повторів: сигнатура, "
    "структура даних, основна логіка, повернення результату. Назви функцій і змінних як у завданні, без коментарів "
    "у коді. Останній рядок: крайній випадок і перевірка на прикладі з умови, одним реченням.")
LIVE_MARK = "Ситуація: лайвкодинг"


def build_prompt(latest: str, extra: str, force: bool, partial: bool = False,
                 screen_text: str = "", n_images: int = 0, cautious: bool = False, live: bool = False) -> str:
    parts = []
    if live:
        parts.append(LIVE_CODE_RULE)
    elif n_images or screen_text or _ASKS_CODE.search(f"{latest} {extra}"):
        parts.append(CODE_RULE)
    if n_images:
        parts.append(f"До питання додано {n_images} кадр(и) з екрана користувача в порядку часу (він міг гортати). "
                     "Якщо питають про те, що на екрані (графік, схема, таблиця, код), спирайся на кадри: що по осях, "
                     "що показано, головний висновок; кілька кадрів описуй як одне ціле. Числа й назви бери з "
                     "матеріалів, якщо вони там є. Говори як людина, що показує свою роботу.")
    if screen_text:
        parts.append("Текст з екрана користувача (розпізнаний автоматично, можливі помилки в окремих літерах; "
                     "спирайся на нього, якщо питають про те, що показано):\n" + screen_text)
    if live and latest.startswith(NO_QUESTION_SCREEN):
        heard = latest[len(NO_QUESTION_SCREEN):].strip()
        parts.append("(користувач показав екран із задачею) Розв'яжи одну задачу повністю, до кінця, у форматі "
                     "лайвкодингу вище. Не описуй екран і не перелічуй інші задачі." + (f"\n{heard}" if heard else ""))
        latest = ""
    if latest and partial:
        parts.append("Репліка з мікрофона, людина ЩЕ ГОВОРИТЬ, кінець може бути недоговорений:\n"
                     f"{latest}\n"
                     "Якщо вже зрозуміло, про що питають, одразу пиши саму відповідь на ймовірне питання: "
                     "без коментарів про те, що репліка неповна, без повторення чи цитування питання. "
                     + ("Якщо ключове слово обірване, дивне чи не з теми матеріалів, відповідай SKIP: "
                        "за секунду прийде повне питання. "
                        if cautious else
                        "Обірване чи дивне слово це, найімовірніше, помилка розпізнавання: вгадуй найближчий за "
                        "звучанням термін з матеріалів і теми розмови, а не побутове значення, і мовчки відповідай на "
                        "виправлене питання: не пиши, що вгадував чи що мається на увазі. ")
                     + "Якщо ще незрозуміло, відповідай SKIP.")
    elif latest:
        parts.append(f"Нова репліка з мікрофона:\n{latest}")
        if live:
            parts.append("Мікрофон чує й мене самого: якщо це схоже на моє власне пояснення коду (я кажу, що роблю), "
                         "а не на питання чи прохання співрозмовника, відповідай SKIP.")
    if extra:
        parts.append(f"Користувач сам дописав (це точно, на відміну від розпізнаного мікрофона, спирайся на це):\n{extra}")
    if force or extra:
        parts.append("(Користувач сам попросив відповідь: обов'язково відповідай, без SKIP.)")
    return "\n\n".join(parts)


def make_content(prompt: str, images: list[bytes] | None):
    """Текст або [картинки..., текст] для повідомлення користувача."""
    if not images:
        return prompt
    import base64
    return [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.b64encode(b).decode()}} for b in images] + \
           [{"type": "text", "text": prompt}]


class Events:
    """Куди бекенд повідомляє про події (у вікні це Qt-сигнали)."""

    def __init__(self, answer_start, answer_delta, answer_done, status, limits):
        self.answer_start, self.answer_delta = answer_start, answer_delta
        self.answer_done, self.status, self.limits = answer_done, status, limits


class _SkipFilter:
    """Перші символи відповіді тримаємо, поки не ясно, чи це SKIP."""

    def __init__(self):
        self.buf, self.started = "", False

    def feed(self, text: str) -> str | None:
        self.buf += text
        if self.started:
            return text
        b = self.buf.strip()
        if (len(b) < 5 and "SKIP".startswith(b)) or b.startswith("SKIP"):
            return None
        self.started = True
        return self.buf


MAX_TURNS = 30  # запитів в одній сесії CLI, далі нова сесія


class CliAnswerer:
    """Claude Code CLI у режимі stream-json на підписці. Процес живе постійно (без витрат на запуск,
    кеш промпту гарячий). Нове питання перериває стару відповідь (control_request interrupt)."""

    def __init__(self, ev: Events):
        self.ev = ev
        self.model = "sonnet"
        self.effort = "low"
        self.system = SYSTEM_BASE
        self.proc = None
        self.gen = 0   # запит, чию відповідь зараз показуємо
        self.seq = 0   # лічильник запитів
        self.wlock = threading.Lock()
        self.inflight: collections.deque = collections.deque()
        self.next = None
        self.cost, self.n_req = 0.0, 0
        self.interrupting = False  # interrupt уже надіслано, чекаємо result перерваної відповіді
        self.turns = 0             # запитів у поточній сесії CLI
        self.fresh = True          # нова сесія: першому запиту додаємо останні репліки розмови

    def configure(self, model=None, effort=None, system=None):
        changed = False
        for k, v in (("model", model), ("effort", effort), ("system", system)):
            if v is not None and getattr(self, k) != v:
                setattr(self, k, v)
                changed = True
        if changed or self.proc is None:
            threading.Thread(target=self.restart, daemon=True).start()

    def restart(self):
        with self.wlock:
            self._restart_locked()

    def _restart_locked(self):
        old, self.proc = self.proc, None
        if old:
            try:
                old.stdin.close()
                old.kill()
            except Exception:  # noqa: BLE001
                pass
        self.inflight.clear()
        self.next = None
        self.interrupting, self.turns, self.fresh = False, 0, True
        sp = ROOT / f".system_prompt_{self.model}.txt"  # свій файл у кожного процесу (у міксі їх два)
        sp.write_text(self.system)
        claude = which("claude")
        if not claude:
            self.ev.status("не знайдено claude CLI: встанови Claude Code і залогінься")
            return
        cmd = [claude, "-p", "--input-format", "stream-json", "--output-format", "stream-json",
               "--verbose", "--include-partial-messages", "--model", self.model, "--effort", self.effort,
               "--tools", "", "--strict-mcp-config", "--setting-sources", "",
               "--disable-slash-commands", "--no-session-persistence", "--system-prompt-file", str(sp)]
        env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True, bufsize=1, cwd=str(ROOT), env=env)
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()

    def _write(self, obj):
        self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def _send_locked(self, req):
        req["t0"] = time.time()
        prompt = build_prompt(req["latest"], req["extra"], req["force"], req["partial"], req["screen_text"],
                              n_images=len(req["images"] or []), cautious=self.model == "haiku", live=req["live"])
        if self.fresh and req["history"]:
            prompt = f"Попередня розмова (для контексту, на неї не відповідай):\n{req['history']}\n\n{prompt}"
        self.fresh = False
        self.turns += 1
        self.inflight.append(req)
        self._write({"type": "user", "message": {"role": "user", "content": make_content(prompt, req.get("images"))}})

    def _trim(self):
        """Довга сесія: кожен запит перечитує всю історію (більше ліміту, мова «прилипає»). Коли все тихо,
        починаємо нову сесію; перший запит у ній отримає останні репліки розмови."""
        time.sleep(1.0)
        with self.wlock:
            if self.turns >= MAX_TURNS and not self.inflight and self.next is None:
                self._restart_locked()

    @staticmethod
    def _merge(old, new):
        """Новий запит замінює той, що чекав у черзі; почуту репліку зі старого не губимо."""
        if (old is not None and not old["partial"] and not new["partial"] and old["latest"]
                and not old["latest"].startswith(NO_QUESTION_SCREEN) and old["latest"] not in new["latest"]):
            new["latest"] = (old["latest"] + "\n" + new["latest"]).strip()
            new["label"] = old["label"].split("  ·  ")[0] + " / " + new["label"]
        return new

    def ask(self, latest: str, force: bool = False, extra: str = "", partial: bool = False, history: str = "",
            screen=None) -> bool:
        """True, якщо запит надіслано чи поставлено в чергу (False: відкинуто, відповіді не буде)."""
        with self.wlock:
            # відповідь з екраном чи з кодом не перебиваємо ранніми здогадками
            if partial and any(r.get("screen") or r.get("live") for r in self.inflight):
                return False
            if partial and self.next is not None and self.next.get("screen"):
                return False
            if screen is None and self.next is not None and self.next.get("screen"):
                screen = self.next["screen_obj"]  # запит з екраном ще в черзі: новий запит забирає кадри собі
        self.seq += 1
        req = {"gen": self.seq, "screen": bool(screen), "live": LIVE_MARK in self.system, "screen_obj": screen,
               "images": screen.images if screen else None, "screen_text": screen.text if screen else "",
               "latest": latest, "extra": extra, "force": force, "partial": partial, "history": history,
               "label": ("📷 екран без питання" if latest.startswith(NO_QUESTION_SCREEN) else
                         " / ".join(x for x in (latest, extra) if x) + (" …" if partial else ""))
                        + (f"  ·  {screen.label()}" if screen else ""),
               "skip": _SkipFilter(), "text": ""}
        with self.wlock:
            try:
                if self.proc is None or self.proc.poll() is not None:
                    self._restart_locked()
                if self.proc is None:
                    return False
                protected = bool(self.inflight) and (self.inflight[0].get("screen") or self.inflight[0].get("live"))
                if protected and not force:
                    self.next = self._merge(self.next, req)  # відповідь з кодом чи екраном дописується до кінця
                    return True
                self.gen = req["gen"]
                if self.inflight:
                    if not self.interrupting:
                        self._write({"type": "control_request", "request_id": f"int{self.gen}",
                                     "request": {"subtype": "interrupt"}})
                        self.interrupting = True
                    self.next = self._merge(self.next, req)
                else:
                    self._send_locked(req)
                return True
            except (BrokenPipeError, OSError, ValueError, AttributeError):
                self.ev.status("claude CLI впав, перезапускаю...")
                self._restart_locked()
                return False

    def cancel(self):
        """Відкинути поточну відповідь (її замінить відповідь іншої моделі)."""
        with self.wlock:
            self.seq += 1
            self.gen = self.seq
            self.next = None
            if self.inflight and self.proc is not None and self.proc.poll() is None:
                try:
                    self._write({"type": "control_request", "request_id": f"cancel{self.gen}",
                                 "request": {"subtype": "interrupt"}})
                except (BrokenPipeError, OSError, ValueError):
                    pass

    def busy_with_screen(self) -> bool:
        with self.wlock:
            return (any(r.get("screen") or r.get("live") for r in self.inflight)
                    or bool(self.next and self.next.get("screen")))

    def close(self):
        if self.proc:
            self.proc.kill()

    def _limits(self, info: dict):
        wins = info.get("unifiedWindows") or {}
        out = {}
        for k in ("five_hour", "seven_day"):
            w = wins.get(k)
            if isinstance(w, dict) and w.get("utilization") is not None:
                out[k] = (float(w["utilization"]), w.get("resetsAt"))
        if not out and info.get("rateLimitType") and info.get("utilization") is not None:
            out[info["rateLimitType"]] = (float(info["utilization"]), info.get("resetsAt"))
        if out:
            self.ev.limits(out)

    def _reader(self, proc):
        for line in proc.stdout:
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            ty = e.get("type")
            if ty == "rate_limit_event":
                self._limits(e.get("rate_limit_info") or {})
                continue
            if ty == "result":
                self.cost += float(e.get("total_cost_usd") or 0)  # API-еквівалент, для порівняння режимів
                self.n_req += 1
                with self.wlock:
                    if proc is not self.proc:
                        return
                    r = self.inflight.popleft() if self.inflight else None
                    self.interrupting = False
                    show = bool(r) and r["gen"] == self.gen
                    if self.next is not None:
                        nxt, self.next = self.next, None
                        self.gen = nxt["gen"]
                        try:
                            self._send_locked(nxt)
                        except (BrokenPipeError, OSError, ValueError):
                            pass
                if show:
                    if e.get("is_error"):
                        self.ev.status(f"помилка: {str(e.get('result'))[:150]}")
                    elif r["skip"].started:
                        self.ev.status(f"готово за {time.time() - r['t0']:.1f} с")
                        self.ev.answer_done(r["label"], r["text"])
                    else:
                        self.ev.status("не питання, пропускаю")
                if self.turns >= MAX_TURNS:
                    threading.Thread(target=self._trim, daemon=True).start()
                continue
            if ty != "stream_event" or not self.inflight or proc is not self.proc:
                continue
            d = e["event"].get("delta", {})
            if d.get("type") != "text_delta":
                continue
            r = self.inflight[0]
            if r["gen"] != self.gen:
                continue
            was_started = r["skip"].started
            out = r["skip"].feed(d["text"])
            if out is None:
                continue
            r["text"] += out
            if not was_started:
                self.ev.answer_start(f"{r['label']}   [{time.time() - r['t0']:.1f} с]")
            self.ev.answer_delta(out)
        if proc is self.proc:
            self.ev.status("claude CLI завершився, перезапущу при наступному питанні")


class Router:
    """Обирає модель під запит. "sonnet"/"haiku": один процес CLI. "mix": два процеси, Haiku для ранніх
    здогадок (їх зазвичай замінює відповідь на повне питання), Sonnet для всього, що читають уголос остаточно."""

    def __init__(self, ev: Events):
        self.main = CliAnswerer(ev)          # Sonnet (або Haiku в режимі "лише Haiku")
        self.fast: CliAnswerer | None = None  # Haiku для здогадок у міксі
        self.ev = ev
        self.mode, self.effort, self.system = "mix", "low", SYSTEM_BASE
        self.last_partial_fast = False       # остання показана відповідь була здогадкою Haiku

    def configure(self, model=None, effort=None, system=None):
        self.mode = model or self.mode
        self.effort = effort or self.effort
        self.system = system or self.system
        self.main.configure(model=model_for(self.mode, False), effort=self.effort, system=self.system)
        if self.mode == "mix":
            if self.fast is None:
                self.fast = CliAnswerer(self.ev)
            self.fast.configure(model="haiku", effort="low", system=self.system)
        elif self.fast is not None:
            self.fast.close()
            self.fast = None

    def restart(self):
        for a in (self.main, self.fast):
            if a is not None:
                a.restart()

    def ask(self, latest: str, force: bool = False, extra: str = "", partial: bool = False, history: str = "",
            screen=None):
        if self.mode == "mix" and self.fast is not None:
            if partial:
                if self.main.busy_with_screen():
                    return False  # відповідь з екраном чи кодом не перебиваємо здогадкою
                self.main.cancel()
                self.last_partial_fast = True
                return self.fast.ask(latest, force, extra, True, history)
            self.fast.cancel()
            self.last_partial_fast = False
        return self.main.ask(latest, force, extra, partial, history, screen=screen)

    def close(self):
        for a in (self.main, self.fast):
            if a is not None:
                a.close()


class ApiAnswerer:
    """Запасний шлях, якщо в .env є ANTHROPIC_API_KEY (платно за токени)."""

    def __init__(self, ev: Events):
        import anthropic
        self.anthropic = anthropic
        self.client = anthropic.Anthropic()
        self.ev = ev
        self.model, self.effort, self.system = "sonnet", "low", SYSTEM_BASE
        self.gen = 0
        self.history: list[str] = []

    def configure(self, model=None, effort=None, system=None):
        self.model = model or self.model
        self.effort = effort or self.effort
        self.system = system or self.system

    def restart(self):
        self.history.clear()

    def close(self):
        pass

    def ask(self, latest: str, force: bool = False, extra: str = "", partial: bool = False, history: str = "",
            screen=None):
        self.gen += 1
        threading.Thread(target=self._run, args=(self.gen, latest, force, extra, partial, history, screen),
                         daemon=True).start()
        return True

    def _run(self, gen, latest, force, extra, partial, history, screen=None):
        model_id = CLI_MODELS[model_for(self.model, partial)][1]
        self.last_partial_fast = self.model == "mix" and partial
        images = screen.images if screen else None
        user = make_content(f"Попередня розмова:\n{history or '(немає)'}\n\n" + build_prompt(
            latest, extra, force, partial, screen.text if screen else "", len(images or []),
            live=LIVE_MARK in self.system), images)
        kwargs = dict(model=model_id, max_tokens=2048,
                      system=[{"type": "text", "text": self.system, "cache_control": {"type": "ephemeral"}}],
                      messages=[{"role": "user", "content": user}], output_config={"effort": self.effort})
        if model_id == "claude-sonnet-5-5":
            kwargs.update(thinking={"type": "between_tools"}, betas=["server-side-fallback-2026-07-01"],
                          extra_body={"fallbacks": "default"})
            stream_fn = self.client.beta.messages.stream
        else:
            kwargs["thinking"] = {"type": "disabled"}
            stream_fn = self.client.messages.stream
        label = " / ".join(x for x in (latest, extra) if x) + (" …" if partial else "") + \
            (f"  ·  {screen.label()}" if screen else "")
        t0, sf, text = time.time(), _SkipFilter(), ""
        try:
            with stream_fn(**kwargs) as stream:
                for chunk in stream.text_stream:
                    if gen != self.gen:
                        return
                    was = sf.started
                    out = sf.feed(chunk)
                    if out is None:
                        continue
                    text += out
                    if not was:
                        self.ev.answer_start(f"{label}   [{time.time() - t0:.1f} с]")
                    self.ev.answer_delta(out)
                msg = stream.get_final_message()
            if gen != self.gen:
                return
            if msg.stop_reason == "refusal":
                self.ev.status("модель відмовилась відповідати")
            elif sf.started:
                self.ev.status(f"готово за {time.time() - t0:.1f} с")
                self.ev.answer_done(label, text)
            else:
                self.ev.status("не питання, пропускаю")
        except self.anthropic.AuthenticationError:
            self.ev.status("помилка ключа в .env")
        except self.anthropic.RateLimitError:
            self.ev.status("ліміт запитів, спробуй за хвилину")
        except self.anthropic.APIStatusError as e:
            self.ev.status(f"помилка API {e.status_code}")
        except self.anthropic.APIConnectionError:
            self.ev.status("немає з'єднання з API")
