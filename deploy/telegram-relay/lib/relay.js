// На основе сохранённого Cloudflare Worker: те же /botrelay/* и /file/botrelay/*.
import { timingSafeEqual } from "node:crypto";

const RELAY_SECRET_HEADER = "X-Transfer-Bot-Relay-Secret";
const WEBHOOK_SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token";
const TELEGRAM_API_ORIGIN = "https://api.telegram.org";
const MAX_BODY_SIZE = 1024 * 1024;

function jsonError(status, description) {
  return Response.json(
    { ok: false, error_code: status, description },
    { status, headers: { "Cache-Control": "no-store" } },
  );
}

function authenticated(request, header, secret) {
  if (!secret) return false;
  const actual = Buffer.from(request.headers.get(header) || "");
  const expected = Buffer.from(secret);
  return actual.length === expected.length && timingSafeEqual(actual, expected);
}

async function webhook(request, env, fetchImpl) {
  if (!env.TELEGRAM_WEBHOOK_SECRET) {
    return jsonError(503, "Webhook is not configured");
  }
  if (
    !authenticated(request, WEBHOOK_SECRET_HEADER, env.TELEGRAM_WEBHOOK_SECRET)
  ) {
    return jsonError(401, "Unauthorized");
  }
  if (request.method !== "POST") {
    return jsonError(405, "Method not allowed");
  }
  let upstream;
  try {
    upstream = new URL(env.WEBHOOK_UPSTREAM_URL);
    if (
      upstream.protocol !== "https:" ||
      upstream.username ||
      upstream.password ||
      upstream.search ||
      upstream.hash
    )
      throw new Error("Invalid upstream");
  } catch {
    return jsonError(503, "Webhook upstream is not configured");
  }
  try {
    // Ограничиваем тело до обращения к YC; данные события и исключения не логируем.
    const chunks = [];
    let length = 0;
    if (request.body) {
      for await (const chunk of request.body) {
        length += chunk.byteLength;
        if (length > MAX_BODY_SIZE) return jsonError(413, "Payload too large");
        chunks.push(chunk);
      }
    }
    const response = await fetchImpl(upstream.href, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        [WEBHOOK_SECRET_HEADER]: env.TELEGRAM_WEBHOOK_SECRET,
      },
      body: Buffer.concat(chunks),
      redirect: "error",
      signal: AbortSignal.timeout(5000),
    });
    await response.body?.cancel();
    // Подтверждаем только постановку в RAM-очередь бота, не сам факт получения Vercel.
    if (!response.ok)
      return jsonError(503, "Webhook upstream rejected the update");
    return Response.json(
      { ok: true },
      { headers: { "Cache-Control": "no-store" } },
    );
  } catch {
    return jsonError(502, "Webhook upstream is unavailable");
  }
}

export async function relay(request, env, fetchImpl = fetch) {
  const url = new URL(request.url);
  if (url.pathname === "/webhook") return webhook(request, env, fetchImpl);

  if (!authenticated(request, RELAY_SECRET_HEADER, env.RELAY_SHARED_SECRET)) {
    return jsonError(401, "Unauthorized");
  }
  if (!env.BOT_TOKEN) return jsonError(503, "Telegram relay is not configured");
  if (!["POST", "GET", "HEAD"].includes(request.method)) {
    return jsonError(405, "Method not allowed");
  }
  const apiMatch = url.pathname.match(/^\/botrelay\/([A-Za-z][A-Za-z0-9_]*)$/);
  const fileMatch = url.pathname.match(/^\/file\/botrelay\/(.+)$/);
  let target;
  if (apiMatch) {
    target = `${TELEGRAM_API_ORIGIN}/bot${env.BOT_TOKEN}/${apiMatch[1]}${url.search}`;
  } else if (fileMatch) {
    target = `${TELEGRAM_API_ORIGIN}/file/bot${env.BOT_TOKEN}/${fileMatch[1]}`;
  } else {
    return jsonError(404, "Telegram relay route not found");
  }
  const headers = new Headers();
  for (const name of ["accept", "content-type", "range"]) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  try {
    return await fetchImpl(target, {
      method: request.method,
      headers,
      body: ["GET", "HEAD"].includes(request.method) ? null : request.body,
      duplex: "half",
      redirect: "manual",
      // Совместимость с прежним polling на этапе подготовки миграции.
      signal: AbortSignal.timeout(45000),
    });
  } catch {
    return jsonError(502, "Telegram relay upstream is unavailable");
  }
}
