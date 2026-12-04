---
name: lnkdn-cli
description: Drive LinkedIn from a persistent real-Chrome profile that stays logged in. Use when the user wants to open LinkedIn, browse their feed/jobs/messages, scrape their own LinkedIn data, or attach an MCP browser to a logged-in LinkedIn session. Handles the "LinkedIn keeps asking for creds / 2FA" problem via a stable --user-data-dir.
allowed-tools: Bash(lnkdn:*)
---

# lnkdn-cli

Persistent real-Chrome profile for LinkedIn. The mechanism is the
`--user-data-dir`, **not** CDP or scripted login: log in by hand once, keep the
profile dir stable, and the `li_at` / `li_rm` / `bscookie` (trusted-device)
cookies survive for weeks.

`lnkdn` is installed globally on this machine (`npm install -g .`, bin at
`/usr/local/bin/lnkdn`). Run it from anywhere. The CLI source + `node_modules`
live in `~/Documents/claude-code/lnkdn-cli/`; if `lnkdn` is missing, `cd` there
and run `npm install && sudo npm install -g .`.

## First-time setup (user does this by hand)

```bash
lnkdn login
```

Chrome opens on the login page. The **user** types their credentials, ticks
"Keep me logged in", and clears any email/SMS checkpoint — that step is what
blesses `bscookie` as a trusted device. When the feed loads, press **Ctrl-C**
in the terminal so cookies flush to disk. Never script the password.

Then snapshot the working profile: `lnkdn backup`.

## Everyday use

```bash
lnkdn status                 # is li_at / bscookie present? logged in?
lnkdn open feed/             # open a page and exit
lnkdn open jobs/ --wait      # open and keep the window up
lnkdn open "https://www.linkedin.com/in/USERNAME/"
lnkdn dump-cookies out.json  # export session cookies (sensitive)
lnkdn restore                # roll back to the backup profile
```

`open` without login prints a warning and still navigates.

### Attaching a CV / file

Playwright suppresses the native OS file-picker on every page it controls, so
clicking an "Attach CV" button never opens a Finder window. That is expected —
set the file straight on the input instead:

```bash
lnkdn upload "https://www.linkedin.com/jobs/view/XX␣.../" ~/cv/resume.pdf --wait
lnkdn upload "<url>" cv.pdf --selector='input[name="file"]'   # custom input
```

`setInputFiles` writes to the real `<input type="file">` even when it's hidden
behind a styled button, and works headless. For a full apply flow, attach via
the MCP browser (`serve` + `chrome-devtools-mcp`) or a dedicated script that
also fills the other fields and submits.

### Humanised navigation

`open` (and `serve`) navigate like a person, not a script:

- **rate limit** per profile: 18–45s enforced gap between page loads, max 25
  loads/hour — throws with a wait estimate unless `--force`
- staggered post-load settle, stepwise mouse moves, `slowMo` on every action
- `--scroll` — irregular wheel scrolling with back-scrolls and read pauses
- `--read` — dwell proportional to page word count (2–25s)
- char-by-char typing with variable delay (in `humanType`, used by future
  interactive commands)
- fixed `locale`/`timezoneId` (`LNKDN_TZ`, default `Europe/Madrid`) so the
  fingerprint stays consistent with the login

This avoids the obvious bot tells (instant nav, zero scroll, paste-speed
typing, back-to-back page loads). It does **not** beat LinkedIn's behavioural
detection. Keep volume low; don't loop over profiles.

## Sharing the session with an MCP browser

```bash
lnkdn serve --port 9222
# then, in another shell:
claude mcp add --transport stdio chrome-devtools -- \
  npx -y chrome-devtools-mcp@latest --browserUrl=http://127.0.0.1:9222
```

`serve` holds the same logged-in profile open on a CDP port; the MCP server (or
another Playwright client via `chromium.connectOverCDP`) attaches and shares the
session. Ctrl-C to close.

## What silently kills the trusted session

- headless mode, or a spoofed user agent (different fingerprint)
- switching to a VPN / datacenter IP after logging in from home
- deleting or corrupting the profile dir (hence `backup`)
- a LinkedIn password change (invalidates every session everywhere)
- Chrome updating its profile schema

## Constraints

- Only one process may hold the profile dir at once. Close any normal Chrome
  running on the same `--user-data-dir`.
- Do **not** point `LNKDN_PROFILE` at the user's default Chrome profile —
  recent Chrome refuses remote debugging there.
- `li_at` alone is full account access with no 2FA prompt. Treat
  `dump-cookies` output like a password.
- LinkedIn's User Agreement bans automated access; their behavioral detection
  is aggressive on scraping loops, bulk connects, and fast sequential profile
  views. Reading your own feed / filling a form is low risk; harvesting is not.

## Troubleshooting

- **"Opening in existing browser session"** — a Chrome (hand-opened or a prior
  `--wait` run) still holds `~/.lnkdn-chrome`. Close it, or
  `pkill -f "Google Chrome.*lnkdn-chrome"`.
- **Yellow "unsupported command-line flag" bar** — should not appear; the CLI
  sets `chromiumSandbox: true` and strips `--enable-automation` /
  `--disable-blink-features`. If it comes back, check Playwright didn't
  re-add `--no-sandbox`.
- **navigator.webdriver** is patched to `false` via an init script (no flag).

## Config

- `LNKDN_PROFILE` env var — profile dir (default `~/.lnkdn-chrome`)
- backup dir is always `<profile>.backup`
