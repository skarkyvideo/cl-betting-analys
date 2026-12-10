// Cloudflare Pages Function: dina markerade spel, synkade mellan enheter.
// Kräver att sidan ligger bakom Cloudflare Access. Inställningar i Pages-projektet:
//   KV-koppling  MINE         (ett KV-namespace)
//   Variabel     TEAM_DOMAIN  (t.ex. "dittlag.cloudflareaccess.com")
const b64url = (s) => Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0));

async function userEmail(request, env) {
  const token = request.headers.get('Cf-Access-Jwt-Assertion');
  if (!token || !env.TEAM_DOMAIN) return null;
  const [h, p, sig] = token.split('.');
  if (!sig) return null;
  const header = JSON.parse(new TextDecoder().decode(b64url(h)));
  const payload = JSON.parse(new TextDecoder().decode(b64url(p)));
  if (payload.iss !== `https://${env.TEAM_DOMAIN}` || !(payload.exp * 1000 > Date.now())) return null;
  const certs = await (await fetch(`https://${env.TEAM_DOMAIN}/cdn-cgi/access/certs`)).json();
  const jwk = (certs.keys || []).find((k) => k.kid === header.kid);
  if (!jwk) return null;
  const key = await crypto.subtle.importKey('jwk', jwk, { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' }, false, ['verify']);
  const ok = await crypto.subtle.verify('RSASSA-PKCS1-v1_5', key, b64url(sig), new TextEncoder().encode(`${h}.${p}`));
  return ok ? String(payload.email || '').toLowerCase() || null : null;
}

export async function onRequest({ request, env }) {
  const email = await userEmail(request, env).catch(() => null);
  if (!email) return new Response('Inte inloggad', { status: 401 });
  const key = `mine:${email}`;
  if (request.method === 'GET') {
    return new Response((await env.MINE.get(key)) || '{}', { headers: { 'content-type': 'application/json' } });
  }
  if (request.method === 'PUT') {
    const body = await request.text();
    if (body.length > 200000) return new Response('För stort', { status: 413 });
    const data = JSON.parse(body);
    if (typeof data !== 'object' || Array.isArray(data)) return new Response('Fel format', { status: 400 });
    await env.MINE.put(key, JSON.stringify(data));
    return new Response('ok');
  }
  return new Response('Metoden stöds inte', { status: 405 });
}
