/**
 * Diagnostic: GroupedNav must give every mapped group and item a stable unique
 * React key (DEF-harness-015 / reg.ui.nav-key-warning).
 *
 * Workbench navigation used to log:
 *   Each child in a list should have a unique "key" prop.
 *   Check the render method of `GroupedNav`.
 * because `listItems.map` returned item elements with no key. Missing keys are
 * harmless to look at, but list items can keep stale state when groups are
 * reordered or deleted.
 *
 * Run (from App/ui, where tsx is installed):
 *   npx tsx ../../tests/grouped-nav-list-keys.mjs
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
// Resolve React from App/ui: this file lives in tests/, so a bare "react"
// import would not find App/ui/node_modules.
import { createElement } from "../App/ui/node_modules/react/index.js";
import { renderToStaticMarkup } from "../App/ui/node_modules/react-dom/server.node.js";
import { GroupedNav, PlainNavItem } from "../App/ui/src/components/GroupedNav.tsx";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const src = readFileSync(join(root, "App/ui/src/components/GroupedNav.tsx"), "utf8");

assert.match(
  src,
  /named\.map\(\(group\) => \{[\s\S]*?<div\s+key=\{group\.title\}/,
  "named groups must keep a stable key on the mapped group element"
);
assert.match(
  src,
  /listItems\.map\(\(item\) =>[\s\S]{0,240}key=\{item\.id\}/,
  "mapped nav items must use the item id as a React key"
);

function captureKeyWarnings(render) {
  const warnings = [];
  const orig = console.error;
  console.error = (...args) => {
    warnings.push(args.map(String).join(" "));
  };
  try {
    render();
  } finally {
    console.error = orig;
  }
  return warnings.filter(
    (text) =>
      /unique ["']key["'] prop/i.test(text) ||
      /two children with the same key/i.test(text) ||
      /Encountered two children with the same key/i.test(text)
  );
}

function renderNav(items, groupOrder, selectedId = null) {
  return renderToStaticMarkup(
    createElement(GroupedNav, {
      title: "sequences",
      tour: "sequences",
      addLabel: "add sequence",
      addTestId: "nav-add-sequence",
      items,
      groupOrder,
      loading: false,
      error: null,
      emptyText: "no sequences yet.",
      loadingText: "loading sequences...",
      selectedId,
      labelOf: (item) => item.label,
      onAdd: () => {},
      onAddGroup: () => {},
      onDeleteGroup: () => {},
      onReorderItems: () => {},
      onReorderGroups: () => {},
      renderItem: (item, ctx) =>
        createElement(PlainNavItem, {
          id: item.id,
          label: item.label,
          groupTitle: item.groupTitle,
          selected: ctx.selected,
          testId: "nav-item",
          drag: ctx.drag,
          reorder: ctx.reorder,
          onSelect: () => {},
          onDelete: () => {},
          editLabel: `edit ${item.label}`,
          deleteLabel: `delete ${item.label}`,
          showEdit: false
        })
    })
  );
}

const grouped = [
  { id: "seq-alpha", groupTitle: "Ops", sortOrder: 0, label: "Alpha" },
  { id: "seq-beta", groupTitle: "Ops", sortOrder: 1, label: "Beta" },
  { id: "seq-gamma", groupTitle: "Review", sortOrder: 2, label: "Gamma" },
  { id: "seq-loose", groupTitle: null, sortOrder: 3, label: "Loose" }
];

const groupedWarnings = captureKeyWarnings(() => {
  // SSR skips the expand-first-group effect, so grouped rows stay collapsed.
  // The ungrouped tail still maps through renderList, which is the missing-key site.
  const html = renderNav(grouped, ["Ops", "Review"], "seq-alpha");
  assert.match(html, /Ops/);
  assert.match(html, /Review/);
  assert.match(html, /Loose/);
});
assert.equal(
  groupedWarnings.length,
  0,
  `grouped nav must not warn about list keys:\n${groupedWarnings.join("\n")}`
);

const ungrouped = [
  { id: "seq-one", groupTitle: null, sortOrder: 0, label: "One" },
  { id: "seq-two", groupTitle: null, sortOrder: 1, label: "Two" }
];
const ungroupedWarnings = captureKeyWarnings(() => {
  const html = renderNav(ungrouped, []);
  assert.match(html, /One/);
  assert.match(html, /Two/);
});
assert.equal(
  ungroupedWarnings.length,
  0,
  `ungrouped nav must not warn about list keys:\n${ungroupedWarnings.join("\n")}`
);

console.log("ok: GroupedNav mapped groups and items have unique keys");
