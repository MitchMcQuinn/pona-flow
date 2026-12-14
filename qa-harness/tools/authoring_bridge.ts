/**
 * QA bridge to the authoring MCP server (App/mcp), over stdio.
 *
 * The shipped entry point (App/mcp/run-mcp.sh) sends an agent key as X-Pona-Flow-Key.
 * The engine's authoring routes authenticate a human session, so the harness needs a
 * way to author as a signed-in person. This file builds the *same* server from the same
 * source (`createServer` in App/mcp/src/index.ts, unchanged) and only swaps the header
 * the connector sends:
 *
 *   QA_AUTHORING_SESSION=pfs_...   -> Authorization: Bearer pfs_...   (human session)
 *   QA_AUTHORING_AGENT_KEY=stg_... -> X-Pona-Flow-Key: stg_...        (as shipped)
 *
 * Run through tools/qalib/authoring.py, which starts it with App/mcp as the working
 * directory so tsx resolves the @pona-flow/* path aliases from App/mcp/tsconfig.json.
 */

import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const mcpRoot = resolve(here, "../../App/mcp");
const requireFromMcp = createRequire(resolve(mcpRoot, "package.json"));

async function main(): Promise<void> {
  const { createServer } = await import(pathToFileURL(resolve(mcpRoot, "src/index.ts")).href);
  const { connector } = await import(
    pathToFileURL(resolve(mcpRoot, "../connector/src/index.ts")).href
  );
  const { StdioServerTransport } = await import(
    pathToFileURL(requireFromMcp.resolve("@modelcontextprotocol/sdk/server/stdio.js")).href
  );

  const apiBase = (process.env.PONA_FLOW_API_BASE || "http://127.0.0.1:8765").replace(/\/$/, "");
  const session = (process.env.QA_AUTHORING_SESSION || "").trim();
  const agentKey = (process.env.QA_AUTHORING_AGENT_KEY || "").trim();
  if (!session && !agentKey) {
    throw new Error("set QA_AUTHORING_SESSION or QA_AUTHORING_AGENT_KEY");
  }

  const config = {
    apiBase,
    spaceId: (process.env.PONA_FLOW_SPACE_ID || "").trim(),
    agentKey,
  };
  connector.configure({
    apiBase,
    fetch: globalThis.fetch,
    headers: (): Record<string, string> =>
      session ? { Authorization: `Bearer ${session}` } : { "X-Pona-Flow-Key": agentKey },
  });

  const server = createServer(config);
  await server.connect(new StdioServerTransport());
  process.stderr.write(
    `qa authoring bridge ready (api=${apiBase}, auth=${session ? "session" : "agent-key"})\n`
  );
}

main().catch((error: unknown) => {
  process.stderr.write(
    `qa authoring bridge failed: ${error instanceof Error ? error.stack || error.message : String(error)}\n`
  );
  process.exit(1);
});
