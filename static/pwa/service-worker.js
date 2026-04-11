/**
 * АСТРА — Service Worker для PWA-сканера.
 *
 * Стратегия:
 *   - Статические ассеты → cache-first (offline shell).
 *   - Запросы /api/animals/by-identifier/ → network-first (свежие данные),
 *     с fallback на cache (последние результаты).
 *   - Всё остальное → network-first без кеширования (ответы могут зависеть от auth).
 */
const CACHE_VERSION = "astra-pwa-v1";
const STATIC_CACHE = `${CACHE_VERSION}-static`;
const RUNTIME_CACHE = `${CACHE_VERSION}-runtime`;

const PRECACHE_URLS = [
  "/m/scan/",
  "/static/pwa/manifest.webmanifest",
  "/static/pwa/icon-192.svg",
  "/static/pwa/icon-512.svg",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(STATIC_CACHE).then((cache) => cache.addAll(PRECACHE_URLS)).then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(
        keys
          .filter((k) => !k.startsWith(CACHE_VERSION))
          .map((k) => caches.delete(k)),
      ),
    ).then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);

  // Static assets — cache-first.
  if (url.pathname.startsWith("/static/pwa/")) {
    event.respondWith(
      caches.match(req).then((cached) => cached || fetch(req).then((resp) => {
        if (resp && resp.ok) {
          const copy = resp.clone();
          caches.open(STATIC_CACHE).then((c) => c.put(req, copy));
        }
        return resp;
      })),
    );
    return;
  }

  // by-identifier API — network-first, fallback на runtime cache.
  if (url.pathname === "/m/lookup/" || url.pathname === "/api/animals/by-identifier/") {
    event.respondWith(
      fetch(req)
        .then((resp) => {
          if (resp && resp.ok) {
            const copy = resp.clone();
            caches.open(RUNTIME_CACHE).then((c) => c.put(req, copy));
          }
          return resp;
        })
        .catch(() => caches.match(req)),
    );
    return;
  }

  // Сама страница /m/scan/ — network-first с fallback на shell.
  if (url.pathname === "/m/scan/" || url.pathname === "/m/scan") {
    event.respondWith(
      fetch(req).catch(() => caches.match("/m/scan/")),
    );
  }
});
