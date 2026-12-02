// Bind this Worker to the Agent hostname/path; use an encrypted Worker secret.
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.protocol !== "https:" || url.hostname !== env.AGENT_HOST ||
        url.pathname !== "/api/agent" || url.search || request.method !== "GET") {
      return new Response(null, { status: 404 });
    }
    const headers = new Headers(request.headers);
    for (const key of ["X-YJ-Cert-Proxy", "X-YJ-Cert-Verified", "X-YJ-Cert-Identity"]) {
      headers.delete(key);
    }
    const cert = request.cf?.tlsClientAuth;
    if (cert?.certPresented === "1") {
      if (cert.certVerified !== "SUCCESS" || cert.certRevoked !== "0" ||
          !/^[0-9a-f]{64}$/i.test(cert.certFingerprintSHA256 ?? "")) {
        return new Response(null, { status: 403 });
      }
      if (!/^[0-9a-f]{64}$/.test(env.YJ_PROXY_SECRET ?? "")) {
        return new Response(null, { status: 503 });
      }
      headers.set("X-YJ-Cert-Proxy", env.YJ_PROXY_SECRET);
      headers.set("X-YJ-Cert-Verified", "SUCCESS");
      headers.set("X-YJ-Cert-Identity", cert.certFingerprintSHA256);
    }
    return fetch(new Request(request, { headers, redirect: "manual" }));
  }
};
