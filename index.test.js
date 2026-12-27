import test from "node:test";
import assert from "node:assert/strict";
import { messages, idle, check } from "./index.js";
const make = () => ({
  id: "s",
  status: "idle",
  inbox: { nextTurn: [], nextStep: [] },
  session: { snapshotEvents: () => [{ seq: 4, type: "turn/end", time: 1000 }] },
});
test("strict boundary and both queues", () => {
  const a = make();
  assert.equal(idle(a, 120999), null);
  assert.equal(idle(a, 121000).idle_ms, 120000);
  a.inbox.nextTurn.push(1);
  assert.equal(idle(a), null);
  a.inbox.nextTurn.pop();
  a.inbox.nextStep.push(1);
  assert.equal(idle(a), null);
  a.inbox.nextStep.pop();
  a.status = "running";
  assert.equal(idle(a), null);
});
test("only original user evidence", () => {
  const ev = (seq, text, kind = "user") => ({
    seq,
    type: "user/message",
    data: { source: { kind }, content: [{ type: "text", text }] },
  });
  const log = [
    ev(1, "old"),
    ev(2, "A"),
    ev(3, "【DSH Verifier 自动提醒】task"),
    ev(4, "context", "system"),
    ev(5, "B"),
  ];
  assert.deepEqual(
    messages(log, 2).map((x) => x.text),
    ["A", "B"],
  );
});
test("queue is rechecked immediately before dispatch", async () => {
  let count = 0;
  const a = make(),
    ctx = {
      agents: { get: () => a },
      get: () => ({
        prompt: async (q) => {
          assert.equal(q.sessionId, "s");
          assert.equal(q.mode, "queue");
          count++;
        },
      }),
    };
  const api = async (ep) => (ep === "pulse" ? { rpc: "r", text: "hello" } : {});
  await check(ctx, api, "s");
  await check(
    ctx,
    async (ep) => {
      a.status = "running";
      return api(ep);
    },
    "s",
  );
  assert.equal(count, 1);
});
