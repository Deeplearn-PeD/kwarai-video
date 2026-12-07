# Vendored front-end libraries

Copied unchanged from jsDelivr so the app works without network access. All are permissively licensed (htmx,
its SSE extension and idiomorph: Zero-Clause BSD; SortableJS and Pico CSS: MIT), which permits redistribution
with this notice.

| File | Package | Version | Source |
|---|---|---|---|
| `htmx.min.js` | htmx.org | 2.0.11 | https://cdn.jsdelivr.net/npm/htmx.org@2.0.11/dist/htmx.min.js |
| `sse.min.js` | htmx-ext-sse | 2.2.4 | https://cdn.jsdelivr.net/npm/htmx-ext-sse@2.2.4/dist/sse.min.js |
| `idiomorph.min.js` | idiomorph | 0.8.0 | https://cdn.jsdelivr.net/npm/idiomorph@0.8.0/dist/idiomorph.min.js |
| `idiomorph-htmx.js` | idiomorph (htmx `morph` extension) | 0.8.0 | https://cdn.jsdelivr.net/npm/idiomorph@0.8.0/dist/idiomorph-htmx.js |
| `pico.min.css` | @picocss/pico | 2.0.6 | https://cdn.jsdelivr.net/npm/@picocss/pico@2.0.6/css/pico.min.css |
| `Sortable.min.js` | sortablejs | 1.15.7 | https://cdn.jsdelivr.net/npm/sortablejs@1.15.7/Sortable.min.js |

To upgrade, download the new file over the old one and update the version here. Monaco and Three.js are still
loaded from a CDN at run time (`MONACO_CDN`, `THREEJS_CDN`); the editor falls back to a plain textarea offline.
