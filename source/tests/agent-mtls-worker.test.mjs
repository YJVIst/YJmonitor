import assert from 'node:assert/strict';
import test from 'node:test';
import worker from '../../ops/templates/agent-mtls-worker.mjs';

test('Agent edge forwards only identities verified by its own TLS session', async t => {
  const fingerprint = 'b'.repeat(64);
  const env = { AGENT_HOST: 'probe.example', YJ_PROXY_SECRET: 'a'.repeat(64) };
  const valid = { certPresented: '1', certVerified: 'SUCCESS', certRevoked: '0', certFingerprintSHA256: fingerprint };
  const forwarded = [];
  t.mock.method(globalThis, 'fetch', async request => {
    forwarded.push(request);
    return new Response(null);
  });
  function send(cert, host = env.AGENT_HOST) {
    const req = new Request('https://' + host + '/api/agent', { headers: {
      'x-yj-cert-proxy': 'from-client', 'x-yj-cert-verified': 'SUCCESS', 'x-yj-cert-identity': fingerprint,
    } });
    Object.defineProperty(req, 'cf', { value: { tlsClientAuth: cert } });
    return worker.fetch(req, env);
  }
  await send(undefined);
  assert.equal(forwarded.length, 1);
  for (const key of ['x-yj-cert-proxy', 'x-yj-cert-verified', 'x-yj-cert-identity']) {
    assert.equal(forwarded[0].headers.get(key), null);
  }
  await send(valid);
  assert.equal(forwarded[1].headers.get('x-yj-cert-proxy'), env.YJ_PROXY_SECRET);
  assert.equal(forwarded[1].headers.get('x-yj-cert-identity'), fingerprint);
  assert.equal(forwarded[1].redirect, 'manual');
  assert.equal((await send({ ...valid, certRevoked: '1' })).status, 403);
  assert.equal((await send({ ...valid, certVerified: 'FAILED' })).status, 403);
  assert.equal((await send(valid, 'other.example')).status, 404);
  assert.equal(forwarded.length, 2);
});
