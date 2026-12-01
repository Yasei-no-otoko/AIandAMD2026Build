import { DurableObject } from 'cloudflare:workers';

const STREAMLIT_PORT = 8080;
const INACTIVITY_TIMEOUT_MS = 5 * 60 * 1000;
const STARTUP_TIMEOUT_MS = 60 * 1000;
const PRIVATE_CACHE_CONTROL = 'private, no-store';
const textEncoder = new TextEncoder();

async function hasPreviewCredentials(authorization, password) {
  const match = /^Basic +([A-Za-z0-9+/]+={0,2})$/i.exec(authorization ?? '');
  if (!match) return false;

  let credentials;
  try {
    credentials = Uint8Array.from(atob(match[1]), (byte) => byte.charCodeAt(0));
  } catch {
    return false;
  }

  const [provided, expected] = await Promise.all([
    crypto.subtle.digest('SHA-256', credentials),
    crypto.subtle.digest('SHA-256', textEncoder.encode(`preview:${password}`)),
  ]);
  return crypto.subtle.timingSafeEqual(provided, expected);
}

export default {
  async fetch(request, env) {
    if (!env.PREVIEW_PASSWORD?.trim()) {
      return new Response('Preview is unavailable.', {
        status: 503,
        headers: { 'Cache-Control': PRIVATE_CACHE_CONTROL },
      });
    }

    if (!await hasPreviewCredentials(request.headers.get('Authorization'), env.PREVIEW_PASSWORD)) {
      return new Response('Authentication required.', {
        status: 401,
        headers: {
          'Cache-Control': PRIVATE_CACHE_CONTROL,
          'WWW-Authenticate': 'Basic realm="AIandAMD Preview", charset="UTF-8"',
        },
      });
    }

    const forwarded = new Request(request);
    forwarded.headers.delete('Authorization');
    let response;
    try {
      response = await env.STREAMLIT.getByName('preview').fetch(forwarded);
    } catch {
      console.error('Streamlit container request failed');
      return new Response('Preview is starting. Try again shortly.', {
        status: 503,
        headers: { 'Cache-Control': PRIVATE_CACHE_CONTROL, 'Retry-After': '5' },
      });
    }

    if (response.status === 101) return response;
    const privateResponse = new Response(response.body, response);
    privateResponse.headers.set('Cache-Control', PRIVATE_CACHE_CONTROL);
    return privateResponse;
  },
};

export class StreamlitContainer extends DurableObject {
  ready = false;
  starting;

  constructor(ctx, env) {
    super(ctx, env);
    const container = ctx.container;
    if (container?.running) {
      void ctx.blockConcurrencyWhile(() => container.setInactivityTimeout(INACTIVITY_TIMEOUT_MS));
    }
  }

  async fetch(request) {
    const container = this.ctx.container;
    if (!container) throw new Error('Streamlit container binding is missing');

    const url = new URL(request.url);
    if (!container.running || !this.ready) {
      this.starting ??= this.startAndWaitForPort(container, url).finally(() => {
        this.starting = undefined;
      });
      await this.starting;
    }

    url.protocol = 'http:';
    url.hostname = 'container';
    url.port = '';
    const forwarded = new Request(url, request);
    forwarded.headers.delete('Host');
    try {
      return await container.getTcpPort(STREAMLIT_PORT).fetch(forwarded);
    } catch (error) {
      this.ready = false;
      throw error;
    }
  }

  async startAndWaitForPort(container, browserUrl) {
    this.ready = false;
    if (!container.running) {
      container.start({
        image: container.images.base,
        instance: 'basic',
        enableInternet: true,
        env: {
          AIAND_API_KEY: this.env.AIAND_API_KEY ?? '',
          AIAND_BASE_URL: 'https://api.aiand.com/v1',
          AIAND_MODEL: 'moonshotai/kimi-k3.1-pro',
          AIAND_REASONING_EFFORT: 'low',
          STREAMLIT_BROWSER_SERVER_ADDRESS: browserUrl.hostname,
          STREAMLIT_BROWSER_SERVER_PORT: browserUrl.port || (browserUrl.protocol === 'https:' ? '443' : '80'),
          STREAMLIT_SERVER_CORS_ALLOWED_ORIGINS: browserUrl.origin,
          STREAMLIT_SERVER_ENABLE_CORS: 'true',
          STREAMLIT_SERVER_ENABLE_XSRF_PROTECTION: 'true',
        },
      });
      await container.setInactivityTimeout(INACTIVITY_TIMEOUT_MS);
    }

    const port = container.getTcpPort(STREAMLIT_PORT);
    const deadline = Date.now() + STARTUP_TIMEOUT_MS;
    while (container.running && Date.now() < deadline) {
      try {
        const response = await port.fetch('http://container/_stcore/health', {
          signal: AbortSignal.timeout(1000),
        });
        await response.body?.cancel();
        if (response.ok) {
          this.ready = true;
          return;
        }
      } catch {
        // The container starts before Streamlit binds its HTTP port.
      }
      await scheduler.wait(250);
    }
    throw new Error('Streamlit readiness check failed');
  }
}
