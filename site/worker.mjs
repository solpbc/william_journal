import { DurableObject } from "cloudflare:workers";

const readerHost = "read.williams-journal.org";
const siteHost = "williams-journal.org";
const releasePath = "/.well-known/journal-release";
const journalHeaders = ["accept", "accept-language", "range", "if-range", "if-none-match", "content-type"];
const cacheBypassHeaders = ["authorization", "cookie", "range", "if-range", "if-none-match",
  "if-match", "if-modified-since", "if-unmodified-since", "cache-control", "pragma"];
const staticAsset = /^\/(?:static|app\/[a-z-]+\/static)\/[a-zA-Z0-9_./-]+\.(?:css|js|mjs|woff2?)$/;
const unavailable = () => new Response("The journal is unavailable. Please try again shortly.", {
  status: 503, headers: { "Retry-After": "5", "Cache-Control": "no-store" },
});

function journalRequestHeaders(request) {
  const headers = new Headers();
  for (const name of journalHeaders) {
    if (request.headers.has(name)) headers.set(name, request.headers.get(name));
  }
  headers.set("Host", readerHost);
  return headers;
}

async function fetchOrigin(request, url, env, headers) {
  const releaseProbe = url.pathname === releasePath;
  const path = releaseProbe ? "/api/shell" : url.pathname + url.search;
  const timeout = new AbortController();
  const timer = setTimeout(() => timeout.abort(), 15_000);
  try {
    return await env.READER_ORIGIN.fetch(`http://${readerHost}/${env.REVISION}${path}`, {
      method: releaseProbe ? "GET" : request.method,
      headers,
      body: releaseProbe ? null : request.body,
      redirect: "manual",
      signal: timeout.signal,
    });
  } finally {
    clearTimeout(timer);
  }
}

function readerResponse(response, cacheStatus) {
  const headers = new Headers(response.headers);
  headers.set("Cache-Control", "no-store");
  if (cacheStatus) headers.set("X-William-Cache", cacheStatus);
  return new Response(response.body, {status: response.status, headers});
}

async function awsReader(request, url, env, ctx) {
  const cacheable = request.method === "GET" && !url.search && staticAsset.test(url.pathname)
    && !cacheBypassHeaders.some(name => request.headers.has(name));
  const cacheKey = new Request(`${url.origin}/__asset-cache/${env.REVISION}${url.pathname}`);
  if (cacheable) {
    const hit = await caches.default.match(cacheKey);
    if (hit) return readerResponse(hit, "HIT");
  }
  const headers = cacheable ? new Headers() : journalRequestHeaders(request);
  const response = await fetchOrigin(request, url, env, headers);
  if (response.headers.get("X-William-Revision") !== env.REVISION) {
    await response.body?.cancel();
    return unavailable();
  }
  if (url.pathname === releasePath) {
    if (!response.ok || (await response.json()).clock?.today !== "20251231") return unavailable();
    return Response.json({revision: env.REVISION}, {headers: {"Cache-Control": "no-store"}});
  }
  const cacheControl = response.headers.get("Cache-Control") ?? "";
  const vary = response.headers.get("Vary")?.trim().toLowerCase();
  const type = response.headers.get("Content-Type") ?? "";
  // The journal uses no-cache with an ETag for build assets at stable URLs.
  // This Worker revalidates their identity by routing and caching by revision.
  const publicAsset = /^public\b/i.test(cacheControl)
    || (cacheControl === "no-cache" && response.headers.has("ETag"));
  if (cacheable && response.status === 200 && !response.headers.has("Set-Cookie")
    && publicAsset && (!vary || vary === "accept-encoding") && !/\b(?:private|no-store)\b/i.test(cacheControl)
    && /^(?:(?:text|application)\/(?:css|javascript)|font\/woff2?)(?:;|$)/i.test(type)) {
    const stored = new Headers(response.headers);
    stored.set("Cache-Control", "public, max-age=86400");
    const copy = new Response(response.clone().body, {status: 200, headers: stored});
    ctx.waitUntil(caches.default.put(cacheKey, copy).catch(() => {}));
    return readerResponse(response, "MISS");
  }
  return readerResponse(response, "BYPASS");
}

export class WilliamReader extends DurableObject {
  async startReader() {
    const container = this.ctx.container;
    if (!container.running) {
      container.start({ image: container.images.reader, instance: "basic", enableInternet: false });
    }
    await container.setInactivityTimeout(5 * 60 * 1000);
    const port = container.getTcpPort(8080);
    const deadline = Date.now() + 75_000;
    while (true) {
      try {
        const probe = await port.fetch("http://" + readerHost + "/api/shell", {signal: AbortSignal.timeout(3000)});
        const shell = await probe.json();
        if (probe.ok && shell.clock?.today === "20251231") break;
      } catch {
        // The VM is starting or the application has not opened its port yet.
      }
      if (Date.now() >= deadline) throw new Error("Reader readiness timed out");
      await new Promise(resolve => setTimeout(resolve, 500));
    }
    const proc = await container.exec(["cat", "/revision"]);
    const result = await proc.output();
    const revision = new TextDecoder().decode(result.stdout).trim();
    if (result.exitCode !== 0 || revision !== this.env.REVISION) throw new Error("Reader revision mismatch");
    return revision;
  }

  async fetch(request) {
    if (!this.ctx.container.running) this.ready = undefined;
    this.ready ??= this.startReader();
    try {
      const revision = await this.ready;
      const url = new URL(request.url);
      if (url.pathname === releasePath) return Response.json({ revision }, {headers: {"Cache-Control": "no-store"}});
      url.protocol = "http:";
      // Convey needs the public Host, but needs no visitor identifiers or credentials.
      const headers = journalRequestHeaders(request);
      return await this.ctx.container.getTcpPort(8080).fetch(url, {
        method: request.method, headers, body: request.body, redirect: "manual",
      });
    } catch {
      this.ready = undefined;
      return unavailable();
    }
  }
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (url.hostname === "www." + siteHost) {
      url.hostname = siteHost;
      return Response.redirect(url, 308);
    }
    if (url.hostname === (env.READER_HOST ?? readerHost)) {
      if (url.pathname === "/robots.txt") {
        return new Response("User-agent: *\nDisallow: /\n", {headers: {"Content-Type": "text/plain; charset=utf-8"}});
      }
      if (env.READER_ORIGIN) {
        try {
          return await awsReader(request, url, env, ctx);
        } catch {
          return unavailable();
        }
      }
      const reader = env.READER.getByName("william-" + env.REVISION);
      return reader.fetch(request);
    }
    if (url.hostname !== (env.SITE_HOST ?? siteHost)) return new Response(null, {status: 404});
    if (url.pathname === releasePath) return Response.json({ revision: env.REVISION }, {headers: {"Cache-Control": "no-store"}});
    return env.ASSETS.fetch(request);
  },
};
