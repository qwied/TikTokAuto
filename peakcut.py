# -*- coding: utf-8 -*-
"""PeakCut-движок для StreamClipper: плашка-заголовок в середине кадра,
субтитры-«караоке» (legacy), AI-отбор моментов с границами истории и хэштеги.

Портировано из открытого проекта PeakCut
(https://github.com/haziqahmedqasmi/PeakCut, лицензия MIT) и адаптировано:
  * шрифт Montserrat ExtraBold — уже вшит в репо (fontsdir для libass);
  * слова приходят в формате StreamClipper {"word", "start", "end"};
  * русский язык в подсветке ключевых слов и в стоп-словах хэштегов;
  * AI-отбор моментов крутится на ЛОКАЛЬНОЙ Qwen 2.5 1.5B (ai_caption) —
    бесплатно, без ключей и без регистрации, как просил пользователь.
  * ГРАНИЦЫ ИСТОРИИ (2026-12-04, «нарезка должна быть логичной»): LLM
    читает транскрипт окна С ТАЙМИНГАМИ фраз и возвращает t0/t1 — начало
    завязки и конец развязки; клип вырезается по ним (приём «smart clip
    boundaries — never cut mid-sentence» из Prompt2Clip, MIT). Прежние
    приёмы: контекст-паддинг перед пиком (auto-clip-tool) и резка по
    паузам речи (auto-editor).

Стиль title (по умолчанию с 2026-12-04): караоке-субтитров НЕТ вовсе —
в середине кадра тематическая плашка-заголовок (write_title_ass),
скрытая на время рекламного баннера. Legacy-караоке (bounce/hype/clean)
и белый крючок сохранены для отката через config.
"""
import json
import logging
import math
import os
import re
import struct

log = logging.getLogger("peakcut")

W, H = 1080, 1920          # выходной кадр (vertical.py: WIDTH x HEIGHT)

# ASS-цвета — &HBBGGRR. size — размер шрифта ASS (высота строки).
STYLES = {
    "bounce": {"label": "Bounce", "font": "Montserrat ExtraBold", "size": 132,
               "base": "FFFFFF", "active": "00F0FF", "strong": "FFFFFF",
               "outline": 7, "pop": 112, "upper": True, "per": 3},
    "hype": {"label": "Hype", "font": "Montserrat ExtraBold", "size": 152,
             "base": "FFFFFF", "active": "3C3CFF", "strong": "00D7FF",
             "outline": 7, "pop": 114, "upper": True, "per": 2},
    "clean": {"label": "Clean", "font": "Montserrat ExtraBold", "size": 100,
              "base": "FFFFFF", "active": "6BD7FF", "strong": "FFFFFF",
              "outline": 5, "pop": 106, "upper": False, "per": 4},
}
HOOK = {"font": "Montserrat ExtraBold", "size": 96, "ink": "14100E",
        "box": "FFFFFF", "pad_x": 36, "pad_y": 22, "radius": 26, "max_w": 900}
# --- ПЛАШКА-ЗАГОЛОВОК (стиль title): караоке-субтитров НЕТ -------------------
# Просьба пользователя (2026-12-04): «не надо субтитров — просто заголовки
# под тематику нарезки, в середину экрана, красиво, чтобы не загораживала
# баннер и нарезку». Уточнение (2026-12-04, после прод-превью): «почему белое
# на чёрном, а не белый текст с жёлтым как было» — ТЁМНЫЙ БОКС УБРАН вовсе:
# белый жирный текст с тёмной обводкой (читается на любом фоне, как старое
# караоке), КЛЮЧЕВОЕ СЛОВО заголовка — ЖЁЛТЫМ (привычный акцент старого
# караоке «белый текст с жёлтым»), под текстом жёлтая полоска. Пока идёт
# рекламный баннер (RubUP, центр кадра), плашка скрыта.
# Цвета ASS — &HBBGGRR.
TITLE = {"font": "Montserrat ExtraBold", "size": 84, "ink": "FFFFFF",
         "hot": "00FFFF",                  # #FFFF00 — жёлтое ключевое слово
         "accent": "00FFFF",               # #FFFF00 — жёлтая полоска снизу
         "pad_y": 30, "max_w": 860}
# Слова-маркеры темы: такое слово красим жёлтым (первое попавшееся).
_HOT_RE = re.compile(
    r"(не\s+ожидал|невероятн\w*|нереальн\w*|зан[оё]с\w*|зав[оё]з\w*|джекпо\w*|"
    r"шок\w*|жесть|прикол\w*|смех\w*|ору\w*|ржу\w*|лол|космос|огонь|"
    r"скандал\w*|ссор\w*|драк\w*|мат\w*|фейл\w*|клатч\w*|камбэк\w*|"
    r"легендарн\w*|историческ\w*|взорвал\w*|порвал\w*|разнёс\w*|"
    r"провал\w*|побед\w*|выигрыш\w*|проигрыш\w*|банк\w*|хайп\w*|"
    r"мега\w*|топ\w*|изол\w*|максимал\w*|жёстк\w*|жестк\w*|безумн\w*|"
    r"не\s+поверишь|да\s+ладно|в\s+шоке|в\s+истери\w*)", re.I)
FONT_NAMES = ("Montserrat-ExtraBold.ttf",)
CAP_MAX_W = 960            # субтитры никогда не шире этого
CAPTION_LEAD = 0.0


def _font_file():
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.path.join(here, "fonts"), here,
                 os.path.join(here, "..", "fonts")):
        for n in FONT_NAMES:
            p = os.path.join(cand, n)
            if os.path.isfile(p):
                return p
    return None


class _Font(object):
    """Метрики TTF: измеряем текст ровно как libass его рисует — каждое слово
    кладётся вручную, выделенное слово растёт без сдвига соседей."""
    _cache = {}
    _pil = {}

    @classmethod
    def get(cls, path=None):
        path = path or _font_file()
        if path not in cls._cache:
            cls._cache[path] = _Font(path)
        return cls._cache[path]

    def __init__(self, path):
        if not path:
            raise RuntimeError("шрифт субтитров не найден")
        d = open(path, "rb").read()
        tables = {}
        for i in range(struct.unpack(">H", d[4:6])[0]):
            tag, _, off, _ = struct.unpack(">4sIII", d[12 + 16 * i: 28 + 16 * i])
            tables[tag] = off
        self.upm = struct.unpack(">H", d[tables[b"head"] + 18:
                                          tables[b"head"] + 20])[0]
        o = tables[b"OS/2"]
        self.asc, self.desc = struct.unpack(">HH", d[o + 74: o + 78])
        self.cap = struct.unpack(">h", d[o + 88: o + 90])[0] \
            or int(self.upm * 0.7)
        self.path = path

    def em(self, size):
        return size * self.upm / (self.asc + self.desc)

    def width(self, text, size):
        try:
            from PIL import ImageFont
            f = _Font._pil.get("f")
            if f is None:
                f = _Font._pil["f"] = ImageFont.truetype(self.path, 200)
            return f.getlength(text) * self.em(size) / 200
        except Exception:
            return len(text) * self.em(size) * 0.62

    def cap_shift(self, size):
        return ((self.asc - self.desc) / 2 - self.cap / 2) \
            * size / (self.asc + self.desc)


def geometry(src_w, src_h, layout="blur"):
    """Где в кадре 1080x1920 картинка и куда встают крючок и субтитры."""
    layout = (layout or "blur").lower()
    if not src_w or not src_h:
        src_w, src_h = 16, 9
    if src_h >= src_w and layout != "crop":
        layout = "crop"        # уже вертикально — только crop имеет смысл
    if layout in ("crop", "left", "right", "split"):
        return 300, 1380 if layout != "split" else (H // 2)
    if layout == "fit":
        return 300, 1380
    fg_h = min(H, int(round(W * float(src_h) / float(src_w) / 2)) * 2)
    top = (H - fg_h) // 2
    return max(230, top - 190), min(1640, top + fg_h + 180)


def _ts(t):
    t = max(0.0, float(t))
    h, m = int(t // 3600), int(t % 3600 // 60)
    return "%d:%02d:%05.2f" % (h, m, t % 60)


def _clean(text):
    return re.sub(r"[\x00-\x1f\x7f]+", " ",
                  re.sub(r"[{}\\]", "", str(text))).strip()


def _key(word):
    return re.sub(r"[^a-zа-яё0-9']", "", str(word).lower())


def _groups(words, per):
    out, cur = [], []
    for w in words:
        if cur and (len(cur) >= per
                    or sum(len(x["w"]) for x in cur) + len(w["w"]) > 16
                    or w["s"] - cur[-1]["e"] > 0.45
                    or cur[-1]["w"][-1:] in ".?!"):
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


def _round_rect(x0, y0, x1, y1, r):
    """Путь ASS (\\p1): скруглённый прямоугольник с углом r."""
    n = lambda v: "%.0f" % v                                # noqa: E731
    return (f"m {n(x0 + r)} {n(y0)} l {n(x1 - r)} {n(y0)} "
            f"b {n(x1)} {n(y0)} {n(x1)} {n(y0)} {n(x1)} {n(y0 + r)} "
            f"l {n(x1)} {n(y1 - r)} b {n(x1)} {n(y1)} {n(x1)} {n(y1)} "
            f"{n(x1 - r)} {n(y1)} l {n(x0 + r)} {n(y1)} "
            f"b {n(x0)} {n(y1)} {n(x0)} {n(y1)} {n(x0)} {n(y1 - r)} "
            f"l {n(x0)} {n(y0 + r)} b {n(x0)} {n(y0)} {n(x0)} {n(y0)} "
            f"{n(x0 + r)} {n(y0)}")


def _split_title_lines(title, size):
    """Заголовок в 1-2 сбалансированные строки под максимальную ширину."""
    f = _Font.get()
    words = _clean(title).split()
    if not words:
        return [], size
    lines = [" ".join(words)]
    if f.width(lines[0], size) > TITLE["max_w"] and len(words) > 1:
        cut = min(range(1, len(words)),
                  key=lambda i: max(f.width(" ".join(words[:i]), size),
                                    f.width(" ".join(words[i:]), size)))
        lines = [" ".join(words[:cut]), " ".join(words[cut:])]
    widest = max(f.width(l, size) for l in lines)
    if widest > TITLE["max_w"]:
        size = max(40, int(size * TITLE["max_w"] / widest))
    return lines, size


def _visible_spans(dur, skip):
    """Отрезки [(a, b)], когда БАННЕР НЕ играет — плашка видна только там.

    skip — показы рекламного баннера [(s, e)] (banner.plan_intervals):
    пока нарезка стоит на паузе и RubUP занимает центр кадра, заголовок
    скрыт (просьба «чтобы не загораживала баннер»). Короткие хвосты <1 c
    не показываем — мигание только мешает."""
    dur = max(0.5, float(dur or 0))
    ivs = []
    for s, e in (skip or ()):                # noqa: B007
        try:
            s, e = max(0.0, float(s)), min(float(e), dur)
        except (TypeError, ValueError):
            continue
        if e - s > 0.05:
            ivs.append((s, e))
    if not ivs:
        return [(0.0, dur)]
    ivs.sort()
    spans, t = [], 0.0
    for s, e in ivs:
        if s - t >= 1.0:
            spans.append((t, min(s, dur)))
        t = max(t, e)
    if dur - t >= 1.0:
        spans.append((t, dur))
    return spans


def title_y(w=W, h=H):
    """Центр плашки по вертикали: СЕРЕДИНА экрана, без лица и без баннера.

    Вертикальный клип (макет split): полоса камеры 0..36% кадра, разделитель
    на ~691 — плашка чуть ниже него (38.5% кадра), в верхней части игровой
    зоны; центр кадра (там RubUP) не трогаем. Горизонтальный клип — ниже
    центра. Точная зона баннера скрыта по времени (_visible_spans)."""
    w, h = int(w or W), int(h or H)
    return int(h * 0.385) if h > w else int(h * 0.55)


def _hot_word_in(title):
    """Ключевое слово для жёлтого акцента (пользователь: «белый текст
    с жёлтым как было» — так в старом караоке подсвечивалось активное
    слово). Приоритет: слово из маркеров темы (_HOT_RE), затем слово,
    набранное КАПСОМ (уже кричащее), затем самое длинное слово. Возвращает
    слово в исходной форме или "" — красить нечего."""
    words = _clean(title).split()
    if not words:
        return ""
    for w in words:
        if _HOT_RE.search(w):
            return w
    for w in words:
        core = re.sub(r"[^A-Za-zА-Яа-яЁё0-9]", "", w)
        if len(core) >= 3 and core.isupper():
            return w
    return max(words, key=lambda w: len(re.sub(r"[^A-Za-zА-Яа-яЁё0-9]", "", w)))


def _title_events(title, dur, y, skip=()):
    """События плашки-заголовка (стиль прод-правки 2026-12-04): БЕЗ тёмного
    бокса — белый жирный текст с тёмной обводкой (читается на любом фоне,
    как старое караоке), ключевое слово — ЖЁЛТЫМ, под текстом жёлтая
    полоска; мягкое появление \fad."""
    lines, size = _split_title_lines(title, TITLE["size"])
    if not lines:
        return []
    f = _Font.get()
    line_h = f.em(size) * 1.18
    # полоска-акцент строго по ширине текста, на 0.55 строки ниже текста
    widest = max(f.width(l, size) for l in lines)
    n = lambda v: "%.0f" % v                                # noqa: E731
    aw = min(240.0, max(160.0, widest * 0.42))   # жёлтая полоска под текстом
    ay = y + line_h * (len(lines) - 1) / 2.0 + TITLE["pad_y"]
    bar = (f"m {n((W - aw) / 2)} {n(ay - 5)} l {n((W + aw) / 2)} {n(ay - 5)} "
           f"l {n((W + aw) / 2)} {n(ay + 5)} l {n((W - aw) / 2)} {n(ay + 5)}")
    hot = _hot_word_in(title)

    def colored(line):
        # слово -> жёлтое; перед и после — явный сброс к белому (\1c),
        # чтобы обводка/тень не окрашивались. Теги ASS — одиночные {}:
        # двойные {{}} libass съел бы как «тег + пустой тег» — грязь.
        if not hot or hot not in line:
            return line
        return line.replace(hot, "{\\1c&H%s&}%s{\\1c&H%s&}"
                            % (TITLE["hot"], hot, TITLE["ink"]), 1)

    ev = []
    for a, b in _visible_spans(dur, skip):
        span = "%s,%s" % (_ts(a), _ts(b))
        ev.append(f"Dialogue: 3,{span},Title,,0,0,0,,{{\\an7\\pos(0,0)"
                  f"\\fad(220,220)\\c&H{TITLE['accent']}&\\alpha&H30&"
                  f"\\p1}}{bar}{{\\p0}}")
        for i, line in enumerate(lines):
            cy = y - line_h * (len(lines) - 1) / 2 + i * line_h \
                - f.cap_shift(size)
            ev.append(f"Dialogue: 5,{span},Title,,0,0,0,,"
                      f"{{\\an5\\pos({W // 2},{cy:.0f})\\fad(220,180)"
                      f"\\fs{size}}}{colored(line)}")
    return ev


def _title_head(w, h):
    # Обводка 5 + тень 2 — читаемость без бокса (как у старого караоке)
    return f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Title,{TITLE['font']},{TITLE['size']},&H00{TITLE['ink']},&H00{TITLE['ink']},&H00201A14,&H78000000,0,0,0,0,100,100,0,0,1,5,2,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def write_title_ass(path, title, width=W, height=H, skip=(), duration=60.0):
    """ASS БЕЗ караоке-субтитров: только тематическая плашка-заголовок.

    Стиль (прод-правка 2026-12-04): БЕЗ тёмного бокса — белый жирный текст
    с тёмной обводкой, ключевое слово ЖЁЛТЫМ («белый текст с жёлтым как
    было»), под текстом жёлтая полоска. Плашка стоит в середине кадра
    (title_y), скрыта на время показов рекламного баннера (skip —
    интервалы banner.plan_intervals). duration — длительность клипа (сек)."""
    global W, H
    W, H = int(width), int(height)
    y = title_y(W, H)
    ev = _title_events(title, float(duration or 60.0), y, skip)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(_title_head(W, H) + "\n".join(ev) + "\n")
    return path


def _hook_events(hook, dur, y):
    """Крючок (legacy-караоке): тёмный текст в белом скруглённом боксе."""
    f, size = _Font.get(), HOOK["size"]
    words = _clean(hook).split()
    if not words:
        return []
    lines = [" ".join(words)]
    if f.width(lines[0], size) > HOOK["max_w"] and len(words) > 1:
        cut = min(range(1, len(words)),
                  key=lambda i: max(f.width(" ".join(words[:i]), size),
                                    f.width(" ".join(words[i:]), size)))
        lines = [" ".join(words[:cut]), " ".join(words[cut:])]
    widest = max(f.width(l, size) for l in lines)
    if widest > HOOK["max_w"]:
        size = max(40, int(size * HOOK["max_w"] / widest))
        widest = max(f.width(l, size) for l in lines)
    line_h = f.em(size) * 1.16
    bw, bh = widest + 2 * HOOK["pad_x"], line_h * len(lines) + 2 * HOOK["pad_y"]
    x0, y0, r = (W - bw) / 2, y - bh / 2, min(HOOK["radius"], bh / 2)
    x1, y1 = x0 + bw, y0 + bh
    box = _round_rect(x0, y0, x1, y1, r)
    span = "%s,%s" % (_ts(0), _ts(dur))
    ev = [f"Dialogue: 3,{span},Hook,,0,0,0,,{{\\an7\\pos(0,0)\\fad(160,0)"
          f"\\c&H{HOOK['box']}&\\p1}}{box}{{\\p0}}"]
    for i, line in enumerate(lines):
        cy = y - line_h * (len(lines) - 1) / 2 + i * line_h - f.cap_shift(size)
        ev.append(f"Dialogue: 4,{span},Hook,,0,0,0,,"
                  f"{{\\an5\\pos({W // 2},{cy:.0f})\\fad(160,0)\\fs{size}}}{line}")
    return ev


def build_ass(words, start, end, hook, style_name="bounce", highlight=(),
              hook_y=None, cap_y=None, width=W, height=H):
    """ASS с поп-караоке и плашкой-крючком. words — {"word","start","end"}."""
    global W, H
    W, H = width, height
    st = STYLES.get(str(style_name or "bounce").lower(), STYLES["bounce"])
    pk = [{"w": w.get("word") or w.get("w") or "",
           "s": float(w.get("start", w.get("s", 0)) or 0),
           "e": float(w.get("end", w.get("e", 0)) or 0)}
          for w in (words or [])]
    pk = [dict(w, s=w["s"] - CAPTION_LEAD, e=w["e"] - CAPTION_LEAD) for w in pk]
    strong = {_key(h) for h in (highlight or ()) if _key(h)}
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{st['font']},{st['size']},&H00{st['base']},&H00{st['base']},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,{st['outline']},0,5,0,0,0,1
Style: Hook,{HOOK['font']},{HOOK['size']},&H00{HOOK['ink']},&H00{HOOK['ink']},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    dur = max(0.1, float(end) - float(start))
    ev = _hook_events(hook or "", dur, hook_y if hook_y is not None else 300)
    f = _Font.get()
    inside = [dict(w, w=_clean(w["w"])) for w in pk
              if w["s"] >= float(start) - 0.05 and w["s"] < float(end)]
    inside = sorted((w for w in inside if w["w"]), key=lambda w: w["s"])
    for i, w in enumerate(inside[:-1]):
        w["e"] = max(w["s"], min(w["e"], inside[i + 1]["s"]))
    groups = _groups(inside, st["per"])
    for gi, g in enumerate(groups):
        g_start = max(0.0, g[0]["s"] - float(start))
        g_end = min(g[-1]["e"] + 0.25,
                    groups[gi + 1][0]["s"] if gi + 1 < len(groups)
                    else float(end)) - float(start)
        if g_end - g_start < 0.02:
            continue
        texts = []
        for x in g:
            t = re.sub(r"[.,;:]+$", "", x["w"])
            texts.append(t.upper() if st["upper"] else t)
        size = st["size"]
        gap = f.width("n n", size) - 2 * f.width("n", size) \
            + (2 * st["outline"] + 6) * size / st["size"]
        total = sum(f.width(t, size) for t in texts) + gap * (len(texts) - 1)
        if total > CAP_MAX_W:
            size = max(36, int(size * CAP_MAX_W / total))
            gap = f.width("n n", size) - 2 * f.width("n", size) \
                + (2 * st["outline"] + 6) * size / st["size"]
            total = sum(f.width(t, size) for t in texts) + gap * (len(texts) - 1)
        cy = (cap_y if cap_y is not None else H - 540) - f.cap_shift(size)
        x = (W - total) / 2
        for i, (w, t) in enumerate(zip(g, texts)):
            wd = f.width(t, size)
            p = max(104, min(st["pop"], 100 + int(2200 / max(wd, 1))))
            pos = f"\\an5\\pos({x + wd / 2:.0f},{cy:.0f})\\fs{size}"
            x += wd + gap
            a = max(g_start, w["s"] - float(start))
            b = (g[i + 1]["s"] - float(start)) if i + 1 < len(g) else g_end
            base = st["strong"] if _key(w["w"]) in strong else st["base"]
            if a - g_start >= 0.02:
                ev.append(f"Dialogue: 1,{_ts(g_start)},{_ts(a)},Cap,,0,0,0,,"
                          f"{{{pos}\\c&H{base}&}}{t}")
            if b - a >= 0.02:
                ev.append(f"Dialogue: 2,{_ts(a)},{_ts(b)},Cap,,0,0,0,,"
                          f"{{{pos}\\c&H{st['active']}&\\fscx94\\fscy94"
                          f"\\t(0,90,\\fscx{p}\\fscy{p})\\t(90,200,"
                          f"\\fscx{p - 5}\\fscy{p - 5})}}{t}")
            if g_end - b >= 0.02:
                ev.append(f"Dialogue: 1,{_ts(b)},{_ts(g_end)},Cap,,0,0,0,,"
                          f"{{{pos}\\c&H{base}&\\fscx{p - 5}\\fscy{p - 5}"
                          f"\\t(0,90,\\fscx100\\fscy100)}}{t}")
    return head + "\n".join(ev) + "\n"


def write_ass(words, path, width=W, height=H, hook="", style="bounce",
              highlight=(), layout="blur", src_w=16, src_h=9):
    """Собрать ASS в файл; layout/src_* — от макета 9:16 (blur/crop/split)."""
    global W, H
    W, H = int(width), int(height)
    hook_y, cap_y = geometry(src_w, src_h, layout)
    if words:
        last = words[-1]
        last_e = float(last.get("e", last.get("end", 0)) or 0.0)
    else:
        last_e = 60.0
    ass = build_ass(words, 0.0, last_e + 0.6,
                    hook, style, highlight, hook_y=hook_y, cap_y=cap_y,
                    width=width, height=height)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(ass)
    return path


# --- AI-ОТБОР МОМЕНТОВ (порт brain.py PeakCut на локальную Qwen) ------------

LOUD_MARK_MIN = 1.0        # окно с score заметно выше среднего помечается (LOUD)
MAX_TEXT_CHARS = 560       # обрезок транскрипта окна: контекст LLM 4096 (n_ctx)
MAX_LLM_WINDOWS = 10
SNAP_MAX_MOVE = 6.0        # макс сдвиг границы к фразе (сек) — не переписать окно
EDGE_TRIM_MAX = 15.0       # трим мёртвой тишины по краям окна — не больше


def _mmss(t):
    t = max(0, int(t))
    return "%d:%02d" % (t // 60, t % 60)


BRAIN_HEAD = (
    "Ты редактор вирусных шортсов по записям стримов (TikTok, Shorts, Reels). "
    "Ниже — нумерованные окна с транскриптом: строки вида [м:сс] — время от "
    "НАЧАЛА ОКНА. В каждом окне найди ЛУЧШУЮ ЗАКОНЧЕННУЮ ИСТОРИЮ, которая "
    "зацепит зрителя, никогда не видевшего этот стрим: смешной момент со "
    "смехом, фейл, клатч, рэж, шок, ССОРА/КОНФЛИКТ/разборки, ЗАНОС/ЗАВОЗ "
    "(крупный выигрыш, казино/ставки, камбэк в игре), горячее мнение или "
    "история с развязкой. Скучные диалоги, паузы, реклама — score 0.\n"
    "ГРАНИЦЫ ИСТОРИИ (t0/t1 в секундах ОТ НАЧАЛА ОКНА): t0 — начало ЗАВЯЗКИ "
    "(фраза, с которой тема становится понятной), t1 — конец РАЗВЯЗКИ/"
    "пунчлайна, когда эмоция улеглась. Зритель должен понять, с чего история "
    "началась и чем закончилась. ПРИВЯЗЫВАЙ t0 к времени [м:сс] ФРАЗЫ "
    "завязки, а t1 — к концу фразы развязки (конец фразы = начало следующей "
    "строки): история не должна начинаться и обрываться СЕРЕДИНЫ фразы.\n"
    "Ответ: ТОЛЬКО JSON-массив вида "
    '[{"i": номер_окна, "score": 0-100, "hook": "крючок до 55 знаков", '
    '"t0": 0.0, "t1": 60.0}] '
    "для ЛУЧШИХ окон (не более {n}).\n"
)


def _phrase_bounds(lines, dur):
    """Интервалы фраз [(a, b)] по таймингам Whisper (сек от начала окна):
    конец фразы = начало следующей; последняя — до конца окна (речь может
    тянуться). База для «никогда не резать середину фразы» (Prompt2Clip)."""
    ts = []
    for l in (lines or []):
        try:
            t = float(l.get("t") or 0)
        except (TypeError, ValueError):
            continue
        if " ".join(str(l.get("text") or "").split()):
            ts.append(max(0.0, t))
    if not ts:
        return []
    dur = max(1.0, float(dur or 0))
    ts.sort()
    ivs = []
    for i, a in enumerate(ts):
        b = ts[i + 1] if i + 1 < len(ts) else min(dur, a + 8.0)
        if b > a:
            ivs.append((a, b))
    return ivs


def _snap_bound(t0, t1, dur, lines):
    """Снап границ LLM к границам ФРАЗ: t0 — к началу фразы-контейнера,
    t1 — к её концу. Гарантия «клип начинается и заканчивается по фразам»
    даже когда мелкая LLM назвала границу на глаз. Сдвиг безграничным не
    бывает: граничный случай — фраза длинная, тогда сдвиг до её края всё
    равно меньше, чем оборванная мысль в клипе."""
    ivs = _phrase_bounds(lines, dur)
    if not ivs:
        return t0, t1
    for a, b in ivs:                       # t0 внутрь фразы — к её началу
        if a <= t0 < b:
            if t0 - a <= SNAP_MAX_MOVE:
                t0 = a
            break
    for a, b in ivs:                       # t1 внутрь фразы — к её концу
        if a < t1 <= b:
            if b - t1 <= SNAP_MAX_MOVE:
                t1 = b
            break
    return max(0.0, t0), min(float(dur), t1)


def _edge_trim(s, e, lines):
    """Детерминированный трим мёртвой тишины по краям окна (окно 60 c,
    стример заговорил на 6-й секунде и замолчал за 5 с до конца):
    клип начинается с ПЕРВОЙ фразы и заканчивается в конце ПОСЛЕДНЕЙ —
    начало и развязка не теряются, тишина по краям уходит. Трим
    ограничен EDGE_TRIM_MAX; короче 20 с историю не делаем."""
    dur = float(e) - float(s)
    if dur < 25.0:
        return s, e
    ivs = _phrase_bounds(lines, dur)
    if not ivs:
        return s, e
    first, last_end = ivs[0][0], ivs[-1][1]
    s2, e2 = s, e
    lead = first
    if EDGE_TRIM_MAX >= lead >= 0.5:
        s2 = s + lead
    tail = dur - last_end
    if EDGE_TRIM_MAX >= tail >= 0.5:
        e2 = s + last_end
    if e2 - s2 < 20.0:                     # не сделать историю короче 20 c
        return s, e
    return s2, e2


def _window_text(w):
    """Транскрипт окна для LLM: строки с таймингами [м:сс], если они есть
    (vod._rerank_by_transcript пишет "lines"); старый формат — голый текст."""
    lines = w.get("lines") or [] if isinstance(w, dict) else []
    if not lines:
        raw = w.get("text") if isinstance(w, dict) else w
        return " ".join(str(raw or "").split())
    parts = []
    for l in lines:
        try:
            t = _mmss(float(l.get("t") or 0))
        except (TypeError, ValueError):
            t = _mmss(0)
        txt = " ".join(str(l.get("text") or "").split())
        if txt:
            parts.append("[%s] %s" % (t, txt))
    return " ".join(parts)


def _fail_open(wins, texts, max_windows):
    """БЕЗ LLM: окна как были, но мёртвую тишину по краям детерминированно
    тримим (клип начинается с первой фразы, заканчивается в конце последней
    — начало истории и развязка не теряются). Порядок не трогаем."""
    out = []
    for i, (s, e, sc) in enumerate(wins):
        s2, e2 = float(s), float(e)
        if i < max_windows and i < len(texts):
            s2, e2 = _edge_trim(s2, e2, (texts[i] or {}).get("lines"))
        out.append((int(s2), int(e2), float(sc)))
    return out


def ai_moments(workdir, wins, ask_fn=None, max_windows=MAX_LLM_WINDOWS):
    """Отбор окон по смыслу + ГРАНИЦЫ ИСТОРИИ (t0/t1).

    moments.json (пишет vod._rerank_by_transcript) содержит транскрипты
    окон с таймингами фраз. Локальная Qwen читает их и возвращает score,
    крючок и границы законченной истории (t0 — завязка, t1 — развязка,
    секунды от начала окна). Окно обрезается по t0/t1, затем ГРАНИЦЫ
    СНАПЯТСЯ К ГРАНИЦАМ ФРАЗ (_snap_bound) и края окна тримятся от мёртвой
    тишины (_edge_trim) — клип начинает с начала фразы и заканчивается в
    конце фразы: «начатое и законченное» не зависит от точности мелкой
    LLM (прод 2026-12-04: «нарезаются моменты без смысла законченного и
    начатого»). Любая ошибка / кривой JSON — окна без LLM, но с тримом
    краёв (fail-open).
    """
    path = os.path.join(str(workdir), "moments.json")
    try:
        if not wins or not os.path.isfile(path):
            return wins
        with open(path, encoding="utf-8") as fh:
            meta = json.load(fh)
        texts = meta.get("windows") or []
        if not texts:
            return wins
        have_llm = True
        if ask_fn is None:
            try:
                import ai_caption
                ask_fn = ai_caption.ask
            except Exception:
                have_llm = False
        if not have_llm:
            return _fail_open(wins, texts, max_windows)
        hi = max(float(w[2]) for w in wins) or 1.0
        cands = []
        for i, w in enumerate(texts):
            if i >= min(len(wins), max_windows):
                break
            s, e, sc = wins[i][0], wins[i][1], float(wins[i][2])
            txt = _window_text(w)[:MAX_TEXT_CHARS]
            loud = " (LOUD)" if sc >= 0.6 * hi else ""
            cands.append({"i": i + 1, "s": s, "e": e, "sc": sc,
                          "line": "%d. [%s..%s]%s %s"
                                  % (i + 1, _mmss(s), _mmss(e), loud, txt)})
        prompt = BRAIN_HEAD.replace("{n}", str(min(8, len(cands)))) \
            + "\n".join(c["line"] for c in cands)
        raw = ""
        try:
            raw = str(ask_fn(prompt, max_tokens=320) or "")
        except Exception:
            raw = ""
        m = re.search(r"\[.*\]", raw, re.S)
        if not m:
            log.info("PeakCut-отбор: LLM без JSON (%s...) — трим краёв",
                     (raw[:60] or "пусто").replace("\n", " "))
            return _fail_open(wins, texts, max_windows)
        picks = json.loads(m.group(0))
        if not isinstance(picks, list):
            return _fail_open(wins, texts, max_windows)
        boost = {}
        hooks = {}
        bounds = {}                     # idx -> (t0, t1) — границы истории
        for p in picks:
            try:
                idx = int(p.get("i")) - 1
                if 0 <= idx < len(wins):
                    boost[idx] = max(0.0, min(100.0, float(p.get("score") or 0)))
                    hooks[idx] = _clean(p.get("hook") or "")[:80]
                    b0, b1 = p.get("t0"), p.get("t1")
                    if b0 is not None and b1 is not None:
                        b0, b1 = float(b0), float(b1)
                        if 0.0 <= b0 < b1:
                            bounds[idx] = (b0, b1)
            except Exception:
                continue
        if not boost:
            log.info("PeakCut-отбор: LLM не выбрала ни одного окна — трим краёв")
            return _fail_open(wins, texts, max_windows)
        ranked = []
        cut_n = snap_n = trim_n = 0
        for i, (s, e, sc) in enumerate(wins):
            ai = boost.get(i)
            ns = (5.0 + ai / 100.0 * 95.0) if ai is not None \
                else max(0.0, float(sc)) * 0.6
            s2, e2 = float(s), float(e)
            lines_i = (texts[i] or {}).get("lines") \
                if i < len(texts) else []
            b = bounds.get(i)
            if b is not None:
                # Обрезка окна до законченной истории (t0 завязка, t1 развязка)
                # со СНАПОМ к границам фраз: история начинается с начала фразы
                # и заканчивается в конце фразы — никогда посреди предложения.
                dur = e2 - s2
                t0 = min(max(0.0, b[0]), max(0.0, dur - 20.0))
                t1 = min(max(t0 + 20.0, b[1]), dur)
                t0s, t1s = _snap_bound(t0, t1, dur, lines_i)
                if (t0s, t1s) != (t0, t1):
                    snap_n += 1
                if dur >= 25.0 and (t0s >= 0.5 or t1s <= dur - 0.5):
                    s2, e2 = s2 + t0s, s2 + t1s
                    cut_n += 1
            else:
                s3, e3 = _edge_trim(s2, e2, lines_i)
                if (s3, e3) != (s2, e2):
                    s2, e2 = s3, e3
                    trim_n += 1
            ranked.append((int(s2), int(e2), ns))
        ranked.sort(key=lambda x: -float(x[2]))
        if hooks:
            for i, h in hooks.items():
                if i < len(texts) and h:
                    texts[i]["hook"] = h
            meta["windows"] = texts
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(meta, fh, ensure_ascii=False)
        log.info("PeakCut-отбор: LLM выбрала окна %s — порядок обновлён, "
                 "лучшее теперь на %d c; история вырезана по t0/t1 в %d "
                 "окнах (снап к фразам: %d, трим краёв: %d)",
                 sorted(i + 1 for i in boost), ranked[0][0], cut_n,
                 snap_n, trim_n)
        return ranked
    except Exception:
        log.exception("PeakCut-отбор упал — окна как были")
        return wins


# --- ХЭШТЕГИ (порт hashtags.py PeakCut + русские стоп-слова) ----------------

MOST, LEAST = 5, 3

STOP = set("""
about above after again against all also always among and another any anyone
anything are around because been before being between both but came can cannot
come could did does doing done dont down each else even ever every everyone
everything find first for from gave get gets getting give going gone gonna good
got great guys had has have having here him his how into its just keep kind
know last left let like little look looking made make makes many may maybe mean
more most much must myself need never next nobody not nothing now off okay once
one only onto other our out over own people put really right said same say says
see she should since some someone something still such sure take than that the
their them then there these they thing things think this those though through
time too took try under until upon use very want wanna was way we well went
were what when where whether which while who whole why will with without won
would yeah yes you your
я ты он она оно мы вы они мне тебя ему ей нам вам их меня тебя него неё них
нас вас свой своё всё все все все-таки был была было были будут будешь может
можно надо нужно нельзя есть это этот эта эти то что как так но а и же вот
короче да нет ну даже чтобы если когда там тут здесь очень ещё уже тоже тоже
типа блин вообще просто кто почему где потом сейчас сегодня вчера теперь зато
хотя разве ли не ли-ка скажи скажем знач значит воп щем вообще-то
реально буквально честно наверное вообще-то конкретно серьёзно полностью
бро мужик пацаны чат стрим видео клип лайф подписывайтесь донат донаты
""".split())

CATEGORY_TAGS = {"funny": "funny", "fail": "fails", "clutch": "clutch",
                 "rage": "rage", "shock": "shocking", "take": "hottake",
                 "story": "storytime", "смешно": "funny", "фейл": "fails"}
FILLER = ("shorts", "clips", "viral")
CHANNEL_NOISE = {"live", "official", "tv", "gaming", "clips", "channel",
                 "highlights", "youtube", "twitch", "kick", "tiktok", "stream"}
_WORD = re.compile(r"[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё0-9']{2,19}")
_TAG_IN_TEXT = re.compile(r"(?:^|\s)#\w+")


def _tag(s):
    t = re.sub(r"[^A-Za-zА-Яа-яЁё0-9]", "", str(s or "")).lower()[:30]
    return "" if len(t) < 3 or t.isdigit() or t in STOP else t


def channel_tag(uploader):
    words = [w for w in re.findall(r"[A-Za-zА-Яа-яЁё0-9]+", str(uploader or ""))
             if w.lower() not in CHANNEL_NOISE]
    t = _tag("".join(words))
    return t if 3 <= len(t) <= 25 else ""


def keywords(text, title="", count=2):
    raw = str(text or "").split()
    in_title = {w.lower() for w in _WORD.findall(str(title or ""))}
    score = {}
    for i, r in enumerate(raw):
        m = _WORD.search(r)
        if not m:
            continue
        w = m.group(0).strip("'").lower()
        if w in STOP or len(w) < 4 or not _tag(w):
            continue
        name = r[:1].isupper() and i > 0 and raw[i - 1][-1:] not in ".?!"
        score[w] = score.get(w, 0) + 1 + (2 if name else 0) \
            + (2 if w in in_title else 0)
    best = sorted((w for w in score if score[w] >= 2),
                  key=lambda w: (-score[w], -len(w), w))
    return best[:count]


def make_hashtags(text="", title="", uploader="", category="other",
                  ai_tags=(), limit=MOST):
    """3-5 хэштегов из реального контента, без нейросети — мгновенно."""
    out = []

    def add(t):
        t = _tag(t)
        if t and t not in out and len(out) < limit:
            out.append(t)

    add(channel_tag(uploader))
    for t in list(ai_tags or [])[:2]:
        add(t)
    for t in keywords(text, title):
        add(t)
    add(CATEGORY_TAGS.get(str(category or "").lower(), ""))
    for t in FILLER:
        if len(out) < LEAST:
            add(t)
    return out
