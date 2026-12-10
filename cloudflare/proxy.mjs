const FORWARDED_HEADERS = [
  "forwarded",
  "x-forwarded-for",
  "x-forwarded-host",
  "x-forwarded-port",
  "x-forwarded-proto",
  "x-real-ip",
];

function jsonError(message, status) {
  return new Response(JSON.stringify({ error: message }), {
    status,
    headers: {
      "Access-Control-Allow-Origin": "*",
      "Cache-Control": "no-store",
      "Content-Type": "application/json; charset=utf-8",
      "X-Content-Type-Options": "nosniff",
    },
  });
}

function parseOrigin(value) {
  if (!value) return null;

  let origin;
  try {
    origin = new URL(value);
  } catch {
    return null;
  }

  const isLocalHttp = origin.protocol === "http:" &&
    ["localhost", "127.0.0.1", "[::1]"].includes(origin.hostname);
  if ((!isLocalHttp && origin.protocol !== "https:") ||
      !origin.hostname || origin.username || origin.password ||
      origin.pathname !== "/" || origin.search || origin.hash) {
    return null;
  }

  return origin;
}

/**
 * Send a request to the configured Python/Flask origin without allowing the
 * incoming URL or forwarding headers to choose a different upstream host.
 */
export async function proxyToOrigin(request, env) {
  const origin = parseOrigin(env?.KYDRA_ORIGIN);
  if (!origin) {
    return jsonError("KYDRA_ORIGIN ausente ou inválida", 503);
  }

  const publicUrl = new URL(request.url);
  const upstreamUrl = new URL(origin.origin);
  // Assigning pathname (instead of passing it as a URL reference) prevents a
  // path beginning with // from changing the upstream hostname.
  upstreamUrl.pathname = publicUrl.pathname;
  upstreamUrl.search = publicUrl.search;

  const headers = new Headers(request.headers);
  for (const name of FORWARDED_HEADERS) headers.delete(name);
  headers.delete("host");
  headers.set("x-forwarded-host", publicUrl.host);
  headers.set("x-forwarded-proto", publicUrl.protocol.slice(0, -1));

  // Cloudflare supplies this at the edge. Never trust a client-provided
  // X-Forwarded-For value when the platform header is unavailable.
  const clientIp = request.headers.get("cf-connecting-ip");
  if (clientIp) headers.set("x-forwarded-for", clientIp);

  const init = {
    method: request.method,
    headers,
    redirect: "manual",
  };
  if (request.method === "GET" || request.method === "HEAD") {
    init.cf = { cacheTtl: 0 };
  } else {
    init.body = request.body;
  }

  try {
    return await fetch(upstreamUrl, init);
  } catch {
    return jsonError("Backend Kydra temporariamente indisponível", 502);
  }
}

export function isBackendPath(pathname) {
  return pathname === "/health" ||
    pathname === "/manifest.json" ||
    /^\/(?:catalog|meta|stream|hls)(?:\/|$)/.test(pathname);
}
