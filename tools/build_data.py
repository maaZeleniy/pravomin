#!/usr/bin/env python3
"""Собрать банк вопросов приложения из data/raw/*.json в app/questions.json

Пишет:
  app/questions.json   банк вопросов (общий для мини-аппа и бота);
  app/standalone.html   автономная версия мини-аппа (банк и Telegram SDK внутри).
"""
import json
import os
import random
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = os.path.join(BASE, "data", "raw")
OUT = os.path.join(BASE, "app", "questions.json")

ORDER = [
    ("general", "📘", "Общие положения"),
    ("kadry", "🗂", "Кадровая работа"),
    ("pay", "💰", "Денежное довольствие"),
    ("social", "🛡️", "Социальные гарантии"),
    ("pensii", "🏠", "Пенсии и жильё"),
    ("discipline", "⚖️", "Дисциплинарный устав"),
    ("ustavy", "📖", "Уставы"),
    ("oborona", "🎖️", "Оборона и защита информации"),
    ("pravo", "📕", "Ответственность военнослужащих"),
]

ICONS = {cid: icon for cid, icon, _t in ORDER}
TITLES = {cid: title for cid, _i, title in ORDER}

REQUIRED_DOC = ("id", "title", "short", "questions")
REQUIRED_Q = ("id", "q", "options", "answer", "explain", "source")


def load_category(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    cid = data["id"]
    if cid not in TITLES:
        raise SystemExit(f"{path}: неизвестная категория {cid!r}")
    data.setdefault("title", TITLES[cid])
    seen = set()
    for doc in data["docs"]:
        for field in REQUIRED_DOC:
            if field not in doc:
                raise SystemExit(f"{path}: у документа нет поля {field!r}")
        if not doc["questions"]:
            raise SystemExit(f"{path}: пустой документ {doc['id']!r}")
        for q in doc["questions"]:
            for field in REQUIRED_Q:
                if field not in q:
                    raise SystemExit(f"{path}: в вопросе нет поля {field!r}")
            if q["id"] in seen:
                raise SystemExit(f"{path}: повтор id {q['id']!r}")
            seen.add(q["id"])
            if len(q["options"]) != 4:
                raise SystemExit(f"{path}: {q['id']}: не 4 варианта")
            if not (isinstance(q["answer"], int) and 0 <= q["answer"] < 4):
                raise SystemExit(f"{path}: {q['id']}: answer вне диапазона")
            q["options"] = [str(x).strip() for x in q["options"]]
            q.setdefault("explain", "")
            q.setdefault("source", "")
            q.setdefault("level", 1)
            if not (isinstance(q["level"], int) and q["level"] in (1, 2, 3)):
                raise SystemExit(f"{path}: {q['id']}: level должен быть 1, 2 или 3")
            # Детерминированно перемешиваем варианты, чтобы верный ответ
            # не стоял всегда на одной позиции (в JSON его позиция из автора).
            pairs = list(enumerate(q["options"]))
            correct = q["answer"]
            random.Random("shuffle:" + q["id"]).shuffle(pairs)
            q["options"] = [opt for _, opt in pairs]
            q["answer"] = next(i for i, (src, _) in enumerate(pairs) if src == correct)
    data["title"] = TITLES[cid]
    data["icon"] = ICONS[cid]
    return data


def main():
    check_only = "--check" in sys.argv
    categories = []
    total = 0
    for cid, _icon, _title in ORDER:
        path = os.path.join(RAW, cid + ".json")
        if not os.path.exists(path):
            print(f"[skip] нет файла {path}")
            continue
        cat = load_category(path)
        n = sum(len(d["questions"]) for d in cat["docs"])
        total += n
        print(f"[ok] {cid}: {n} вопросов, документов {len(cat['docs'])}")
        categories.append(cat)
    if check_only:
        print("проверка пройдена, всего", total)
        return
    if not categories:
        raise SystemExit("нет ни одной категории")
    out = {
        "version": 1,
        # только дата: сборка воспроизводима в пределах дня
        "generated": time.strftime("%Y-%m-%d"),
        "total": total,
        "categories": categories,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"записано {OUT}: {total} вопросов, {os.path.getsize(OUT)} байт")

    # автономная версия мини-аппа (банк вопросов встроен в HTML) —
    # её можно положить на любой статический хостинг без API
    index_html = os.path.join(BASE, "app", "index.html")
    if os.path.exists(index_html):
        with open(index_html, encoding="utf-8") as f:
            html = f.read()
        marker = "<script>\n(function(){"
        inject = ("<script>\nwindow.__QUESTIONS__ = "
                  + json.dumps(out, ensure_ascii=False).replace("</", "<\\/")
                  + ";\n</script>\n")
        if marker in html:
            html = html.replace(marker, inject + marker, 1)
            # встроить Telegram SDK, чтобы мини-апп грузился одним запросом
            sdk_path = os.path.join(BASE, "app", "telegram-web-app.js")
            if os.path.exists(sdk_path):
                with open(sdk_path, encoding="utf-8") as f:
                    sdk = f.read()
                html = html.replace(
                    '<script src="telegram-web-app.js"></script>',
                    "<script>\n" + sdk + "\n</script>", 1)
            standalone = os.path.join(BASE, "app", "standalone.html")
            with open(standalone, "w", encoding="utf-8") as f:
                f.write(html)
            print(f"записано {standalone}: {os.path.getsize(standalone)} байт")
        else:
            print("[warn] не найден маркер вставки в index.html, standalone не собран")


if __name__ == "__main__":
    main()
