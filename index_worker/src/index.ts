import { WorkflowEntrypoint, type WorkflowEvent, type WorkflowStep } from "cloudflare:workers";

interface Env {
  INDEX: KVNamespace;
  STATE: R2Bucket;
  INDEX_SECRET: string;
}

interface StartRequest {
  account: string;
  token: string;
  timestamp: number;
}

interface JobEvent {
  account: string;
}

interface Stub {
  uid: string;
  hash: string | null;
}

type Recipe = Record<string, unknown> & { hash?: string | null };
type Index = Record<string, Recipe>;

const encoder = new TextEncoder();
const decoder = new TextDecoder();
const indexPrefix = "recipe-index-v1-"; // Keep the existing KV key across format upgrades.
const tokenPrefix = "token/";
const jobPrefix = "job/";
const statePrefix = "state/";
const syncPrefix = "sync/";
const progressPrefix = "recipe-index-progress-";
const ttl = 90 * 24 * 3600;
const tokenTtl = ttl;
const batchSize = 8;
const intervalMs = 1500;
const fields = [
  "uid", "name", "cookbook_uid", "categories", "rating", "source", "created",
  "prep_minutes", "cook_minutes", "total_minutes", "servings_min", "servings_max",
  "on_favorites", "is_pinned", "in_trash", "total_time",
];

// Every key is derived from INDEX_SECRET, so without a real one requests could be
// forged and indexes sealed under a guessable key. Refuse to do anything instead.
function hasSecret(env: Env): boolean {
  return typeof env.INDEX_SECRET === "string" && env.INDEX_SECRET.length >= 32;
}

function bytesFromHex(hex: string): Uint8Array {
  if (!/^[0-9a-f]+$/.test(hex) || hex.length % 2) throw new Error("Invalid signature");
  return Uint8Array.from(hex.match(/../g)!, (part) => parseInt(part, 16));
}

function bytesFromBase64Url(value: string): Uint8Array {
  const base64 = value.replace(/-/g, "+").replace(/_/g, "/");
  return Uint8Array.from(atob(base64.padEnd(Math.ceil(base64.length / 4) * 4, "=")), (c) => c.charCodeAt(0));
}

async function digest(value: string): Promise<ArrayBuffer> {
  return crypto.subtle.digest("SHA-256", encoder.encode(value));
}

async function verifyRequest(request: Request, secret: string): Promise<StartRequest | null> {
  const body = await request.arrayBuffer();
  if (body.byteLength > 20_000) return null;
  const signature = request.headers.get("X-Index-Signature") ?? "";
  if (!/^[0-9a-f]{64}$/.test(signature)) return null;
  const key = await crypto.subtle.importKey("raw", await digest(`recipe-dispatch-v1:${secret}`),
    { name: "HMAC", hash: "SHA-256" }, false, ["verify"]);
  if (!await crypto.subtle.verify("HMAC", key, bytesFromHex(signature).buffer as ArrayBuffer, body)) return null;
  try {
    const parsed = JSON.parse(decoder.decode(body)) as StartRequest;
    if (!/^[0-9a-f]{64}$/.test(parsed.account) ||
        !Number.isInteger(parsed.timestamp) || Math.abs(Date.now() / 1000 - parsed.timestamp) > 300) return null;
    return parsed;
  } catch {
    return null;
  }
}

async function aesKey(secret: string, purpose: string, account?: string): Promise<CryptoKey> {
  const material = account ? `${purpose}:${secret}:${account}` : `${purpose}:${secret}`;
  return crypto.subtle.importKey("raw", await digest(material), "AES-GCM", false, ["decrypt", "encrypt"]);
}

async function tokenFor(env: Env, account: string): Promise<string> {
  const object = await env.STATE.get(tokenPrefix + account);
  if (!object || Number(object.customMetadata?.expiresAt) <= Date.now()) throw new Error("Index token expired or was deleted");
  const sealed = await object.text();
  const bytes = bytesFromBase64Url(sealed);
  const key = await aesKey(env.INDEX_SECRET, "recipe-token-v1");
  const plain = await crypto.subtle.decrypt(
    { name: "AES-GCM", iv: bytes.slice(0, 12), additionalData: encoder.encode(account) },
    key, bytes.slice(12),
  );
  return decoder.decode(plain);
}

async function decodeIndex(env: Env, account: string, blob: ArrayBuffer | null): Promise<Index> {
  if (!blob) return {};
  const bytes = new Uint8Array(blob);
  if (decoder.decode(bytes.slice(0, 4)) !== "RIX2") return {};
  const key = await aesKey(env.INDEX_SECRET, "recipe-index-v2", account);
  const plain = await crypto.subtle.decrypt(
    { name: "AES-GCM", iv: bytes.slice(4, 16), additionalData: encoder.encode(account) },
    key, bytes.slice(16),
  );
  const data = JSON.parse(decoder.decode(plain)) as { v: number; recipes: Index };
  if (data.v !== 2 || typeof data.recipes !== "object" || data.recipes === null) throw new Error("Invalid index");
  return data.recipes;
}

async function loadIndex(env: Env, account: string): Promise<Index> {
  return decodeIndex(env, account, await env.INDEX.get(indexPrefix + account, "arrayBuffer"));
}

async function loadState(env: Env, account: string, id: string): Promise<Index> {
  const object = await env.STATE.get(`${statePrefix}${account}/${id}`);
  if (!object) throw new Error("Index staging state missing");
  return decodeIndex(env, account, await object.arrayBuffer());
}

async function encodeIndex(env: Env, account: string, recipes: Index): Promise<Uint8Array> {
  const key = await aesKey(env.INDEX_SECRET, "recipe-index-v2", account);
  const nonce = crypto.getRandomValues(new Uint8Array(12));
  const plain = encoder.encode(JSON.stringify({ v: 2, recipes }));
  const ciphertext = new Uint8Array(await crypto.subtle.encrypt(
    { name: "AES-GCM", iv: nonce, additionalData: encoder.encode(account) }, key, plain,
  ));
  const blob = new Uint8Array(4 + nonce.length + ciphertext.length);
  blob.set(encoder.encode("RIX2"));
  blob.set(nonce, 4);
  blob.set(ciphertext, 16);
  return blob;
}

async function saveState(env: Env, account: string, id: string, recipes: Index): Promise<void> {
  await env.STATE.put(`${statePrefix}${account}/${id}`, await encodeIndex(env, account, recipes));
}

async function saveIndex(env: Env, account: string, id: string, recipes: Index): Promise<void> {
  const blob = await encodeIndex(env, account, recipes);
  await env.STATE.put(`${statePrefix}${account}/${id}`, blob);
  await env.INDEX.put(indexPrefix + account, blob, { expirationTtl: ttl });
}

async function saveProgress(env: Env, account: string, pending: number): Promise<void> {
  await env.INDEX.put(progressPrefix + account, JSON.stringify({ pending }), { expirationTtl: ttl });
}

async function jobId(env: Env, account: string): Promise<string | null> {
  const object = await env.STATE.get(jobPrefix + account);
  return object ? object.text() : null;
}

async function ensureJob(env: Env, workflow: Workflow, account: string): Promise<void> {
  const token = await env.STATE.head(tokenPrefix + account);
  if (!token || Number(token.customMetadata?.expiresAt) <= Date.now()) return;
  const existingId = await jobId(env, account);
  if (existingId) {
    try {
      const status = await (await workflow.get(existingId)).status();
      if (["queued", "running", "waiting", "paused"].includes(status.status)) return;
    } catch { /* A failed create can leave a pointer without an instance. */ }
    await env.STATE.delete(jobPrefix + account);
  }
  const id = crypto.randomUUID();
  const claimed = await env.STATE.put(jobPrefix + account, id, { onlyIf: { etagDoesNotMatch: "*" } });
  if (!claimed) return;
  try {
    await workflow.create({ id, params: { account } });
  } catch (error) {
    if (await jobId(env, account) === id) await env.STATE.delete(jobPrefix + account);
    throw error;
  }
}

async function paprikaGet(token: string, path: string): Promise<unknown> {
  const response = await fetch(`https://www.paprikaapp.com/api${path}`, {
    headers: { Authorization: `Bearer ${token}` },
    signal: AbortSignal.timeout(8000),
  });
  if (!response.ok) throw new Error(`Paprika returned ${response.status}`);
  const raw = new Uint8Array(await response.arrayBuffer());
  const data = raw[0] === 0x1f && raw[1] === 0x8b
    ? await new Response(new Blob([raw]).stream().pipeThrough(new DecompressionStream("gzip"))).json()
    : JSON.parse(decoder.decode(raw));
  return data.result;
}

function remaining(stubs: Stub[], index: Index): number {
  return stubs.filter(s => s.uid && index[s.uid]?.hash !== (s.hash ?? null)).length;
}

function summarize(recipe: Record<string, unknown>, hash: string | null): Recipe {
  const summary: Recipe = {};
  for (const field of fields) summary[field] = recipe[field] ?? null;
  summary.hash = hash;
  summary._ingredients = String(recipe.ingredients ?? "").toLowerCase();
  return summary;
}

export class IndexWorkflow extends WorkflowEntrypoint<Env, JobEvent> {
  async run(event: WorkflowEvent<JobEvent>, step: WorkflowStep): Promise<void> {
    if (!hasSecret(this.env)) throw new Error("INDEX_SECRET is missing or shorter than 32 characters");
    const { account } = event.payload;
    const status = await step.do("check recipe changes", async () => {
      const token = await tokenFor(this.env, account);
      const current = await paprikaGet(token, "/v2/sync/status/") as Record<string, unknown>;
      if (!Number.isInteger(current.recipes)) throw new Error("Paprika recipe change counter missing");
      const previous = await this.env.STATE.get(syncPrefix + account);
      const indexExists = await this.env.INDEX.get(indexPrefix + account) !== null;
      return { counter: current.recipes as number, unchanged: indexExists && previous !== null && Number(previous) === current.recipes };
    });
    if (status.unchanged) {
      await step.do("renew unchanged index", async () => {
        if (await jobId(this.env, account) !== event.instanceId) return;
        const blob = await this.env.INDEX.get(indexPrefix + account, "arrayBuffer");
        if (blob) await this.env.INDEX.put(indexPrefix + account, blob, { expirationTtl: ttl });
        await saveProgress(this.env, account, 0);
      });
    } else {
    const stubs = await step.do("list recipe stubs", async () => {
      const token = await tokenFor(this.env, account);
      return await paprikaGet(token, "/v2/sync/recipes/") as Stub[];
    });
    const pending = await step.do("plan index", async () => {
      if (await jobId(this.env, account) !== event.instanceId) return [] as Stub[];
      const index = await loadIndex(this.env, account);
      const hashes = new Map(stubs.filter(s => s.uid).map(s => [s.uid, s.hash ?? null]));
      for (const uid of Object.keys(index)) if (!hashes.has(uid)) delete index[uid];
      if (await jobId(this.env, account) === event.instanceId) {
        await saveIndex(this.env, account, event.instanceId, index);
        await saveProgress(this.env, account, remaining(stubs, index));
      }
      return stubs.filter(s => s.uid && index[s.uid]?.hash !== (s.hash ?? null)); // same set remaining() counts
    });
    for (let offset = 0; offset < pending.length; offset += batchSize) {
      const batch = pending.slice(offset, offset + batchSize);
      await step.do(`index batch ${offset / batchSize + 1}`, async () => {
        if (await jobId(this.env, account) !== event.instanceId) return 0;
        const token = await tokenFor(this.env, account);
        const index = await loadState(this.env, account, event.instanceId);
        let fetched = 0;
        for (const stub of batch) {
          if (index[stub.uid]?.hash === (stub.hash ?? null)) continue;
          if (fetched) await scheduler.wait(intervalMs);
          const recipe = await paprikaGet(token, `/v2/sync/recipe/${encodeURIComponent(stub.uid)}/`) as Record<string, unknown>;
          index[stub.uid] = summarize(recipe, stub.hash ?? null);
          if (await jobId(this.env, account) !== event.instanceId) return 0;
          await saveState(this.env, account, event.instanceId, index);
          fetched++;
        }
        if (await jobId(this.env, account) !== event.instanceId) return 0;
        await saveIndex(this.env, account, event.instanceId, index);
        await saveProgress(this.env, account, remaining(stubs, index));
        console.log(JSON.stringify({ event: "index_checkpoint", account: account.slice(0, 8), indexed: Object.keys(index).length }));
        return fetched;
      });
    }
    await step.do("record recipe change counter", async () => {
      if (await jobId(this.env, account) === event.instanceId) {
        await this.env.STATE.put(syncPrefix + account, String(status.counter));
      }
    });
    }
    await step.do("finish index", async () => {
      if (await jobId(this.env, account) === event.instanceId) {
        await this.env.STATE.delete(jobPrefix + account);
      }
      await this.env.STATE.delete(`${statePrefix}${account}/${event.instanceId}`);
    });
  }
}

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const workflow = (ctx.exports as { IndexWorkflow: Workflow }).IndexWorkflow;
    const path = new URL(request.url).pathname;
    if (request.method !== "POST" || (path !== "/start" && path !== "/delete")) return new Response("Not found", { status: 404 });
    if (!hasSecret(env)) {
      console.error("INDEX_SECRET is missing or shorter than 32 characters; refusing requests");
      return new Response("Service unavailable", { status: 503 });
    }
    const body = await verifyRequest(request, env.INDEX_SECRET);
    if (!body) return new Response("Unauthorized", { status: 401 });
    const { account } = body;
    if (path === "/delete") {
      const id = await jobId(env, account);
      if (id) {
        try {
          const instance = await workflow.get(id);
          const status = await instance.status();
          if (["queued", "running", "waiting", "paused"].includes(status.status)) await instance.terminate();
        } catch { /* Continue deleting data when the instance no longer exists. */ }
      }
      await Promise.all([
        env.STATE.delete(tokenPrefix + account),
        env.STATE.delete(jobPrefix + account),
        env.STATE.delete(syncPrefix + account),
        ...(id ? [env.STATE.delete(`${statePrefix}${account}/${id}`)] : []),
        env.INDEX.delete(indexPrefix + account),
        env.INDEX.delete(progressPrefix + account),
      ]);
      return Response.json({ deleted: true });
    }
    if (typeof body.token !== "string" || body.token.length > 2000) return new Response("Bad request", { status: 400 });
    // Verify the token can be opened before persisting it in the job queue.
    const sealed = bytesFromBase64Url(body.token);
    await crypto.subtle.decrypt(
      { name: "AES-GCM", iv: sealed.slice(0, 12), additionalData: encoder.encode(account) },
      await aesKey(env.INDEX_SECRET, "recipe-token-v1"), sealed.slice(12),
    );
    await env.STATE.put(tokenPrefix + account, body.token, {
      customMetadata: { expiresAt: String(Date.now() + tokenTtl * 1000) },
    });
    await ensureJob(env, workflow, account);
    return Response.json({ queued: true });
  },
  async scheduled(_event: ScheduledEvent, env: Env, ctx: ExecutionContext): Promise<void> {
    if (!hasSecret(env)) {
      console.error("INDEX_SECRET is missing or shorter than 32 characters; skipping scheduled sync");
      return;
    }
    const workflow = (ctx.exports as { IndexWorkflow: Workflow }).IndexWorkflow;
    let tokenCursor: string | undefined;
    do {
      const page = await env.STATE.list({ prefix: tokenPrefix, cursor: tokenCursor });
      await Promise.all(page.objects.map(async object => {
        const account = object.key.slice(tokenPrefix.length);
        const current = await env.STATE.head(object.key);
        if (current && Number(current.customMetadata?.expiresAt) <= Date.now()) {
          await Promise.all([env.STATE.delete(object.key), env.STATE.delete(syncPrefix + account)]);
        } else if (current) {
          await ensureJob(env, workflow, account);
        }
      }));
      tokenCursor = page.truncated ? page.cursor : undefined;
    } while (tokenCursor);
    let cursor: string | undefined;
    do {
      const page = await env.STATE.list({ prefix: statePrefix, cursor });
      const expired = page.objects.filter(object => Date.now() - object.uploaded.getTime() > 24 * 3600_000);
      await Promise.all(expired.map(async object => {
        const [account, id] = object.key.slice(statePrefix.length).split("/");
        const token = await env.STATE.head(tokenPrefix + account);
        if (await jobId(env, account) !== id || !token || Number(token.customMetadata?.expiresAt) <= Date.now()) {
          await env.STATE.delete(object.key);
        }
      }));
      cursor = page.truncated ? page.cursor : undefined;
    } while (cursor);
  },
};
