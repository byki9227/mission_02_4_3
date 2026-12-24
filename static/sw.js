const CACHE_NAME = "omnipost-install-v1";
const PRECACHE = [
  "/",
  "/manifest.webmanifest",
  "/favicon.ico",
  "/apple-touch-icon.png",
  "/icons/android/android-launcher-192.png",
  "/icons/android/android-launcher-512.png",
  "/icons/android/android-maskable-192.png",
  "/icons/android/android-maskable-512.png",
  "/icons/ios/apple-touch-icon-180.png",
  "/icons/desktop/desktop-icon-192.png",
  "/icons/desktop/desktop-icon-512.png",
  "/icons/desktop/favicon-32.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(PRECACHE)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/")) return;

  event.respondWith(
    fetch(request)
      .then((response) => {
        if (response && response.ok && (url.pathname === "/" || url.pathname.startsWith("/icons/") || url.pathname === "/manifest.webmanifest")) {
          const copy = response.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(request, copy));
        }
        return response;
      })
      .catch(() => caches.match(request).then((cached) => cached || caches.match("/")))
  );
});
