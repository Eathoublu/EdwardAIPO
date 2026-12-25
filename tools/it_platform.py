#!/usr/bin/env python3
"""Edward IT platform automation toolkit (Playwright + WebDriver).

范式（Edward 不需要人手把手教）：
  1. 让人扫码登录一次：``edward browser login --platform <id> --url <login-url>``
     登录态（cookies / storage_state）会落到 ``.opencode/state/platforms/``。
  2. 把一次探索出来的操作固化成 recipe JSON，放进
     ``edward/execution/automation/``。
  3. 之后所有重复操作都用 ``edward browser do --platform <id> --script <recipe>``
     跑，整个过程不需要 AI 参与，可以挂 cron、定时刷新进程或指采集器。

本文件只依赖标准库；真正需要浏览器时才懒加载 playwright / selenium。
stdout 始终输出一个 JSON 对象，诊断信息写 stderr。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

STEALTH_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN', 'zh', 'en']});
Object.defineProperty(navigator, 'platform', {get: () => 'MacIntel'});
window.chrome = window.chrome || {runtime: {}};
"""
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def project_root() -> Path:
    env = os.environ.get("EDWARD_PROJECT_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / ".opencode").is_dir() or (parent / "edward").is_dir():
            return parent
    return Path.cwd().resolve()


def platform_dir() -> Path:
    env = os.environ.get("EDWARD_PLATFORM_DIR")
    path = Path(env).expanduser() if env else project_root() / ".opencode" / "state" / "platforms"
    path.mkdir(parents=True, exist_ok=True)
    return path


def storage_path(platform: str) -> Path:
    return platform_dir() / f"{platform}.storage.json"


def cookies_path(platform: str) -> Path:
    return platform_dir() / f"{platform}.cookies.json"


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def load_recipe(path: str) -> dict[str, Any]:
    data = read_json(Path(path).expanduser(), None)
    if not isinstance(data, dict):
        raise SystemExit(f"recipe 读取失败或不是 JSON 对象: {path}")
    data.setdefault("steps", [])
    if not isinstance(data["steps"], list):
        raise SystemExit("recipe.steps 必须是数组")
    return data


def render(value: Any, variables: dict[str, Any]) -> Any:
    if not isinstance(value, str):
        return value

    def repl(match: re.Match[str]) -> str:
        key = match.group(1)
        return str(variables.get(key, match.group(0)))

    return re.sub(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}", repl, value)


def extract_number(text: str) -> float:
    match = re.search(r"-?\d[\d,]*(?:\.\d+)?", text or "")
    if not match:
        raise ValueError(f"文本中没有数字: {text!r}")
    return float(match.group(0).replace(",", ""))


# ---------------------------------------------------------------------------
# Playwright engine
# ---------------------------------------------------------------------------


class PlaywrightSession:
    def __init__(self, headless: bool, storage_state: Path | None) -> None:
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self.browser = self._pw.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context_args: dict[str, Any] = {
            "user_agent": USER_AGENT,
            "viewport": {"width": 1440, "height": 900},
        }
        if storage_state and storage_state.exists():
            context_args["storage_state"] = str(storage_state)
        self.context = self.browser.new_context(**context_args)
        self.context.add_init_script(STEALTH_SCRIPT)
        self.page = self.context.new_page()

    def close(self) -> None:
        try:
            self.context.close()
        finally:
            self.browser.close()
            self._pw.stop()

    def goto(self, url: str, timeout_ms: int) -> None:
        self.page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)

    def wait_for(self, selector: str, timeout_ms: int, state: str = "visible") -> None:
        self.page.locator(selector).first.wait_for(state=state, timeout=timeout_ms)

    def click(self, selector: str, timeout_ms: int) -> None:
        self.page.locator(selector).first.click(timeout=timeout_ms)

    def fill(self, selector: str, value: str, timeout_ms: int) -> None:
        self.page.locator(selector).first.fill(value, timeout=timeout_ms)

    def press(self, selector: str, key: str, timeout_ms: int) -> None:
        locator = self.page.locator(selector).first
        if selector:
            locator.press(key, timeout=timeout_ms)
        else:
            self.page.keyboard.press(key)

    def select(self, selector: str, value: str, timeout_ms: int) -> None:
        self.page.locator(selector).first.select_option(value, timeout=timeout_ms)

    def set_input_files(self, selector: str, files: list[str], timeout_ms: int) -> None:
        self.page.locator(selector).first.set_input_files(files, timeout=timeout_ms)

    def text(self, selector: str, timeout_ms: int) -> str:
        return self.page.locator(selector).first.inner_text(timeout=timeout_ms)

    def attribute(self, selector: str, name: str, timeout_ms: int) -> Any:
        return self.page.locator(selector).first.get_attribute(name, timeout=timeout_ms)

    def table(self, selector: str, timeout_ms: int) -> list[list[str]]:
        return self.page.evaluate(
            """(sel) => {
                const table = document.querySelector(sel);
                if (!table) return [];
                return Array.from(table.querySelectorAll('tr')).map(tr =>
                    Array.from(tr.querySelectorAll('th,td')).map(td => td.innerText.trim())
                );
            }""",
            selector,
        )

    def screenshot(self, path: str, full_page: bool) -> None:
        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(target), full_page=full_page)

    def download(self, selector: str, path: str, timeout_ms: int) -> str:
        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        with self.page.expect_download(timeout=timeout_ms) as info:
            self.page.locator(selector).first.click(timeout=timeout_ms)
        download = info.value
        download.save_as(str(target))
        return str(target)

    def eval_script(self, script: str) -> Any:
        return self.page.evaluate(script)

    def assert_text(self, selector: str, contains: str, timeout_ms: int) -> bool:
        text = self.text(selector, timeout_ms)
        if contains not in text:
            raise AssertionError(f"断言失败: {contains!r} 不在 {text[:200]!r}")
        return True

    def url(self) -> str:
        return self.page.url

    def save_state(self, path: Path) -> None:
        self.context.storage_state(path=str(path))


# ---------------------------------------------------------------------------
# Selenium / WebDriver engine
# ---------------------------------------------------------------------------


class SeleniumSession:
    def __init__(self, headless: bool) -> None:
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options

        options = Options()
        if headless:
            options.add_argument("--headless=new")
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_argument(f"--user-agent={USER_AGENT}")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)
        self.driver = webdriver.Chrome(options=options)
        self.driver.execute_cdp_cmd(
            "Page.addScriptToEvaluateOnNewDocument", {"source": STEALTH_SCRIPT}
        )

    def close(self) -> None:
        self.driver.quit()

    def load_cookies(self, cookies: list[dict[str, Any]]) -> None:
        for cookie in cookies:
            item = {key: cookie[key] for key in ("name", "value", "path", "domain", "secure", "httpOnly") if key in cookie}
            expiry = cookie.get("expiry")
            if isinstance(expiry, (int, float)):
                item["expiry"] = int(expiry)
            try:
                self.driver.add_cookie(item)
            except Exception:  # noqa: BLE001 - skip cookies for other domains
                continue

    def goto(self, url: str, timeout_ms: int) -> None:
        self.driver.set_page_load_timeout(max(1, timeout_ms // 1000))
        self.driver.get(url)

    def wait_for(self, selector: str, timeout_ms: int, state: str = "visible") -> None:
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as ec
        from selenium.webdriver.support.ui import WebDriverWait

        condition = ec.presence_of_element_located((By.CSS_SELECTOR, selector))
        if state == "visible":
            condition = ec.visibility_of_element_located((By.CSS_SELECTOR, selector))
        WebDriverWait(self.driver, max(1, timeout_ms // 1000)).until(condition)

    def _find(self, selector: str):
        from selenium.webdriver.common.by import By

        return self.driver.find_element(By.CSS_SELECTOR, selector)

    def click(self, selector: str, timeout_ms: int) -> None:
        self.wait_for(selector, timeout_ms)
        self._find(selector).click()

    def fill(self, selector: str, value: str, timeout_ms: int) -> None:
        self.wait_for(selector, timeout_ms)
        element = self._find(selector)
        element.clear()
        element.send_keys(value)

    def press(self, selector: str, key: str, timeout_ms: int) -> None:
        from selenium.webdriver.common.keys import Keys

        key_value = getattr(Keys, key.upper(), key)
        if selector:
            self.wait_for(selector, timeout_ms)
            self._find(selector).send_keys(key_value)
        else:
            self.driver.switch_to.active_element.send_keys(key_value)

    def select(self, selector: str, value: str, timeout_ms: int) -> None:
        from selenium.webdriver.support.ui import Select

        self.wait_for(selector, timeout_ms)
        Select(self._find(selector)).select_by_value(value)

    def set_input_files(self, selector: str, files: list[str], timeout_ms: int) -> None:
        self.wait_for(selector, timeout_ms)
        self._find(selector).send_keys("\n".join(str(Path(f).expanduser()) for f in files))

    def text(self, selector: str, timeout_ms: int) -> str:
        self.wait_for(selector, timeout_ms)
        return self._find(selector).text

    def attribute(self, selector: str, name: str, timeout_ms: int) -> Any:
        self.wait_for(selector, timeout_ms)
        return self._find(selector).get_attribute(name)

    def table(self, selector: str, timeout_ms: int) -> list[list[str]]:
        return self.driver.execute_script(
            """const sel = arguments[0];
               const table = document.querySelector(sel);
               if (!table) return [];
               return Array.from(table.querySelectorAll('tr')).map(tr =>
                   Array.from(tr.querySelectorAll('th,td')).map(td => td.innerText.trim()));""",
            selector,
        )

    def screenshot(self, path: str, full_page: bool) -> None:
        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        self.driver.save_screenshot(str(target))

    def download(self, selector: str, path: str, timeout_ms: int) -> str:
        raise NotImplementedError("selenium 引擎暂不支持自动下载，请改用 playwright")

    def eval_script(self, script: str) -> Any:
        return self.driver.execute_script(script)

    def assert_text(self, selector: str, contains: str, timeout_ms: int) -> bool:
        text = self.text(selector, timeout_ms)
        if contains not in text:
            raise AssertionError(f"断言失败: {contains!r} 不在 {text[:200]!r}")
        return True

    def url(self) -> str:
        return self.driver.current_url


# ---------------------------------------------------------------------------
# Recipe runner
# ---------------------------------------------------------------------------


def run_steps(session: Any, steps: list[dict[str, Any]], timeout_ms: int, variables: dict[str, Any]) -> None:
    for index, raw_step in enumerate(steps, start=1):
        if not isinstance(raw_step, dict):
            raise ValueError(f"第 {index} 步不是对象")
        action = str(raw_step.get("action") or "").strip()
        step = {key: render(value, variables) for key, value in raw_step.items()}
        step_timeout = int(step.get("timeout_ms") or timeout_ms)
        try:
            if action == "goto":
                session.goto(step["url"], step_timeout)
            elif action == "wait_for":
                session.wait_for(step["selector"], step_timeout, step.get("state", "visible"))
            elif action == "click":
                session.click(step["selector"], step_timeout)
            elif action == "fill":
                session.fill(step["selector"], str(step.get("value", "")), step_timeout)
            elif action == "press":
                session.press(step.get("selector", ""), step.get("key", "Enter"), step_timeout)
            elif action == "select":
                session.select(step["selector"], str(step.get("value", "")), step_timeout)
            elif action == "set_input_files":
                session.set_input_files(
                    step["selector"], [str(item) for item in step.get("files", [])], step_timeout
                )
            elif action == "wait":
                time.sleep(float(step.get("seconds", 1)))
            elif action == "extract_text":
                variables[str(step["save_as"])] = session.text(step["selector"], step_timeout)
            elif action == "extract_number":
                text = session.text(step["selector"], step_timeout)
                variables[str(step["save_as"])] = extract_number(text)
            elif action == "extract_attr":
                variables[str(step["save_as"])] = session.attribute(
                    step["selector"], step.get("attribute", "href"), step_timeout
                )
            elif action == "extract_table":
                variables[str(step["save_as"])] = session.table(step["selector"], step_timeout)
            elif action == "screenshot":
                session.screenshot(step["path"], bool(step.get("full_page", False)))
            elif action == "download":
                variables[str(step.get("save_as") or "download")] = session.download(
                    step["selector"], step["path"], step_timeout
                )
            elif action == "eval":
                value = session.eval_script(step["script"])
                if step.get("save_as"):
                    variables[str(step["save_as"])] = value
            elif action == "assert_text":
                session.assert_text(step["selector"], str(step.get("contains", "")), step_timeout)
            elif action == "assert_url":
                pattern = str(step.get("regex", ""))
                if pattern and not re.search(pattern, session.url()):
                    raise AssertionError(f"URL 不匹配 /{pattern}/: {session.url()}")
            else:
                raise ValueError(f"不支持的 action: {action!r}")
        except Exception as exc:  # noqa: BLE001 - surface step context
            raise RuntimeError(f"第 {index} 步 {action} 失败: {exc}") from exc


def cmd_do(args: argparse.Namespace) -> int:
    recipe = load_recipe(args.script)
    platform = args.platform or str(recipe.get("platform") or "")
    if not platform:
        raise SystemExit("缺少平台标识 --platform 或 recipe.platform")
    engine = str(recipe.get("engine") or "playwright").lower()
    headless = args.headless if args.headless is not None else bool(recipe.get("headless", True))
    timeout_ms = int(recipe.get("timeout_seconds", 60)) * 1000
    variables: dict[str, Any] = dict(recipe.get("vars") or {})
    started_at = now_iso()

    steps = recipe.get("steps", [])
    if engine == "selenium":
        cookies_file = cookies_path(platform)
        if not cookies_file.exists():
            raise SystemExit(f"未找到 {platform} 的 cookie，请先运行: edward browser login --platform {platform} --url <登录页>")
        cookies = read_json(cookies_file, {}).get("cookies", [])
        session = SeleniumSession(headless=headless)
        try:
            first_url = None
            if steps and str(steps[0].get("action")) == "goto":
                first_url = render(steps[0].get("url"), variables)
            if first_url:
                session.goto(first_url, timeout_ms)
            session.load_cookies(cookies)
            if first_url:
                session.goto(first_url, timeout_ms)
            run_steps(session, steps, timeout_ms, variables)
            final_url = session.url()
        finally:
            session.close()
    else:
        storage = storage_path(platform)
        if not storage.exists():
            raise SystemExit(
                f"未找到 {platform} 的登录态，请先运行: edward browser login --platform {platform} --url <登录页>"
            )
        session = PlaywrightSession(headless=headless, storage_state=storage)
        try:
            run_steps(session, steps, timeout_ms, variables)
            final_url = session.url()
        finally:
            session.close()

    result: dict[str, Any] = {
        "id": args.metric_id or platform,
        "platform": platform,
        "engine": engine,
        "ok": True,
        "url": final_url,
        "source": final_url,
        "observed_at": now_iso(),
        "started_at": started_at,
        "vars": variables,
    }
    if args.value_var:
        if args.value_var not in variables:
            raise SystemExit(f"变量 {args.value_var!r} 不存在，可选: {', '.join(variables) or '无'}")
        result["value"] = variables[args.value_var]
    print(json.dumps(result, ensure_ascii=False))
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    platform = args.platform
    if args.engine == "selenium":
        return _selenium_login(args)
    return _playwright_login(args)


def _wait_login(driver_like: Any, success_selector: str | None, success_url_regex: str | None,
                timeout: int, enter_to_finish: bool, start_url: str, cookies_getter) -> bool:
    done_event = threading.Event()
    if enter_to_finish and sys.stdin.isatty():
        def wait_enter() -> None:
            try:
                input()
            except EOFError:
                return
            done_event.set()

        threading.Thread(target=wait_enter, daemon=True).start()

    deadline = time.time() + max(10, timeout)
    stable = 0
    while time.time() < deadline:
        if done_event.is_set():
            return True
        try:
            if success_selector:
                elements = driver_like.find_elements("css selector", success_selector)
                if elements:
                    return True
            current_url = driver_like.current_url
            if success_url_regex and re.search(success_url_regex, current_url):
                return True
            if not success_selector and not success_url_regex and not enter_to_finish:
                if current_url != start_url and cookies_getter():
                    stable += 1
                    if stable >= 2:
                        return True
                else:
                    stable = 0
        except Exception:  # noqa: BLE001 - page may be navigating
            pass
        time.sleep(1)
    return False


def _playwright_login(args: argparse.Namespace) -> int:
    from playwright.sync_api import sync_playwright

    platform = args.platform
    storage = storage_path(platform)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=False, args=["--disable-blink-features=AutomationControlled"]
        )
        context_args: dict[str, Any] = {
            "user_agent": USER_AGENT,
            "viewport": {"width": 1440, "height": 900},
        }
        if storage.exists():
            context_args["storage_state"] = str(storage)
        context = browser.new_context(**context_args)
        context.add_init_script(STEALTH_SCRIPT)
        page = context.new_page()
        page.goto(args.url, wait_until="domcontentloaded", timeout=60_000)
        print(
            f"请在打开的浏览器中扫码/登录 {platform}。"
            + ("完成后回到终端按回车。" if args.enter_to_finish else "检测到登录成功会自动保存。"),
            file=sys.stderr,
        )

        done_event = threading.Event()
        if args.enter_to_finish and sys.stdin.isatty():
            def wait_enter() -> None:
                try:
                    input()
                except EOFError:
                    return
                done_event.set()

            threading.Thread(target=wait_enter, daemon=True).start()

        start_url = page.url
        deadline = time.time() + max(10, args.timeout)
        stable = 0
        ok = False
        while time.time() < deadline:
            if done_event.is_set():
                ok = True
                break
            try:
                if args.success_selector and page.locator(args.success_selector).first.is_visible():
                    ok = True
                    break
                if args.success_url_regex and re.search(args.success_url_regex, page.url):
                    ok = True
                    break
                if (
                    not args.success_selector
                    and not args.success_url_regex
                    and not args.enter_to_finish
                    and page.url != start_url
                ):
                    if context.cookies():
                        stable += 1
                        if stable >= 2:
                            ok = True
                            break
                    else:
                        stable = 0
            except Exception:  # noqa: BLE001
                pass
            time.sleep(1)

        if not ok:
            print("等待登录超时，仍保存当前登录态。", file=sys.stderr)
        context.storage_state(path=str(storage))
        cookies = context.cookies()
        write_json(
            cookies_path(platform),
            {"platform": platform, "saved_at": now_iso(), "url": page.url, "cookies": cookies},
        )
        final_url = page.url
        browser.close()

    print(
        json.dumps(
            {
                "ok": ok,
                "platform": platform,
                "engine": "playwright",
                "url": final_url,
                "storage_state": str(storage),
                "cookie_count": len(cookies),
                "saved_at": now_iso(),
            },
            ensure_ascii=False,
        )
    )
    return 0 if cookies else 1


def _selenium_login(args: argparse.Namespace) -> int:
    platform = args.platform
    session = SeleniumSession(headless=False)
    try:
        session.goto(args.url, 60_000)
        print(
            f"请在打开的浏览器中扫码/登录 {platform}。"
            + ("完成后回到终端按回车。" if args.enter_to_finish else "检测到登录成功会自动保存。"),
            file=sys.stderr,
        )
        start_url = session.url()
        ok = _wait_login(
            session.driver,
            args.success_selector,
            args.success_url_regex,
            args.timeout,
            args.enter_to_finish,
            start_url,
            lambda: session.driver.get_cookies(),
        )
        cookies = session.driver.get_cookies()
        write_json(
            cookies_path(platform),
            {"platform": platform, "saved_at": now_iso(), "url": session.url(), "cookies": cookies},
        )
        # selenium 引擎也给 playwright 留一份可复用的 storage_state 形状
        write_json(
            storage_path(platform),
            {"cookies": cookies, "origins": [], "engine": "selenium", "saved_at": now_iso()},
        )
        final_url = session.url()
    finally:
        session.close()
    print(
        json.dumps(
            {
                "ok": ok,
                "platform": platform,
                "engine": "selenium",
                "url": final_url,
                "cookie_count": len(cookies),
                "saved_at": now_iso(),
            },
            ensure_ascii=False,
        )
    )
    return 0 if cookies else 1


def cmd_list(args: argparse.Namespace) -> int:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in sorted(platform_dir().glob("*.storage.json")):
        platform = path.name[: -len(".storage.json")]
        seen.add(platform)
        cookies_file = cookies_path(platform)
        cookies = read_json(cookies_file, {}) or {}
        items.append(
            {
                "platform": platform,
                "storage_state": str(path),
                "cookies": str(cookies_file) if cookies_file.exists() else None,
                "cookie_count": len(cookies.get("cookies", []) or []),
                "saved_at": cookies.get("saved_at"),
                "updated_at": datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds"),
            }
        )
    for path in sorted(platform_dir().glob("*.cookies.json")):
        platform = path.name[: -len(".cookies.json")]
        if platform in seen:
            continue
        cookies = read_json(path, {}) or {}
        items.append(
            {
                "platform": platform,
                "storage_state": None,
                "cookies": str(path),
                "cookie_count": len(cookies.get("cookies", []) or []),
                "saved_at": cookies.get("saved_at"),
                "updated_at": datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds"),
            }
        )
    if args.json:
        print(json.dumps({"platforms": items}, ensure_ascii=False, indent=2))
        return 0
    if not items:
        print("尚无已登录平台。用 `edward browser login --platform <id> --url <登录页>` 开始。")
        return 0
    print(f"{'平台':<18}{'cookie':>8}  保存时间")
    for item in items:
        print(f"{item['platform']:<18}{item['cookie_count']:>8}  {item.get('saved_at') or item.get('updated_at') or '—'}")
    return 0


def cmd_cookies(args: argparse.Namespace) -> int:
    platform = args.platform
    data = read_json(cookies_path(platform), None)
    if not isinstance(data, dict):
        data = read_json(storage_path(platform), None)
    if not isinstance(data, dict):
        print(f"未找到 {platform} 的登录态，请先登录。", file=sys.stderr)
        return 1
    cookies = data.get("cookies") or []
    summary = []
    for cookie in cookies:
        item = {
            "name": cookie.get("name"),
            "domain": cookie.get("domain"),
            "path": cookie.get("path"),
            "secure": cookie.get("secure"),
            "httpOnly": cookie.get("httpOnly"),
            "expiry": cookie.get("expiry") or cookie.get("expires"),
        }
        if args.show_values:
            item["value"] = cookie.get("value")
        summary.append(item)
    payload = {"platform": platform, "saved_at": data.get("saved_at"), "count": len(summary), "cookies": summary}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"{platform}: {len(summary)} 个 cookie，保存于 {data.get('saved_at') or '未知'}")
        for item in summary:
            print(f"  - {item['name']} @ {item['domain']}{item['path']}")
    return 0


def cmd_install(args: argparse.Namespace) -> int:
    import subprocess

    try:
        import playwright  # noqa: F401
    except ImportError:
        print("未安装 playwright，正在安装 ...", file=sys.stderr)
        subprocess.run([sys.executable, "-m", "pip", "install", "playwright"], check=False)
        try:
            import playwright  # noqa: F401
        except ImportError:
            print("playwright 安装失败。请手动运行: python3 -m pip install playwright", file=sys.stderr)
            return 2
    completed = subprocess.run([sys.executable, "-m", "playwright", "install", args.browser])
    return int(completed.returncode)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="it_platform", description="Edward IT platform automation toolkit")
    sub = parser.add_subparsers(dest="command", required=True)

    install = sub.add_parser("install", help="安装浏览器内核")
    install.add_argument("--browser", default="chromium")
    install.set_defaults(func=cmd_install)

    login = sub.add_parser("login", help="扫码登录并保存 cookies / storage_state")
    login.add_argument("--platform", required=True)
    login.add_argument("--url", required=True)
    login.add_argument("--engine", choices=("playwright", "selenium"), default="playwright")
    login.add_argument("--success-url-regex", dest="success_url_regex")
    login.add_argument("--success-selector", dest="success_selector")
    login.add_argument("--timeout", type=int, default=600)
    login.add_argument("--enter-to-finish", dest="enter_to_finish", action="store_true")
    login.set_defaults(func=cmd_login)

    do = sub.add_parser("do", help="用已保存登录态执行 recipe")
    do.add_argument("--platform", required=True)
    do.add_argument("--script", "-f", required=True)
    do.add_argument("--headless", dest="headless", action="store_true")
    do.add_argument("--headed", dest="headless", action="store_false")
    do.set_defaults(headless=None)
    do.add_argument("--value-var", dest="value_var")
    do.add_argument("--metric-id", dest="metric_id", help="覆盖输出 id，便于对接 metrics.json")
    do.add_argument("--json", action="store_true")
    do.set_defaults(func=cmd_do)

    listing = sub.add_parser("list", help="列出已登录平台")
    listing.add_argument("--json", action="store_true")
    listing.set_defaults(func=cmd_list)

    cookies = sub.add_parser("cookies", help="查看登录 cookie 概况")
    cookies.add_argument("--platform", required=True)
    cookies.add_argument("--show-values", dest="show_values", action="store_true")
    cookies.add_argument("--json", action="store_true")
    cookies.set_defaults(func=cmd_cookies)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except SystemExit:
        raise
    except ModuleNotFoundError as exc:
        name = getattr(exc, "name", "") or "依赖"
        print(
            f"缺少依赖 {name}。请运行: python3 -m pip install {name}\n"
            "（Playwright 还需: python3 -m playwright install chromium）",
            file=sys.stderr,
        )
        return 2
    except Exception as exc:  # noqa: BLE001 - contract: errors go to stderr
        print(f"it_platform error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
