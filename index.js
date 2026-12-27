import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { spawn } from "node:child_process";

export const name = "dsh-verifier";
export const inject = ["agents", "tools", "systemPrompt"];
const base = path.dirname(fileURLToPath(import.meta.url));
const marker = "【DSH Verifier 自动提醒】";
const defaults = JSON.parse(
  fs.readFileSync(path.join(base, "prompts.json"), "utf8"),
);
const overrides = path.join(base, "data", "prompts.json");
let latest = {},
  stamp;
function message(id, params = {}) {
  try {
    const version = fs.statSync(overrides, { throwIfNoEntry: false })?.mtimeMs;
    if (version !== stamp) {
      latest =
        version == null ? {} : JSON.parse(fs.readFileSync(overrides, "utf8"));
      stamp = version;
    }
  } catch {
    /* Keep last complete version during a file replacement. */
  }
  return (latest[id] ?? defaults[id].default).replace(
    /\{(\w+)\}/g,
    (m, k) => params[k] ?? m,
  );
}

const text = { type: "string" };
const specs = {
  list: ["tool.list"],
  product_list: ["tool.product_list"],
  product_read: ["tool.product_read",{path:text}],
  product_asset: ["tool.product_asset",{path:text}],
  product_change: ["tool.product_change",{ticket:text,revision:text,note:text,evidence:{type:"array",items:text},remove:{type:"array",items:text}}],
  rollback: ["tool.pipeline_rollback",{ticket:text,step:{type:"integer",minimum:1},note:text}],
  current: ["tool.current"],
  status: ["tool.status"],
  create: [
    "tool.create",
    { codes: { type: "array", items: text }, goal: text },
  ],
  add: ["tool.add", { codes: { type: "array", items: text }, goal: text }],
  submit: [
    "tool.submit",
    {
      ticket: text,
      path: text,
      note: text,
      evidence: { type: "array", items: text, maxItems: 200 },
    },
  ],
  sleep: [
    "tool.sleep",
    { seconds: { type: "integer", minimum: 1, maximum: 3600 }, note: text },
  ],
  pause: ["tool.pause", { note: text }],
  feedback: ["tool.feedback", { note: text }],
  restart: ["tool.restart", { ticket: text, note: text }],
  replace: ["tool.replace", {run:{type:"integer"}, note:text, goal:text, codes:{type:"array", items:text}}],
  archive: ["tool.archive", { run: { type: "integer" }, note: text }],
};

export function messages(events, seed = 0) {
  const history = [];
  for (const { type, data: m, seq } of events) {
    if (seq < seed || type !== "user/message" || m.source?.kind !== "user")
      continue;
    const content = m.content
      .filter((b) => b.type === "text")
      .map((b) => b.text)
      .join("\n");
    if (content.trimStart().startsWith(marker)) continue;
    history.push({
      seq,
      id: String(m.id ?? seq),
      text: content || message("plugin.nontext"),
    });
  }
  return history;
}
function isRoot(a) {
  return (
    a?.session &&
    a.session.header?.origin !== "subagent" &&
    a.session.header?.lineage?.origin !== "subagent"
  );
}
function context(agent, ctx, op, args) {
  if (!isRoot(agent)) throw Error(message("plugin.root"));
  const events = agent.session.snapshotEvents();
  const history = messages(
    events,
    agent.session.inheritedEventCount ?? agent.session.header?.seedLength ?? 0,
  );
  const cwd =
    ctx.get("workingDirectory")?.get(agent.session) ?? agent.session.header.cwd;
  const title = events.findLast((e) => e.type === "session/title")?.data?.title;
  const keys = Object.keys(specs[op][1] ?? {});
  const params = Object.fromEntries(keys.map((k) => [k, args[k]]));
  if (op !== "submit" && keys.some((k) => args[k] == null))
    throw Error(message("plugin.missing", { fields: keys.join(", ") }));
  return {
    ...params,
    sid: agent.id,
    title: title?.slice(0, 490) ?? "",
    cwd,
    history,
  };
}
export function idle(a, now = Date.now(), due = false) {
  if (
    !isRoot(a) ||
    a.status !== "idle" ||
    !a.inbox ||
    a.inbox.nextTurn.length ||
    a.inbox.nextStep.length
  )
    return null;
  const e = a.session
    .snapshotEvents()
    .findLast((x) => x.type === "turn/end" || x.type === "turn/start");
  if (e?.type !== "turn/end") return null;
  const last = typeof e.time === "number" ? e.time : Date.parse(e.time);
  if (!Number.isFinite(last) || now - last < (due ? 0 : 120000)) return null;
  return {
    sid: a.id,
    epoch: String(e.seq) + "-" + last,
    idle_ms: now - last,
    running: false,
    queued: 0,
  };
}

export async function check(ctx, api, sid, due = false, pausedAt = null) {
  let agent = ctx.agents.get(sid);
  if (!agent) {
    const resolver = ctx.get("sessionController");
    if (!resolver?.resolveAgent) return;
    agent = (await resolver.resolveAgent(sid))?.agent;
  }
  if (pausedAt != null) {
    if (!isRoot(agent)) return;
    const last = messages(
      agent.session.snapshotEvents(),
      agent.session.inheritedEventCount ??
        agent.session.header?.seedLength ??
        0,
    ).at(-1);
    if (last && last.seq > pausedAt)
      await api("task/sync", { sid, history: [last] });
    return;
  }
  const q = idle(agent, Date.now(), due);
  if (!q) return;
  const job = await api("pulse", q);
  if (!job.rpc) return;
  let sent = false,
    detail = message("plugin.changed");
  try {
    if (idle(ctx.agents.get(sid), Date.now(), due)?.epoch !== q.epoch) return;
    const payload = {
      sessionId: sid,
      mode: "queue",
      clientTimeZone: "Asia/Shanghai",
      content: [{ type: "text", text: job.text }],
    };
    const control = ctx.get("sessionController");
    if (control)
      await control.prompt(
        { ...payload, requestId: job.rpc },
        AbortSignal.timeout(20000),
      );
    else {
      const { result } = await ctx
        .get("apiProxy")
        .sessions.prompt({ rpcId: job.rpc, payload });
      if (!result.ok) throw Error("prompt");
    }
    sent = true;
  } catch {
    detail = message("plugin.failed");
  } finally {
    await api("receipt", { sid, rpc: job.rpc, sent, detail });
  }
}

export function apply(ctx) {
  const config = JSON.parse(
    fs.readFileSync(path.join(base, "data", "plugin.json"), "utf8"),
  );
  if (!config.key || !Number.isInteger(config.port))
    throw Error(message("plugin.init"));
  let stopped = false,
    timer,
    autoStarted = false;
  async function api(endpoint, data, signal) {
    const res = await fetch(
      "http://127.0.0.1:" + config.port + "/plugin/" + endpoint,
      {
        method: data ? "POST" : "GET",
        redirect: "error",
        signal: signal ?? AbortSignal.timeout(data ? 540000 : 15000),
        headers: {
          Authorization: "Bearer " + config.key,
          "Content-Type": "application/json",
        },
        body: data ? JSON.stringify(data) : undefined,
      },
    );
    const value = await res.json();
    if (!res.ok) throw Error(value.detail ?? message("plugin.offline"));
    return value;
  }
  for (const [op, [description, properties = {}]] of Object.entries(specs)) {
    const required = op === "submit" ? ["ticket"] : Object.keys(properties);
    ctx.tools.register({
      name: op.startsWith("product_") ? op : "pipeline_" + op,
      get description() {
        return message(description);
      },
      timeoutMs: 600000,
      parameters: {
        type: "object",
        properties,
        required,
        additionalProperties: false,
      },
      output: {
        schema: { type: "string" },
        render: (_, value) => [{ type: "text", text: value }],
      },
      async execute(args, exec) {
        const data =
          op === "list" ? undefined : context(exec.agent, ctx, op, args);
        const result = await api(
          op === "list" ? "menu" : "task/" + op,
          data,
          exec.signal,
        );
        if (op === "product_asset") {
          const dest = path.join(data.cwd,"verifier-"+crypto.randomUUID()+".png");
          fs.writeFileSync(dest,Buffer.from(result.png,"base64"),{flag:"wx"});
          return JSON.stringify({path:dest,revision:result.revision});
        }
        return JSON.stringify(result);
      },
    });
  }
  ctx.systemPrompt.context({
    name: "verifier:usage",
    order: ctx.systemPrompt.getContextOrder("WORKING_DIRECTORY") + 2,
    required: true,
    interpolate: false,
    text: ({ agent }) => (isRoot(agent) ? message("dsh.system") : ""),
  });
  async function poll() {
    try {
      const ids = await api("watch?replies=1&version=0.7.1");
      for (const item of ids) {
        if (stopped) return;
        try {
          await check(ctx, api, item.sid ?? item, !!item.due, item.pausedAt);
        } catch (err) {
          console.warn(message("plugin.watch"), err.name);
        }
      }
    } catch (e) {
      if (
        !autoStarted &&
        config.autostart &&
        e.cause?.code === "ECONNREFUSED"
      ) {
        autoStarted = true;
        const p = spawn(
          path.join(base, ".venv", "Scripts", "python.exe"),
          ["run.py", "serve"],
          { cwd: base, windowsHide: true, detached: true, stdio: "ignore" },
        );
        p.on("error", () => console.warn(message("plugin.start")));
        p.unref();
      }
    } finally {
      if (!stopped) timer = setTimeout(poll, 5000);
    }
  }
  ctx.on("dispose", () => {
    stopped = true;
    clearTimeout(timer);
  });
  void poll();
}
