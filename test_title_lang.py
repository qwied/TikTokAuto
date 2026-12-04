# -*- coding: utf-8 -*-
"""Языковой гейт заголовков (порядок пользователя 2026-12-04: «почему тема
на английском, а не на русском») и чистка названий стрима для плашки."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ai_caption  # noqa: E402


def test_cyr_ratio():
    assert ai_caption.cyr_ratio("ИЗОЛЯЦИЯ ДЕНЬ 19") == 1.0
    assert ai_caption.cyr_ratio("MOUZ 1:0 NEMIGA BO3") == 0.0
    # «Стример работает, а Nemiga — это настоящий» — русский доминирует
    assert ai_caption.cyr_ratio("Стример работает, а Nemiga — это настоящий") > 0.7
    assert ai_caption.cyr_ratio("") == 0.0


def test_clean_stream_title_junk():
    # !команды и сегменты после «|» — мусор, на плашку не попадает
    assert ai_caption.clean_stream_title(
        "ИЗОЛЯЦИЯ ДЕНЬ 19 | !tg !donate !winline !ggse") == "ИЗОЛЯЦИЯ ДЕНЬ 19"
    # URL режется ДО разреза по «//» — не оставляет «https»
    assert "https" not in ai_caption.clean_stream_title(
        "НАСРАЛ 2026. День 4 !cock https://t.me/fakerstream")
    # счёт и скобки — прочь
    t = ai_caption.clean_stream_title("[MAJOR] MOUZ [1:0] NEMIGA | BO3")
    assert "[" not in t and "1:0" not in t


def test_make_title_english_fallback_banned():
    # латинское название турнира НЕ попадает в заголовок: берём
    # запасной тематический русский
    out = ai_caption.make_title("", fallback="[MAJOR] MOUZ [1:0] NEMIGA | BO3")
    assert out and ai_caption.cyr_ratio(out) >= 0.9
    # русское название стрима проходит (после чистки)
    out2 = ai_caption.make_title("", fallback="ИЗОЛЯЦИЯ ДЕНЬ 19 | !tg !donate")
    assert out2.startswith("ИЗОЛЯЦИЯ ДЕНЬ 19")


def test_make_title_uses_transcript_phrase():
    t = ("болтовня болтовня. ОН РЕАЛЬНО ЗАНЁС, все в шоке. дальше больше "
         "разговоров")
    out = ai_caption.make_title(t, fallback="ник")
    assert out == "ОН РЕАЛЬНО ЗАНЁС, все в шоке"


def test_clean_title_hanging_tail():
    # «занёс на» — оборванный предлог дотирается
    out = ai_caption.make_title("он реально занёс на х1000 вчера вечером",
                                fallback="ник")
    assert not out.rstrip().endswith((" на", " в", " и", " а", " но", " что",
                                      " как", " это"))
    # заголовок с большой буквы
    assert out[0].isupper()


def test_generic_titles_varied_and_russian():
    seen = {ai_caption.generic_title(s) for s in ("a", "b", "c", "d", "e",
                                                  "f", "g", "h")}
    assert len(seen) > 1                       # не один и тот же
    for t in seen:
        assert ai_caption.cyr_ratio(t) == 1.0


def test_ok_llm_title_gates():
    assert ai_caption._ok_llm_title("Он не ожидал ТАКОГО от неё")
    assert not ai_caption._ok_llm_title("He did not expect this moment")
    assert not ai_caption._ok_llm_title("коротко")
    assert not ai_caption._ok_llm_title("Стример работает, а это")
    # полу-английский перевод не проходит
    assert not ai_caption._ok_llm_title("The streamer is working now")


if __name__ == "__main__":
    import pathlib
    import tempfile
    for name, fn in sorted({k: v for k, v in globals().items()
                            if k.startswith("test_")}.items()):
        try:
            fn(pathlib.Path(tempfile.mkdtemp()))   # тесты с tmp_path
        except TypeError:
            fn()                                    # тесты без аргументов
        print("OK", name)
    print("all ok")
