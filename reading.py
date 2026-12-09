"""Чи читає користувач уголос нашу відповідь (тоді це не питання) і до якого місця дочитав."""

import re

_W = re.compile(r"[\w']+")


def _key(w: str) -> str:
    # 5 перших літер: у whisper і у відповіді часто різні закінчення ("шари"/"шарів")
    return w.lower()[:5]


def word_spans(text: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in _W.finditer(text)]


def match(phrase: str, answer: str) -> tuple[float, int]:
    """Частка слів фрази, що йдуть у тому ж порядку у відповіді (LCS), і індекс
    останнього збіглого слова відповіді (-1, якщо збігів немає)."""
    p = [_key(w) for w in _W.findall(phrase)]
    a = [_key(w) for w in _W.findall(answer)]
    if not p or not a:
        return 0.0, -1
    n, m = len(p), len(a)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            dp[i][j] = dp[i + 1][j + 1] + 1 if p[i] == a[j] else max(dp[i + 1][j], dp[i][j + 1])
    i = j = 0
    last = -1
    while i < n and j < m:
        if p[i] == a[j]:
            last = j
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    return dp[0][0] / n, last


def _letters(t: str) -> str:
    return "".join(c for c in t.lower() if c.isalpha())


def char_cover(phrase: str, answer: str, n: int = 4) -> float:
    """Частка буквених 4-грам фрази, що є у відповіді. Не залежить від того,
    як whisper розірвав чи склеїв слова ("під цикли" / "підцикли")."""
    p, a = _letters(phrase), _letters(answer)
    if len(p) < n + 4 or len(a) < n:
        return 0.0
    grams = {a[i:i + n] for i in range(len(a) - n + 1)}
    ps = [p[i:i + n] for i in range(len(p) - n + 1)]
    return sum(g in grams for g in ps) / len(ps)


def detect(phrase: str, answers: list[str], upto: int = -1, threshold: float = 0.6,
           char_threshold: float = 0.7) -> tuple[int, int] | None:
    """Повертає (номер відповіді у списку, до якого слова дочитано) або None, якщо це не читання.
    upto: до якого слова поточної відповіді (answers[0]) вже дочитано; шукаємо збіг поруч із ним,
    щоб короткі слова ("у", "не") не тягнули підсвітку далеко вперед."""
    n_words = len(_W.findall(phrase))
    if n_words < 3:
        return None
    best = None
    for k, ans in enumerate(answers):
        if not ans:
            continue
        ratio, last = match(phrase, ans)
        cover = char_cover(phrase, ans)
        if ratio >= threshold or cover >= char_threshold:
            score = max(ratio, cover)
            if best is None or score > best[0]:
                best = (score, k, last)
    if best is None:
        return None
    _, k, last = best
    if k == 0:
        last = progress(phrase, answers[0], upto)
    return k, last


def progress(phrase: str, answer: str, upto: int) -> int:
    """До якого слова відповіді дочитано. Беремо лише хвіст почутого (останні 8 слів: те, що щойно
    прочитали) і шукаємо його біля поточної позиції; якщо там нема, то по всій відповіді (стрибок)."""
    tail = " ".join(_W.findall(phrase)[-8:])
    words = _W.findall(answer)
    start = max(0, upto - 3)
    window = " ".join(words[start:start + 24])
    ratio, wlast = match(tail, window)
    if ratio >= 0.5 and wlast >= 0:
        return max(upto, start + wlast)
    ratio, glast = match(tail, answer)
    if ratio >= 0.75 and glast >= 0:
        return glast
    return upto
