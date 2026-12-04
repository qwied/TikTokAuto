# -*- coding: utf-8 -*-
"""AI-заголовки TikTok: локальная нейросеть — БЕСПЛАТНО и БЕЗ КЛЮЧЕЙ.

Что делает:
  * из транскрипта клипа (Whisper пишет transcript.txt в рабочей папке при
    сборке субтитров) LLM придумывает ОДНУ цепляющую русскую фразу —
    заголовок описания TikTok вместо скучного ника канала;
  * нет модели / llama-cpp / транскрипта — запасной план БЕЗ нейросети:
    «выжимка» самой сочной фразы из транскрипта (extractive hook);
  * нет и транскрипта — прежнее поведение (fallback-строка вызывающего).

Модель: Qwen2.5-1.5B-Instruct (GGUF, q4_k_m, ~1.1 ГБ) — крутится локально
на CPU раннера GitHub Actions, скачивается ОДИН раз в кэш ~/.cache/
streamclipper-ai (workflow кэширует папку actions/cache). Никаких внешних
API, никаких ключей, никакого участия пользователя: бесплатно навсегда.

Безопасность TikTok: любая сгенерированная строка проходит маску мата
(как субтитры) и ужимается до 70 знаков. Ошибки никогда не роняют клип —
плоховатый AI-заголовок лучше упавшего workflow.
"""

import logging
import os
import re
import threading

log = logging.getLogger("ai_caption")

DEFAULT_MODEL_NAME = "qwen2.5-1.5b-instruct-q4_k_m.gguf"
MODEL_URL = ("https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/"
             "resolve/main/" + DEFAULT_MODEL_NAME)
CACHE_DIR = os.path.expanduser("~/.cache/streamclipper-ai")
TITLE_MAX = 70                      # TikTok-заголовок: короче читается чаще

_lock = threading.Lock()
_llm = None

# «Взрывные» слова для запасной выжимки (что цепляет зрителя в первых фразах)
_KICK_RE = re.compile(
    r"(смешно|прикол|жесть|ого|вау|вот это|не поверишь|невероятно|нереально|"
    r"шок|капец|блин|лол|ору|ржу|ржач|никогда|серьёзно|серьезно|залип|"
    r"не ожидал|да ладно|жесть|топ)", re.I)
_CYR_RE = re.compile(r"[а-яёА-ЯЁё]")


def cyr_ratio(text):
    """Доля кириллицы среди букв (без пробелов/цифр). 0..1; без букв — 0.

    Жалоба пользователя (прод 2026-12-04): «тема на английском». Мелкая
    Qwen регулярно отвечает англицизмами/полукорявым переводом — проверяем
    ЯЗЫК у каждого кандидата, не только «есть хоть одна буква»."""
    t = str(text or "")
    letters = re.findall(r"[а-яёА-ЯЁa-zA-Z]", t)
    if not letters:
        return 0.0
    cyr = sum(1 for c in letters if "а" <= c.lower() <= "я" or c.lower() == "ё")
    return cyr / float(len(letters))


_JUNK_RE = re.compile(
    r"^(субтитры|смотри до конца|подпишись|ставь лайк|привет|друзья)\b", re.I)

# маты (маска — как в subtitle._mask_profanity, но модуль сам по себе)
_PROFANITY_RE = re.compile(
    r"\b(бля[а-яё]*|х[уy][йеёия][а-яё]*|пизд[а-яё]*|пзд|еб[а-яё]*|"
    r"ёб[а-яё]*|заеб[а-яё]*|охуе[а-яё]*|ахуе[а-яё]*|на[хф]уй|похер|"
    r"них[уя]я|сука[а-яё]*|мудак[а-яё]*|мудил[а-яё]*|гандон|гондон|"
    r"долбо[её]б[а-яё]*|дебил[а-яё]*)\b", re.I)
_PROF_MASK = lambda m: (m.group(0)[:1] + "*" * max(1, len(m.group(0)) - 1))


def _mask_profanity(text):
    """Мат -> б******** (TikTok банит описания с явным матом)."""
    return _PROFANITY_RE.sub(_PROF_MASK, str(text or ""))


def _clean(text, max_len=0):
    """Одна строка, без мусора по краям и кавычек-обёрток."""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    t = t.strip('"«»\'“”„“')
    t = re.sub(r"^(заголовок|title|вариант)\s*[:\-–—]\s*", "", t, flags=re.I)
    if max_len and len(t) > max_len:
        t = t[:max_len]
    return t.strip()


def model_path():
    """Путь к GGUF-модели: env AI_LLM_PATH или кэш. Пусто — файла нет."""
    p = os.environ.get("AI_LLM_PATH") or os.path.join(CACHE_DIR,
                                                      DEFAULT_MODEL_NAME)
    return p if os.path.exists(p) else ""


def available():
    """LLM реально готова к работе? (файл модели + llama-cpp стоит)"""
    if not model_path():
        return False
    try:
        import llama_cpp  # noqa: F401
        return True
    except ImportError:
        return False


def _load_llm():
    """Ленивый старт модели (один раз на процесс; ~1-2 с на CPU)."""
    global _llm
    with _lock:
        if _llm is not None:
            return _llm
        p = model_path()
        if not p:
            return None
        try:
            from llama_cpp import Llama
            # n_ctx 4096: PeakCut-отбор читает транскрипты 10 окон
            # (до ~560 знаков каждое) — 2048 не вмещал, JSON обрезался
            _llm = Llama(model_path=p, n_ctx=4096, n_gpu_layers=0,
                         n_threads=max(2, (os.cpu_count() or 2) // 2),
                         verbose=False)
            log.info("AI-заголовки: LLM загружена (%s)", os.path.basename(p))
        except Exception as e:
            log.warning("AI-заголовки: LLM недоступна (%s) — режим выжимки", e)
            _llm = None
        return _llm


def _gen_title(llm, transcript, max_len=TITLE_MAX):
    """До две фазы генерации: худший враг — полуанглийский ответ мелкой Qwen
    (прод 2026-12-04: «Стример работает, а Nemiga — это настоящий»).
    Каждый кандидат проходит языковой гейт; слабый — ретрай с более строгим
    напоминанием. Возвращает "" при любом мусоре."""
    snippet = _clean(transcript, 700)
    if not _CYR_RE.search(snippet):
        return ""
    raw = ""
    for attempt, temp in ((0, 0.7), (1, 0.55)):
        extra = ("\nВАЖНО: отвечай ТОЛЬКО на русском языке, латиница — только "
                 "названия игр/команд. Никаких английских фраз и дословного "
                 "перевода." if attempt else "")
        out = llm.create_chat_completion(
            messages=[
                {"role": "system",
                 "content": ("Ты редактор вирусных TikTok-клипов русских "
                             "стримеров. Придумай ОДИН цепляющий заголовок на "
                             "русском языке по реплике стримера. Правила: "
                             "максимум 55 знаков и ЗАКОНЧЕННОЕ предложение; "
                             "ТОЛЬКО заголовок — без кавычек, без хэштегов, "
                             "без пояснений; живой разговорный тон, интрига "
                             "или эмоция; без мата; простая грамматика без "
                             "незавершённых оборотов. Примеры хороших "
                             "заголовков: «Он не ожидал ТАКОГО от неё», "
                             "«Такого ещё не было за весь стрим», "
                             "«Вы не поверите, что он сделал дальше», "
                             "«Вот это занос на х1000»." + extra)},
                {"role": "user",
                 "content": "Реплика стримера: %s" % snippet},
            ],
            temperature=temp, top_p=0.9, max_tokens=48, stop=["\n"],
        )
        raw = (out.get("choices") or [{}])[0].get("message", {}).get("content", "")
        cand = _clean(raw, max_len + 10)
        if _ok_llm_title(cand):
            return cand
    return ""


def _ok_llm_title(t):
    """Языковой гейт кандидата LLM: преимущественно русский, цельный,
    без обрывов. Незаконченный оборот или латинская каша — брак."""
    t = _clean(t)
    if len(t) < 12 or len(t) > 60:
        return False
    if cyr_ratio(t) < 0.6:            # доминирует латиница — не наш ответ
        return False
    if re.search(r"\b(the|and|you|what|this|is|was|stream|clip|moment|"
                 r"with|from|have|has)\b", t, re.I):
        return False                  # английские служебные слова — перевод
    if re.search(r"\s(а|и|но|что|как|это|чтобы|который|которая|которые)$",
                 t, re.I):
        return False                  # оборванный оборот
    return True


def clean_stream_title(t, max_len=48):
    """Название стрима -> чистая тема плашки без мусора.

    Прод 2026-12-04: на плашку попадало «ИЗОЛЯЦИЯ ДЕНЬ 19 | !tg !donate
    !winline !ggse» и «[MAJOR] MOUZ [1:0] NEMIGA | BO3 | PGL Major…».
    Сначала ссылки (иначе // -разрез съест адрес до «https:»), затем режем
    по «|», выкидываем !команды, счёт, эмодзи/декор; дальше всё равно
    требует кириллицы — латинские названия турниров до зрителя не доедут."""
    t = str(t or "")
    t = re.sub(r"https?://\S+", " ", t)             # ссылки — ДО разреза по «//»
    t = t.split("|")[0].split("//")[0]
    t = re.sub(r"!\S+", " ", t)                     # !бот !donate и пр.
    t = re.sub(r"\b\d{1,2}:\d{1,2}\b", " ", t)      # счёт 1:0
    t = re.sub(r"[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0000FE0F]",
               " ", t)                               # эмодзи/декор
    t = re.sub(r"[\[\](){}«»\"']", " ", t)           # скобки-декор
    t = re.sub(r"\s+", " ", t).strip(" —–-:.!?")
    if len(t) > max_len:
        cut = t[:max_len]
        sp = cut.rfind(" ")
        t = (cut[:sp] if sp > 20 else cut).rstrip(" ,.;:—–-")
    return t.strip()


_HANGING_RE = re.compile(
    r"\s+(и|а|но|что|как|это|за|в|на|с|к|по|у|о|об|от|до|из|под|для|же|ли|"
    r"бы|не|мой|моя|свой|уже|уже|вот|типа|короче|даже|который|которая|"
    r"которые|чтобы|если|когда)$", re.I)


def _trim_hanging(t):
    """Оборванный хвост («занёс на», «а Nemiga — это») — дотираем: висячий
    предлог/союз/местоимение на конце выглядит как баг и режет доверие."""
    prev = None
    while prev != t:
        prev = t
        t = _HANGING_RE.sub("", t).rstrip(" ,.;:—–-")
    return t


def extractive_hook(text, max_len=TITLE_MAX):
    """Заголовок БЕЗ нейросети: самая сочная РУССКАЯ фраза транскрипта —
    то, что стример реально сказал (заголовок точно по теме нарезки).

    Порядок: короткая фраза с «взрывным» словом (18..48 знаков — идеально
    для плашки) -> фраза с «взрывным» словом до max_len -> фраза 25..70 ->
    ужимка первой фразы по границе слова. Пусто — транскрипта не было.
    """
    t = _mask_profanity(_clean(text))
    if not t or not _CYR_RE.search(t):
        return ""
    parts = [p.strip(" —–-«»\"") for p in re.split(r"(?<=[.!?…])\s+", t)]
    parts = [p for p in parts
             if len(p) >= 12 and not _JUNK_RE.match(p)]
    if not parts:
        return ""
    # идеал плашки — короткая (18..48) фраза с «взрывным» словом;
    # длинные фразы (> 48) не обрываем посреди слова
    juicy_short = [p for p in parts if 18 <= len(p) <= 48
                   and _KICK_RE.search(p)]
    if juicy_short:
        return _trim_hanging(juicy_short[0])
    juicy = [p for p in parts if len(p) <= max_len and _KICK_RE.search(p)]
    if juicy:
        return _trim_hanging(juicy[0])
    in_range = [p for p in parts if 25 <= len(p) <= max_len]
    if in_range:
        return _trim_hanging(in_range[0])
    p0 = parts[0]
    if len(p0) <= max_len:
        return _trim_hanging(p0)
    cut = p0[:max_len]
    sp = cut.rfind(" ")
    return _trim_hanging((cut[:sp] if sp > 20 else cut).rstrip(" ,.;:—–-"))


def _clean_title(title, max_len=TITLE_MAX):
    """Финальный контроль AI-строки: мат, длина, КИРИЛЛИЦА ДОМИНИРУЕТ, мусор.

    Прод 2026-12-04 (жалоба «тема на английском»): требуем cyr_ratio ≥ 0.5 —
    полу-русские полупереводы и латинские каши больше не проходят.
    Обрезка — по границе ЗАКОНЧЕННОГО предложения (последнее .!? до
    лимита), иначе по границе слова: незаконченная фраза в описании
    выглядит как баг и режет досматриваемость.
    """
    t = _mask_profanity(_clean(title))     # БЕЗ обрезки: граница ниже
    if not t or len(t) < 10 or cyr_ratio(t) < 0.5:
        return ""
    if _JUNK_RE.match(t):
        return ""
    if len(t) > max_len:
        cut = t[:max_len]
        best = -1
        for m in re.finditer(r"[.!?…](?=$|[\s»\"'”])", cut):
            if m.end() >= 25:
                best = m.end()
        if best > 0:
            cut = cut[:best]
        else:
            sp = cut.rfind(" ")
            cut = cut[:sp] if sp > 20 else cut
            # висячий предлог/союз («момент за») — дотираем хвост
            cut = re.sub(r"\s+(и|а|но|что|как|за|в|на|с|к|по|у|о|об|от|до|"
                         r"из|под|для|же|ли|бы|не)$", "", cut, flags=re.I)
        t = cut.rstrip(" ,.;:—–-")
    # висячий предлог/союз («момент за», «занёс на») — дотираем ВСЕГДА,
    # не только при обрезке: незаконченный хвост выглядит как баг
    t = _trim_hanging(t)
    # заголовок плашки с большой буквы (Whisper отдаёт фразы строчными)
    if t and t[0].islower():
        t = t[0].upper() + t[1:]
    # незакрытая скобка/кавычка после обрезки — убираем хвост
    for a, b in (("(", ")"), ("«", "»"), ('"', '"')):
        if t.count(a) > t.count(b):
            i = t.rfind(a)
            if i > 10:
                t = t[:i].rstrip(" ,.;:—–-")
    return t


# Запасные ТЕМАТИЧЕСКИЕ русские заголовки (когда ни транскрипта, ни русского
# названия стрима — латинский ник канала на плашку больше не попадает).
# Вариант выбирается по хэшу текста — соседние клипы не повторяются.
_GENERIC_TITLES = (
    "Самый неожиданный момент стрима",
    "Вот это развязка",
    "Такого на стриме ещё не было",
    "Он не ожидал такого финала",
    "Момент, который чат не забудет",
    "Вот так поворот событий",
    "Это надо было видеть вживую",
    "Самая жёсткая минута эфира",
    "Легендарный момент этого стрима",
    "Досмотри до конца — там всё главное",
)


def generic_title(seed="", max_len=48):
    """Стабильный по seed тематический русский заголовок (не повторяется
    на соседних клипах: вариант по md5(seed))."""
    try:
        import hashlib
        h = int(hashlib.md5(str(seed or "x").encode("utf-8")).hexdigest(), 16)
        return _GENERIC_TITLES[h % len(_GENERIC_TITLES)][:max_len]
    except Exception:
        return _GENERIC_TITLES[0][:max_len]


def make_title(transcript, fallback="", max_len=TITLE_MAX):
    """Главный вход: транскрипт -> заголовок. Никогда не бросает исключений.

    Порядок (2026-12-04, «тема на английском, белое на чёрном»):
      1) самая сочная ЦЕЛЬНАЯ РУССКАЯ фраза транскрипта (extractive_hook) —
         она по определению по теме нарезки;
      2) LLM с языковым гейтом (только преимущественно русские, цельные);
      3) чистка названия стрима (без !команд/счёта/ссылок) — и только если
         в нём доминирует кириллица;
      4) запасной ТЕМАТИЧЕСКИЙ русский заголовок (generic_title).
    Латинский ник канала на плашку и в описания больше не попадает."""
    try:
        text = _clean(transcript)
        title = ""
        # 1) ФРАЗА СТРИМЕРА (extractive) — всегда цельная, русская и точно
        # по теме нарезки; LLM-переписывание мелкой Qwen дало в проде
        # «Стример работает, а Nemiga — это настоящий» — теперь LLM только
        # ЗАПАСНОЙ план, когда в транскрипте нет ни одной цельной фразы.
        if text:
            title = extractive_hook(text, max_len)
        if not title and text and available():
            m = _load_llm()
            if m is not None:
                try:
                    title = _gen_title(m, text, max_len)
                except Exception as e:
                    log.warning("AI-заголовки: генерация упала (%s) — "
                                "выжимка из транскрипта", e)
        title = _clean_title(title, max_len)
        if not title:
            # Название стрима: чистим от !команд/счёта/ссылок и требуем
            # кириллицы — «ИЗОЛЯЦИЯ ДЕНЬ 19» пройдёт, «[MAJOR] MOUZ [1:0]
            # NEMIGA | BO3…» — нет (жалоба «на английском»).
            fb = clean_stream_title(fallback, max_len=max_len)
            if fb and len(fb) >= 10 and cyr_ratio(fb) >= 0.5:
                title = _mask_profanity(fb)
        if not title:
            title = generic_title(seed=text or fallback, max_len=max_len)
        return title or ""
    except Exception as e:
        log.warning("AI-заголовки: %s — вернул fallback", e)
        return generic_title(seed=str(fallback or ""), max_len=max_len)


def transcript_of(workdir):
    """Транскрипт клипа: transcript.txt в рабочей папке (пишет subtitle.py
    после Whisper). Пусто — файла нет (клип без речи)."""
    p = os.path.join(str(workdir), "transcript.txt")
    try:
        with open(p, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def ask(prompt, max_tokens=200, temp=0.7):
    """Прямой вопрос к локальной LLM (Qwen 2.5 1.5B, без ключей) —
    им пользуется PeakCut-отбор моментов (peakcut.ai_moments).
    "" — модель недоступна: вызывающий обязан иметь fallback."""
    llm = _load_llm()
    if llm is None:
        return ""
    try:
        out = llm.create_chat_completion(
            messages=[{"role": "user", "content": str(prompt)}],
            temperature=temp, top_p=0.9, max_tokens=int(max_tokens),
            stop=["\n\n"])
        raw = (out.get("choices") or [{}])[0].get("message",
                                                  {}).get("content", "")
        return _clean(raw)
    except Exception as e:
        log.warning("AI-ask: %s — вернул пусто", e)
        return ""


def ensure_model(target_dir=CACHE_DIR, timeout_s=600):
    """Скачать GGUF-модель, если её нет (вызывается из workflow-шага;
    в Python — для локальных запусков). Возвращает путь или ""."""
    os.makedirs(str(target_dir), exist_ok=True)
    dst = os.path.join(str(target_dir), DEFAULT_MODEL_NAME)
    if os.path.exists(dst) and os.path.getsize(dst) > 400_000_000:
        return dst
    import subprocess as _sp
    log.info("AI-заголовки: качаю модель %s (~400 МБ)", MODEL_URL)
    r = _sp.run(["curl", "-sL", "--retry", "3", "-o", dst, MODEL_URL],
                timeout=timeout_s)
    if r.returncode != 0 or os.path.getsize(dst) < 100_000_000:
        log.warning("AI-заголовки: модель не скачалась — режим выжимки")
        return ""
    return dst


if __name__ == "__main__":   # ручная проверка: python ai_caption.py "текст..."
    import sys
    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    sample = (sys.argv[1] if len(sys.argv) > 1 else
              "Вот это поворот, ребята! Я вообще не ожидал, что он так "
              "сможет. Вы видели это? Это просто жесть, я в шоке. "
              "Ладно, дальше будет ещё интереснее, оставайтесь со мной.")
    print("модель:", available(), model_path())
    print("заголовок:", make_title(sample, fallback="Тест Канал twitch"))
