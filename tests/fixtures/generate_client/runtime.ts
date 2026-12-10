// Runtime checks of client.ts (the golden file) against a fake fetch, run with
// Node's type stripping by tests/test_generate_client.py. Not type-checked by
// tsc (it uses node:assert), so it sticks to plain, erasable TypeScript.
import assert from "node:assert/strict";

import { ApiError, createClient } from "./client.ts";

interface Seen {
  url: string;
  init: RequestInit;
}

const seen: Seen[] = [];
let answer: () => Response = () => Response.json({});

const fake = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
  seen.push({ url: String(input), init: init ?? {} });
  return answer();
};

const api = createClient({
  baseUrl: "https://api.test/",
  headers: () => ({ Authorization: "Bearer t" }),
  fetch: fake,
});

function last(): Seen {
  const call = seen.at(-1);
  assert.ok(call, "fetch was not called");
  return call;
}

async function rejection(promise: Promise<unknown>): Promise<unknown> {
  try {
    await promise;
  } catch (error) {
    return error;
  }
  assert.fail("expected a rejection");
}

// Query strings: arrays repeat the key, null and undefined are skipped.
answer = () => Response.json({ items: [], total: 0 });
const page = await api.listUsers({ limit: 5, ids: ["a", "b c"], search: null, role: undefined });
assert.deepEqual(page, { items: [], total: 0 });
assert.equal(last().url, "https://api.test/api/v1/users?limit=5&ids=a&ids=b+c");
assert.equal(last().init.method, "GET");
assert.equal(last().init.credentials, "same-origin");
assert.equal(last().init.body, undefined);
const headers = new Headers(last().init.headers);
assert.equal(headers.get("Authorization"), "Bearer t");
assert.equal(headers.get("Content-Type"), null);

// No query object, no "?".
await api.meListDevices();
assert.equal(last().url, "https://api.test/api/v1/me/devices");

// JSON bodies are serialised and labelled.
answer = () => Response.json({ id: "1" }, { status: 201 });
const created = await api.createUser({ name: "Ada" });
assert.deepEqual(created, { id: "1" });
assert.equal(last().init.method, "POST");
assert.equal(last().init.body, JSON.stringify({ name: "Ada" }));
assert.equal(new Headers(last().init.headers).get("Content-Type"), "application/json");

// Path parameters are encoded, renamed ones land in the right slot.
answer = () => Response.json({});
await api.getUser("a/b c");
assert.equal(last().url, "https://api.test/api/v1/users/a%2Fb%20c");
await api.thing("x y", "z", { "page[size]": 2 });
assert.equal(last().url, "https://api.test/api/v1/things/x%20y/z?page%5Bsize%5D=2");
await api.getApiV1OrgsOrgIdMembersMemberId("o", 7);
assert.equal(last().url, "https://api.test/api/v1/orgs/o/members/7");

// 204 resolves to undefined; binary responses to a Blob.
answer = () => new Response(null, { status: 204 });
assert.equal(await api.deleteUser("1"), undefined);
answer = () => new Response("bytes", { headers: { "Content-Type": "application/octet-stream" } });
const file = await api.download("f.bin");
assert.ok(file instanceof Blob);
assert.equal(await file.text(), "bytes");

// Form bodies pass through untouched, so fetch sets the multipart boundary.
answer = () => Response.json({}, { status: 201 });
const form = new FormData();
form.append("file", new Blob(["x"]), "x.txt");
await api.upload(form);
assert.equal(last().init.body, form);
assert.equal(new Headers(last().init.headers).get("Content-Type"), null);

// The caller's init wins over the defaults, except method and body.
answer = () => Response.json(null);
const controller = new AbortController();
await api.raw({ headers: { "X-Extra": "1" }, credentials: "include", signal: controller.signal });
assert.equal(new Headers(last().init.headers).get("X-Extra"), "1");
assert.equal(new Headers(last().init.headers).get("Authorization"), "Bearer t");
assert.equal(last().init.credentials, "include");
assert.equal(last().init.signal, controller.signal);

// zeebpy's error envelope.
answer = () =>
  Response.json(
    {
      success: false,
      error: { code: "RESOURCE_NOT_FOUND", message: "Not found", details: [{ field: "id" }] },
    },
    { status: 404, statusText: "Not Found" },
  );
let error = await rejection(api.getUser("1"));
assert.ok(error instanceof ApiError);
assert.equal(error.status, 404);
assert.equal(error.code, "RESOURCE_NOT_FOUND");
assert.equal(error.message, "Not found");
assert.deepEqual(error.details, [{ field: "id" }]);
assert.equal(error.name, "ApiError");

// FastAPI's {detail: string}.
answer = () => Response.json({ detail: "Forbidden here" }, { status: 403 });
error = await rejection(api.getUser("1"));
assert.ok(error instanceof ApiError);
assert.equal(error.status, 403);
assert.equal(error.code, "http_error");
assert.equal(error.message, "Forbidden here");

// FastAPI's validation list.
const problems = [{ loc: ["body", "name"], msg: "Field required", type: "missing" }];
answer = () => Response.json({ detail: problems }, { status: 422 });
error = await rejection(api.createUser({ name: "" }));
assert.ok(error instanceof ApiError);
assert.equal(error.code, "validation_error");
assert.deepEqual(error.details, problems);

// A body that is not JSON.
answer = () => new Response("oops", { status: 502, statusText: "Bad Gateway" });
error = await rejection(api.raw());
assert.ok(error instanceof ApiError);
assert.equal(error.status, 502);
assert.equal(error.code, "http_error");
assert.equal(error.message, "Bad Gateway");
assert.equal(error.body, "oops");

// No response at all.
answer = () => {
  throw new TypeError("fetch failed");
};
error = await rejection(api.raw());
assert.ok(error instanceof ApiError);
assert.equal(error.status, 0);
assert.equal(error.code, "network_error");
assert.ok(error.details instanceof TypeError);

// Cancellation is not a network error: the AbortError reaches the caller as is.
answer = () => {
  throw new DOMException("The operation was aborted.", "AbortError");
};
error = await rejection(api.raw());
assert.ok(!(error instanceof ApiError));
assert.equal((error as Error).name, "AbortError");

// Without options.fetch the global fetch is looked up per call.
const original = globalThis.fetch;
globalThis.fetch = fake;
try {
  answer = () => Response.json("pong");
  assert.equal(await createClient().pingGet(), "pong");
  assert.equal(last().url, "/api/v1/ping");
} finally {
  globalThis.fetch = original;
}

console.log("runtime ok");
