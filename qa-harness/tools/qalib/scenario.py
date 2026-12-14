"""Scenario framework: declare a check once, get a ledger row (and a defect) every run.

A scenario is a function decorated with ``@scenario``. It receives a ``Context`` and:

- returns a short string describing what actually happened  -> PASS
- calls ``ctx.check(False, "...")`` / ``ctx.fail("...")``        -> FAIL  (product misbehaved)
- raises ``Skip("why")`` / calls ``ctx.skip``                   -> SKIP
- raises anything else                                         -> ERROR (harness or environment)

Pass ``defect={...}`` to the decorator to describe the bug a failure means. The runner then
files it in the ledger automatically (deduplicated by ``key``), with the scenario's step
trace as the repro steps, and marks it ``verified`` the first time the scenario passes
after someone set the defect to ``fixed``.
"""

from __future__ import annotations

import re
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import config
from .redact import sanitize
from .authoring import AuthoringMCP
from .client import PonaClient
from .flows import FlowBuilder
from .graph import Graph


class ScenarioFailure(AssertionError):
    """The product did not do what the scenario expected."""

    def __init__(self, message: str, detail: str = ""):
        self.detail = detail
        super().__init__(message)


class Skip(Exception):
    """The scenario cannot run here (a missing prerequisite, not a product failure)."""


@dataclass
class Scenario:
    id: str
    category: str
    description: str
    expected: str
    func: Callable[["Context"], Any]
    tool: str = ""
    tags: tuple[str, ...] = ()
    order: int = 100
    defect: dict[str, Any] | None = None
    suite: str = ""
    source: str = ""


REGISTRY: list[Scenario] = []
_current_suite = ""
_current_source = ""


def set_loading(suite: str, source: str) -> None:
    global _current_suite, _current_source
    _current_suite, _current_source = suite, source


def scenario(
    id: str,
    category: str,
    description: str,
    expected: str,
    tool: str = "",
    tags: tuple[str, ...] | list[str] = (),
    order: int = 100,
    defect: dict[str, Any] | None = None,
) -> Callable[[Callable[["Context"], Any]], Callable[["Context"], Any]]:
    """Register a scenario.

    ``defect`` keys: ``key`` (stable dedupe id, required), ``severity`` (P0..P3),
    ``component`` (ui | graph | runtime | mcp | auth), ``title``, and optionally
    ``hypothesis``, ``fix``, ``leverage`` (1..5) and ``area``.
    """

    def register(func: Callable[["Context"], Any]) -> Callable[["Context"], Any]:
        if any(existing.id == id for existing in REGISTRY):
            raise ValueError(f"duplicate scenario id {id!r}")
        if defect is not None:
            missing = [k for k in ("key", "severity", "component", "title") if not defect.get(k)]
            if missing:
                raise ValueError(f"scenario {id}: defect spec is missing {missing}")
        REGISTRY.append(
            Scenario(
                id=id,
                category=category,
                description=description,
                expected=expected,
                func=func,
                tool=tool,
                tags=tuple(tags),
                order=order,
                defect=defect,
                suite=_current_suite,
                source=_current_source,
            )
        )
        return func

    return register


@dataclass
class Session:
    """State shared by every scenario in one runner invocation."""

    persona: str
    run_id: str
    ledger: Any
    headed: bool = False
    keep_artifacts: bool = False
    shared: dict[str, Any] = field(default_factory=dict)
    _admin: PonaClient | None = None
    _graph: Graph | None = None

    def admin(self) -> PonaClient:
        if self._admin is None:
            client = PonaClient(label="admin")
            client.ensure_admin()
            self._admin = client
        return self._admin

    def graph(self) -> Graph:
        if self._graph is None:
            self._graph = Graph()
        return self._graph

    def close(self) -> None:
        if self._admin is not None:
            self._admin.close()
        if self._graph is not None:
            self._graph.close()


class Context:
    """What a scenario function receives."""

    def __init__(self, session: Session, spec: Scenario) -> None:
        self.session = session
        self.spec = spec
        self.persona = session.persona
        self.run_id = session.run_id
        self.shared = session.shared
        self.steps: list[str] = []
        self.evidence: list[str] = []
        self.keep_artifacts = False
        self.defect_id = ""
        self._cleanup: list[Callable[[], None]] = []
        self._admin_client: PonaClient | None = None
        # Masked like every path the ledger records, so the journal row and the directory agree.
        slug = sanitize(re.sub(r"[^A-Za-z0-9_.-]+", "-", spec.id))
        self.artifacts_dir: Path = config.ARTIFACTS_DIR / session.persona / session.run_id / slug

    # -- outcome helpers ---------------------------------------------------

    def step(self, text: str) -> None:
        """Record a human-readable step. The step list becomes a defect's repro steps."""
        self.steps.append(text)

    def check(self, condition: Any, message: str, detail: str = "") -> None:
        if not condition:
            raise ScenarioFailure(message, detail)

    def fail(self, message: str, detail: str = "") -> None:
        raise ScenarioFailure(message, detail)

    def skip(self, reason: str) -> None:
        raise Skip(reason)

    def attach(self, path: str | Path, always: bool = False) -> None:
        """Record a file as evidence (a path inside the repo is stored repo-relative).

        Evidence of a passing scenario is deleted after the run unless ``always=True`` or
        the runner was started with ``--keep-artifacts``; failures always keep theirs.
        """
        p = Path(path)
        try:
            self.evidence.append(str(p.resolve().relative_to(config.REPO_ROOT)))
        except ValueError:
            self.evidence.append(str(p))
        if always:
            self.keep_artifacts = True

    def write_artifact(self, name: str, text: str) -> str:
        """Write a text file of evidence. Secret values in the text and in the name are masked."""
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        path = self.artifacts_dir / sanitize(name)
        path.write_text(sanitize(text), encoding="utf-8")
        rel = str(path.relative_to(config.REPO_ROOT))
        self.evidence.append(rel)
        return rel

    # -- identities --------------------------------------------------------

    @property
    def admin(self) -> PonaClient:
        """The QA instance admin, with requests traced into this scenario's steps."""
        if self._admin_client is None:
            client = self.session.admin().clone(label="admin")
            client.trace = self.steps
            self._cleanup.append(client.close)
            self._admin_client = client
        return self._admin_client

    def anonymous(self) -> PonaClient:
        client = PonaClient(trace=self.steps, label="anonymous")
        self._cleanup.append(client.close)
        return client

    def agent(self, space_id: str, name: str = "qa-agent", role_id: str | None = None) -> PonaClient:
        """A client holding a freshly minted agent key for ``space_id``."""
        key = self.admin.mint_agent_key(space_id, name, role_id)
        client = PonaClient(trace=self.steps).as_agent(key["token"], label=f"agent:{name}@{space_id}")
        client.me = {k: v for k, v in key.items() if k != "token"}
        self._cleanup.append(client.close)
        return client

    def space(self, name: str, description: str = "") -> str:
        """Create the space if needed and return its id (the normalized name)."""
        return str(self.admin.ensure_space(name, description)["id"])

    # -- tools -------------------------------------------------------------

    def authoring(self, space_id: str = "", stock: bool = False, agent_key: str = "") -> AuthoringMCP:
        """A running authoring MCP client. ``stock=True`` launches it the way the docs say."""
        if stock:
            mcp = AuthoringMCP(agent_key=agent_key, space_id=space_id, stock=True, trace=self.steps)
        else:
            mcp = AuthoringMCP(
                session_token=self.session.admin().session_token, space_id=space_id, trace=self.steps
            )
        mcp.start()
        self._cleanup.append(mcp.close)
        return mcp

    def builder(self, space_id: str, prefix: str | None = None) -> FlowBuilder:
        return FlowBuilder(self.authoring(space_id), self.admin, space_id, prefix=prefix)

    def browser(self, space_id: str = "", viewport: tuple[int, int] = (1440, 900), reduced_motion: bool = True):
        """A headless browser session (use as a context manager), opened on ``space_id``.

        Screenshots land in the run's artifact directory.
        """
        from ui_driver import UISession  # imported lazily: only UI scenarios need Playwright

        return UISession(
            artifacts_dir=self.artifacts_dir,
            headless=not self.session.headed,
            viewport=viewport,
            trace=self.steps,
            space_id=space_id,
            reduced_motion=reduced_motion,
        )

    @property
    def graph(self) -> Graph:
        return self.session.graph()

    # -- defects -----------------------------------------------------------

    def log_defect(
        self,
        severity: str,
        component: str,
        title: str,
        hypothesis: str = "",
        key: str = "",
        stack_trace: str = "",
        repro_steps: str = "",
        fix: str = "",
        leverage: int = 3,
        area: str = "",
    ) -> str:
        """File a defect against this scenario and run. Returns the defect id."""
        import track  # the ledger module at qa-harness/track.py

        defect_id, _created = self.session.ledger.log_defect(
            self.persona,
            track.normalize_severity(severity),
            track.normalize_component(component),
            title,
            repro_steps or self.repro_text(),
            root_cause_hypothesis=hypothesis,
            stack_trace=stack_trace,
            area=area,
            proposed_fix=fix,
            leverage=leverage,
            key=key or f"{self.spec.id}:{title}",
            run_id=self.run_id,
            scenario_id=self.spec.id,
            evidence="\n".join(self.evidence),
        )
        self.defect_id = self.defect_id or defect_id
        return defect_id

    def repro_text(self) -> str:
        header = [
            f"Scenario {self.spec.id} ({self.spec.source})",
            f"Re-run: qa-harness/run.sh --only '{self.spec.id}'",
            "Steps taken:",
        ]
        steps = [f"{index}. {text}" for index, text in enumerate(self.steps, start=1)] or ["(no steps recorded)"]
        return "\n".join(header + steps)

    def close(self) -> None:
        for cleanup in reversed(self._cleanup):
            try:
                cleanup()
            except Exception:
                pass
        self._cleanup.clear()


def format_exception(err: BaseException) -> str:
    return "".join(traceback.format_exception(type(err), err, err.__traceback__))
