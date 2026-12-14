"""Sweep for leftovers of the removed code-execution STEP kind.

The feature is archived under Docs/code-execution/. A developer must not find a control,
a tool argument, a route or a schema reference that still promises it, and what remains
on purpose (a refusal for old steps) must be clean.

Not covered here: opening a pre-removal ``kind: "code"`` STEP in the builder. Such a node
can only be put in the graph by writing Cypher directly, which the harness does not do.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from _dev_bom import BomBuilder, bom_space, node, query_object  # noqa: E402

from qalib import Skip, config, scenario  # noqa: E402
from qalib.flows import new_prefix  # noqa: E402

REPO = config.REPO_ROOT
WORDS = ("code execution", "python", "javascript", "sandbox", "resource", "script", "language")
STEP_TYPES = ["http", "wait", "join", "operation"]


@scenario(
    id="dev.codeexec.builder-controls",
    category="Code execution removed / UI",
    description="In the workbench start a new STEP (create, step, '+ add new node', name it) and walk "
    "every option of the step type control.",
    expected="The step types are request, wait, join and operation. No option, field label or text on "
    "the form mentions code, a language, a script, a sandbox or a resource, and nothing errors.",
    tool="ui_driver",
    order=410,
)
def builder_controls(ctx):
    space_id = bom_space(ctx)
    with ctx.browser(space_id) as ui:
        ui.ensure_signed_in()
        ui.dismiss_tour()
        ui.open_workbench()
        ui.click_testid("builder-operation-toggle-option-create")
        ui.click_testid("builder-label-toggle-option-STEP")
        ui.click_testid("builder-picker-toggle")
        ui.step("press '+ add new node', type the name sweep_probe and press Enter (the STEP is not saved)")
        ui.page.locator(".builderPickerCreate").click()
        ui.page.get_by_placeholder("name").first.fill("sweep_probe")
        ui.page.keyboard.press("Enter")
        ui.wait_for('[data-testid="builder-step-type"]')
        options = ui.page.locator('[data-testid^="builder-step-type-option-"]').evaluate_all(
            "els => els.map(e => e.dataset.testid.replace('builder-step-type-option-', ''))"
        )
        ctx.check(options == STEP_TYPES, f"the step type control offers {options}")
        seen: dict[str, list[str]] = {}
        mentions: list[str] = []
        for option in options:
            ui.click_testid(f"builder-step-type-option-{option}")
            ui.page.wait_for_timeout(400)
            labels = ui.page.locator(".builderField label").evaluate_all("els => els.map(e => e.innerText.trim())")
            seen[option] = labels
            body = ui.text()
            for word in WORDS:
                for match in re.finditer(rf"(?i).{{0,40}}\b{word}s?\b.{{0,40}}", body):
                    mentions.append(f"{option}: {match.group(0).strip()!r}")
            selects = ui.page.locator("select").evaluate_all("els => els.map(e => [...e.options].map(o => o.text))")
            for choices in selects:
                bad = [c for c in choices if re.search(r"(?i)python|javascript|code", c)]
                ctx.check(not bad, f"a dropdown on the {option} form offers {bad}")
        ctx.attach(ui.shot("step-type-control"))
        ctx.check(not mentions, f"the STEP form still mentions code execution: {mentions[:5]}")
        ctx.check(
            not any("no longer supported" in label for labels in seen.values() for label in labels),
            "a new STEP shows the legacy code-step notice",
        )
        problems = [e for e in ui.console_problems() if 'unique "key" prop' not in e]
        ctx.check(not problems, f"console errors while switching step types: {problems[:3]}")
        ctx.check(not ui.failed_api_calls(500), f"HTTP 5xx while switching step types: {ui.failed_api_calls(500)[:3]}")
    return "step types: " + ", ".join(f"{k} ({len(v)} fields)" for k, v in seen.items()) + "; no code-execution wording"


@scenario(
    id="dev.codeexec.authoring-tools",
    category="Code execution removed / MCP",
    description="Read the authoring MCP tool schemas for a code-step argument, then try to save a STEP "
    "with step_type 'code' (python source inline) through create_operation, and a legacy code_step argument.",
    expected="No tool advertises a code, language or resource argument; the raw code STEP is refused with "
    "a message that says code execution is no longer supported; the legacy argument creates nothing; no "
    "STEP is written.",
    tool="authoring-mcp",
    order=420,
)
def authoring_tools(ctx):
    space_id = bom_space(ctx)
    authoring = ctx.authoring(space_id)
    builder = BomBuilder(authoring, ctx.admin, space_id, prefix=new_prefix("c"))
    tools = authoring.list_tools()
    arguments = sorted({name for tool in tools for name in (tool.get("inputSchema") or {}).get("properties", {})})
    leftovers = [a for a in arguments if re.search(r"(?i)(^|_)(code|language|resource|script|sandbox)(_|$)", a)]
    ctx.check(not leftovers, f"authoring tools still take the arguments {leftovers}")
    blob = json.dumps(tools)
    wording = sorted(set(re.findall(r"(?i)code[- ]execution|code_step|python|javascript|sandbox|resource_id", blob)))
    ctx.check(not wording, f"authoring tool descriptions still mention {wording}")

    label = builder.label("code")
    query = query_object(
        ctx.admin.generate_id(),
        label,
        "create",
        "STEP",
        [node(label, label, source="new", id_value=ctx.admin.generate_id())],
    )
    query["match"][0]["patterns"][0]["path"][0]["node"]["sequencial_properties"] = {
        "step_type": "code",
        "language": "python",
        "resource_name": "probe",
        "code": "print('hello')",
    }
    raw = builder.call_raw(
        "create_operation", name=label, operation="create", node_label="STEP", add_as_sequence=False, query=query
    )
    ctx.check(
        raw["is_error"] and "no longer supported" in raw["message"],
        f"a STEP with step_type 'code' was not refused clearly: {raw['message'][:300]}",
    )
    legacy_label = builder.label("code_legacy")
    legacy = builder.call_raw(
        "create_operation",
        name=legacy_label,
        operation="create",
        node_label="STEP",
        attributive_label=legacy_label,
        add_as_sequence=False,
        code_step={"language": "python", "code": "print('hello')"},
    )
    written = ctx.graph.query(
        "MATCH (s:STEP) WHERE s.attributive_label IN $labels RETURN s.attributive_label AS label",
        labels=[label, legacy_label],
    )
    if written:
        for row in written:
            builder.remove("delete_step", attributive_label=row["label"])
    ctx.check(
        not written,
        f"a code STEP was written to the graph: {written}",
        f"raw -> {raw['message'][:300]}\ncode_step -> {legacy['message'][:300]}",
    )
    return (
        f"{len(tools)} authoring tools, no code arguments; step_type 'code' refused with "
        f"{json.loads(raw['message']).get('error')!r}; the old code_step argument creates nothing"
    )


@scenario(
    id="dev.codeexec.routes-and-storage",
    category="Code execution removed / API",
    description="As the signed-in admin call the archived resource routes (GET and PUT on the space's "
    "/resources, a resource id, and the instance-level path), read the OpenAPI document, and list the "
    "catalog's tables.",
    expected="Every archived route answers a JSON 404 (not a 500 and not the app's HTML), the API "
    "document lists no resource or code route, and a fresh catalog has no resources table.",
    tool="api",
    order=430,
)
def routes_and_storage(ctx):
    space_id = bom_space(ctx)
    answers = {}
    for path in (f"/api/spaces/{space_id}/resources", f"/api/spaces/{space_id}/resources/ID_probe", "/api/resources"):
        for method in ("GET", "PUT"):
            response = ctx.admin.request(method, path, json_body={} if method == "PUT" else None)
            answers[f"{method} {path}"] = (response.status_code, response.headers.get("content-type", ""))
    wrong = {k: v for k, v in answers.items() if v[0] != 404 or "json" not in v[1]}
    ctx.check(not wrong, f"archived resource routes do not answer a JSON 404: {wrong}")
    openapi = ctx.admin.get("/openapi.json")
    routes: list[str] = []
    if openapi.status_code == 200:
        routes = [p for p in openapi.json().get("paths", {}) if re.search(r"(?i)resource|/code|runner|sandbox", p)]
        ctx.check(not routes, f"the API document still lists {routes}")
    import sqlite3

    catalog = REPO / "data.db"
    ctx.step(f"list the tables of the catalog {catalog.name} (read-only)")
    with sqlite3.connect(f"file:{catalog}?mode=ro", uri=True) as db:
        tables = sorted(row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'"))
    ctx.check("resources" not in tables, "the catalog still has a resources table")
    return f"{len(answers)} archived routes answer JSON 404; no resources table" + (
        "; none in the API document" if openapi.status_code == 200 else "; the instance serves no OpenAPI document"
    )


@scenario(
    id="dev.codeexec.engine-refuses-legacy-step",
    category="Code execution removed / Runtime",
    description="Hand the engine's step executor a leftover step of kind 'code' (in process, nothing is "
    "written), and check the engine has no sandbox settings or runner module left to call.",
    expected="The step fails at once with a plain 'not supported' error, without an HTTP call, and the "
    "engine has no runner module, resources module or code-execution settings.",
    tool="engine",
    order=440,
)
def engine_refuses_legacy_step(ctx):
    python = REPO / ".venv" / "bin" / "python"
    if not python.exists():
        raise Skip("the product virtualenv is not at .venv, so the engine cannot be imported")
    probe = (
        "import json, time, importlib.util\n"
        "from Engine.server import execution_run, config\n"
        "t = time.monotonic()\n"
        "r = execution_run._execute_step('QA_DEV', {'id': 'ID_probe', 'query_id': '', 'kind': 'code', "
        "'resource_id': 'ID_x', 'endpoint': '', 'body': ''}, {})\n"
        "print(json.dumps({'result': r, 'seconds': round(time.monotonic() - t, 3),\n"
        "  'settings': [n for n in dir(config) if 'runner' in n.lower() or 'code_exec' in n.lower()],\n"
        "  'modules': [m for m in ('Engine.runner', 'Engine.server.resources', 'Engine.server.routes.resources')\n"
        "              if importlib.util.find_spec(m) is not None]}))\n"
    )
    ctx.step("in the product's Python: Engine.server.execution_run._execute_step(space, {kind: 'code', resource_id: ...}, {})")
    done = subprocess.run([str(python), "-c", probe], capture_output=True, text=True, cwd=str(REPO), timeout=60)
    ctx.check(done.returncode == 0, "the engine could not be asked to run a legacy code step", done.stderr[-2000:])
    reply = json.loads(done.stdout.strip().splitlines()[-1])
    result = reply["result"]
    ctx.check(
        result.get("_ok") is False and "not supported" in str(result.get("_error")),
        f"a legacy code step returned {result}",
    )
    ctx.check(reply["seconds"] < 1, f"refusing a legacy code step took {reply['seconds']}s")
    ctx.check(not reply["settings"], f"engine settings for the sandbox runner remain: {reply['settings']}")
    ctx.check(not reply["modules"], f"archived engine modules are still importable: {reply['modules']}")
    return f"refused in {reply['seconds']}s with {result.get('_error')!r}; no runner settings or modules"


@scenario(
    id="dev.codeexec.shipped-bundle",
    category="Code execution removed / UI",
    description="Search the built UI bundle (App/ui/dist) and the UI, authoring and MCP sources for the "
    "removed feature's controls and client: the Code execution editor, language choices, the resources "
    "client and the sandbox runner settings.",
    expected="None are shipped. The only code-step text left is the notice and the 'convert to HTTP "
    "request' button for a pre-removal STEP.",
    tool="static",
    order=450,
)
def shipped_bundle(ctx):
    needles = ("persistCodeResources", "code_step", "runner_url", "resource_name", "Code execution", "/resources")
    places = {
        "built bundle": sorted((REPO / "App/ui/dist/assets").glob("*.js")),
        "UI source": [p for p in (REPO / "App/ui/src").rglob("*.ts*") if ".test." not in p.name],
        "authoring source": list((REPO / "App/authoring/src").rglob("*.ts")),
        "MCP server source": list((REPO / "App/mcp/src").rglob("*.ts")),
    }
    if not places["built bundle"]:
        raise Skip("App/ui/dist has no built bundle to search")
    hits = []
    for place, files in places.items():
        for path in files:
            text = path.read_text(encoding="utf-8", errors="ignore")
            for needle in needles:
                if needle in text:
                    hits.append(f"{place}: {path.relative_to(REPO)} contains {needle!r}")
    ctx.check(not hits, f"{len(hits)} leftovers of the removed feature are shipped", "\n".join(hits[:40]))
    bundle = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in places["built bundle"])
    ctx.check(
        "convert to HTTP request" in bundle and "no longer supported" in bundle,
        "the built bundle lacks the notice and convert button for pre-removal code STEPs",
    )
    archived = [
        str(p.relative_to(REPO))
        for p in (REPO / "App/ui/src/services/resources.ts", REPO / "App/connector/src/resources.ts", REPO / "Engine/runner")
        if p.exists()
    ]
    ctx.check(not archived, f"archived files are back in the product tree: {archived}")
    return f"searched {sum(len(f) for f in places.values())} files; only the legacy-step notice remains"


SCHEMA_FILES = ("Docs/Example JSON schema/EXECUTION-package.schema.json", "Docs/Example JSON schema/QUERY-package.schema.json")
REFERENCE_SOURCES = (
    "README.md",
    "Docs",
    "public-docs",
    "Engine/schema",
    "Engine/server",
    "App/composer/src",
    "App/authoring/src",
    "App/ui/src/state",
)


@scenario(
    id="dev.codeexec.schema-references",
    category="Code execution removed / Schemas",
    description="Check the published package schemas: no code-step or resource fields, every internal "
    "$ref resolves. Follow every '*-package.schema.json' path that the README, docs and source comments "
    "name. Validate the runs stored on this instance against the EXECUTION schema.",
    expected="The schemas carry no code-execution fields and no dangling $ref, every path that is named "
    "exists, and stored runs are valid against the schema the README says they match.",
    tool="static",
    order=460,
    defect={
        "key": "docs:package-schema-references-broken",
        "severity": "P3",
        "component": "mcp",
        "title": "README and source comments point at schema files that do not exist, and the published EXECUTION schema rejects every stored run",
        "area": "Docs",
        "hypothesis": "The schema files were moved under 'Docs/Example JSON schema/' without updating references, "
        "and the engine added package fields (space_id, owner_id, sequence_query_id, auto_generate) without "
        "updating the schema, which sets additionalProperties: false.",
        "fix": "Point the references at the real paths, drop the temporalProperties reference, add the engine's "
        "fields to the EXECUTION schema and validate a composed package against it in a test.",
        "leverage": 2,
    },
)
def schema_references(ctx):
    import sqlite3

    from jsonschema import Draft202012Validator

    schemas = {}
    for name in SCHEMA_FILES:
        raw = (REPO / name).read_text(encoding="utf-8")
        schemas[name] = json.loads(raw)
        leftovers = sorted(set(re.findall(r'(?i)"(code|resource_id|resource_name|language)"', raw)))
        ctx.check(not leftovers, f"{name} still defines {leftovers}")
        definitions = set(schemas[name].get("$defs") or {})
        dangling = [
            ref for ref in re.findall(r'"\$ref"\s*:\s*"#/\$defs/([^"]+)"', raw) if ref not in definitions
        ]
        ctx.check(not dangling, f"{name} has $ref targets that do not exist: {dangling}")

    named: dict[str, set[str]] = {}
    pattern = re.compile(r"((?:Docs|Engine|App|public-docs)(?:/[\w\- ]+)*/[A-Z]+-package\.schema\.json)")
    for source in REFERENCE_SOURCES:
        root = REPO / source
        files = [root] if root.is_file() else [
            p for p in root.rglob("*") if p.suffix in (".md", ".py", ".sql", ".ts", ".tsx") and "code-execution" not in p.parts
        ]
        for path in files:
            for match in pattern.findall(path.read_text(encoding="utf-8", errors="ignore")):
                named.setdefault(match.strip(), set()).add(str(path.relative_to(REPO)))
    missing = {ref: sorted(where) for ref, where in named.items() if not (REPO / ref).exists()}

    validator = Draft202012Validator(schemas[SCHEMA_FILES[0]])
    rejected, checked, reasons = 0, 0, set()
    with sqlite3.connect(f"file:{REPO / 'data.db'}?mode=ro", uri=True) as db:
        for (package,) in db.execute("SELECT package FROM state ORDER BY rowid DESC LIMIT 50"):
            try:
                document = json.loads(package)
            except (TypeError, ValueError):
                continue
            checked += 1
            errors = list(validator.iter_errors(document))
            if errors:
                rejected += 1
                reasons.update(error.message[:140] for error in errors[:3])
    problems = []
    if missing:
        problems.append(f"{len(missing)} schema paths named in docs and source do not exist: {sorted(missing)}")
    if rejected:
        problems.append(f"{rejected} of {checked} stored runs are invalid against the EXECUTION schema")
    detail = "\n".join(
        [f"{ref}  (named in {', '.join(where[:4])})" for ref, where in sorted(missing.items())]
        + [f"jsonschema: {reason}" for reason in sorted(reasons)]
    )
    ctx.check(not problems, "; ".join(problems), detail)
    return f"schemas clean; {len(named)} named paths exist; {checked} stored runs validate"
