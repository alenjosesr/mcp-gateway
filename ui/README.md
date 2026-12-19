# mcp-gateway web UI

The admin console described in ADR section 15. It uses React 19, TypeScript, Vite, Tailwind v4, TanStack Query, React Router 7 and Recharts. The build goes to `../src/mcpgw/ui_dist`, and the Python backend serves it from there. Files under `/assets/*` are served as they are. Every other path that isn't an API path returns `index.html`, so client-side routing works.

## Commands

```bash
npm install
npm run build      # type-check, then build into ../src/mcpgw/ui_dist
npm run dev        # Vite on :5173; proxies /api and /mcp to http://localhost:8095
npm test           # unit tests (vitest): diff, schema form, formatting, API client
npm run e2e        # end-to-end tests in Google Chrome against a running gateway
npm run gen:api    # regenerate src/api/schema.d.ts from a running backend
../scripts/check-api-types.sh --write   # the same without a backend (CI checks it)
```

`gen:api` reads `http://localhost:8095/api/openapi.json`; set `MCPGW_OPENAPI` for another address. It runs openapi-typescript from `tools/`, a small workspace with its own lockfile that pins openapi-typescript 7.13.0 and TypeScript 5.9.3, because the UI's TypeScript 7 has no JavaScript compiler API (build log 7 below). Regenerate after changing a request model in `src/mcpgw/api/`. `scripts/check-api-types.sh` builds the description in-process (no server, no database) and runs the same locked generator; CI runs it and fails when the committed file differs, and `--write` regenerates it; `types.ts` re-exports the request types from it and holds the hand-written response types.

If you browse through Vite (`npm run dev`), start the backend with `MCPGW_ALLOWED_HOSTS=localhost:5173`. The backend checks the Host header. The simpler way is to run `npm run build` and browse the backend directly.

## Layout

```
src/
  api/client.ts        fetch wrapper: cookie session, X-MCPGW-CSRF on every change, 401 -> login
  api/schema.d.ts      generated from /api/openapi.json (request bodies) by npm run gen:api
  api/types.ts         hand-written response types (most endpoints return plain dicts)
  lib/diff.ts          word diff, JSON line diff, hidden-character reveal (approvals)
  lib/schemaForm.ts    sign-in forms built from each type's JSON schema
  lib/format.ts        "3 min ago", countdowns, percentages, name suggestions
  lib/theme.ts         dark (default) / light / follow system
  components/ui/       local shadcn-style parts: Button, Field, Dialog, Accordion, Tabs, Toast…
  components/          Layout (sidebar), SignInForm, RulesEditor, KeyReveal, charts, Table
  pages/               one file per page from ADR section 15, plus setup and login
e2e/                   Playwright specs; screenshots of every step land in e2e/screenshots/
```

## Rules every page follows

These come from ADR section 15.

- An empty list says what to do next, with a button (`Empty`).
- An error says what failed (`what`), why (the backend's `detail`), and who can fix it (`ErrorBox`).
- Live pages refetch every 5 s (`LIVE` in `lib/live.ts`). The new-app page polls every 2 s until it shows **Connected**.
- Charts cover 1 hour, 24 hours and 7 days.
- Both themes meet WCAG AA contrast (checked with a script; see the build log). Every control is a real button, link or input. Dialogs keep focus inside and close on Esc. Accordions use `aria-expanded` and `aria-controls`.
- `prefers-reduced-motion` turns off the glow drift and every movement, and keeps only opacity changes.
- Icons come from `components/ui/icons.tsx` (`Icon`), never inline per page. Each moves once, in the icon itself, on hover, keyboard focus, or when its page opens. Under reduced motion they render without their motion classes.
- Anything that can be deleted can be deleted from its list: a "⋯" row menu (`Menu`) opens the same confirmation as the detail page, and the detail page ends with a `DangerZone`. What can't be done stays in the menu, dimmed, with the reason.
- The CSP is `default-src 'self'`. The fonts are self-hosted through `@fontsource/*`. There are no inline scripts and no CDNs.

## End-to-end tests

`e2e/first-ten-minutes.spec.ts` walks the ADR section 5 path in Chrome:

1. Set the password.
2. Add the tickets sample, which uses a service token with custom headers.
3. Run the test. Every step must pass.
4. Approve the tools and switch the server on.
5. Create an app with the read-only tools. The key is shown once, with tabs.
6. Call the gateway once with `fastmcp.Client`.
7. The app page shows **Connected**.
8. The call appears in Activity.
9. Try it explains one allowed tool and one refused tool.

Other specs:

- Every page loads in both themes with no console errors and no overflow at 1024 px.
- Keyboard use: the skip link, the focus ring, the focus trap in dialogs, Esc, and accordions.
- An approval of a changed description: the word diff, and hidden characters that need their own confirmation.

Run it against a gateway with the samples (ports as used during development):

```bash
export MCPGW_DATABASE_URL=postgresql://mcpgw:dev@127.0.0.1:55434/mcpgw \
       MCPGW_ENCRYPTION_KEYS_FILE=.local-ui/keys MCPGW_LOCAL_SETUP=true \
       MCPGW_PORT=8095 MCPGW_PUBLIC_URL=http://localhost:8095 \
       SAMPLE_CLIENT_ID=support-platform SAMPLE_CLIENT_SECRET=local-sample-secret-1234 \
       SAMPLE_DOCS_KEY=local-docs-key-5678 SAMPLE_TEST_HOOKS=1 SAMPLE_TOKENS_URL=http://127.0.0.1:9010
export MCPGW_SAMPLES='[{"name":"tickets","title":"Ticket server","url":"http://127.0.0.1:9011/mcp","allow_http":true,"owner":"support-platform","sign_in":{"mode":"new","name":"company-token","type":"service_token","settings":{"token_url":"http://127.0.0.1:9010/oauth/token","client_id":"support-platform","send_credentials":"headers","credential_names":{"id":"X-Client-Id","secret":"X-Client-Secret"},"response":{"token":"serviceAccessToken","expires_in":"expires_in"}},"secrets":{"client_secret":"local-sample-secret-1234"}}},{"name":"docs","title":"Docs","url":"http://127.0.0.1:9012/mcp","allow_http":true,"sign_in":{"mode":"new","name":"docs-key","type":"fixed","settings":{"header":"X-Api-Key","prefix":""},"secrets":{"value":"local-docs-key-5678"}}}]'
PORT=9010 uv run python samples/tokens.py &
PORT=9011 uv run python samples/tickets.py &
PORT=9012 uv run python samples/docs.py &
uv run mcpgw serve &
cd ui && npm run e2e
```

The specs get a fresh one-time setup link from `E2E_ADMIN_LINK_CMD` (default: `uv run mcpgw admin-link`, run in the repository root with the environment above). Each spec sets the password `E2E_PASSWORD` again, so the specs can run in any order and as often as you like. Optional settings:

- `E2E_BASE_URL`: default `http://localhost:8095`.
- `E2E_TICKETS_CONTROL`: the sample's test hook, default `http://127.0.0.1:9011/control`.
- `E2E_CHROME_CHANNEL`: default `chrome`.

## Build log: what broke, why, and the fix

Kept so the next person doesn't trip over the same things.

| # | What failed | Why | Fix |
|---|---|---|---|
| 1 | `openapi-typescript` crashed: `Cannot read properties of undefined (reading 'createKeywordTypeNode')` | npm installed TypeScript 7 (the native Go compiler). It has no JavaScript compiler API, and openapi-typescript needs one. | Pinned `typescript@^6`, and added an npm `overrides` entry so openapi-typescript accepts it as a peer. |
| 2 | `tsc -b` failed on `vite.config.ts` (`process`, `test` field) | The config ran through the app's tsconfig, which has no Node types. | `tsconfig.json` includes only `src`. Vite type-checks its own config. |
| 3 | The backend stopped about 3 minutes after starting | Processes started with `nohup … &` inside a one-off shell were killed when that shell's process group ended. | Start everything from one supervising script (`.local-ui/run.sh`) that runs in the background and waits on its children. |
| 4 | `POST /api/auth/setup` returned 500 `DiskFullError` | The Podman VM disk (93 GB) was full, so Postgres in the container couldn't write. The container then got stuck and still held port 55433. | Used a native Postgres 16 from the `pgserver` wheel on port 55434 for UI work. Did not prune anyone's images. The coordinator freed space separately. |
| 5 | The chrome-devtools MCP couldn't start a browser | Another session already held its Chrome profile. | Used Playwright with the installed Chrome (`channel: "chrome"`) instead. The checks became the e2e suite. |
| 6 | E2E: `getByLabel("Client secret")` matched 2 elements | The Show/Hide button's label is "Show Client secret". | Locators use `{ exact: true }`. |
| 7 | `npm run gen:api` crashed again, and `schema.d.ts` was stale since 1.1 | The fix in 1 stopped working when the project moved to TypeScript 7: the `overrides` entry forced openapi-typescript onto it. npm can't install a second TypeScript for a peer dependency. | `tools/package.json` and its `package-lock.json` pin openapi-typescript 7.13.0 with TypeScript 5.9.3; `gen:api` runs `npm ci --prefix tools` (locked, with integrity hashes, no install scripts) and then `npm exec --prefix tools -- openapi-typescript`. openapi-typescript is no longer a dev dependency of the UI. `schema.d.ts` regenerated. |
| 7 | E2E: Activity had no row named `tickets_get_ticket` | The call log stores the server's original tool name (`get_ticket`) and the server, not the exposed name. | Activity shows `tickets · get_ticket`. The tool filter is labelled "server's own name". |
| 8 | E2E: Try it selected the Activity page's "App" filter | React Router 7 runs navigation in a transition, so the old page stays on screen for a moment after the click. | The test waits for the new page's heading after each navigation. |
| 9 | Tab left the delete dialog for the browser's address bar | A native `<dialog>` keeps focus off the page behind it, but Chrome lets Tab move on to the browser itself. | `Dialog` cycles Tab and Shift+Tab inside itself. |
| 10 | The new-app page was wider than the window when the snippet was long | Grid items have `min-width: auto`, so long `<pre>` lines widened the whole column. | Global `.grid > * { min-width: 0 }`, `min-w-0` on flex key boxes, and long URLs wrap with `overflow-wrap: anywhere`. |
| 11 | The Copy button covered the code in snippets | The button sat on top of a horizontally scrolling `<pre>`. | `CodeBlock` has a header row with the label and the Copy button, and the code sits below it. |
| 12 | The JS bundle was 855 kB | Recharts. | The chart loads lazily (`components/CallsChart.tsx`). The main bundle is about 445 kB. |
| 13 | ButtonLinks had dark text on the green button | `a { color: inherit }` was unlayered CSS, and unlayered CSS beats Tailwind's layered utilities. | Element defaults moved into `@layer base`. |
| 14 | Independent review: 13 findings | An outside review of the code against the backend. | Fixed in the UI: stale secret fields are dropped before sending; the sign-in name is checked (max 40, pattern) before saving; header names are trimmed in the missing-fields check; the new-key dialog can't be dismissed by Esc or a backdrop click; the approvals filter can't get stuck on an empty list; "Save rules" compares sorted rules and reloads after saving; the wizard puts `?continue=` in the URL so a reload continues the draft; the server edit dialog checks the address and can allow plain HTTP for the new host; a rename must keep the `server_` prefix; layouts stack below 1280 px; accordions can sit inside headings, landmark regions are used only on big sections, and Activity rows carry hidden column labels; error state is reset when a dialog reopens; deleting a server refreshes approvals, tools and overview. Backend items went into the agent report. |
