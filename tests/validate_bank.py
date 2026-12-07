#!/usr/bin/env python3
"""Валидатор банка вопросов. Запуск: python3 tests/validate_bank.py

Проверяет исходники data/raw/*.json и собранный банк app/questions.json:
структуру, уникальность, заполненность разборов и источников, отсутствие заглушек,
распределение правильных ответов, согласованность сборки с исходниками.
Код выхода 1, если есть проблемы.
"""
import json
import os
import random
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(ROOT, "data", "raw")
GENERATED = os.path.join(ROOT, "app", "questions.json")

CATEGORIES = {
    "general": ("📘", "Общие положения"),
    "kadry": ("🗂", "Кадровая работа"),
    "pay": ("💰", "Денежное довольствие"),
    "social": ("🛡️", "Социальные гарантии"),
    "pensii": ("🏠", "Пенсии и жильё"),
    "discipline": ("⚖️", "Дисциплинарный устав"),
    "ustavy": ("📖", "Уставы"),
    "oborona": ("🎖️", "Оборона и защита информации"),
    "pravo": ("📕", "Ответственность военнослужащих"),
}
MIN_EXPLAIN = 15
PLACEHOLDERS = ("todo", "???", "заглушка", "текст вопроса", "lorem ipsum", "xxx")


def norm(text):
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def fix_problems(problems, where, cond, what):
    if not cond:
        problems.append("%s: %s" % (where, what))


def check_question_list(problems, where, questions, seen_ids, seen_texts):
    for q in questions:
        qid = q.get("id")
        fix_problems(problems, where, isinstance(qid, str) and bool(qid), "вопрос без id")
        if qid:
            fix_problems(problems, where, qid not in seen_ids, "повтор id %r" % qid)
            seen_ids.add(qid)

        text = str(q.get("q") or "").strip()
        fix_problems(problems, "%s/%s" % (where, qid), len(text) >= 10,
                     "текст вопроса короче 10 символов")
        nt = norm(text)
        if nt:
            fix_problems(problems, "%s/%s" % (where, qid), nt not in seen_texts,
                         "повторяющийся текст вопроса")
            seen_texts.add(nt)
        fix_problems(problems, "%s/%s" % (where, qid),
                     not any(p in norm(text) for p in PLACEHOLDERS),
                     "в тексте вопроса заглушка")

        opts = q.get("options")
        fix_problems(problems, "%s/%s" % (where, qid),
                     isinstance(opts, list) and len(opts) == 4,
                     "вариантов не 4")
        if isinstance(opts, list):
            for i, o in enumerate(opts):
                fix_problems(problems, "%s/%s" % (where, qid),
                             isinstance(o, str) and len(o.strip()) >= 1,
                             "пустой вариант %d" % (i + 1))
                fix_problems(problems, "%s/%s" % (where, qid),
                             not any(p in norm(o) for p in PLACEHOLDERS),
                             "в варианте %d заглушка" % (i + 1))
            fix_problems(problems, "%s/%s" % (where, qid),
                         len({norm(o) for o in opts}) == len(opts),
                         "варианты ответа повторяются")

        ans = q.get("answer")
        fix_problems(problems, "%s/%s" % (where, qid),
                     isinstance(ans, int) and not isinstance(ans, bool) and 0 <= ans < 4,
                     "answer должен быть int 0..3")

        lvl = q.get("level", 1)
        fix_problems(problems, "%s/%s" % (where, qid),
                     isinstance(lvl, int) and not isinstance(lvl, bool) and lvl in (1, 2, 3),
                     "level должен быть 1, 2 или 3")

        explain = str(q.get("explain") or "").strip()
        fix_problems(problems, "%s/%s" % (where, qid),
                     len(explain) >= MIN_EXPLAIN, "разбор пустой или короткий")
        src = str(q.get("source") or "").strip()
        fix_problems(problems, "%s/%s" % (where, qid), len(src) >= 5,
                     "пустой источник нормы")
        if src:
            fix_problems(problems, "%s/%s" % (where, qid),
                         not any(p in norm(src) for p in PLACEHOLDERS),
                         "в источнике заглушка")


def main():
    problems = []
    raw_total = 0
    raw_by_qid = {}
    raw_bank = {}

    for cid, (icon, title) in CATEGORIES.items():
        path = os.path.join(RAW, cid + ".json")
        if not os.path.exists(path):
            problems.append("нет файла %s" % os.path.relpath(path, ROOT))
            continue
        try:
            data = json.load(open(path, encoding="utf-8"))
        except Exception as e:  # noqa: BLE001 - нужен понятный отчёт
            problems.append("%s: не читается JSON (%s)" % (os.path.basename(path), e))
            continue

        fix_problems(problems, cid, data.get("id") == cid, "id категории не совпадает")
        fix_problems(problems, cid, str(data.get("title") or "").strip() == title,
                     "title категории ожидался %r" % title)
        docs = data.get("docs")
        fix_problems(problems, cid, isinstance(docs, list) and bool(docs), "нет документов")
        if not isinstance(docs, list):
            continue

        for doc in docs:
            did = doc.get("id")
            where = "%s/%s" % (cid, did)
            for field in ("id", "title", "short", "questions"):
                fix_problems(problems, where, field in doc, "у документа нет поля %r" % field)
            label = str(doc.get("label") or "").strip()
            fix_problems(problems, where, bool(label),
                         "у документа нет label (чей документ, номер и дата)")
            fix_problems(problems, where, "№" in label and " от " in label,
                         "label должен содержать номер и дату: «Приказ МО РФ № 444 от 29.02.2012»")
            if doc.get("repealed") is True:
                fix_problems(problems, where, bool(str(doc.get("replaced_by") or "").strip()),
                             "у утратившего силу документа нет replaced_by")
            else:
                red = str(doc.get("redaction") or "").strip()
                fix_problems(problems, where,
                             re.match(r"^ред\. от \d{2}\.\d{2}\.\d{4}$", red) is not None,
                             "redaction должен быть «ред. от ДД.ММ.ГГГГ»")
            url = str(doc.get("url") or "").strip()
            fix_problems(problems, where, bool(url) and url.startswith("https://"),
                         "у документа нет https-ссылки на исходник (url)")
            summary = str(doc.get("summary") or "").strip()
            fix_problems(problems, where, len(summary) >= 80,
                         "у документа нет выжимки (summary, минимум 80 символов)")
            kp = doc.get("key_points")
            fix_problems(problems, where,
                         isinstance(kp, list) and len(kp) >= 3
                         and all(isinstance(k, str) and len(k.strip()) >= 10 for k in kp),
                         "у документа нужен список key_points (минимум 3 пункта)")
            qs = doc.get("questions") or []
            fix_problems(problems, where, isinstance(qs, list) and bool(qs),
                         "у документа нет вопросов")
            if isinstance(qs, list):
                for q in qs:
                    if isinstance(q, dict) and q.get("id"):
                        raw_by_qid[q["id"]] = q
                raw_total += len(qs)
                raw_bank.setdefault(cid, []).extend(qs)

    seen_ids = set()
    seen_texts = set()
    for cid in CATEGORIES:
        check_question_list(problems, cid, raw_bank.get(cid, []), seen_ids, seen_texts)

    # ---- собранный банк -----------------------------------------------------
    if not os.path.exists(GENERATED):
        problems.append("нет собранного банка app/questions.json — запусти tools/build.sh")
        bank = None
    else:
        try:
            bank = json.load(open(GENERATED, encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            problems.append("app/questions.json не читается: %s" % e)
            bank = None

    if bank is not None:
        cats = bank.get("categories") or []
        fix_problems(problems, "bank", len(cats) == len(CATEGORIES),
                     "категорий в банке %d, ждали %d" % (len(cats), len(CATEGORIES)))
        fix_problems(problems, "bank", bank.get("total") == raw_total,
                     "total в банке (%s) != сумма исходников (%d)"
                     % (bank.get("total"), raw_total))
        got_ids = {c.get("id") for c in cats}
        fix_problems(problems, "bank", got_ids == set(CATEGORIES),
                     "id категорий в банке: %s" % sorted(got_ids))
        for c in cats:
            cid = c.get("id")
            if cid not in CATEGORIES:
                continue
            icon, title = CATEGORIES[cid]
            fix_problems(problems, "bank/%s" % cid, c.get("icon") == icon, "неверная иконка")
            fix_problems(problems, "bank/%s" % cid, c.get("title") == title, "неверный title")
            fix_problems(problems, "bank/%s" % cid,
                         (c.get("docs") or []) and all(d.get("questions") for d in c["docs"]),
                         "пустой документ в собранном банке")

        got = []
        for c in cats:
            cid = c.get("id")
            for d in c.get("docs") or []:
                fix_problems(problems, "bank/%s/%s" % (cid, d.get("id")),
                             bool(d.get("label")), "в собранном банке нет label документа")
                for q in d.get("questions") or []:
                    got.append(q)
        fix_problems(problems, "bank", len(got) == raw_total,
                     "вопросов в банке %d, в исходниках %d" % (len(got), raw_total))
        for q in got:
            for _f in ("q", "explain", "source", "options"):
                _v = q.get(_f)
                _s = " ".join(map(str, _v)) if isinstance(_v, list) else str(_v or "")
                fix_problems(problems, "bank/%s" % q.get("id"),
                             not re.search(r"https?://", _s),
                             "в тексте вопроса внешняя ссылка вместо текста")

        for q in got:
            qid = q.get("id")
            fix_problems(problems, "bank/%s" % qid, qid in raw_by_qid,
                         "вопрос есть в банке, но нет в исходниках")
            fix_problems(problems, "bank/%s" % qid,
                         len(q.get("options") or []) == 4 and isinstance(q.get("answer"), int)
                         and 0 <= q["answer"] < 4, "варианты/answer повреждены")
            fix_problems(problems, "bank/%s" % qid, bool(q.get("explain")),
                         "в банке пустой разбор")
            # варианты в банке — перемешанные варианты исходника, а answer указывает на тот же текст
            src = raw_by_qid.get(qid)
            if src and len(q.get("options") or []) == 4 and isinstance(q.get("answer"), int) \
                    and 0 <= q["answer"] < 4 and len(src.get("options") or []) == 4:
                want = norm(src["options"][src["answer"]])
                got_ans = norm(q["options"][q["answer"]])
                fix_problems(problems, "bank/%s" % qid, want == got_ans,
                             "answer указывает не на верный вариант")
                fix_problems(problems, "bank/%s" % qid,
                             {norm(o) for o in q["options"]} == {norm(o) for o in src["options"]},
                             "набор вариантов не совпадает с исходником")

        # распределение правильных ответов: без перекоса
        ans_all = [q.get("answer") for q in got if isinstance(q.get("answer"), int)]
        if ans_all:
            share = max(ans_all.count(i) for i in range(4)) / float(len(ans_all))
            fix_problems(problems, "bank", share <= 0.40,
                         "перекос правильных ответов: %.0f%% на одной позиции" % (share * 100))

    # ---- отчёт -------------------------------------------------------------
    if problems:
        print("ПРОБЛЕМЫ В БАНКЕ (%d):" % len(problems))
        for p in problems[:60]:
            print(" - " + p)
        if len(problems) > 60:
            print(" ... и ещё %d" % (len(problems) - 60))
        return 1

    print("банк в порядке: %d вопросов, %d категорий, %d документов"
          % (raw_total, len(CATEGORIES),
             sum(len(json.load(open(os.path.join(RAW, c + ".json"), encoding="utf-8"))["docs"])
                 for c in CATEGORIES)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
