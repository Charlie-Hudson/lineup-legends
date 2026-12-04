// Lineup Legends service worker.
// Pages always come from the network (games are saved on the server), so
// the app never shows an old match. Static files (styles, logo, icons) are
// cached so the app opens fast, and a friendly offline page shows when
// there is no signal.

const VERSION = "ll-v1";
const OFFLINE_URL = "/offline";
const PRECACHE = [
    OFFLINE_URL,
    "/static/favicon.svg",
    "/static/img/logo.svg",
    "/static/img/icon-192.png"
];

self.addEventListener("install", (event) => {
    event.waitUntil(
        caches.open(VERSION)
            .then((cache) => cache.addAll(PRECACHE))
            .then(() => self.skipWaiting())
    );
});

self.addEventListener("activate", (event) => {
    event.waitUntil(
        caches.keys()
            .then((keys) => Promise.all(keys.filter((key) => key !== VERSION).map((key) => caches.delete(key))))
            .then(() => self.clients.claim())
    );
});

self.addEventListener("fetch", (event) => {
    const request = event.request;
    if (request.method !== "GET") return;

    const url = new URL(request.url);

    // Pages: always from the network, offline page if that fails
    if (request.mode === "navigate") {
        event.respondWith(
            fetch(request).catch(() => caches.match(OFFLINE_URL))
        );
        return;
    }

    // Our static files and Google Fonts: serve from cache, refresh in background
    const cacheable = (url.origin === self.location.origin && url.pathname.startsWith("/static/")) ||
        url.hostname === "fonts.googleapis.com" || url.hostname === "fonts.gstatic.com";
    if (!cacheable) return;

    event.respondWith(
        caches.open(VERSION).then((cache) =>
            cache.match(request).then((cached) => {
                const fresh = fetch(request).then((response) => {
                    if (response.ok || response.type === "opaque") cache.put(request, response.clone());
                    return response;
                }).catch(() => cached);
                return cached || fresh;
            })
        )
    );
});
