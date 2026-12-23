/// <reference types="vitest/config" />
import react from '@vitejs/plugin-react';
import { readFileSync } from 'node:fs';
import { defineConfig, loadEnv, type Plugin } from 'vite';

// Те же пути и ограничения, что в nginx. Сам SDK исполняется только внутри sandbox.
const eventMap: Plugin = {
  name: 'event-map',
  configureServer(server) {
    const csp = readFileSync(new URL('./nginx.conf', import.meta.url), 'utf8').match(
      /add_header Content-Security-Policy "(default-src 'none'; script-src [^"]+)"/,
    )?.[1];
    if (!csp) throw new Error('В nginx нет политики для карты');
    const env = loadEnv(server.config.mode, server.config.envDir, '');
    const mapsKey = (
      server.config.env.VITE_YANDEX_MAPS_API_KEY ??
      env.VITE_YANDEX_MAPS_API_KEY ??
      ''
    ).trim();
    const geocoderKey = (env.YANDEX_GEOCODER_API_KEY ?? '').trim() || mapsKey;
    server.middlewares.use(async (req, res, next) => {
      if (req.url === '/event-map.html') {
        res.setHeader('Content-Security-Policy', csp);
        res.setHeader('Referrer-Policy', 'origin');
      }
      const url = new URL(req.url ?? '/', 'http://localhost');
      const isSdk = req.url === '/event-map-sdk';
      const isGeocode = url.pathname === '/event-map-geocode';
      if (!isSdk && !isGeocode) return next();
      const key = isGeocode ? geocoderKey : mapsKey;
      const referer = req.headers.referer;
      const scheme = server.config.server.https ? 'https' : 'http';
      if (
        req.method !== 'GET' ||
        referer !== `${scheme}://${req.headers.host}/` ||
        !key ||
        server.config.mode === 'e2e' ||
        !/^[a-zA-Z0-9_-]{1,128}$/.test(key)
      ) {
        res.writeHead(403).end();
        return;
      }
      res.setHeader('Cache-Control', 'no-store');
      const geocode = isGeocode ? (url.searchParams.get('geocode')?.trim() ?? '') : null;
      if (geocode === '') {
        res.writeHead(400).end();
        return;
      }
      const upstream =
        geocode === null
          ? 'https://api-maps.yandex.ru/v3/?' + new URLSearchParams({ apikey: key, lang: 'ru_RU' })
          : 'https://geocode-maps.yandex.ru/v1/?' +
            new URLSearchParams({
              apikey: key,
              geocode,
              lang: 'ru_RU',
              format: 'json',
              results: '1',
            });
      try {
        const response = await fetch(upstream, {
          headers: { Referer: referer },
          redirect: 'error',
          signal: AbortSignal.timeout(10000),
        });
        const body = Buffer.from(await response.arrayBuffer());
        res.setHeader('Content-Type', response.headers.get('content-type') ?? 'text/plain');
        res.writeHead(response.status).end(body);
      } catch {
        res.writeHead(502).end();
      }
    });
  },
};

export default defineConfig({
  plugins: [react(), eventMap],
  server: {
    // Cloudflare quick tunnel: адрес меняется при каждом запуске, разрешаем весь домен
    allowedHosts: ['.trycloudflare.com'],
    proxy: {
      '/api': 'http://localhost:8000',
    },
  },
  test: {
    include: ['src/**/*.test.{ts,tsx}'],
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    css: { modules: { classNameStrategy: 'non-scoped' } },
  },
});
