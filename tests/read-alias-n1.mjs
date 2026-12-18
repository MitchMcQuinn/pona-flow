/**
 * DEF-harness-005: a read that returns n1.<prop> runs and returns that property.
 *
 * create_operation documents return_items as { expression: 'n1.name' }. The MATCH
 * names the node after its attributive_label, so a saved `n1.title` used to fail
 * at run time with "Variable `n1` not defined". The documented alias is rewritten
 * onto that variable. A bare `n.<prop>` on the same node still rewrites, and an
 * explicit variable (including one that only starts with n1, such as n12.role_id)
 * is left alone.
 *
 * When local Neo4j answers, the composed read is executed and must return the
 * property. A missing database skips that check. Run from App/ui:
 *   npx tsx ../../tests/read-alias-n1.mjs
 */

import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { buildOperationQuery } from "../App/authoring/src/index.ts";
import composer from "./helpers/composer.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const LABEL = "qn1read_ticket";
const TITLE = "Gate A";

function readQuery(expression, attributiveLabel = LABEL, extra = {}) {
  return buildOperationQuery(
    {
      name: "n1 read",
      operation: "read",
      node_label: "INSTANCE",
      attributive_label: attributiveLabel,
      return_items: [{ expression, alias: "found_title" }],
      ...extra,
    },
    { queryId: "q-n1", entityIds: [] }
  );
}

function readCypher(expression, attributiveLabel = LABEL) {
  return composer.composeQuery(readQuery(expression, attributiveLabel)).cypher;
}

const documented = readCypher("n1.title");
assert.match(
  documented,
  new RegExp(
    `MATCH \\(${LABEL}:INSTANCE \\{ attributive_label: '${LABEL}' \\}\\)`
  ),
  documented
);
assert.match(documented, new RegExp(`RETURN ${LABEL}\\.title AS found_title`), documented);
assert.doesNotMatch(documented, /(?<![A-Za-z0-9_])n1(?![A-Za-z0-9_])/);

const bare = readCypher("n.title");
assert.match(bare, new RegExp(`RETURN ${LABEL}\\.title AS found_title`), bare);

const explicit = readCypher(`${LABEL}.title`);
assert.match(explicit, new RegExp(`RETURN ${LABEL}\\.title AS found_title`), explicit);

const roleId = readCypher("n12.role_id");
assert.match(roleId, /RETURN n12\.role_id AS found_title/, roleId);
assert.doesNotMatch(roleId, new RegExp(`${LABEL}2`));

const words = readCypher("toInteger(coalesce(n1.count, 0))");
assert.match(
  words,
  new RegExp(`RETURN toInteger\\(coalesce\\(${LABEL}\\.count, 0\\)\\) AS found_title`),
  words
);
assert.match(words, /toInteger/);
assert.match(words, /coalesce/);

const namedN = readCypher("n1.title", "n");
assert.match(namedN, /MATCH \(n:INSTANCE \{ attributive_label: 'n' \}\)/, namedN);
assert.match(namedN, /RETURN n\.title AS found_title/, namedN);

const alreadyN1 = readCypher("n1.title", "n1");
assert.match(alreadyN1, /MATCH \(n1:INSTANCE \{ attributive_label: 'n1' \}\)/, alreadyN1);
assert.match(alreadyN1, /RETURN n1\.title AS found_title/, alreadyN1);
const bareOnN1 = readCypher("n.title", "n1");
assert.match(bareOnN1, /RETURN n1\.title AS found_title/, bareOnN1);

const updated = buildOperationQuery(
  {
    name: "n1 update",
    operation: "update",
    node_label: "INSTANCE",
    attributive_label: LABEL,
    set_expressions: ["n1.status = $status"],
  },
  { queryId: "q-n1-set", entityIds: [] }
);
const updateCypher = composer.composeQuery(updated).cypher;
assert.match(updateCypher, new RegExp(`SET ${LABEL}\\.status = \\$status`), updateCypher);
assert.doesNotMatch(updateCypher, /(?<![A-Za-z0-9_])n1(?![A-Za-z0-9_])/);

function liveReturn(cypher) {
  const python = path.join(root, ".venv/bin/python");
  const script = `
import os, sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root / "Engine"))
label = sys.argv[2]
title = sys.argv[3]
cypher = sys.stdin.read()
from server import config
config.load_env_files()
uri = (os.environ.get("NEO4J_URI") or "").strip()
password = os.environ.get("NEO4J_PASSWORD") or ""
if not uri or not password:
    print("SKIP")
    raise SystemExit(0)
try:
    from neo4j import GraphDatabase
    from server.graph import direct_bolt_uri
except Exception:
    print("SKIP")
    raise SystemExit(0)
user = (os.environ.get("NEO4J_USER") or "neo4j").strip() or "neo4j"
try:
    driver = GraphDatabase.driver(direct_bolt_uri(uri), auth=(user, password), connection_timeout=3)
    driver.verify_connectivity()
except Exception:
    print("SKIP")
    raise SystemExit(0)

def cleanup(session):
    session.run(
        "MATCH (n:INSTANCE {attributive_label: $label}) DETACH DELETE n",
        {"label": label},
    ).consume()

try:
    with driver.session() as session:
        cleanup(session)
        session.run(
            "CREATE (:INSTANCE {attributive_label: $label, title: $title})",
            {"label": label, "title": title},
        ).consume()
        try:
            row = session.run(cypher).single()
            value = "" if row is None else row.get("found_title")
        finally:
            cleanup(session)
finally:
    driver.close()
print("" if value is None else value)
`;
  const result = spawnSync(python, ["-c", script, root, LABEL, TITLE], {
    input: cypher,
    encoding: "utf8",
  });
  if (result.error && result.error.code === "ENOENT") return "SKIP";
  if (result.status !== 0) {
    const detail = (result.stderr || result.stdout || "").trim();
    throw new Error(detail || `neo4j read exited ${result.status}`);
  }
  return (result.stdout || "").trim();
}

const live = liveReturn(documented);
if (live === "SKIP") {
  console.log("read-alias-n1: composed ok; local neo4j skipped");
} else {
  assert.equal(live, TITLE, documented);
  console.log("read-alias-n1: ok");
}
