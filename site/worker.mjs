import { DurableObject } from "cloudflare:workers";

const readerHost = "read.williams-journal.org";
const siteHost = "williams-journal.org";
const releasePath = "/.well-known/journal-release";
const unavailable = () => new Response("The journal is unavailable. Please try again shortly.", {
  status: 503, headers: { "Retry-After": "5", "Cache-Control": "no-store" },
});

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
      const headers = new Headers();
      for (const name of ["accept", "accept-language", "range", "if-range", "if-none-match", "content-type"]) {
        if (request.headers.has(name)) headers.set(name, request.headers.get(name));
      }
      headers.set("Host", readerHost);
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
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.hostname === "www." + siteHost) {
      url.hostname = siteHost;
      return Response.redirect(url, 308);
    }
    if (url.hostname === readerHost) {
      if (url.pathname === "/robots.txt") {
        return new Response("User-agent: *\nDisallow: /\n", {headers: {"Content-Type": "text/plain; charset=utf-8"}});
      }
      const reader = env.READER.getByName("william-" + env.REVISION);
      return reader.fetch(request);
    }
    if (url.hostname !== siteHost) return new Response(null, {status: 404});
    if (url.pathname === releasePath) return Response.json({ revision: env.REVISION }, {headers: {"Cache-Control": "no-store"}});
    return env.ASSETS.fetch(request);
  },
};
