# -*- coding: utf-8 -*-
"""Тесты плашки-заголовка (стиль title, «не надо субтитров») и границ
истории t0/t1 в peakcut.ai_moments (просьба пользователя 2026-12-04).

1) Караоке-субтитров в ASS нет вовсе — только события Title.
2) Плашка скрыта, пока играет рекламный баннер (skip-интервалы).
3) ai_moments режет окно по границам ЗАКОНЧЕННОЙ истории от LLM
   (приём Prompt2Clip «smart clip boundaries, never cut mid-sentence»).
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import peakcut  # noqa: E402


def _ts_seconds(stamp):
    h, m, rest = stamp.split(":")
    return int(h) * 3600 + int(m) * 60 + float(rest)


def _spans(txt):
    body = txt.split("[Events]", 1)[1]
    out = []
    for line in body.splitlines():
        if not line.startswith("Dialogue:"):
            continue
        parts = line.split(",")
        out.append((_ts_seconds(parts[1]), _ts_seconds(parts[2])))
    return out


def test_title_ass_no_karaoke(tmp_path):
    p = str(tmp_path / "title.ass")
    peakcut.write_title_ass(p, "Он не ожидал ТАКОГО от неё",
                            width=1080, height=1920, duration=60.0)
    txt = open(p, encoding="utf-8").read()
    assert "Style: Title" in txt
    assert "Dialogue:" in txt
    assert "Cap," not in txt            # караоке-строк нет вовсе
    assert "Hook," not in txt
    assert "не ожидал" in txt
    assert _spans(txt), "события плашки обязаны быть"
    for a, b in _spans(txt):            # баннера нет — виден весь клип
        assert (a, b) == (0.0, 60.0)


def test_title_hidden_during_banner(tmp_path):
    p = str(tmp_path / "title.ass")
    peakcut.write_title_ass(p, "Вот это занос", width=1080, height=1920,
                            duration=60.0, skip=[(25.0, 35.0)])
    txt = open(p, encoding="utf-8").read()
    spans = _spans(txt)
    assert spans, "плашка должна быть видна вне баннера"
    for a, b in spans:
        assert not (a < 35.0 and b > 25.0), "плашка попала на показ баннера"
    assert any(a <= 25.0 for a, _b in spans)      # до баннера
    assert any(b >= 35.0 for _a, b in spans)      # и после него


def test_title_y_middle_below_cam_strip():
    # вертикальный клип: чуть ниже разделителя split (36% кадра)
    assert peakcut.title_y(1080, 1920) == int(1920 * 0.385)
    # горизонтальный клип: ниже центра
    assert peakcut.title_y(1920, 1080) == int(1080 * 0.55)


def test_ai_moments_story_bounds(tmp_path):
    wins = [(100.0, 160.0, 1.0), (300.0, 360.0, 0.5)]
    meta = {"windows": [
        {"i": 0, "s": 100, "e": 160, "score": 1.0, "text": "",
         "lines": [{"t": 0.0, "text": "Смотрите, что сейчас будет"},
                   {"t": 12.0, "text": "Да ладно, он реально занёс"},
                   {"t": 45.0, "text": "Ладно, идём дальше"}]},
        {"i": 1, "s": 300, "e": 360, "score": 0.5, "text": "болтовня"}]}
    with open(tmp_path / "moments.json", "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False)
    seen = {}

    def ask(prompt, max_tokens=200):
        seen["p"] = prompt
        return ('[{"i": 1, "score": 90, "hook": "Вот это занос", '
                '"t0": 10.0, "t1": 50.0}]')

    out = peakcut.ai_moments(str(tmp_path), wins, ask_fn=ask)
    # окно обрезано по границам истории: t0=10 как назвала LLM (сдвиг к
    # началу фразы (0,12) невозможен — 10 c > SNAP_MAX_MOVE), t1=50 СНАПНУТ
    # к концу фразы (45..53) — клип не обрывается посреди фразы: 100+10..153
    assert out[0][0] == 110 and out[0][1] == 153
    assert "[0:12]" in seen["p"]        # тайминги фраз дошли до LLM
    meta2 = json.load(open(tmp_path / "moments.json", encoding="utf-8"))
    assert meta2["windows"][0]["hook"] == "Вот это занос"


def test_ai_moments_snap_to_phrase(tmp_path):
    # LLM назвала границу посреди фразы: t0 снапится к НАЧАЛУ фразы,
    # t1 — к её КОНЦУ (клип «начат и закончен», не «с середины»)
    wins = [(100.0, 160.0, 1.0)]
    meta = {"windows": [{"i": 0, "s": 100, "e": 160, "score": 1.0,
                         "text": "",
                         "lines": [{"t": 0.0, "text": "Смотрите"},
                                   {"t": 10.0, "text": "Он занёс"},
                                   {"t": 40.0, "text": "Все в шоке"}]}]}
    with open(tmp_path / "moments.json", "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False)

    def ask(prompt, max_tokens=200):
        return '[{"i": 1, "score": 90, "hook": "х", "t0": 12.0, "t1": 44.0}]'

    out = peakcut.ai_moments(str(tmp_path), wins, ask_fn=ask)
    # t0=12 внутри фразы (10,40) -> снап к 10; t1=44 внутри (40,48) -> к 48
    assert out[0][0] == 110 and out[0][1] == 148


def test_ai_moments_edge_trim_no_llm(tmp_path):
    # LLM недоступна/без JSON: детерминированный трим мёртвой тишины —
    # окно начинается с ПЕРВОЙ фразы и заканчивается в конце последней
    wins = [(100.0, 160.0, 1.0)]
    meta = {"windows": [{"i": 0, "s": 100, "e": 160, "score": 1.0,
                         "text": "",
                         "lines": [{"t": 6.0, "text": "Начало темы"},
                                   {"t": 30.0, "text": "Развязка"}]}]}
    with open(tmp_path / "moments.json", "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False)

    def ask(prompt, max_tokens=200):
        return "не JSON вовсе"

    out = peakcut.ai_moments(str(tmp_path), wins, ask_fn=ask)
    # первая фраза на 6 c -> старт 106; конец последней фразы 30+8=38 -> хвост
    # тишины 22 c > EDGE_TRIM_MAX(15) -> НЕ тримим (только старт подрезан)
    assert out[0][0] == 106 and out[0][1] == 160


def test_ai_moments_bad_bounds_kept(tmp_path):
    wins = [(100.0, 160.0, 1.0)]
    meta = {"windows": [{"i": 0, "s": 100, "e": 160, "score": 1.0,
                         "text": "болтовня", "lines": []}]}
    with open(tmp_path / "moments.json", "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False)

    def ask(prompt, max_tokens=200):
        return '[{"i": 1, "score": 90, "hook": "х", "t0": 50.0, "t1": 10.0}]'

    out = peakcut.ai_moments(str(tmp_path), wins, ask_fn=ask)
    assert (out[0][0], out[0][1]) == (100, 160)


def test_window_text_legacy_and_lines():
    assert peakcut._window_text({"text": "  был  занос  "}) == "был занос"
    assert peakcut._window_text("голый текст") == "голый текст"
    w = {"lines": [{"t": 61.0, "text": "поздняя фраза"}],
         "text": "резерв"}
    assert peakcut._window_text(w) == "[1:01] поздняя фраза"


if __name__ == "__main__":
    import pathlib
    import tempfile
    for name, fn in sorted({k: v for k, v in globals().items()
                            if k.startswith("test_")}.items()):
        with tempfile.TemporaryDirectory() as td:
            try:
                fn(pathlib.Path(td))       # тесты с tmp_path
            except TypeError:
                fn()                       # тесты без аргументов
        print("OK", name)
    print("all ok")
