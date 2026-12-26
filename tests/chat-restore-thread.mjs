/**
 * Reloading the page reopens the conversation in progress.
 *
 * Run from App/ui: `npx tsx ../../tests/chat-restore-thread.mjs`
 */
import assert from "node:assert/strict";
import { chooseThreadToRestore } from "../App/ui/src/chat/restoreThread.ts";

const threads = [{ id: "newest" }, { id: "older" }];

assert.equal(chooseThreadToRestore(threads, null), "newest");
assert.equal(chooseThreadToRestore(threads, "older"), "older");
assert.equal(chooseThreadToRestore(threads, "missing"), "newest");
assert.equal(chooseThreadToRestore(threads, ""), null);
assert.equal(chooseThreadToRestore([], null), null);
assert.equal(chooseThreadToRestore([], "newest"), null);

console.log("ok");
