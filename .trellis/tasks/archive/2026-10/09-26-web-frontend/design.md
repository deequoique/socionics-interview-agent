# Design: web frontend

## 1. Files

```text
socionics_agent/web/static/
├── index.html            # shell: header, main, script type=module
├── app.js                # router (history API), session bootstrap, page mounting
├── api.js                # fetch wrapper: credentials same-origin, X-Requested-With header, error mapping, long-poll helper
├── pages/login.js
├── pages/interview.js    # pre-start panel, chat, composer, thinking panel wiring
├── pages/history.js      # list + report card
├── components/thinking.js
├── components/report.js
├── strings.js
└── styles.css            # tokens on :root, dark-mode overrides, layout breakpoints
```

The FastAPI app serves `index.html` for `/`, `/interview`, `/history` (history-API routing) and static assets under `/static/`.

## 2. State

A tiny store per page: `session` (from `GET /me`), `run` (detail), `turns` (by seq), `trace` (by seq), `draft` (localStorage). Polling: one loop per page with `after` cursors for transcript and trace; backoff 1 s → 8 s on failures; stops on `completed`/`abandoned` after a final fetch.

## 3. Send path

`client_turn_id = crypto.randomUUID()`; optimistic bubble marked pending; on 202 store `seq`; when the transcript echoes a user turn with that `seq`, clear pending and draft; on 409 keep pending and retry after the next poll; on 401 route to login.

## 4. Thinking panel

Each assistant message owns a disclosure element whose content is filled from the trace entry with the same `seq` (timings table + internals). On desktop the same content is mirrored into a right-hand drawer showing the current turn. Visibility from the trace response decides which blocks render.

## 5. Layout

CSS custom properties for colours and spacing; breakpoints at 768 px and 1024 px; `env(safe-area-inset-*)` on the composer; `visualViewport.resize` adjusts the composer offset.

## 6. Tradeoffs

- No framework keeps the repository Python-only and the pages reviewable; the cost is hand-written DOM code, kept small by limiting to two pages.
- Long-poll loops rather than SSE match the API design and survive tab suspension on mobile.

## 7. Rollback

Static files only; the placeholder page from web-foundation can be restored.
