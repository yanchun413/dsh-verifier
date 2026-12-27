import assert from "node:assert/strict";
import path from "node:path";
import fs from "node:fs";
import { pathToFileURL } from "node:url";
const { apply } = await import(pathToFileURL(path.resolve("plugin/index.js")));
let dispose,
  sent = 0;
const tools = new Map();
const events = [];
function add(text) {
  const seq = events.length + 1;
  events.push({
    seq,
    type: "user/message",
    data: {
      id: String(seq),
      content: [{ type: "text", text }],
      source: { kind: "user" },
    },
  });
}
add("Write a report");
const agent = {
  id: "test-session",
  status: "running",
  session: { header: { cwd: process.cwd() }, snapshotEvents: () => events },
  inbox: { nextStep: [], nextTurn: [] },
};
const ctx = {
  agents: { get: () => agent },
  get: (k) =>
    k === "sessionController"
      ? {
          prompt: async (r) => {
            sent++;
            add(r.content[0].text);
            agent.status = "running";
          },
        }
      : undefined,
  tools: { register: (t) => tools.set(t.name, t) },
  systemPrompt: { getContextOrder: () => 1, context: () => {} },
  on: (_, fn) => (dispose = fn),
};
apply(ctx);
async function call(op, args = {}) {
  return JSON.parse(await tools.get("pipeline_" + op).execute(args, { agent }));
}
try {
  assert.equal((await call("current")).status, "empty");
  const { ticket } = await call("create", { codes: ["099"], goal: "report" });
  events.push({ seq: 2, type: "turn/end", time: Date.now() - 121000 });
  agent.status = "idle";
  for (let i = 0; i < 80 && sent === 0; i++)
    await new Promise((r) => setTimeout(r, 100));
  assert.equal(sent, 1);
  await assert.rejects(
    call("archive", { run: 1, note: "abandon" }),
    /用户新发言/,
  );
  await call("pause", { note: "waiting" });
  assert(!tools.has("pipeline_resume"));
  add("Continue");
  const r = await call("current");
  await assert.rejects(call("submit", { ticket, path: "proof.md" }));
  fs.writeFileSync("proof.md", "missing");
  const failed = await call("submit", { ticket: r.ticket, path: "proof.md" });
  assert.equal(failed.verdict, "FAIL");
  fs.writeFileSync("proof.md", "ready");
  const passed = await call("submit", {
    ticket: failed.ticket,
    path: "proof.md",
  });
  assert.equal(passed.status, "completed");
} finally {
  dispose();
}
