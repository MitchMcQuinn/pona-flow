#!/usr/bin/env python3
"""
Browser / UI driver: headless Chrome through Playwright, on local accounts.

Why Playwright and not the repo's Cypress suite: the Cypress binary is not installed in
this environment (``CYPRESS_INSTALL_BINARY=0``) and its sign-in commands are Clerk-only,
while this instance runs ``PONA_FLOW_AUTH_MODE=local``. Playwright drives the Chrome
that is already on the machine (``channel="chrome"``), so there is no browser download.
The app's existing ``data-testid`` hooks (see ``App/ui/cypress/README.md``) are reused.

Library use (from a scenario)::

    with ctx.browser() as ui:
        ui.ensure_signed_in()
        ui.dismiss_tour()
        ui.open_sequence("my sequence")
        nodes = ui.graph_nodes()
        ctx.attach(ui.shot("graph"))

Command line (look at a screen without clicking through it by hand)::

    qa-harness/.venv/bin/python qa-harness/tools/ui_driver.py explore            # signed-out landing
    qa-harness/.venv/bin/python qa-harness/tools/ui_driver.py explore --sign-in  # the app shell
    qa-harness/.venv/bin/python qa-harness/tools/ui_driver.py explore --url /guide.html
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from qalib import config  # noqa: E402
from qalib.redact import mask_output, sanitize  # noqa: E402

try:
    from playwright.sync_api import (  # noqa: E402
        Error as PlaywrightError,
        Locator,
        Page,
        TimeoutError as PlaywrightTimeout,
        sync_playwright,
    )
except ImportError as err:  # pragma: no cover - bootstrap guard
    raise SystemExit(
        "Playwright is not installed in this interpreter. Run qa-harness/bootstrap.sh and "
        "use qa-harness/.venv/bin/python."
    ) from err

# Console noise that is not a product problem in headless Chrome / Vite dev mode.
CONSOLE_IGNORE = (
    "Download the React DevTools",
    "[vite]",
    "GL Driver Message",
    "GPU stall due to ReadPixels",
    "WebGL",
)


class UIError(AssertionError):
    """The UI did not reach the state a step required."""


class UISession:
    """One headless browser context pointed at the local UI."""

    def __init__(
        self,
        artifacts_dir: Path | None = None,
        base_url: str | None = None,
        headless: bool = True,
        viewport: tuple[int, int] = (1440, 900),
        trace: list[str] | None = None,
        default_timeout_ms: int = 15000,
        space_id: str = "",
        reduced_motion: bool = True,
    ) -> None:
        self.base_url = (base_url or config.UI_BASE).rstrip("/")
        config.assert_local(self.base_url, "the Pona Flow UI")
        self.artifacts_dir = artifacts_dir or (config.ARTIFACTS_DIR / "adhoc")
        self.headless = headless
        self.viewport = viewport
        self.trace: list[str] = trace if trace is not None else []
        self.default_timeout_ms = default_timeout_ms
        # The app opens the space remembered in localStorage (else the first one listed);
        # there is no switcher on screen, so a session picks its space the same way.
        self.space_id = space_id
        # Headless Chrome renders the animated WebGL orb in software, at a few frames a
        # second, and every click waits for stable frames. The app honours
        # prefers-reduced-motion, so sessions ask for it unless a check needs the motion.
        self.reduced_motion = reduced_motion
        self.console: list[dict[str, str]] = []
        self.page_errors: list[str] = []
        self.api_calls: list[dict[str, Any]] = []
        self.shots: list[str] = []
        self._pw = None
        self._browser = None
        self._context = None
        self.page: Page = None  # type: ignore[assignment]

    # -- lifecycle --------------------------------------------------------

    def __enter__(self) -> "UISession":
        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.chromium.launch(channel="chrome", headless=self.headless)
        except PlaywrightError:
            # No system Chrome: fall back to a Playwright-managed Chromium if one is installed.
            self._browser = self._pw.chromium.launch(headless=self.headless)
        self._context = self._browser.new_context(
            viewport={"width": self.viewport[0], "height": self.viewport[1]},
            base_url=self.base_url,
            reduced_motion="reduce" if self.reduced_motion else "no-preference",
        )
        self._context.set_default_timeout(self.default_timeout_ms)
        if self.space_id:
            self._context.add_init_script(
                f"try {{ window.localStorage.setItem('pona-flow.ui.spaceId', {json.dumps(self.space_id)}); }} catch (e) {{}}"
            )
        self.page = self._context.new_page()
        self.page.on("console", self._on_console)
        self.page.on("pageerror", lambda exc: self.page_errors.append(str(exc)))
        self.page.on("response", self._on_response)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is not None and self.page is not None:
                try:
                    self.shot("failure")
                except Exception:
                    pass
            if self._context is not None:
                self._context.close()
            if self._browser is not None:
                self._browser.close()
        finally:
            if self._pw is not None:
                self._pw.stop()

    def _on_console(self, message) -> None:
        text = message.text or ""
        if any(noise in text for noise in CONSOLE_IGNORE):
            return
        self.console.append({"type": message.type, "text": text[:500]})

    def _on_response(self, response) -> None:
        url = response.url
        if "/api/" not in url:
            return
        path = "/" + url.split("/", 3)[-1]
        self.api_calls.append(
            {"method": response.request.method, "path": path.split("?")[0], "status": response.status}
        )

    def step(self, text: str) -> None:
        self.trace.append(f"[browser] {text}")

    # -- evidence ---------------------------------------------------------

    def shot(self, name: str, full_page: bool = False) -> str:
        """Save a screenshot under the run's artifact directory. Returns a repo-relative path."""
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "shot"
        path = self.artifacts_dir / sanitize(f"{len(self.shots) + 1:02d}-{slug}.png")
        self.page.screenshot(path=str(path), full_page=full_page)
        try:
            rel = str(path.relative_to(config.REPO_ROOT))
        except ValueError:
            rel = str(path)
        self.shots.append(rel)
        return rel

    def console_errors(self) -> list[str]:
        """Console errors and uncaught page errors seen so far."""
        errors = [entry["text"] for entry in self.console if entry["type"] == "error"]
        return errors + [f"uncaught: {text}" for text in self.page_errors]

    def console_problems(self) -> list[str]:
        """Console errors minus the expected signed-out probe of ``/api/me`` (a 401 by design)."""
        return [
            text
            for text in self.console_errors()
            if "status of 401" not in text
        ]

    def failed_api_calls(self, minimum_status: int = 500) -> list[dict[str, Any]]:
        return [call for call in self.api_calls if call["status"] >= minimum_status]

    # -- generic helpers --------------------------------------------------

    def goto(self, path: str = "/", wait: str = "networkidle") -> None:
        self.step(f"open {self.base_url}{path}")
        self.page.goto(path, wait_until="domcontentloaded")
        try:
            self.page.wait_for_load_state(wait, timeout=4000)
        except PlaywrightTimeout:
            # Long-lived connections (SSE, HMR) can keep the network busy; the DOM is what matters.
            pass

    def testid(self, test_id: str) -> Locator:
        return self.page.get_by_test_id(test_id)

    def text(self) -> str:
        return self.page.locator("body").inner_text()

    def has_text(self, needle: str, timeout_ms: int = 5000) -> bool:
        try:
            self.page.get_by_text(needle, exact=False).first.wait_for(state="visible", timeout=timeout_ms)
            return True
        except PlaywrightTimeout:
            return False

    def wait_for(self, selector: str, timeout_ms: int | None = None, state: str = "visible") -> Locator:
        locator = self.page.locator(selector).first
        try:
            locator.wait_for(state=state, timeout=timeout_ms or self.default_timeout_ms)
        except PlaywrightTimeout as err:
            raise UIError(f"timed out waiting for {selector!r} to be {state}") from err
        return locator

    def click_testid(self, test_id: str, timeout_ms: int | None = None) -> None:
        self.step(f"click [data-testid={test_id}]")
        try:
            self.testid(test_id).first.click(timeout=timeout_ms or self.default_timeout_ms)
        except PlaywrightTimeout as err:
            raise UIError(f"could not click [data-testid={test_id}]") from err

    def inventory(self) -> dict[str, Any]:
        """What a person could see and press on the current screen (for exploration)."""
        return self.page.evaluate(
            """() => {
              const vis = (el) => {
                const r = el.getBoundingClientRect();
                const s = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
              };
              const txt = (el) => (el.innerText || el.value || el.getAttribute('aria-label') || el.title || '')
                .trim().replace(/\\s+/g, ' ').slice(0, 80);
              const pick = (sel) => [...document.querySelectorAll(sel)].filter(vis);
              return {
                url: location.href,
                title: document.title,
                headings: pick('h1,h2,h3').map(txt).filter(Boolean),
                buttons: pick('button,[role=button],a[href]').map((el) => ({
                  text: txt(el), testid: el.getAttribute('data-testid') || '', disabled: !!el.disabled,
                })).filter((b) => b.text || b.testid),
                inputs: pick('input,textarea,select').map((el) => ({
                  type: el.type || el.tagName.toLowerCase(), id: el.id || '',
                  name: el.name || '', placeholder: el.placeholder || '',
                  testid: el.getAttribute('data-testid') || '',
                  label: (el.labels && el.labels[0] ? el.labels[0].innerText : el.getAttribute('aria-label') || '').trim(),
                })),
                testids: [...new Set(pick('[data-testid]').map((el) => el.getAttribute('data-testid')))],
                alerts: pick('[role=alert],.authError,.toast').map(txt).filter(Boolean),
              };
            }"""
        )

    # -- auth and onboarding ----------------------------------------------

    def auth_screen(self, timeout_ms: int = 20000) -> str:
        """Which screen the app opened on: ``setup``, ``login``, ``app`` or ``unreachable``."""
        deadline = time.monotonic() + timeout_ms / 1000
        while time.monotonic() < deadline:
            headings = [h.strip().lower() for h in self.page.locator("h1").all_inner_texts()]
            if "set up pona flow" in headings:
                return "setup"
            if "sign in" in headings:
                return "login"
            if "cannot reach the pona flow api" in headings:
                return "unreachable"
            if self.page.locator(".appShell").count() and not self.page.locator("#auth-email").count():
                return "app"
            self.page.wait_for_timeout(200)
        raise UIError(f"the app did not show setup, sign-in or the dashboard (headings: {headings})")

    def submit_auth_form(self, email: str, password: str, display_name: str = "") -> None:
        if display_name and self.page.locator("input[autocomplete=name]").count():
            self.page.locator("input[autocomplete=name]").fill(display_name)
        self.page.locator("#auth-email").fill(email)
        self.page.locator("#auth-password").fill(password)
        self.step(f"fill email {email}, a password, and submit the form")
        self.page.locator("form.authCard button[type=submit]").click()

    def auth_error(self, timeout_ms: int = 4000) -> str:
        try:
            alert = self.page.locator(".authError").first
            alert.wait_for(state="visible", timeout=timeout_ms)
            return alert.inner_text().strip()
        except PlaywrightTimeout:
            return ""

    def wait_for_app(self, timeout_ms: int = 30000) -> None:
        try:
            self.page.locator(".appShell").first.wait_for(state="attached", timeout=timeout_ms)
            self.page.locator("#auth-email").first.wait_for(state="detached", timeout=timeout_ms)
        except PlaywrightTimeout as err:
            raise UIError(f"the dashboard did not load after sign-in: {self.auth_error(500) or 'no error shown'}") from err
        self.settle()

    def settle(self, timeout_ms: int = 10000) -> str:
        """Wait until the app has picked its space and stopped switching views.

        Right after sign-in the shell renders the chat view and then restores the last
        view, so a button seen in the first few hundred milliseconds may be replaced.
        Returns the settled view (``chat`` / ``workbench``), or ``no-space`` when the
        create-space dialog is waiting.
        """
        deadline = time.monotonic() + timeout_ms / 1000
        last, since = "", time.monotonic()
        while time.monotonic() < deadline:
            if self.testid("modal-create-space").count():
                return "no-space"
            now = self.view() if self.current_space_id() else "loading"
            if now != last:
                last, since = now, time.monotonic()
            elif now in ("chat", "workbench") and time.monotonic() - since >= 0.8:
                return now
            self.page.wait_for_timeout(150)
        return last

    def ensure_signed_in(self) -> str:
        """Open the app and get past auth as the QA admin. Returns the screen it started on."""
        creds = config.admin_credentials()
        self.goto("/")
        screen = self.auth_screen()
        if screen == "setup":
            self.submit_auth_form(creds["email"], creds["password"], creds["display_name"])
        elif screen == "login":
            self.submit_auth_form(creds["email"], creds["password"])
        elif screen == "unreachable":
            raise UIError("the UI reports that /api/auth/status is unreachable")
        self.wait_for_app()
        return screen

    # -- spaces and the product tour --------------------------------------

    def create_space_modal_open(self, timeout_ms: int = 4000) -> bool:
        try:
            self.testid("modal-create-space").first.wait_for(state="visible", timeout=timeout_ms)
            return True
        except PlaywrightTimeout:
            return False

    def create_space(self, name: str) -> None:
        """Fill the create-space dialog (shown on its own when the instance has no space)."""
        if not self.create_space_modal_open():
            raise UIError("the create-space dialog is not open")
        self.step(f"type {name!r} as the space name and confirm")
        self.testid("modal-create-space").locator("input").first.fill(name)
        self.testid("modal-confirm-btn").click()
        try:
            self.testid("modal-create-space").first.wait_for(state="detached", timeout=self.default_timeout_ms)
        except PlaywrightTimeout as err:
            raise UIError(f"the create-space dialog did not close: {self.text()[-300:]!r}") from err

    def tour_open(self, timeout_ms: int = 3000) -> bool:
        try:
            self.testid("tour-card").first.wait_for(state="visible", timeout=timeout_ms)
            return True
        except PlaywrightTimeout:
            return False

    def walk_tour(self, max_cards: int = 30) -> list[str]:
        """Press next until the tour closes. Returns the title line of every card."""
        titles: list[str] = []
        while len(titles) < max_cards and self.testid("tour-card").count():
            card = self.testid("tour-card").first
            lines = [line.strip() for line in card.inner_text().splitlines() if line.strip()]
            titles.append(next((l for l in lines if " of " not in l and l not in ("skip tour", "all set")), ""))
            self.step(f"tour card {len(titles)}: {titles[-1]!r} -> next")
            self.testid("tour-next").first.click()
            self.page.wait_for_timeout(350)
        return titles

    def dismiss_tour(self) -> bool:
        """Skip the product tour if it is showing. Returns whether it was."""
        if not self.tour_open(1500):
            return False
        if self.testid("tour-skip").count():
            self.click_testid("tour-skip")
        else:
            self.walk_tour()
        self.testid("tour-card").first.wait_for(state="detached", timeout=5000)
        return True

    def current_space_name(self) -> str:
        locator = self.page.locator(".topbarSpaceName").first
        return locator.inner_text().strip() if locator.count() else ""

    def current_space_id(self) -> str:
        locator = self.page.locator("#space-selector").first
        return (locator.get_attribute("data-space-id") or "") if locator.count() else ""

    # -- views ------------------------------------------------------------

    def view(self) -> str:
        """``chat`` or ``workbench``: the top bar shows the button for the *other* view."""
        if self.testid("topbar-back-btn").count():
            return "chat"
        if self.testid("topbar-chat-btn").count():
            return "workbench"
        return "unknown"

    def _switch_view(self, wanted: str, button: str) -> None:
        deadline = time.monotonic() + self.default_timeout_ms / 1000
        while self.view() != wanted:
            if time.monotonic() > deadline:
                raise UIError(f"could not switch to the {wanted} view (now: {self.view()})")
            try:
                self.testid(button).first.click(timeout=5000)
                self.step(f"click [data-testid={button}] to open the {wanted} view")
            except (PlaywrightTimeout, PlaywrightError):
                pass  # the top bar re-rendered under the click; look again
            self.page.wait_for_timeout(250)

    def open_workbench(self) -> None:
        self._switch_view("workbench", "topbar-back-btn")
        self.testid("nav-workbench").first.wait_for(state="visible", timeout=self.default_timeout_ms)

    def open_chat(self) -> None:
        self._switch_view("chat", "topbar-chat-btn")
        self.page.locator(".chatComposer textarea").first.wait_for(state="visible", timeout=self.default_timeout_ms)

    # -- chat -------------------------------------------------------------

    def send_chat(self, message: str, timeout_ms: int = 120000) -> str:
        """Send one chat message and return the assistant's reply text."""
        self.open_chat()
        replies = self.page.locator(".chatMessage-assistant .chatMessageBody")
        before = replies.count()
        self.step(f"send the chat message {message!r}")
        self.page.locator(".chatComposer textarea").first.fill(message)
        self.page.get_by_role("button", name="send", exact=True).click()
        deadline = time.monotonic() + timeout_ms / 1000
        last, stable_since = "", time.monotonic()
        while time.monotonic() < deadline:
            if replies.count() > before:
                text = replies.nth(replies.count() - 1).inner_text().strip()
                if text != last:
                    last, stable_since = text, time.monotonic()
                elif text and time.monotonic() - stable_since > 2.0:
                    return text
            self.page.wait_for_timeout(300)
        if last:
            return last
        raise UIError(f"no assistant reply within {timeout_ms // 1000}s")

    # -- workbench: sequences and the graph explorer -----------------------

    def sequence_names(self) -> list[str]:
        self.open_workbench()
        return [text.strip() for text in self.testid("nav-sequence-item").all_inner_texts()]

    def open_sequence(self, name: str) -> None:
        self.open_workbench()
        self.step(f"open the sequence {name!r} from the workbench list")
        item = self.testid("nav-sequence-item").filter(has_text=name).first
        try:
            item.click(timeout=self.default_timeout_ms)
            self.testid("topbar-run-btn").first.wait_for(state="visible", timeout=self.default_timeout_ms)
        except PlaywrightTimeout as err:
            raise UIError(f"could not open the sequence {name!r}; listed: {self.sequence_names()}") from err

    def graph_testids(self, timeout_ms: int = 10000) -> list[str]:
        """The ``graph-node-*`` / ``graph-rel-*`` hooks drawn in the graph explorer."""
        try:
            self.testid("graph-view-container").first.wait_for(state="visible", timeout=timeout_ms)
        except PlaywrightTimeout:
            return []
        self.page.wait_for_timeout(600)  # the layout settles after the container mounts
        return self.page.evaluate(
            "() => [...document.querySelectorAll('[data-testid^=\"graph-node-\"],[data-testid^=\"graph-rel-\"]')]"
            ".map((el) => el.getAttribute('data-testid'))"
        )

    def graph_nodes(self, timeout_ms: int = 10000) -> list[str]:
        return [t for t in self.graph_testids(timeout_ms) if t.startswith("graph-node-")]

    def click_graph_node(self, test_id: str) -> None:
        self.step(f"click the graph node [{test_id}]")
        self.testid(test_id).first.click(force=True)

    def pending_parameters(self) -> list[str]:
        """Names the run is paused on (the parameter prompt), or [] when it is not paused."""
        if "paused for operator input" not in self.text():
            return []
        ids = self.page.locator("[data-testid^='param-input-']").evaluate_all(
            "els => els.map((el) => el.getAttribute('data-testid'))"
        )
        return [(tid or "").replace("param-input-", "") for tid in ids]

    def _press_run(self, timeout_ms: int) -> None:
        """Press run and wait for the run request to come back."""
        sent = sum(1 for call in self.api_calls if call["path"] == "/api/sequence/run")
        try:
            self.testid("topbar-run-btn").first.click(timeout=timeout_ms)
        except PlaywrightTimeout as err:
            raise UIError("the run button is missing or stayed disabled") from err
        deadline = time.monotonic() + timeout_ms / 1000
        while time.monotonic() < deadline:
            if sum(1 for call in self.api_calls if call["path"] == "/api/sequence/run") > sent:
                self.page.wait_for_timeout(500)  # let the result or the prompt render
                return
            self.page.wait_for_timeout(150)
        raise UIError("pressing run sent no POST /api/sequence/run")

    def run_open_sequence(self, params: dict[str, str] | None = None, timeout_ms: int = 30000) -> list[str]:
        """Run the open sequence, answering parameter prompts from ``params``.

        Returns the parameter names it is still paused on ([] when the run went through).
        Call it again with more values to continue a paused run.
        """
        params = {name: str(value) for name, value in (params or {}).items()}
        for _ in range(10):
            pending = self.pending_parameters()
            if pending:
                filled = False
                for name in pending:
                    field = self.page.locator(f"#param-{name}")
                    if name in params and field.count() and field.input_value() != params[name]:
                        self.step(f"fill parameter {name} = {params[name]!r}")
                        field.fill(params[name])
                        filled = True
                if not filled:
                    return pending
                self.step("press run sequence to continue")
            else:
                self.step("press run sequence")
            self._press_run(timeout_ms)
            if not self.pending_parameters():
                return []
        return self.pending_parameters()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pona Flow headless UI driver")
    sub = parser.add_subparsers(dest="command", required=True)
    explore = sub.add_parser("explore", help="open a screen and print what is on it")
    explore.add_argument("--url", default="/")
    explore.add_argument("--sign-in", action="store_true", help="sign in as the QA admin first")
    explore.add_argument("--click", action="append", default=[], help="data-testid to click, in order")
    explore.add_argument("--wait-ms", type=int, default=1500)
    explore.add_argument("--out", default="", help="screenshot directory (default artifacts/adhoc)")
    args = parser.parse_args(argv)
    mask_output()

    out_dir = Path(args.out) if args.out else config.ARTIFACTS_DIR / "adhoc"
    with UISession(artifacts_dir=out_dir) as ui:
        if args.sign_in:
            ui.ensure_signed_in()
            if args.url != "/":
                ui.goto(args.url)
        else:
            ui.goto(args.url)
        for test_id in args.click:
            ui.click_testid(test_id)
        ui.page.wait_for_timeout(args.wait_ms)
        shot = ui.shot("explore")
        report = ui.inventory()
        report["screenshot"] = shot
        report["console_errors"] = ui.console_errors()
        report["failed_api_calls"] = ui.failed_api_calls(400)
        print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
