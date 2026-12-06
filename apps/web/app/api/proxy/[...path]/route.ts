/**
 * Same-origin catch-all proxy for the FastAPI upstream.
 *
 * Why this exists: the browser UI must never hold the backend secret. When
 * the backend enables API-key auth (server-only ``OPENDOC_API_KEY``), every
 * UI request is routed through this server-side route, which injects the
 * ``X-API-Key`` header before forwarding. The key is read from process.env
 * here (Node runtime) and is never echoed to the client or baked into the
 * browser bundle — it is deliberately NOT a NEXT_PUBLIC_ variable.
 *
 * URL shape:  /api/proxy/<path...>[?query]
 * Forwards to: {OPENDOC_API_UPSTREAM}/<path...>?query
 *              (default http://localhost:8000)
 *
 * All HTTP methods are forwarded; request bodies stream through for
 * POST/PUT/PATCH (multipart uploads, raw byte PUTs, JSON posts); the upstream
 * response is returned verbatim (status + headers + body).
 */

export const runtime = 'nodejs';
export const dynamic = 'force-dynamic';

const DEFAULT_UPSTREAM = 'http://localhost:8000';

/** Hop-by-hop / rewriting request headers that must not be forwarded as-is. */
const REQUEST_STRIP = new Set([
  'host',
  'connection',
  'keep-alive',
  'transfer-encoding',
  'upgrade',
  'proxy-authorization',
  'proxy-authenticate',
  'te',
  'trailer',
  // Undici computes this from the forwarded body stream.
  'content-length',
  // Never trust a client-supplied key: it is replaced with the server-side
  // secret below (or dropped when auth is disabled).
  'x-api-key',
]);

/** Response headers that must not be passed back verbatim. */
const RESPONSE_STRIP = new Set([
  'connection',
  'keep-alive',
  'transfer-encoding',
  'upgrade',
  // Body framing is re-computed by the Response we return.
  'content-length',
  // fetch decompresses transparently; the header would lie about the body.
  'content-encoding',
]);

interface ProxyContext {
  params: { path: string[] };
}

function upstreamOrigin(): string {
  return (process.env.OPENDOC_API_UPSTREAM || DEFAULT_UPSTREAM).replace(
    /\/+$/,
    '',
  );
}

/**
 * Build the absolute upstream URL for the captured path segments.
 * Returns null when the path is empty or attempts to escape the proxied
 * tree (defence in depth — Next.js already constrains ``[...path]``).
 */
function buildTarget(segments: string[], search: string): string | null {
  if (!Array.isArray(segments) || segments.length === 0) return null;
  const decoded: string[] = [];
  for (const raw of segments) {
    let seg: string;
    try {
      seg = decodeURIComponent(raw);
    } catch {
      return null; // malformed percent-encoding
    }
    // Refuse traversal / embedded separators: everything stays under
    // {upstream}/<segments...>.
    if (seg === '..' || seg.includes('/') || seg.includes('\\')) {
      return null;
    }
    decoded.push(seg);
  }
  return `${upstreamOrigin()}/${decoded.join('/')}${search}`;
}

async function handleProxy(
  request: Request,
  context: ProxyContext,
): Promise<Response> {
  const search = new URL(request.url).search;
  const target = buildTarget(context.params?.path ?? [], search);
  if (target === null) {
    return Response.json({ detail: 'invalid_proxy_path' }, { status: 400 });
  }

  const method = request.method.toUpperCase();

  const headers = new Headers();
  request.headers.forEach((value, key) => {
    if (REQUEST_STRIP.has(key.toLowerCase())) return;
    headers.set(key, value);
  });

  // Server-only secret injection. Absent when auth is disabled.
  const apiKey = process.env.OPENDOC_API_KEY;
  if (apiKey) {
    headers.set('X-API-Key', apiKey);
  }

  const hasBody = method !== 'GET' && method !== 'HEAD';
  const init: RequestInit & { duplex?: 'half' } = {
    method,
    headers,
    cache: 'no-store',
    redirect: 'manual',
  };
  if (hasBody) {
    // Stream the client body through (multipart, raw bytes, JSON).
    init.body = request.body;
    init.duplex = 'half';
  }

  let upstream: Response;
  try {
    upstream = await fetch(target, init);
  } catch {
    return Response.json({ detail: 'proxy_upstream_unreachable' }, {
      status: 502,
    });
  }

  const responseHeaders = new Headers(upstream.headers);
  responseHeaders.forEach((_, key) => {
    if (RESPONSE_STRIP.has(key.toLowerCase())) responseHeaders.delete(key);
  });

  return new Response(method === 'HEAD' ? null : upstream.body, {
    status: upstream.status,
    statusText: upstream.statusText,
    headers: responseHeaders,
  });
}

export const GET = handleProxy;
export const POST = handleProxy;
export const PUT = handleProxy;
export const PATCH = handleProxy;
export const DELETE = handleProxy;
export const HEAD = handleProxy;
export const OPTIONS = handleProxy;
