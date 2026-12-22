import assert from "node:assert/strict";
import { test } from "node:test";
import { relay } from "../lib/relay.js";

const env = {
  BOT_TOKEN: "123:test-token",
  RELAY_SHARED_SECRET: "relay-secret",
  TELEGRAM_WEBHOOK_SECRET: "webhook-secret",
  WEBHOOK_UPSTREAM_URL: "https://app.example/api/telegram/webhook",
};
const webhookHeader = "X-Telegram-Bot-Api-Secret-Token";
const relayHeader = "X-Transfer-Bot-Relay-Secret";

function incoming(path, secret = env.TELEGRAM_WEBHOOK_SECRET) {
  return new Request(`https://relay.example${path}`, {
    method: "POST",
    headers: {
      [webhookHeader]: secret,
      "Content-Type": "application/json",
      Cookie: "private-session",
      Authorization: "private-auth",
    },
    body: JSON.stringify({ update_id: 123 }),
  });
}

test("webhook forwards the update and only required credentials before acknowledging", async () => {
  let release;
  let started;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  const forwarding = new Promise((resolve) => {
    started = resolve;
  });
  let acknowledged = false;
  const result = relay(incoming("/webhook"), env, async (url, options) => {
    assert.equal(url, env.WEBHOOK_UPSTREAM_URL);
    assert.equal(options.method, "POST");
    assert.equal(options.redirect, "error");
    assert.deepEqual(options.headers, {
      "Content-Type": "application/json",
      [webhookHeader]: env.TELEGRAM_WEBHOOK_SECRET,
    });
    assert.deepEqual(JSON.parse(options.body.toString()), { update_id: 123 });
    started();
    await gate;
    return new Response(null, { status: 200 });
  }).then((response) => {
    acknowledged = true;
    return response;
  });
  await forwarding;
  assert.equal(acknowledged, false);
  release();
  const response = await result;
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("Cache-Control"), "no-store");
});

test("wrong or missing webhook secret never reaches YC", async () => {
  for (const secret of ["", "wrong", env.RELAY_SHARED_SECRET]) {
    const response = await relay(incoming("/webhook", secret), env, () =>
      assert.fail("upstream"),
    );
    assert.equal(response.status, 401);
  }
});

test("unconfigured or unsafe upstream fails without forwarding", async () => {
  for (const target of [
    undefined,
    "http://app.example/",
    "https://user:pass@app.example/",
  ]) {
    const response = await relay(
      incoming("/webhook"),
      { ...env, WEBHOOK_UPSTREAM_URL: target },
      () => assert.fail("upstream"),
    );
    assert.equal(response.status, 503);
  }
});

test("YC errors and network failures are not acknowledged", async () => {
  for (const status of [301, 401, 413, 500, 503]) {
    const response = await relay(
      incoming("/webhook"),
      env,
      async () => new Response(null, { status }),
    );
    assert.equal(response.status, 503);
  }
  const response = await relay(incoming("/webhook"), env, async () => {
    throw new Error("private upstream data");
  });
  assert.equal(response.status, 502);
  assert.equal(
    (await response.text()).includes("private upstream data"),
    false,
  );
});

test("webhook only accepts POST and enforces a body limit", async () => {
  const get = new Request("https://relay.example/webhook", {
    headers: { [webhookHeader]: env.TELEGRAM_WEBHOOK_SECRET },
  });
  assert.equal(
    (await relay(get, env, () => assert.fail("upstream"))).status,
    405,
  );
  const large = new Request("https://relay.example/webhook", {
    method: "POST",
    headers: { [webhookHeader]: env.TELEGRAM_WEBHOOK_SECRET },
    body: "x".repeat(1024 * 1024 + 1),
  });
  assert.equal(
    (await relay(large, env, () => assert.fail("upstream"))).status,
    413,
  );
});

test("outbound Bot API keeps form bodies and does not forward relay credentials", async () => {
  const body = "chat_id=123&text=hello";
  const request = new Request("https://relay.example/botrelay/sendMessage", {
    method: "POST",
    headers: {
      [relayHeader]: env.RELAY_SHARED_SECRET,
      "Content-Type": "application/x-www-form-urlencoded",
    },
    body,
  });
  const response = await relay(request, env, async (url, options) => {
    assert.equal(
      url,
      `https://api.telegram.org/bot${env.BOT_TOKEN}/sendMessage`,
    );
    assert.equal(options.headers.get(relayHeader), null);
    assert.equal(
      options.headers.get("Content-Type"),
      "application/x-www-form-urlencoded",
    );
    assert.equal(await new Response(options.body).text(), body);
    return Response.json({ ok: true, result: { message_id: 1 } });
  });
  assert.equal(response.status, 200);
});

test("file download keeps range headers and Bot API query parameters survive", async () => {
  for (const [path, expected] of [
    [
      "/file/botrelay/documents/test.txt",
      `/file/bot${env.BOT_TOKEN}/documents/test.txt`,
    ],
    [
      "/botrelay/getUpdates?offset=10&timeout=30",
      `/bot${env.BOT_TOKEN}/getUpdates?offset=10&timeout=30`,
    ],
  ]) {
    const request = new Request(`https://relay.example${path}`, {
      headers: { [relayHeader]: env.RELAY_SHARED_SECRET, Range: "bytes=0-10" },
    });
    const response = await relay(request, env, async (url, options) => {
      assert.equal(url, `https://api.telegram.org${expected}`);
      assert.equal(options.headers.get("Range"), "bytes=0-10");
      return new Response("file");
    });
    assert.equal(response.status, 200);
  }
});

test("webhook secret cannot authenticate Bot API calls", async () => {
  const response = await relay(incoming("/botrelay/sendMessage"), env, () =>
    assert.fail("upstream"),
  );
  assert.equal(response.status, 401);
});
