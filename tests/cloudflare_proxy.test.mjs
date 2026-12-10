import assert from "node:assert/strict";
import test from "node:test";
import { isBackendPath, proxyToOrigin } from "../cloudflare/proxy.mjs";

function replaceFetch(implementation) {
  const previous = globalThis.fetch;
  globalThis.fetch = implementation;
  return () => {
    globalThis.fetch = previous;
  };
}

test("Pages middleware proxies API routes but leaves static Pages assets alone", () => {
  for (const pathname of [
    "/health",
    "/manifest.json",
    "/catalog/movie/kydra-search.json",
    "/meta/movie/tt123.json",
    "/stream/movie/tt123.json",
    "/hls/segment.ts",
  ]) {
    assert.equal(isBackendPath(pathname), true, pathname);
  }
  for (const pathname of ["/", "/static/css/home.css", "/favicon.ico", "/unknown"]) {
    assert.equal(isBackendPath(pathname), false, pathname);
  }
});

test("proxy preserves the route and query while replacing untrusted forwarding headers", async () => {
  let captured;
  const restore = replaceFetch(async (url, init) => {
    captured = { url: String(url), init };
    return new Response("ok", { status: 200 });
  });

  try {
    const request = new Request(
      "https://kydra.pages.dev/stream/movie/tt123.json?lang=pt-BR",
      {
        headers: {
          "cf-connecting-ip": "203.0.113.42",
          "forwarded": "for=198.51.100.11;host=attacker.example",
          "x-forwarded-for": "198.51.100.11",
          "x-forwarded-host": "attacker.example",
          "x-forwarded-proto": "http",
        },
      },
    );

    const response = await proxyToOrigin(request, {
      KYDRA_ORIGIN: "https://backend.example",
    });

    assert.equal(response.status, 200);
    assert.equal(captured.url, "https://backend.example/stream/movie/tt123.json?lang=pt-BR");
    assert.equal(captured.init.headers.get("x-forwarded-for"), "203.0.113.42");
    assert.equal(captured.init.headers.get("x-forwarded-host"), "kydra.pages.dev");
    assert.equal(captured.init.headers.get("x-forwarded-proto"), "https");
    assert.equal(captured.init.headers.get("forwarded"), null);
    assert.equal(captured.init.cf.cacheTtl, 0);
  } finally {
    restore();
  }
});

test("a request path beginning with // cannot change the upstream host", async () => {
  let capturedUrl;
  const restore = replaceFetch(async (url) => {
    capturedUrl = String(url);
    return new Response("ok");
  });

  try {
    await proxyToOrigin(
      new Request("https://gateway.example//attacker.example/private"),
      { KYDRA_ORIGIN: "https://backend.example" },
    );
    assert.equal(capturedUrl, "https://backend.example//attacker.example/private");
  } finally {
    restore();
  }
});

test("rejects missing or insecure production origins", async () => {
  let called = false;
  const restore = replaceFetch(async () => {
    called = true;
    return new Response("unexpected");
  });

  try {
    for (const KYDRA_ORIGIN of [undefined, "http://backend.example", "https://user@backend.example"]) {
      const response = await proxyToOrigin(
        new Request("https://gateway.example/manifest.json"),
        { KYDRA_ORIGIN },
      );
      assert.equal(response.status, 503);
      assert.equal(response.headers.get("access-control-allow-origin"), "*");
    }
    assert.equal(called, false);
  } finally {
    restore();
  }
});

test("returns a gateway error if the backend cannot be reached", async () => {
  const restore = replaceFetch(async () => {
    throw new Error("network failure");
  });

  try {
    const response = await proxyToOrigin(
      new Request("https://gateway.example/health"),
      { KYDRA_ORIGIN: "https://backend.example" },
    );
    assert.equal(response.status, 502);
    assert.deepEqual(await response.json(), {
      error: "Backend Kydra temporariamente indisponível",
    });
  } finally {
    restore();
  }
});
