/**
 * The top-bar space name lists the caller's spaces and ends with "create space".
 *
 * DEF-agency-owner-003. Run from App/ui: `npx tsx ../../tests/space-switcher.mjs`
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { spaceMenuEntries } from "../App/ui/src/components/spaceMenu.ts";

const spaces = [
  { id: "CLIENT_ACME", label: "Client Acme" },
  { id: "CLIENT_BOLT", label: "Client Bolt" }
];

const offered = spaceMenuEntries(spaces, true);
assert.deepEqual(
  offered.map((entry) => (entry.kind === "space" ? entry.id : entry.label)),
  ["CLIENT_ACME", "CLIENT_BOLT", "create space"]
);
assert.equal(offered.at(-1)?.kind, "create");
assert.equal(offered.at(-1)?.kind === "create" ? offered.at(-1).label : "", "create space");
assert.equal(offered[0].kind === "space" ? offered[0].label : "", "Client Acme");
assert.equal(offered[1].kind === "space" ? offered[1].label : "", "Client Bolt");

const member = spaceMenuEntries(spaces, false);
assert.equal(member.length, 2);
assert.ok(member.every((entry) => entry.kind === "space"));
assert.equal(member.at(-1)?.kind, "space");

const firstOnly = spaceMenuEntries([], true);
assert.deepEqual(firstOnly, [{ kind: "create", label: "create space" }]);

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const switcher = readFileSync(join(root, "App/ui/src/components/SpaceSwitcher.tsx"), "utf8");
const topbar = readFileSync(join(root, "App/ui/src/components/TopBar.tsx"), "utf8");
const lifecycle = readFileSync(join(root, "App/ui/src/hooks/useSpacesLifecycle.ts"), "utf8");
const app = readFileSync(join(root, "App/ui/src/App.tsx"), "utf8");

const mapAt = switcher.indexOf("entries.map");
const createAt = switcher.indexOf('data-testid="space-menu-create"');
assert.ok(mapAt >= 0 && createAt > mapAt, "create space is rendered from the menu entries");
assert.match(switcher, /spaceMenuEntries\(spaces, canCreateSpace\)/);
assert.match(switcher, /id="space-selector"/);
assert.match(switcher, /data-testid="space-selector-menu"/);
assert.match(switcher, /data-space-id=\{selectedSpaceId \|\| ""\}/);
assert.doesNotMatch(topbar, /<span[^>]*id="space-selector"/);
assert.match(topbar, /<SpaceSwitcher/);
assert.match(
  lifecycle,
  /const showCreateSpaceModal = bootstrapCreateSpace \|\| createSpaceModal\.open/
);
assert.match(lifecycle, /function openCreateSpaceModal/);
assert.match(lifecycle, /if \(!spaceId \|\| spaceId === state\.spaceId\) return/);
assert.match(app, /onCreateSpace=\{spacesLifecycle\.openCreateSpaceModal\}/);
assert.match(app, /onSelectSpace=\{spacesLifecycle\.selectSpace\}/);

console.log("ok");
