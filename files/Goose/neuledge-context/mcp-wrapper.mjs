
// mcp-wrapper.mjs - stdio shim for Goose 1.64 in front of @neuledge/context.
// Goose first sends "server/discover" (id 0) and waits ~10 s. If the server is slow to
// start (cold disk / busy CPU), Goose gives up, sends legacy "initialize" (id 1), and the
// late reply to discover (id 0) then breaks the handshake:
//   "uncorrelated error response: expected id 1, error response carried 0".
// This shim answers server/discover immediately with -32601 (Method not found), which makes
// Goose fall back to the legacy initialize handshake right away, and never forwards
// server/discover to the child, so no late id 0 reply can appear.
import { spawn } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const cli = path.join(here, "node_modules", "@neuledge", "context", "dist", "cli.js");
const child = spawn(process.execPath, [cli, "serve", ...process.argv.slice(2)], {
  stdio: ["pipe", "pipe", "inherit"],
  windowsHide: true,
});

child.stdout.pipe(process.stdout);
child.stdin.on("error", () => {});
child.on("exit", (code, signal) => process.exit(code ?? (signal ? 1 : 0)));
child.on("error", (err) => {
  process.stderr.write("mcp-wrapper: failed to start context: " + String(err) + "\n");
  process.exit(1);
});

let buf = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => {
  buf += chunk;
  let idx;
  while ((idx = buf.indexOf("\n")) !== -1) {
    let line = buf.slice(0, idx);
    buf = buf.slice(idx + 1);
    if (line.endsWith("\r")) line = line.slice(0, -1);
    handleLine(line);
  }
});
process.stdin.on("end", () => {
  if (buf.trim()) handleLine(buf);
  buf = "";
  child.stdin.end();
});

function handleLine(line) {
  const clean = line.replace(/^\uFEFF/, "");
  if (!clean.trim()) return;
  let msg = null;
  try { msg = JSON.parse(clean); } catch { msg = null; }
  if (msg && !Array.isArray(msg) && msg.method === "server/discover") {
    if (msg.id !== undefined && msg.id !== null) {
      process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id: msg.id, error: { code: -32601, message: "Method not found" } }) + "\n");
    }
    return; // never forward discover to the child
  }
  child.stdin.write(clean + "\n");
}

