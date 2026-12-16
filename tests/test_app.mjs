#!/usr/bin/env node
/**
 * Смоук-тест мини-аппа «Правовой минимум ВС РФ» на jsdom.
 *
 * Запуск:  node tests/test_app.mjs   (или npm run test:app)
 * Код выхода: 0 — всё зелёное, 1 — есть провалы.
 *
 * Что проверяется:
 *   1) прод-сборка dist/index.html: старт приложения, главная (6 категорий, версия 1.4.0,
 *      нет баннера превью), категория → список документов, раунд из 10 вопросов,
 *      разбор верного и неверного ответа, экран результата, «Что нового»,
 *      прогресс в localStorage в ключе pravomin_stats_v1:<uid>;
 *   2) превью-сборка dist/preview/index.html: баннер #pv-banner «ТЕСТОВАЯ СБОРКА»,
 *      версия *-dev, прогресс в ключах pravomin_preview_*, Supabase/fetch не вызывается;
 *   3) за прогон нет console.error, window.onerror и unhandledrejection.
 *
 * Сеть не используется: window.fetch — детерминированная заглушка со счётчиком,
 * внешние ресурсы jsdom не грузит. Telegram.WebApp подменяется моком (initData с user id=1).
 *
 * Полезно: PRAVOMIN_SKIP_BUILD=1 — не пересобирать dist;
 *          PRAVOMIN_TEST_VERBOSE=1 — печатать console.warn и предупреждения jsdom.
 */

import { existsSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const ROOT = fileURLToPath(new URL("..", import.meta.url));
const VERSION = readFileSync(path.join(ROOT, "VERSION"), "utf8").trim();
const PROD_HTML = "dist/index.html";
const PREVIEW_HTML = "dist/preview/index.html";
const ORIGIN = "https://maazeleniy.github.io/pravomin/";
const CATEGORIES = ["Служба и статус", "Уставы", "Денежное довольствие и выплаты", "Льготы, пенсии и жильё", "Оборона и защита информации", "Ответственность военнослужащих"];

let jsdom = null;
try {
  jsdom = await import("jsdom");
} catch (err) {
  console.error("Не найден jsdom — установите зависимости: cd " + ROOT + " && npm install");
  console.error(String((err && err.message) || err));
  process.exit(1);
}
const jsdomLib = jsdom && jsdom.default ? jsdom.default : jsdom;
const { JSDOM, VirtualConsole } = jsdomLib;

/* ───────────────────────── отчёт ───────────────────────── */

const failures = [];
const report = { checks: 0, prodNet: [], previewNet: [], cssWarnings: [], warnings: [] };
const globalRejections = [];
let currentScenario = "";

process.on("unhandledRejection", function (reason) {
  globalRejections.push(reason);
});

class Fail extends Error {}
function assert(cond, msg) {
  if (!cond) throw new Fail(msg);
}

function norm(s) {
  return String(s == null ? "" : s).replace(/\s+/g, " ").trim();
}
function snip(s, n) {
  const t = norm(s);
  const max = n || 400;
  return t.length > max ? t.slice(0, max) + "…" : t;
}
function indent(text, pad) {
  return String(text).split("\n").map(function (line) { return pad + line; }).join("\n");
}
function describeError(err) {
  if (err instanceof Fail) return err.message;
  if (err && err.stack) return String(err.stack);
  return String(err);
}
function formatConsoleArgs(args) {
  return args.map(function (a) {
    if (typeof a === "string") return a;
    if (a && typeof a === "object" && (a.stack || a.message)) return String(a.stack || a.message);
    try { return JSON.stringify(a); } catch (e) { return String(a); }
  }).join(" ");
}

async function step(name, fn) {
  try {
    await fn();
    report.checks += 1;
    console.log("  ✓ " + name);
    return true;
  } catch (err) {
    failures.push({ scenario: currentScenario, name: name, message: describeError(err) });
    console.log("  ✗ " + name);
    console.log(indent(describeError(err), "      "));
    return false;
  }
}

async function runSteps(steps) {
  for (let i = 0; i < steps.length; i++) {
    const ok = await step(steps[i][0], steps[i][1]);
    if (!ok) return false;
  }
  return true;
}

function note(text) {
  console.log("· " + text);
}

/* ───────────────────────── утилиты DOM ───────────────────────── */

function wait(ms) {
  return new Promise(function (resolve) { setTimeout(resolve, ms); });
}

async function waitFor(fn, what, timeoutMs) {
  const limit = timeoutMs || 5000;
  const started = Date.now();
  for (;;) {
    let ok = false;
    try { ok = !!fn(); } catch (e) { ok = false; }
    if (ok) return;
    if (Date.now() - started > limit) throw new Fail("не дождались за " + limit + " мс: " + what);
    await wait(20);
  }
}

function txt(el) {
  return el ? norm(el.textContent) : "";
}
function appOf(doc) {
  return doc.getElementById("app");
}
function appText(doc) {
  return txt(appOf(doc));
}
function counterText(doc) {
  return txt(doc.querySelector("#app .counter"));
}
function options(doc) {
  return Array.from(doc.querySelectorAll("#app .opt"));
}
function optionTexts(doc) {
  return options(doc).map(function (btn) {
    const keyEl = btn.querySelector(".key");
    const key = keyEl ? txt(keyEl) : "";
    let t = txt(btn);
    if (key && t.indexOf(key) === 0) t = t.slice(key.length).trim();
    return t;
  });
}
function findByOnclick(doc, re) {
  return Array.from(doc.querySelectorAll("#app [onclick]")).filter(function (el) {
    return re.test(el.getAttribute("onclick") || "");
  });
}
function cardByTitle(doc, title) {
  const cards = Array.from(doc.querySelectorAll("#app [onclick]"));
  const want = norm(title);
  for (let i = 0; i < cards.length; i++) {
    const nameEl = cards[i].querySelector(".name");
    if (nameEl && norm(nameEl.textContent) === want) return cards[i];
  }
  return null;
}
function clickEl(el, what) {
  assert(el, "не найден элемент: " + what);
  el.click();
}
/* главная: темы для повторения спрятаны под раскрываемым списком */
function topicsHead(doc) {
  const heads = findByOnclick(doc, /PV\.toggleCats\(/);
  assert(heads.length === 1, "на главной " + heads.length + " заголовков «Темы», ждали 1");
  return heads[0];
}
async function openTopics(doc) {
  const head = topicsHead(doc);
  if (head.getAttribute("aria-expanded") !== "true") {
    head.click();
    await wait(10);
  }
  const cards = findByOnclick(doc, /PV\.openCat\(/);
  assert(cards.length === CATEGORIES.length,
    "после раскрытия списка тем карточек категорий " + cards.length + ", ждали " + CATEGORIES.length);
  return cards;
}
function storageKeys(window) {
  const ls = window.localStorage;
  const out = [];
  for (let i = 0; i < ls.length; i++) out.push(ls.key(i));
  return out.filter(function (k) { return k != null; });
}
function readJson(window, key) {
  const raw = window.localStorage.getItem(key);
  if (raw == null) return null;
  try { return JSON.parse(raw); } catch (e) { return null; }
}
function assertIncludes(haystack, needle, what) {
  const h = String(haystack == null ? "" : haystack);
  const n = String(needle == null ? "" : needle);
  if (n && h.indexOf(n) >= 0) return;
  throw new Fail(
    what + "\nждали фрагмент: " + JSON.stringify(snip(n, 160)) +
    "\nфактический текст: " + JSON.stringify(snip(h, 200))
  );
}
function assertSameList(actual, expected, what) {
  const a = actual.map(norm).join(" || ");
  const e = expected.map(norm).join(" || ");
  if (a === e) return;
  throw new Fail(
    what + "\nждали: " + JSON.stringify(snip(e, 500)) +
    "\nфактически: " + JSON.stringify(snip(a, 500))
  );
}
function assertCounter(doc, expectedTotal, what) {
  const raw = counterText(doc);
  const m = /^(\d+)\s*\/\s*(\d+)$/.exec(raw);
  assert(m, what + ": нет счётчика вопросов (ждали «1 / " + expectedTotal + "»), фактически: " + JSON.stringify(raw));
  assert(m[2] === String(expectedTotal),
    what + ": в раунде " + m[2] + " вопросов, ждали " + expectedTotal + " (счётчик: " + JSON.stringify(raw) + ")");
  return { index: Number(m[1]), total: Number(m[2]) };
}

/* ───────────────────────── банк вопросов ───────────────────────── */

function flattenBank(bank) {
  const out = [];
  const cats = (bank && bank.categories) || [];
  cats.forEach(function (c) {
    (c.docs || []).forEach(function (d) {
      (d.questions || []).forEach(function (q) {
        out.push({
          id: String(q.id),
          q: String(q.q),
          options: Array.isArray(q.options) ? q.options.map(String) : [],
          answer: Number(q.answer),
          explain: String(q.explain || ""),
          source: String(q.source || ""),
          catId: String(c.id),
          catTitle: String(c.title),
          docId: String(d.id),
          docShort: String(d.short || d.title || ""),
          docLabel: String(d.label || ""),
          docRedaction: String(d.redaction || ""),
          docUrl: String(d.url || ""),
          level: Number(q.level || 1),
          docRepealed: !!d.repealed,
          docReplacedBy: String(d.replaced_by || "")
        });
      });
    });
  });
  return out;
}

function findQuestion(flat, questionText) {
  const want = norm(questionText);
  for (let i = 0; i < flat.length; i++) {
    if (norm(flat[i].q) === want) return flat[i];
  }
  return null;
}

function findCategory(bank, title) {
  const cats = (bank && bank.categories) || [];
  for (let i = 0; i < cats.length; i++) {
    if (norm(cats[i].title) === norm(title)) return cats[i];
  }
  return null;
}

/* ───────────────────────── моки ───────────────────────── */

function createTelegramMock() {
  const calls = { ready: 0, expand: 0, events: [], haptic: [], links: [], header: [], background: [] };
  function noop() {}
  const mainButton = {
    setParams: noop, onClick: noop, offClick: noop, show: noop, hide: noop,
    setText: noop, enable: noop, disable: noop, showProgress: noop, hideProgress: noop,
    text: "", isVisible: false, isActive: true, isProgressVisible: false
  };
  const backButton = { onClick: noop, offClick: noop, show: noop, hide: noop, isVisible: false };
  const webapp = {
    initData: "query_id=SMOKE&user=" + encodeURIComponent(JSON.stringify({ id: 1, first_name: "Тест" })),
    initDataUnsafe: { user: { id: 1, first_name: "Тест" } },
    version: "7.10",
    platform: "android",
    colorScheme: "dark",
    themeParams: {
      bg_color: "#0f1115",
      secondary_bg_color: "#171a20",
      text_color: "#eef1f5",
      hint_color: "#8c94a3",
      link_color: "#5ea9ff",
      button_color: "#2f6ef7",
      button_text_color: "#ffffff"
    },
    isExpanded: false,
    viewportHeight: 800,
    viewportStableHeight: 800,
    ready: function () { calls.ready += 1; },
    expand: function () { calls.expand += 1; },
    close: noop,
    sendData: noop,
    enableClosingConfirmation: noop,
    disableVerticalSwipes: noop,
    onEvent: function (name, cb) {
      calls.events.push({ name: String(name), hasCallback: typeof cb === "function" });
    },
    offEvent: noop,
    openLink: function (url) { calls.links.push(String(url)); },
    openTelegramLink: function (url) { calls.links.push(String(url)); },
    setHeaderColor: function (c) { calls.header.push(String(c)); },
    setBackgroundColor: function (c) { calls.background.push(String(c)); },
    setBottomBarColor: noop,
    MainButton: mainButton,
    BackButton: backButton,
    SecondaryButton: mainButton,
    HapticFeedback: {
      impactOccurred: function (style) { calls.haptic.push("impact:" + style); },
      notificationOccurred: function (type) { calls.haptic.push("notify:" + type); },
      selectionChanged: function () { calls.haptic.push("selection"); }
    }
  };
  return { webapp: webapp, calls: calls };
}

/**
 * Мок ставится ДО скриптов страницы, но в dist встроен настоящий Telegram SDK:
 * он делает `window.Telegram.WebApp = WebApp` и перетёр бы мок. Поэтому window.Telegram
 * отдаётся через getter, а запись в Telegram/Telegram.WebApp тихо игнорируется.
 */
function installTelegram(window, webapp) {
  const root = {};
  function ignore() {}
  try {
    Object.defineProperty(root, "WebApp", {
      configurable: true,
      enumerable: true,
      get: function () { return webapp; },
      set: ignore
    });
    Object.defineProperty(window, "Telegram", {
      configurable: true,
      get: function () { return root; },
      set: ignore
    });
  } catch (e) {
    /* запасной путь: обычное присваивание (SDK может перетереть — тогда тест скажет об этом) */
    try {
      root.WebApp = webapp;
      window.Telegram = root;
    } catch (e2) { /* совсем не вышло — тест упадёт на проверке tg.ready() */ }
  }
}

function safeDefine(window, name, value) {
  try {
    window[name] = value;
  } catch (e) {
    try {
      Object.defineProperty(window, name, { configurable: true, writable: true, value: value });
    } catch (e2) { /* нечего делать */ }
  }
}

function createFetchMock() {
  const log = [];
  function responseFor(url) {
    let body = {};
    if (/questions\.json/.test(url)) {
      return { ok: false, status: 404, url: url };
    }
    if (/state_get/.test(url)) body = [{ state: null }];
    else if (/leaderboard/.test(url)) body = [];
    else if (/my_rank/.test(url)) body = 0;
    else if (/state_upsert/.test(url)) body = {};
    else if (/\/feedback/.test(url)) body = {};
    const text = JSON.stringify(body);
    return {
      ok: true,
      status: 200,
      statusText: "OK",
      url: url,
      headers: { get: function () { return "application/json"; } },
      json: function () { return Promise.resolve(body); },
      text: function () { return Promise.resolve(text); },
      clone: function () { return this; }
    };
  }
  function fetch(input, init) {
    const url = typeof input === "string" ? input : String((input && input.url) || input);
    log.push({
      url: url,
      method: (init && init.method) || "GET",
      body: init && init.body ? String(init.body) : ""
    });
    return Promise.resolve(responseFor(url));
  }
  return { fetch: fetch, log: log };
}

/* ───────────────────────── открытие сборки ───────────────────────── */

function openApp(relPath, setup) {
  const file = path.join(ROOT, relPath);
  const html = readFileSync(file, "utf8");
  const sink = { errors: [], warnings: [] };
  const net = createFetchMock();
  const tg = createTelegramMock();

  const virtualConsole = new VirtualConsole();
  virtualConsole.on("error", function () {
    sink.errors.push({ kind: "console.error", detail: formatConsoleArgs(Array.prototype.slice.call(arguments)) });
  });
  virtualConsole.on("warn", function () {
    report.warnings.push(formatConsoleArgs(Array.prototype.slice.call(arguments)));
  });
  virtualConsole.on("jsdomError", function (err) {
    const msg = String((err && err.message) || err);
    if (/could not parse css|stylesheet/i.test(msg)) {
      report.cssWarnings.push(msg);
      return;
    }
    sink.errors.push({
      kind: "jsdomError",
      detail: msg + (err && err.detail ? "\n" + String(err.detail.stack || err.detail) : "")
    });
  });

  const dom = new JSDOM(html, {
    url: ORIGIN,
    runScripts: "dangerously",
    pretendToBeVisual: true,
    virtualConsole: virtualConsole,
    beforeParse: function (window) {
      safeDefine(window, "scrollTo", function () {});
      safeDefine(window, "scroll", function () {});
      safeDefine(window, "open", function () { return null; });
      safeDefine(window, "matchMedia", function (query) {
        return {
          matches: false,
          media: String(query),
          onchange: null,
          addListener: function () {},
          removeListener: function () {},
          addEventListener: function () {},
          removeEventListener: function () {},
          dispatchEvent: function () { return false; }
        };
      });
      safeDefine(window, "fetch", net.fetch);
      installTelegram(window, tg.webapp);
      if (setup) setup(window, net);
      window.addEventListener("error", function (ev) {
        const msg = (ev && ev.message) || (ev && ev.error && ev.error.message) || String(ev);
        sink.errors.push({ kind: "window.error", detail: String(msg) });
      });
      window.addEventListener("unhandledrejection", function (ev) {
        const reason = ev && ev.reason;
        sink.errors.push({
          kind: "unhandledrejection",
          detail: String((reason && (reason.stack || reason.message)) || reason)
        });
      });
    }
  });

  return {
    dom: dom,
    window: dom.window,
    document: dom.window.document,
    html: html,
    file: file,
    sink: sink,
    net: net,
    tg: tg
  };
}

function closeApp(ctx) {
  try { ctx.window.close(); } catch (e) { /* уже закрыт */ }
}

async function waitForHome(ctx, where) {
  const doc = ctx.document;
  try {
    await waitFor(function () {
      const app = appOf(doc);
      return !!(app && !app.querySelector(".spin") && app.querySelector(".title"));
    }, "главный экран");
    await wait(60);
  } catch (err) {
    throw new Fail(
      (where || "главный экран") + " не появился: " + err.message +
      "\nсодержимое #app: " + JSON.stringify(snip(appText(doc), 300)) +
      "\nподсказка: «Загружаю вопросы…» / «Не удалось загрузить вопросы» — в сборке нет встроенного банка __QUESTIONS__"
    );
  }
}

/* какой ответ сейчас на экране + его данные из банка */
function currentQuestion(doc, flat) {
  const qEl = doc.querySelector("#app .q");
  assert(qEl, "на экране нет текста вопроса (#app .q)");
  const questionText = txt(qEl);
  assert(questionText.length > 10, "текст вопроса подозрительно короткий: " + JSON.stringify(snip(questionText)));
  const bankQ = findQuestion(flat, questionText);
  assert(bankQ, "вопрос с экрана не найден в банке вопросов: " + JSON.stringify(snip(questionText, 120)));
  return bankQ;
}

/* доиграть текущий раунд до экрана результата, выбирая первый вариант */
async function playQuizToResult(ctx) {
  const doc = ctx.document;
  let guard = 0;
  while (guard < 40) {
    guard += 1;
    const opts = options(doc);
    if (!opts.length) break;
    const free = opts.filter(function (o) { return !o.disabled; });
    if (free.length) {
      free[0].click();
      await wait(0);
      continue;
    }
    const nextBtn = doc.querySelector("#app .btn");
    if (!nextBtn) break;
    nextBtn.click();
    await wait(0);
  }
  const big = doc.querySelector("#app .big");
  assert(big, "после раунда нет экрана результата (не найден #app .big)");
  return txt(big);
}

/* ───────────────────────── сборка артефактов ───────────────────────── */

function buildArtifacts() {
  if (process.env.PRAVOMIN_SKIP_BUILD === "1") {
    note("сборка пропущена (PRAVOMIN_SKIP_BUILD=1)");
    return;
  }
  const res = spawnSync("bash", ["tools/build.sh", "--preview"], { cwd: ROOT, encoding: "utf8" });
  if (res.error) {
    console.warn("! tools/build.sh не запустился (" + res.error.message + ") — беру готовый dist");
    return;
  }
  if (res.status !== 0) {
    const tail = ((res.stdout || "") + (res.stderr || "")).trim().split("\n").slice(-10).join("\n");
    console.warn("! tools/build.sh завершился с кодом " + res.status + " — беру готовый dist");
    if (tail) console.warn(tail);
    return;
  }
  note("dist пересобран: bash tools/build.sh --preview");
}

/* ───────────────────────── сценарий: прод-сборка ───────────────────────── */

async function prodScenario() {
  currentScenario = "прод " + PROD_HTML;
  console.log("\n▶ " + currentScenario);
  const ctx = openApp(PROD_HTML);
  report.prodNet = ctx.net.log;
  const doc = ctx.document;
  const win = ctx.window;
  let flat = [];
  const seenIds = new Set();

  try {
    await runSteps([
      ["прод: страница загружена без исключений", async function () {
        assert(/<div id="app">/.test(ctx.html), "в " + PROD_HTML + " нет контейнера #app — это не та сборка");
        const bank = win.__QUESTIONS__;
        assert(bank && bank.categories && bank.categories.length > 0,
          "в сборке нет встроенного банка window.__QUESTIONS__ (приложение будет грузить questions.json по сети)");
        assert(bank.categories.length === CATEGORIES.length,
          "в банке " + bank.categories.length + " категорий, ждали " + CATEGORIES.length);
        flat = flattenBank(bank);
        assert(flat.length >= 10, "в банке всего " + flat.length + " вопросов");
      }],

      ["прод: главная показана, мок Telegram.WebApp реально используется", async function () {
        await waitForHome(ctx, "прод-приложение");
        assert(win.PV && typeof win.PV === "object", "приложение не выставило window.PV (скрипт не доработал до конца)");
        assert(ctx.tg.calls.ready >= 1,
          "приложение не вызвало tg.ready() — похоже, встроенный SDK перетёр мок (счётчик ready: " + ctx.tg.calls.ready + ")");
        const themed = ctx.tg.calls.events.some(function (e) { return e.name === "themeChanged"; });
        assert(themed, "приложение не подписалось на tg.onEvent('themeChanged')");
      }],

      ["прод: темы спрятаны под раскрываемым списком", async function () {
        assert(findByOnclick(doc, /PV\.openCat\(/).length === 0,
          "список тем раскрыт сразу — ждали свёрнутый вид");
        const head = topicsHead(doc);
        const headName = head.querySelector(".seclabel") || head.querySelector(".name");
        assert(headName && norm(txt(headName)) === "Темы",
          "заголовок списка тем = " + JSON.stringify(headName ? txt(headName) : "") + ", ждали «Темы»");
        assert(head.getAttribute("aria-expanded") === "false",
          "у заголовка тем aria-expanded = " + JSON.stringify(head.getAttribute("aria-expanded")) + ", ждали false");
        const collapsed = appText(doc);
        CATEGORIES.forEach(function (title) {
          assert(collapsed.indexOf(title) < 0, "в свёрнутом виде на главной видна категория «" + title + "»");
        });
        await openTopics(doc);
        const opened = appText(doc);
        CATEGORIES.forEach(function (title) {
          assertIncludes(opened, title, "после раскрытия на главной нет категории «" + title + "»");
        });
        const head2 = topicsHead(doc);
        assert(head2.getAttribute("aria-expanded") === "true",
          "после раскрытия у заголовка тем aria-expanded = " + JSON.stringify(head2.getAttribute("aria-expanded")) + ", ждали true");
      }],

      ["прод: на главной 6 категорий", async function () {
        const at = appText(doc);
        CATEGORIES.forEach(function (title) {
          assertIncludes(at, title, "на главной нет категории «" + title + "»");
        });
        const cards = findByOnclick(doc, /PV\.openCat\(/);
        assert(cards.length === CATEGORIES.length,
          "карточек категорий " + cards.length + ", ждали " + CATEGORIES.length);
      }],

      ["прод: версия " + VERSION + " в подписи", async function () {
        const at = appText(doc);
        assert(at.indexOf("v" + VERSION) >= 0, "на главной нет подписи версии v" + VERSION + ": " + JSON.stringify(snip(at, 240)));
        assert(at.indexOf("-dev") < 0, "в прод-сборке показана dev-версия (-dev)");
        const links = findByOnclick(doc, /PV\.whatsNew\(/);
        assert(links.length === 1, "ссылка «что нового» встречается " + links.length + " раз, ждали 1");
      }],

      ["прод: баннера превью нет", async function () {
        assert(!doc.getElementById("pv-banner"), "в прод-сборке есть #pv-banner — режим превью протёк в прод");
        assert(!doc.body.classList.contains("pv-on"), "у body в прод-сборке класс pv-on");
        assert(typeof win.__PREVIEW__ === "undefined", "в прод-сборке определён window.__PREVIEW__");
        assert(ctx.html.indexOf("__PREVIEW__") < 0, "в " + PROD_HTML + " найдена строка __PREVIEW__ (ломает tools/check.sh)");
      }],

      ["прод: категория → список документов", async function () {
        const title = CATEGORIES[0];
        const card = cardByTitle(doc, title);
        clickEl(card, "карточка категории «" + title + "»");
        await wait(10);

        const cat = findCategory(win.__QUESTIONS__, title);
        assert(cat && cat.docs && cat.docs.length, "в банке у категории «" + title + "» нет документов");
        const at = appText(doc);
        assertIncludes(at, title, "на экране категории нет её названия");
        const startCards = findByOnclick(doc, /PV\.start\(/);
        assert(startCards.length === 1,
          "на экране категории " + startCards.length + " кнопок старта, ждали 1 («Тренировка по теме»)");
        const docCards = findByOnclick(doc, /PV\.openDoc\(/);
        assert(docCards.length === cat.docs.length,
          "на экране категории " + docCards.length + " карточек документов, ждали " + cat.docs.length);
        cat.docs.forEach(function (d) {
          const label = norm(d.label || d.short || d.title);
          assertIncludes(at, label, "в списке документов нет реквизитов «" + label + "»");
          if (d.redaction) {
            assertIncludes(at, norm(d.redaction), "в списке документов нет редакции «" + d.redaction + "»");
          }
        });
        assert(findByOnclick(doc, /PV\.home\(/).length >= 1, "на экране категории нет кнопки «Назад»");
      }],

      ["прод: экран документа — выжимка, моменты, ссылка и уровни", async function () {
        const title = CATEGORIES[0];
        const cat = findCategory(win.__QUESTIONS__, title);
        const d = cat.docs[0];
        const cards = findByOnclick(doc, /PV\.openDoc\(/);
        clickEl(cards[0], "карточка документа");
        await wait(10);
        const at = appText(doc);
        if (d.summary) {
          assertIncludes(at, norm(d.summary).slice(0, 40), "на экране документа нет выжимки");
        }
        if (d.key_points && d.key_points.length) {
          d.key_points.forEach(function (k) {
            assertIncludes(at, norm(k).slice(0, 30), "на экране документа нет момента «" + k + "»");
          });
        }
        if (d.url) {
          const link = doc.querySelector("#app a.doclink");
          assert(link, "на экране документа нет ссылки на исходник");
          assert(link.getAttribute("href") === d.url,
            "ссылка на документ ведёт не туда: " + link.getAttribute("href"));
        }
        const lvl1 = findByOnclick(doc, /PV\.startDoc\('[^']+','[^']+',1\)/);
        assert(lvl1.length === 1, "нет кнопки обычных вопросов");
        const lvl2 = findByOnclick(doc, /PV\.startDoc\('[^']+','[^']+',2\)/);
        const lvl3 = findByOnclick(doc, /PV\.startDoc\('[^']+','[^']+',3\)/);
        assert(lvl2.length === 1, "нет кнопки вопросов со звёздочкой");
        assert(lvl3.length === 1, "нет кнопки ультра-вопросов");
        assert(findByOnclick(doc, /PV\.start\(/).length === 1, "нет кнопки «Все вопросы подряд»");
        clickEl(lvl2[0], "кнопка «Со звёздочкой»");
        await wait(10);
        const cnt = counterText(doc);
        assert(/^1 \/ \d+$/.test(cnt), "раунд со звёздочкой не начался, счётчик: " + JSON.stringify(cnt));
        const line = txt(doc.querySelector("#app .docline"));
        assertIncludes(line, "звёздочк", "в раунде нет пометки уровня со звёздочкой");
        clickEl(findByOnclick(doc, /PV\.home\(/)[0], "выход из раунда");
        await wait(10);
        clickEl(cardByTitle(doc, title), "снова карточка категории");
        await wait(10);
      }],

      ["прод: старт раунда — 10 вопросов", async function () {
        const allCard = cardByTitle(doc, "Тренировка по теме");
        clickEl(allCard, "карточка «Тренировка по теме»");
        await wait(10);
        assertCounter(doc, 10, "старт раунда");
        const docLine = doc.querySelector("#app .docline");
        assert(docLine, "под вопросом нет строки с документом (.docline)");
        const dl = norm(txt(docLine));
        assert(/№ [^ ]+ от \d{2}\.\d{2}\.\d{4}/.test(dl),
          "в подписи документа нет номера и даты: " + JSON.stringify(dl));
        assert(/ред\. от \d{2}\.\d{2}\.\d{4}|утратил силу/.test(dl),
          "в подписи документа нет редакции/статуса: " + JSON.stringify(dl));
        assert(options(doc).length === 4, "вариантов ответа " + options(doc).length + ", ждали 4");
        const bankQ = currentQuestion(doc, flat);
        assertSameList(optionTexts(doc), bankQ.options, "варианты ответа на экране не совпадают с банком (порядок/текст)");
        seenIds.add(bankQ.id);
      }],

      ["прод: верный ответ → разбор «Верно!» и объяснение", async function () {
        const bankQ = currentQuestion(doc, flat);
        const idx = bankQ.answer;
        assert(idx >= 0 && idx < 4, "в банке некорректный answer: " + idx);
        options(doc)[idx].click();
        await wait(10);

        const explain = doc.querySelector("#app .explain");
        assert(explain, "после ответа нет блока разбора (#app .explain)");
        assertIncludes(txt(explain), "Верно!", "разбор не сообщает о верном ответе");
        if (norm(bankQ.explain).length > 8) {
          assertIncludes(txt(explain), norm(bankQ.explain).slice(0, 40), "в разборе нет объяснения из банка");
        }
        const opts = options(doc);
        assert(opts.length === 4, "после ответа пропали варианты");
        assert(opts[idx].classList.contains("right"), "верный вариант не подсвечен классом right");
        assert(opts.every(function (o) { return o.disabled; }), "после ответа варианты не заблокированы");
        assert(opts.filter(function (o) { return o.classList.contains("wrong"); }).length === 0,
          "верный ответ помечен как неправильный");
        if (bankQ.source) {
          assert(doc.querySelector("#app .explain .src"), "в разборе нет источника нормы (.src), хотя в банке он есть");
        }
        assert(ctx.tg.calls.haptic.indexOf("notify:success") >= 0, "нет haptic-подтверждения success");
        assert(doc.querySelector("#app .btn"), "после ответа нет кнопки «Дальше»");
      }],

      ["прод: неверный ответ → разбор «Ошибка.» с верным вариантом", async function () {
        doc.querySelector("#app .btn").click();
        await wait(10);
        assertCounter(doc, 10, "второй вопрос");
        const bankQ = currentQuestion(doc, flat);
        seenIds.add(bankQ.id);
        const wrongIdx = (bankQ.answer + 1) % 4;
        options(doc)[wrongIdx].click();
        await wait(10);

        const explain = doc.querySelector("#app .explain");
        assert(explain, "после неверного ответа нет блока разбора");
        const explainText = txt(explain);
        assertIncludes(explainText, "Ошибка.", "разбор не сообщает об ошибке");
        assertIncludes(explainText, "Правильный ответ", "в разборе нет правильного ответа");
        assertIncludes(explainText, norm(bankQ.options[bankQ.answer]),
          "разбор не называет верный вариант «" + norm(bankQ.options[bankQ.answer]) + "»");
        if (norm(bankQ.explain).length > 8) {
          assertIncludes(explainText, norm(bankQ.explain).slice(0, 40), "в разборе нет объяснения из банка");
        }
        const opts = options(doc);
        assert(opts[wrongIdx].classList.contains("wrong"), "выбранный неверный вариант не подсвечен классом wrong");
        assert(opts[bankQ.answer].classList.contains("right"), "правильный вариант не подсвечен классом right");
        assert(ctx.tg.calls.haptic.indexOf("notify:error") >= 0, "нет haptic-подтверждения error");
      }],

      ["прод: раунд доигран, экран результата", async function () {
        let guard = 0;
        while (guard < 40) {
          guard += 1;
          const opts = options(doc);
          if (!opts.length) break;
          const free = opts.filter(function (o) { return !o.disabled; });
          if (free.length) {
            const bankQ = currentQuestion(doc, flat);
            seenIds.add(bankQ.id);
            free[0].click();
            await wait(0);
            continue;
          }
          const nextBtn = doc.querySelector("#app .btn");
          if (!nextBtn) break;
          nextBtn.click();
          await wait(0);
        }
        const big = doc.querySelector("#app .big");
        assert(big, "экран результата не показан (нет #app .big)");
        const result = txt(big);
        assert(/^\d+ \/ 10$/.test(result), "на экране результата «" + result + "», ждали «N / 10»");
        assertIncludes(appText(doc), "% верных", "на экране результата нет процента верных");
        assertIncludes(appText(doc), "В меню", "на экране результата нет кнопки выхода в меню");
        assert(findByOnclick(doc, /PV\.again\(/).length >= 1, "на экране результата нет кнопки «Ещё раз»");
        assert(seenIds.size === 10, "в раунде было " + seenIds.size + " разных вопросов, ждали 10");
      }],

      ["прод: прогресс в localStorage (pravomin_stats_v1:<uid>)", async function () {
        const keys = storageKeys(win);
        const key = "pravomin_stats_v1:1";
        const raw = win.localStorage.getItem(key);
        assert(raw != null,
          "нет ключа прогресса " + key + "\nключи localStorage: " + (keys.length ? keys.join(", ") : "(пусто)"));

        const st = readJson(win, key);
        assert(st && typeof st === "object", "в ключе " + key + " не JSON-объект");
        assert(st.answered === 10, "answered = " + st.answered + ", ждали 10 (по одному ответу на вопрос)");
        assert(st.right >= 0 && st.right <= 10, "right = " + st.right + " вне 0..10");
        assert(st.perQ && typeof st.perQ === "object", "в прогрессе нет perQ");
        assert(Object.keys(st.perQ).length === 10,
          "в perQ " + Object.keys(st.perQ).length + " записей, ждали 10");
        assert(Array.isArray(st.rounds) && st.rounds.length === 1,
          "раундов в прогрессе: " + (Array.isArray(st.rounds) ? st.rounds.length : "нет") + ", ждали 1");
        assert(st.rounds[0].total === 10, "в сохранённом раунде total = " + st.rounds[0].total + ", ждали 10");
        assert(st.rounds[0].right === st.right, "right в раунде и в статистике расходятся");

        const prodKeys = keys.filter(function (k) { return k.indexOf("pravomin_stats_v1") === 0; });
        assert(prodKeys.length === 1, "ключей статистики несколько: " + prodKeys.join(", "));
      }],

      ["прод: «Экзамен» и «Повторить ошибки» стоят рядом", async function () {
        const resultBig = doc.querySelector("#app .big");
        assert(resultBig, "не на экране результата — проверка порядка кнопок делается после раунда");
        clickEl(findByOnclick(doc, /PV\.home\(/)[0], "кнопка «В меню» на экране результата");
        await wait(10);

        const exam = findByOnclick(doc, /PV\.exam\(/);
        assert(exam.length === 1, "на главной " + exam.length + " карточек «Экзамен», ждали 1");
        const probCards = findByOnclick(doc, /PV\.problems\(/);
        assert(probCards.length === 1, "после ошибок на главной нет карточки работы над ошибками");
        assert(exam[0].nextElementSibling === probCards[0],
          "«Повторить ошибки» стоит не сразу под «Экзаменом» — кнопки запуска вопросов должны быть рядом");
        assertIncludes(txt(probCards[0]), "Повторить ошибки", "карточка ошибок называется не «Повторить ошибки»");
      }],

      ["прод: «Что нового» открывается", async function () {
        const backs = findByOnclick(doc, /PV\.home\(/);
        if (backs.length) { clickEl(backs[0], "кнопка «В меню»"); await wait(10); }
        const link = findByOnclick(doc, /PV\.whatsNew\(/);
        assert(link.length === 1, "на главной не нашлась ссылка «что нового»");
        link[0].click();
        await wait(10);

        const at = appText(doc);
        assertIncludes(at, "Что нового", "экран «Что нового» не открылся");
        assertIncludes(at, "Версия " + VERSION, "в «Что нового» нет версии " + VERSION);
        assertIncludes(at, "Версия 1.2.2", "в «Что нового» нет предыдущих версий");
        assert(win.localStorage.getItem("pravomin_seen_version") === VERSION,
          "после открытия «Что нового» не записан ключ pravomin_seen_version = " + VERSION);
        assert(findByOnclick(doc, /PV\.home\(/).length >= 1, "с экрана «Что нового» нельзя вернуться");
      }],

      ["прод: fetch только к Supabase", async function () {
        await wait(80);
        const log = ctx.net.log;
        assert(log.length > 0,
          "прод не сделал ни одного fetch — не сработала синхронизация (проверь мок Telegram.WebApp: initDataUnsafe.user.id)");
        const bad = log.filter(function (c) {
          return /^https?:\/\//i.test(c.url) && !/^https:\/\/[a-z0-9]+\.supabase\.co\//i.test(c.url);
        });
        assert(bad.length === 0, "прод сходил по неожиданным адресам: " + bad.map(function (c) { return c.url; }).join(", "));
        const sb = log.filter(function (c) { return /supabase\.co/.test(c.url); });
        assert(sb.length > 0, "прод не обращался к Supabase (ждали state_upsert/state_get/leaderboard)");
      }]
    ]);
  } finally {
    await wait(150);
    await step("прод: без console.error, исключений и unhandledrejection", async function () {
      assert(ctx.sink.errors.length === 0, errorReport(ctx.sink.errors));
      assert(globalRejections.length === 0, rejectionReport());
    });
    await wait(20);
    closeApp(ctx);
  }
}

function errorReport(errors) {
  return "за прогон были ошибки (" + errors.length + "):\n" +
    errors.map(function (e) { return "- " + e.kind + ": " + snip(e.detail, 400); }).join("\n");
}
function rejectionReport() {
  return "unhandledrejection за прогон (" + globalRejections.length + "): " +
    globalRejections.map(function (r) {
      return String((r && (r.stack || r.message)) || r);
    }).join(" | ");
}

/* ───────────────────────── сценарий: превью-сборка ───────────────────────── */

async function previewScenario() {
  currentScenario = "превью " + PREVIEW_HTML;
  console.log("\n▶ " + currentScenario);
  const ctx = openApp(PREVIEW_HTML);
  report.previewNet = ctx.net.log;
  const doc = ctx.document;
  const win = ctx.window;

  try {
    await runSteps([
      ["превью: приложение стартует", async function () {
        await waitForHome(ctx, "превью-приложение");
        assert(win.PV && typeof win.PV === "object", "приложение не выставило window.PV");
        assert(ctx.tg.calls.ready >= 1, "приложение не вызвало tg.ready()");
      }],

      ["превью: баннер #pv-banner «ТЕСТОВАЯ СБОРКА» с версией -dev", async function () {
        const banner = doc.getElementById("pv-banner");
        assert(banner, "нет #pv-banner — режим превью не включился");
        const bt = txt(banner);
        assertIncludes(bt, "ТЕСТОВАЯ СБОРКА", "в баннере нет «ТЕСТОВАЯ СБОРКА»");
        assert(bt.indexOf(VERSION + "-dev") >= 0, "в баннере нет версии " + VERSION + "-dev: " + JSON.stringify(snip(bt)));
        assert(/тест/i.test(bt) || bt.indexOf("v" + VERSION + "-dev") >= 0, "в баннере нет пометки тестовой сборки");
        assert(doc.body.classList.contains("pv-on"), "у body нет класса pv-on");
        assert(doc.body.firstElementChild === banner, "#pv-banner не вставлен первым элементом body");
      }],

      ["превью: флаг сборки window.__PREVIEW__", async function () {
        const flag = win.__PREVIEW__;
        assert(flag && typeof flag === "object", "нет window.__PREVIEW__ из tools/build.sh --preview");
        assert(String(flag.version).indexOf("-dev") >= 0,
          "window.__PREVIEW__.version = " + JSON.stringify(String(flag.version)) + ", ждали суффикс -dev");
        assert(flag.built, "в window.__PREVIEW__ нет даты сборки");
      }],

      ["превью: на главной версия *-dev и пометка «тест»", async function () {
        const at = appText(doc);
        assertIncludes(at, "v" + VERSION + "-dev", "на главной нет версии v" + VERSION + "-dev");
        const tag = doc.querySelector("#app .pv-tag");
        assert(tag, "нет пометки .pv-tag у версии");
        assert(norm(tag.textContent) === "тест", "пометка у версии = " + JSON.stringify(snip(txt(tag))) + ", ждали «тест»");
        assertIncludes(at, "В тестовой сборке рейтинг и облако отключены",
          "на главной не сказано, что рейтинг и облако отключены");
      }],

      ["превью: категория → раунд → результат", async function () {
        const title = CATEGORIES[0];
        await openTopics(doc);
        clickEl(cardByTitle(doc, title), "карточка категории «" + title + "»");
        await wait(10);
        clickEl(cardByTitle(doc, "Тренировка по теме"), "карточка «Тренировка по теме»");
        await wait(10);
        assertCounter(doc, 10, "превью: старт раунда");
        const result = await playQuizToResult(ctx);
        assert(/^\d+ \/ 10$/.test(result), "превью: экран результата «" + result + "», ждали «N / 10»");
      }],

      ["превью: прогресс только в pravomin_preview_*", async function () {
        const keys = storageKeys(win);
        const statsKeys = keys.filter(function (k) { return k.indexOf("stats") >= 0; });
        assert(statsKeys.length === 1,
          "ключей прогресса " + statsKeys.length + " (ключи localStorage: " + (keys.length ? keys.join(", ") : "(пусто)") + ")");
        assert(statsKeys[0] === "pravomin_preview_stats_v1:1",
          "прогресс пишется в " + JSON.stringify(statsKeys[0]) + ", ждали pravomin_preview_stats_v1:1");
        const st = readJson(win, statsKeys[0]);
        assert(st && st.answered >= 10, "в превью-прогрессе answered = " + (st && st.answered) + ", ждали >= 10");
        assert(Array.isArray(st.rounds) && st.rounds.length === 1, "в превью не сохранён раунд");
        const prodLeak = keys.filter(function (k) {
          return k === "pravomin_stats_v1" || k.indexOf("pravomin_stats_v1:") === 0;
        });
        assert(prodLeak.length === 0, "в превью используется прод-namespace: " + prodLeak.join(", "));
      }],

      ["превью: обратная связь никуда не уходит", async function () {
        clickEl(findByOnclick(doc, /PV\.home\(/)[0], "кнопка возврата в меню");
        await wait(10);
        clickEl(findByOnclick(doc, /PV\.feedback\('question'\)/)[0], "ссылка «Обратная связь»");
        await waitFor(function () { return doc.getElementById("fbtext"); }, "поле обратной связи #fbtext");
        doc.getElementById("fbtext").value = "Смоук-тест: проверка локальной отправки";
        clickEl(findByOnclick(doc, /PV\.fbSend\(/)[0], "кнопка «Отправить»");
        await wait(10);

        const at = appText(doc);
        assertIncludes(at, "Спасибо!", "превью не подтвердило отправку отзыва");
        assertIncludes(at, "Тестовая сборка: сообщение никуда не отправлено",
          "нет пометки, что сообщение не отправлялось");
        assert(at.indexOf("Не удалось отправить") < 0, "показана ошибка отправки отзыва");
      }],

      ["превью: «Что нового» и ключ pravomin_preview_seen_version", async function () {
        clickEl(findByOnclick(doc, /PV\.fbBack\(/)[0], "кнопка «В меню» из «Спасибо»");
        await wait(10);
        clickEl(findByOnclick(doc, /PV\.whatsNew\(/)[0], "ссылка «что нового»");
        await wait(10);
        const at = appText(doc);
        assertIncludes(at, "Что нового", "экран «Что нового» не открылся");
        assertIncludes(at, "тестовая сборка", "в «Что нового» нет пометки тестовой сборки");
        assert(win.localStorage.getItem("pravomin_preview_seen_version") === VERSION + "-dev",
          "не записан pravomin_preview_seen_version = " + VERSION + "-dev (есть: " +
          JSON.stringify(win.localStorage.getItem("pravomin_preview_seen_version")) + ")");
        assert(win.localStorage.getItem("pravomin_seen_version") == null,
          "в превью записан прод-ключ pravomin_seen_version");
      }],

      ["превью: Supabase и сеть не вызываются", async function () {
        await wait(120);
        const log = ctx.net.log;
        const network = log.filter(function (c) { return /^https?:\/\//i.test(c.url); });
        assert(network.length === 0,
          "превью ходило в сеть " + network.length + " раз: " + network.map(function (c) { return c.method + " " + c.url; }).join(", "));
        if (log.length) {
          console.log("      (замечание) локальные fetch в превью: " +
            log.map(function (c) { return c.url; }).join(", "));
        }
      }]
    ]);
  } finally {
    await wait(150);
    await step("превью: без console.error, исключений и unhandledrejection", async function () {
      assert(ctx.sink.errors.length === 0, errorReport(ctx.sink.errors));
      assert(globalRejections.length === 0, rejectionReport());
    });
    await wait(20);
    closeApp(ctx);
  }
}

/* ───────────────────────── итог ───────────────────────── */

function unique(urls) {
  const seen = {};
  const out = [];
  urls.forEach(function (u) {
    if (!seen[u]) { seen[u] = 1; out.push(u); }
  });
  return out;
}
function shortUrls(list) {
  return unique(list.map(function (c) { return c.url.replace(/^https:\/\/[a-z0-9]+\.supabase\.co/, "SB"); }));
}

/* Only a successful write + read-back of its own snapshot may confirm a result. */
async function syncScenario() {
  currentScenario = "синхронизация #9";
  const key = "pravomin_stats_v1:1";
  function reply(body, ok = true) {
    return { ok, status: ok ? 200 : 503, json: async () => body };
  }
  function deferred() {
    let release;
    const promise = new Promise(resolve => { release = resolve; });
    return { promise, release };
  }
  function mount(state, setup) {
    const server = { state, writes: [], reads: 0 };
    if (setup) setup(server);
    const ctx = openApp(PROD_HTML, (win, net) => {
      if (server.local) win.localStorage.setItem(key, JSON.stringify(server.local));
      if (server.configure) server.configure(win);
      win.fetch = async (url, init) => {
        if (url.endsWith("/state_get")) {
          server.reads++;
          if (server.read) return server.read();
          return reply([{ state: server.state }]);
        }
        if (!url.endsWith("/state_upsert")) return net.fetch(url, init);
        const payload = JSON.parse(init.body);
        server.writes.push(payload);
        if (server.write) return server.write(payload);
        server.state = payload.p_state;
        return reply(null);
      };
    });
    return { ...ctx, server };
  }
  function runExam(win) {
    win.PV.exam();
    for (let i = 0; i < 10; i++) {
      win.PV.answer(0);
      win.PV.next();
    }
  }
  function status(doc) { return txt(doc.getElementById("sync-status")); }
  function saved(doc) { return status(doc).includes("сохранено в облаке"); }
  function stored(win) { return readJson(win, key); }
  const old = { v: 1, uid: 1, sid: "app", ts: 1700000000000, perQ: [["fixture-009",1,1,0,1,1700000000000]], rounds: [] };
  async function check(name, run, setup) {
    await step("#9: " + name, async () => {
      const ctx = mount(old, setup);
      try {
        await waitForHome(ctx);
        await run(ctx.window, ctx.document, ctx.server);
        assert(ctx.sink.errors.length === 0, errorReport(ctx.sink.errors));
      } finally { closeApp(ctx); }
    });
  }
  await check("старт без пустой записи, подтверждён именно завершённый экзамен", async (win, doc, server) => {
    assert(!server.writes.length && !saved(doc), "чтение не должно подтверждать/перезаписывать результат");
    assert(stored(win).perQ["fixture-009"].last === old.ts, "потеря миллисекунд");
    runExam(win);
    assert(!saved(doc), "раннее подтверждение");
    await waitFor(() => saved(doc), "подтверждение записи");
    assert(server.writes.length === 1 && server.writes[0].p_answered === 11, "не тот снимок");
    assert(server.state.rounds.length === 1, "отправлен неполный результат");
    win.PV.home();
    assert(saved(doc), "статус на главной потерян");
  });

  for (const [label, failure] of [
    ["HTTP-отказ", () => reply(null, false)],
    ["обрыв сети", () => Promise.reject(new Error("offline"))],
    ["успешный HTTP, но сервер вернул старые данные", () => reply(null)],
    ["та же метка времени, но другая история раундов", (p, s) => {
      s.state = { ...p.p_state, rounds: [] }; return reply(null);
    }]
  ]) await check(label + " → старое чтение → повтор", async (win, doc, s) => {
    s.write = p => failure(p, s);
    runExam(win);
    await waitFor(() => status(doc).includes("на устройстве"), "локальный статус");
    const before = s.reads;
    s.state = old;
    doc.dispatchEvent(new win.Event("visibilitychange"));
    await waitFor(() => s.reads > before, "повторное чтение");
    await wait(0);
    assert(!saved(doc) && stored(win).answered === 11 && stored(win).rounds.length === 1,
      "старое чтение подтвердило запись или испортило статистику");
    s.write = null;
    clickEl(doc.querySelector("#sync-retry"), "повтор");
    await waitFor(() => saved(doc), "подтверждение повтора");
    assert(s.writes.length === 2 && s.writes[1].p_state.rounds.length === 1, "дубли при повторе");
  });

  await check("поздний успех предыдущего экзамена не подтверждает следующий", async (win, doc, s) => {
    const first = deferred(), second = deferred();
    s.write = async p => {
      await (s.writes.length === 1 ? first.promise : second.promise);
      s.state = p.p_state;
      return reply(null);
    };
    runExam(win);
    await waitFor(() => s.writes.length === 1, "первая запись");
    runExam(win);
    await wait(0);
    assert(s.writes.length === 1 && !saved(doc), "параллельная запись");
    first.release();
    await waitFor(() => s.writes.length === 2, "вторая запись");
    assert(!saved(doc), "чужое подтверждение");
    second.release();
    await waitFor(() => saved(doc), "подтверждение второго экзамена");
    assert(s.state.rounds.length === 2 && s.writes[1].p_answered === 21, "потеря результата");
  });

  await check("ошибка первого чтения блокирует запись до успешной загрузки", async (win, doc, s) => {
    runExam(win);
    await waitFor(() => status(doc).includes("на устройстве"), "локальное сохранение");
    assert(!s.writes.length && stored(win).answered === 10, "запись вслепую");
    s.read = null;
    clickEl(doc.querySelector("#sync-retry"), "повтор начального чтения");
    await waitFor(() => saved(doc), "запись после загрузки");
    assert(s.writes.length === 1 && s.writes[0].p_answered === 11, "снимки не объединены");
  }, s => { s.read = () => reply([], false); });

  await check("первое чтение запоздало: новый ответ добавлен к прошлым по тому же вопросу", async (win, doc, s) => {
    runExam(win);
    const qid = Object.keys(stored(win).perQ)[0];
    assert(!s.writes.length, "пустая запись до первого чтения");
    const previous = { ...old, perQ: [[qid, 3, 2, 1, 0, old.ts]] };
    s.read = null;
    s.firstRead.release(reply([{ state: previous }]));
    await waitFor(() => saved(doc), "подтверждение после позднего чтения");
    assert(s.writes.length === 1 && s.writes[0].p_answered === 13 && stored(win).perQ[qid].a === 4,
      "старые ответы по тому же вопросу затёрты");
    doc.dispatchEvent(new win.Event("visibilitychange"));
    await wait(0);
    assert(stored(win).answered === 13, "повторное чтение удвоило ответы");
  }, s => { s.firstRead = deferred(); s.read = () => s.firstRead.promise; });

  await check("сброс до первого запуска не удаляет ответы текущего сеанса", async (win, doc, s) => {
    runExam(win);
    s.read = null;
    s.firstRead.release(reply([{state:{ ...old, resetAt:old.ts-1000 }}]));
    await waitFor(() => saved(doc), "подтверждение после старого сброса");
    assert(s.writes[0].p_answered === 11 && s.state.resetAt === old.ts-1000,
      "старый сброс скрыл ответы или потерялся");
  }, s => { s.firstRead = deferred(); s.read = () => s.firstRead.promise; });

  await check("после сброса старый снимок не воскрешает результат", async (win, doc, s) => {
    win.PV.resetStats();
    await waitFor(() => saved(doc), "подтверждение сброса");
    s.state = old;
    doc.dispatchEvent(new win.Event("visibilitychange"));
    await wait(20);
    assert(stored(win).answered === 0, "воскресли старые ответы");
  });

  await check("после перезапуска не отправляем сохранённый локально результат вслепую", async (win, doc, s) => {
    assert(!s.writes.length && !saved(doc) && stored(win).answered === 2, "локальный результат не сохранён");
    clickEl(doc.querySelector("#sync-retry"), "повтор после перезапуска");
    await waitFor(() => saved(doc), "подтверждение после перезапуска");
    assert(s.writes[0].p_answered === 2 && s.writes[0].p_anon && !s.writes[0].p_name, "данные или анонимность");
  }, s => { s.local = { answered:1, right:1, perQ:{ "local-1":{a:1, r:1, last:old.ts+1} } }; });

  await check("таймаут без ответа не оставляет вечную синхронизацию", async (win, doc, s) => {
    const timer = win.setTimeout.bind(win);
    win.setTimeout = (cb, ms) => timer(cb, ms === 12000 ? 1 : ms);
    s.write = () => new Promise(() => {});
    runExam(win);
    await waitFor(() => status(doc).includes("на устройстве"), "таймаут записи");
    assert(!saved(doc) && stored(win).rounds.length === 1, "потеря экзамена");
  });

  await check("прогресс незнакомой версии блокирует запись", async (win, doc, s) => {
    runExam(win);
    await waitFor(() => status(doc).includes("на устройстве"), "неизвестная версия");
    assert(!s.writes.length && stored(win).answered === 10, "перезаписан неподдерживаемый формат");
  }, s => { s.state = { ...old, v: 2 }; });

  await check("сбой локального хранилища и сети: нет ложного обещания", async (win, doc, s) => {
    s.write = () => reply(null, false);
    runExam(win);
    await waitFor(() => status(doc).includes("не закрывай"), "предупреждение");
    assert(!saved(doc) && !stored(win), "статус хранилища некорректен");
  }, s => { s.configure = win => { win.Storage.prototype.setItem = () => { throw new Error("quota"); }; }; });
}

async function main() {
  console.log("Смоук-тест мини-аппа «Правовой минимум ВС РФ» (jsdom, без сети)");
  console.log("Репозиторий: " + ROOT);

  buildArtifacts();

  const missing = [PROD_HTML, PREVIEW_HTML].filter(function (rel) {
    return !existsSync(path.join(ROOT, rel));
  });
  if (missing.length) {
    console.error("\nНет файлов сборки: " + missing.join(", "));
    console.error("Соберите их: bash tools/build.sh --preview");
    return 1;
  }

  await prodScenario();
  await previewScenario();
  await syncScenario();

  console.log("\n════════════════════════════════════════════");
  console.log("Проверок пройдено: " + report.checks + " · провалов: " + failures.length);
  if (report.prodNet.length) {
    console.log("· прод: fetch " + report.prodNet.length + " шт — " + shortUrls(report.prodNet).join(", "));
  }
  console.log("· превью: fetch " + report.previewNet.length + " шт" +
    (report.previewNet.length ? " — " + shortUrls(report.previewNet).join(", ") : " (сеть не вызывалась)"));
  if (report.cssWarnings.length) {
    console.log("· предупреждения jsdom о CSS: " + report.cssWarnings.length +
      " (не считаются ошибкой приложения)");
  }
  if (process.env.PRAVOMIN_TEST_VERBOSE === "1" && report.warnings.length) {
    console.log("· console.warn:");
    report.warnings.forEach(function (w) { console.log("    " + snip(w, 200)); });
  }

  if (failures.length) {
    console.log("\nПровалы:");
    failures.forEach(function (f) {
      console.log("  ✗ [" + f.scenario + "] " + f.name);
      console.log(indent(f.message, "      "));
    });
    console.log("\n════ ТЕСТ НЕ ПРОЙДЕН ════");
    return 1;
  }
  console.log("\n════ ТЕСТ ПРОЙДЕН ════");
  return 0;
}

let code = 1;
try {
  code = await main();
} catch (err) {
  console.error("\nНепредвиденная ошибка самого теста (это не провал приложения):");
  console.error((err && err.stack) || err);
  code = 1;
}
process.exitCode = code;
/* Страховка: если что-то в jsdom забыло таймер, не висим в event loop. */
setTimeout(function () { process.exit(code); }, 500).unref();
