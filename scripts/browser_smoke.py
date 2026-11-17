"""Браузерная проверка интерфейса: ошибки JavaScript и доступность (axe-core).

Входит под администратором демо-хозяйства, обходит страницы по ссылкам
(как apps/core/tests/test_cov_page_data.py, но в настоящем Chromium) и на
каждой странице собирает:

* ошибки JavaScript (pageerror) и сообщения console.error;
* нарушения WCAG 2.1 A/AA уровня critical и serious по axe-core.

Запуск (сервер с данными seed_test_data уже работает):

    pip install -r requirements-e2e.txt && python -m playwright install chromium
    export SMOKE_PASSWORD=...   # пароль демо-пользователей из seed_test_data
    python scripts/browser_smoke.py --base-url http://127.0.0.1:8000 [--lang en]

Код выхода 1, если есть ошибки JavaScript или нарушения доступности уровня
critical/serious. Отчет — в --report (JSON).
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from collections import Counter, deque
from pathlib import Path
from urllib.parse import urljoin, urlsplit

# Не открывать: выход, служебная админка, API, файлы, скачивания и экспорт
SKIP = re.compile(r"^/(admin|api|media|static|i18n|jsi18n|sw\.js|manifest)|logout|/download/|/export|/pdf/"
                  r"|\.(csv|xlsx|pdf|mp4|jpg|png|zip)$")
AXE_OPTIONS = {"runOnly": {"type": "tag", "values": ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]}}
BLOCKING = {"critical", "serious"}
PUBLIC_PAGES = ["/accounts/login/", "/accounts/register/"]
# Ошибки консоли, не связанные с кодом страницы (нет внешних сервисов на стенде)
CONSOLE_IGNORE = re.compile(r"favicon|net::ERR_|Failed to load resource")


def _norm(base: str, href: str) -> str | None:
    url = urljoin(base, href)
    parts = urlsplit(url)
    if parts.netloc != urlsplit(base).netloc:
        return None
    path = parts.path or "/"
    return None if SKIP.search(path) else path


def seed_password() -> str:
    """Пароль демо-пользователей — константа DEFAULT_PASSWORD в seed_test_data (без запуска Django)."""
    src = Path(__file__).resolve().parent.parent / "apps/accounts/management/commands/seed_test_data.py"
    for node in ast.parse(src.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "DEFAULT_PASSWORD":
            return node.value.value  # type: ignore[attr-defined]
    raise SystemExit("DEFAULT_PASSWORD не найден в seed_test_data.py")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base-url", default="http://127.0.0.1:8000")
    ap.add_argument("--email", default=os.environ.get("SMOKE_EMAIL", "admin@astra.local"))
    ap.add_argument("--max-pages", type=int, default=400)
    ap.add_argument("--lang", choices=["ru", "en"], default="ru")
    ap.add_argument("--report", default="browser-smoke-report.json")
    ap.add_argument("--width", type=int, default=1280, help="ширина окна (узкое окно — таблицы с прокруткой)")
    ap.add_argument("--no-axe", action="store_true", help="только ошибки JavaScript")
    ap.add_argument("--insecure", action="store_true", help="принять самоподписанный сертификат (стенд)")
    ap.add_argument("--print-seed-password", action="store_true", help="вывести пароль демо-пользователей и выйти")
    args = ap.parse_args()
    if args.print_seed_password:
        print(seed_password())
        return 0
    # Playwright нужен только для обхода (не для --print-seed-password)
    from axe_playwright_python.sync_playwright import Axe
    from playwright.sync_api import sync_playwright

    password = os.environ.get("SMOKE_PASSWORD")
    if not password:
        print("Задайте пароль в переменной SMOKE_PASSWORD", file=sys.stderr)
        return 2
    base = args.base_url.rstrip("/")
    axe = None if args.no_axe else Axe()

    pages: dict[str, dict] = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        ctx = browser.new_context(locale="ru-RU" if args.lang == "ru" else "en-US",
                                  viewport={"width": args.width, "height": 800},
                                  ignore_https_errors=args.insecure,
                                  # Chromium не регистрирует service worker с самоподписанным
                                  # сертификатом стенда (ignore_https_errors на него не действует)
                                  service_workers="block" if args.insecure else "allow")
        ctx.add_cookies([{"name": "django_language", "value": args.lang, "url": base}])
        page = ctx.new_page()
        current: dict = {}  # ошибки текущей страницы (заполняют обработчики событий)
        page.on("pageerror", lambda exc: current.setdefault("js_errors", []).append(str(exc)))
        page.on("console", lambda msg: msg.type == "error" and not CONSOLE_IGNORE.search(msg.text)
                and current.setdefault("console_errors", []).append(msg.text))
        page.on("dialog", lambda d: d.dismiss())

        def visit(path: str, key: str) -> bool:
            """Открыть страницу, записать ошибки и нарушения axe; False — не HTML-страница."""
            current.clear()
            try:
                resp = page.goto(base + path, wait_until="networkidle", timeout=30_000)
            except Exception as exc:  # noqa: BLE001 — таймаут или обрыв: фиксируем и идем дальше
                pages[key] = {"status": None, "js_errors": [f"навигация: {exc}"]}
                return False
            ctype = resp.headers.get("content-type", "") if resp else ""
            if not resp or resp.status != 200 or "text/html" not in ctype or urlsplit(page.url).path != path:
                return False  # ошибка, файл или перенаправление (страница попадет в обход по своему адресу)
            page.wait_for_timeout(300)  # отложенные скрипты (графики, таймеры)
            entry: dict = {"status": resp.status, **current}
            if axe is not None:
                result = axe.run(page, options=AXE_OPTIONS)
                entry["axe"] = [
                    {"id": v["id"], "impact": v["impact"], "help": v["help"], "nodes": len(v["nodes"]),
                     "targets": [n["target"] for n in v["nodes"][:5]]}
                    for v in result.response["violations"]
                ]
            pages[key] = entry
            return True

        # страницы без входа
        for path in PUBLIC_PAGES:
            visit(path, f"(без входа) {path}")

        page.goto(f"{base}/accounts/login/")
        page.fill("#username", args.email)
        page.fill("#password", password)
        page.click("form:has(#username) button[type=submit]")
        page.wait_for_load_state("networkidle")
        if "/accounts/login" in page.url or page.locator("#username").count():
            alerts = page.locator(".alert, .errorlist, .invalid-feedback").all_inner_texts()
            print(f"Вход не выполнен ({page.url}, «{page.title()}»): {alerts}", file=sys.stderr)
            return 2

        queue, seen = deque(["/"]), set()
        while queue and len(pages) < args.max_pages:
            path = queue.popleft()
            if path in seen:
                continue
            seen.add(path)
            if not visit(path, path):
                continue
            for href in page.eval_on_selector_all("a[href]", "els => els.map(e => e.getAttribute('href'))"):
                nxt = _norm(base + path, href) if href and not href.startswith(("#", "javascript:", "mailto:")) else None
                if nxt and nxt not in seen:
                    queue.append(nxt)
        browser.close()

    js_bad = {p: e for p, e in pages.items() if e.get("js_errors") or e.get("console_errors")}
    axe_bad = Counter()
    axe_pages: dict[str, list] = {}
    for p, e in pages.items():
        blocking = [v for v in e.get("axe", []) if v["impact"] in BLOCKING]
        if blocking:
            axe_pages[p] = blocking
            axe_bad.update(v["id"] for v in blocking)
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump({"pages": pages, "summary": {"pages": len(pages), "js_error_pages": len(js_bad),
                                               "axe_blocking": dict(axe_bad)}}, fh, ensure_ascii=False, indent=1)

    print(f"Страниц: {len(pages)}; с ошибками JavaScript: {len(js_bad)}; "
          f"с нарушениями доступности critical/serious: {len(axe_pages)}")
    for p, e in sorted(js_bad.items()):
        for msg in (e.get("js_errors") or []) + (e.get("console_errors") or []):
            print(f"  JS  {p}: {msg[:200]}")
    for rule, n in axe_bad.most_common():
        sample = next(p for p, vs in axe_pages.items() if any(v["id"] == rule for v in vs))
        targets = next(v["targets"] for v in axe_pages[sample] if v["id"] == rule)
        print(f"  axe {rule}: страниц {n}, например {sample}: {targets[:3]}")
    return 1 if js_bad or axe_pages else 0


if __name__ == "__main__":
    sys.exit(main())
