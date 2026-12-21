/* Flurin Fussball: Offline-Speicher. Immer zuerst das Netz fragen, bei Funkloch die letzte Fassung zeigen. */
const SPEICHER = "ff-v1";
const GRUND = ["./", "index.html", "manifest.webmanifest", "symbole/icon-192.png"];
self.addEventListener("install", e => {
  e.waitUntil(caches.open(SPEICHER).then(c => c.addAll(GRUND)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(k => Promise.all(k.filter(n => n !== SPEICHER).map(n => caches.delete(n)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", e => {
  const r = e.request, u = new URL(r.url);
  if (r.method !== "GET" || u.origin !== location.origin) return;   // Tippspiel, Live und Audio laufen direkt
  e.respondWith(fetch(r).then(antwort => {
    if (antwort.ok){ const kopie = antwort.clone(); caches.open(SPEICHER).then(c => c.put(r, kopie)); }
    return antwort;
  }).catch(() => caches.match(r, {ignoreSearch: true}).then(x => x || (r.mode === "navigate" ? caches.match("index.html") : Response.error()))));
});
