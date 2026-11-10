/**
 * АСТРА — Service Worker для PWA-сканера.
 *
 * Стратегия:
 *   - Статика (оболочка сканера и локальные библиотеки) → cache-first:
 *     страница сканера открывается без сети.
 *   - Результаты поиска животных НЕ кэшируются: устройство бывает общим, и
 *     кэш показал бы данные одного пользователя другому (.full-review L-1).
 *   - Всё остальное → сеть, без кэширования (ответы зависят от входа).
 */
const CACHE_VERSION = "astra-pwa-v2";
const STATIC_CACHE = `${CACHE_VERSION}-static`;
const RUNTIME_CACHE = `${CACHE_VERSION}-runtime`;

const PRECACHE_URLS = [
  "/static/pwa/manifest.webmanifest",
  "/static/pwa/icon-192.svg",
  "/static/pwa/icon-512.svg",
  "/static/vendor/bootstrap/bootstrap.min.css",
  "/static/vendor/bootstrap-icons/bootstrap-icons.min.css",
  "/static/vendor/bootstrap-icons/fonts/bootstrap-icons.woff2",
  "/static/vendor/html5-qrcode/html5-qrcode.min.js",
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

  // Статика — cache-first (версионируется именем кэша)
  if (url.pathname.startsWith("/static/pwa/") || url.pathname.startsWith("/static/vendor/")) {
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

  // Страница сканера — из сети (требует входа); без сети — последняя
  // загруженная копия оболочки (данных животных в ней нет).
  if (url.pathname === "/m/scan/" || url.pathname === "/m/scan") {
    event.respondWith(
      fetch(req)
        .then((resp) => {
          if (resp && resp.ok && !resp.redirected) {
            const copy = resp.clone();
            caches.open(STATIC_CACHE).then((c) => c.put("/m/scan/", copy));
          }
          return resp;
        })
        .catch(() => caches.match("/m/scan/")),
    );
  }
  // /m/lookup/ и API — только сеть, без кэша.
});
