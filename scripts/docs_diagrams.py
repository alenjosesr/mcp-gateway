"""The documentation site's diagrams, in the console's design, one SVG for both themes.

``scripts/diagrams.py`` draws the README's diagrams as a dark and a light file
each, because GitHub shows SVGs through ``<img>``. The docs site puts SVGs
inline in the page instead, so one file can follow the reader's theme: here
every colour is a CSS variable (``var(--mg-accent)`` and so on) that the site's
theme (``site/src/styles/theme.css``) sets for dark and light, from the same
console tokens. The drawing helpers, icons and the README's diagrams come from
``scripts/diagrams.py``, so both stay one design.

``scripts/gen_docs_reference.py`` writes the result to ``site/src/diagrams/`` and
CI checks it is up to date. To add a diagram: write a function that takes a
theme name and returns a ``diagrams.Svg`` with a title that says what it shows
(screen readers read it), and add it to ``DOCS_DIAGRAMS``.
"""

from __future__ import annotations

import re
from html import escape

import diagrams
from diagrams import DISPLAY, MONO, Svg, width_of

# Every colour role as the site's CSS variable. Alphas that differ per theme live in
# the variables themselves, so the pairs below carry an opacity of 1.
diagrams.THEMES["css"] = {
    "bg": "var(--mg-bg)",
    "surface": "var(--mg-surface)",
    "surface2": "var(--mg-surface-2)",
    "rule": "var(--mg-rule)",
    "rule_strong": "var(--mg-rule-strong)",
    "ink": "var(--mg-ink)",
    "text": "var(--mg-text)",
    "muted": "var(--mg-muted)",
    "faint": "var(--mg-faint)",
    "accent": "var(--mg-accent)",
    "on_accent": "var(--mg-on-accent)",
    "ok": "var(--mg-ok)",
    "warn": "var(--mg-warn)",
    "bad": "var(--mg-bad)",
    "info": "var(--mg-info)",
    "soft": 0.1,
    "grid": ("var(--mg-grid)", 1),
    "edge": ("var(--mg-glass-edge)", 1),
    "border": ("var(--mg-glass-border)", 1),
    "glow_a": ("var(--mg-glow-a)", 1),
    "glow_b": ("var(--mg-glow-b)", 1),
}

# More icons on the console's 20 x 20 grid (1.5 px strokes, round caps).
diagrams.ICONS.update(
    {
        "db": "M4 5c0-1.4 2.7-2.5 6-2.5s6 1.1 6 2.5v10c0 1.4-2.7 2.5-6 2.5S4 16.4 4 15zM4 5c0 "
        "1.4 2.7 2.5 6 2.5S16 6.4 16 5M4 10c0 1.4 2.7 2.5 6 2.5s6-1.1 6-2.5",
        "git": "M8 4.5a2 2 0 1 1-4 0 2 2 0 0 1 4 0zM8 15.5a2 2 0 1 1-4 0 2 2 0 0 1 4 0zM16 "
        "6a2 2 0 1 1-4 0 2 2 0 0 1 4 0zM6 6.5v7M14 8c0 3.5-8 3-8 5.5",
        "lock": "M5 9h10v8H5zM7 9V6.5a3 3 0 0 1 6 0V9",
        "browser": "M3 4h14v12H3zM3 7.5h14M5.5 5.8h.01M7.5 5.8h.01",
        "gear": "M12.75 10a2.75 2.75 0 1 1-5.5 0 2.75 2.75 0 0 1 5.5 0zM10 2.5v2.25M10 "
        "15.25v2.25M2.5 10h2.25M15.25 10h2.25M4.7 4.7l1.6 1.6M13.7 13.7l1.6 1.6M4.7 "
        "15.3l1.6-1.6M13.7 6.3l1.6-1.6",
        "play": "M6.5 4.5 15.5 10l-9 5.5z",
        "doc": "M5 2.5h6.5L15 6v11.5H5zM11.5 2.5V6H15M7.5 10h5M7.5 13h5",
        "user": "M10 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM4.5 17a5.5 5.5 0 0 1 11 0",
        "send": "M3 9.5 17 3l-6.5 14-2-5.5z",
        "clock": "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0zM10 6v4l2.5 2",
        "shield": "M10 2.5 16 5v4.5c0 4-2.6 6.8-6 8-3.4-1.2-6-4-6-8V5z",
        "cube": "M10 2.5 16.5 6.25v7.5L10 17.5l-6.5-3.75v-7.5zM3.5 6.25 10 10l6.5-3.75M10 10v7.5",
        "globe": "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0zM3 10h14M10 3c2 2 2.8 4.4 2.8 7S12 15 "
        "10 17c-2-2-2.8-4.4-2.8-7S8 5 10 3z",
    }
)


# -- small building blocks -------------------------------------------------------------


def node(
    s: Svg,
    x: float,
    y: float,
    w: float,
    h: float,
    icon: str,
    tone: str,
    kicker: str,
    title: str,
    lines: list[str] = (),
    card_tone: str | None = None,
    mono_title: bool = False,
) -> None:
    """A card with a tinted icon tile, a small label, a title and a few lines."""
    s.card(x, y, w, h, card_tone, r=12)
    s.tile(x + 14, y + 14, icon, tone, 30)
    s.kicker(x + 54, y + 33, kicker)
    font = MONO if mono_title else DISPLAY
    s.text(x + 14, y + 68, title, 15 if mono_title else 16, "ink", 600 if mono_title else 700, font)
    for i, line in enumerate(lines):
        s.text(x + 14, y + 90 + i * 19, line, 13, "muted")


def label(s: Svg, x: float, y: float, text: str, tone: str = "muted", mono: bool = False) -> None:
    """A short label on a background pill, centred on x, for the middle of a connector."""
    font = MONO if mono else diagrams.SANS
    w = width_of(text, 12, font) + 14
    s.add(
        f'<rect x="{x - w / 2:.1f}" y="{y - 11}" width="{w:.1f}" height="20" rx="6" '
        f'fill="{s.c("bg")}" stroke="{s.c("rule")}"/>'
    )
    s.text(x, y + 3.5, text, 12, tone, 500, font, anchor="middle")


def arrow(s: Svg, d: str, tone: str = "muted", dash: str | None = None, width: float = 1.6) -> None:
    """A connector with an arrow head."""
    s.line(d, tone, width, 0.9, dash=dash, arrow=True)


# -- architecture -------------------------------------------------------------------------


def architecture(theme: str) -> Svg:
    """The two roles of one image, Postgres, and who talks to what."""
    s = Svg(
        theme,
        880,
        520,
        "Architecture. AI apps call the gateway role on /mcp with an app key or a company "
        "token. People use the control role: the console, the admin API, health checks and "
        "notifications. Both roles are the same image and share one Postgres, which holds "
        "the registry and sends change notices (LISTEN/NOTIFY); each gateway copy serves "
        "calls from an in-memory snapshot. The gateway calls MCP servers with each server's "
        "sign-in; control checks them and lists their tools. Token services and your "
        "company login sit beside them.",
    )
    # Left: who connects.
    node(
        s,
        20,
        40,
        190,
        118,
        "apps",
        "info",
        "Clients",
        "AI apps",
        ["Claude Code, Cursor,", "your agents"],
    )
    node(
        s,
        20,
        300,
        190,
        118,
        "user",
        "info",
        "People",
        "Console",
        ["Admins and viewers", "in a browser"],
    )
    # Middle: the image.
    s.card(260, 20, 360, 420, r=16)
    s.gate(282, 38, 26)
    s.text(304, 57, "mcp-gateway", 17, "ink", 800, DISPLAY, spacing=-0.3)
    s.text(420, 57, "one image, two roles", 13, "muted")
    node(
        s,
        280,
        80,
        320,
        128,
        "apps",
        "accent",
        "Role: gateway",
        "Serves /mcp",
        ["Who is calling, rules, approved tools,", "limits, sign-in, call log. 2+ copies"],
        card_tone="accent",
    )
    node(
        s,
        280,
        290,
        320,
        128,
        "gear",
        "accent",
        "Role: control",
        "Console and registry",
        ["Admin API, health checks, tool lists,", "notifications. 2 copies are enough"],
    )
    # Postgres between them.
    s.card(372, 222, 136, 52, r=12)
    s.icon("db", 386, 237, 20, "info")
    s.text(414, 253, "Postgres", 14, "ink", 600)
    s.line("M440 222 V 208", "info", 1.6)
    s.line("M440 274 V 290", "info", 1.6)
    s.text(518, 245, "snapshot +", 12, "muted")
    s.text(518, 260, "LISTEN/NOTIFY", 12, "muted", 500, MONO)
    # Right: servers and identity.
    node(
        s,
        670,
        40,
        190,
        118,
        "servers",
        "info",
        "Upstream",
        "MCP servers",
        ["Your servers and", "third-party ones"],
    )
    node(
        s,
        670,
        300,
        190,
        118,
        "key",
        "warn",
        "Identity",
        "Token services",
        ["and your company", "login (OIDC)"],
    )
    # Connectors.
    arrow(s, "M210 99 H 278", "accent")
    label(s, 244, 86, "/mcp", "accent", mono=True)
    arrow(s, "M210 359 H 278", "info")
    label(s, 244, 346, "/api", "info", mono=True)
    arrow(s, "M600 120 H 668", "accent")
    label(s, 634, 107, "calls", "accent")
    arrow(s, "M600 340 C 640 340, 640 150, 668 140", "muted", dash="4 4")
    label(s, 640, 245, "checks", "muted")
    arrow(s, "M600 380 H 668", "warn", dash="4 4")
    label(s, 634, 393, "tokens", "warn")
    s.icon("check", 24, 470, 15, "accent")
    s.text(
        46,
        482,
        "Apps keep working if control stops; copies serve up to 5 min from the snapshot "
        "without Postgres.",
        13,
        "muted",
    )
    return s


# -- the request path ---------------------------------------------------------------------


def request_path(theme: str) -> Svg:
    """Each check a tool call passes, in order, and what the app sees when one fails."""
    s = Svg(
        theme,
        880,
        470,
        "The path of one tool call through the gateway. 1: who is calling, an app key or a "
        "company token. 2: rules, the app is on and a rule allows this tool, for this "
        "person's groups. 3: the approved definition, offered by a working server copy. "
        "4: limits, calls per minute and calls in progress. 5: the server's sign-in, a "
        "fresh token from memory or one renewal. 6: the call, with a time limit and a 1 MB "
        "result cap. 7: the call log. A refused tool looks exactly like a tool that "
        "doesn't exist.",
    )
    steps = [
        ("key", "1", "Who is calling", ["App key mgw_…", "or company token"], "401", "bad"),
        (
            "users",
            "2",
            "Rules",
            ["App on, rule allows", "tool, groups match"],
            "Unknown tool",
            "bad",
        ),
        (
            "approvals",
            "3",
            "Approved",
            ["Stored definition,", "working copy"],
            "not available",
            "warn",
        ),
        (
            "clock",
            "4",
            "Limits",
            ["Calls per minute,", "calls in progress"],
            "Too many calls",
            "warn",
        ),
        ("lock", "5", "Sign-in", ["Token from memory", "or one renewal"], "not available", "warn"),
    ]
    w, gap, top = 152, 16, 70
    s.card(20, 20, 840, 36, r=10)
    s.icon("apps", 34, 29, 18, "info")
    s.text(60, 43, "App sends tools/call", 14, "ink", 600)
    s.text(212, 43, "tickets_get_ticket", 13, "muted", 400, MONO)
    s.text(846, 43, "every check runs on every call", 13, "muted", anchor="end")
    for i, (icon, n, title, body, fail, tone) in enumerate(steps):
        x = 20 + i * (w + gap)
        s.card(x, top, w, 150, r=12)
        s.tile(x + 12, top + 12, icon, "accent", 30)
        s.kicker(x + 52, top + 32, f"Step {n}")
        s.text(x + 12, top + 70, title, 15, "ink", 700, DISPLAY)
        for j, line in enumerate(body):
            s.text(x + 12, top + 92 + j * 18, line, 12.5, "muted")
        s.badge(x + 12, top + 116, fail, tone, "cross")
        if i < len(steps) - 1:
            arrow(s, f"M{x + w + 2} {top + 75} H {x + w + gap - 2}", "accent")
    # The call and the log.
    y2 = 260
    arrow(s, f"M{20 + 4 * (w + gap) + w / 2} {top + 150} V {y2 - 4}", "accent")
    s.card(20, y2, 840, 110, "accent", r=12)
    s.tile(36, y2 + 16, "servers", "accent", 30)
    s.kicker(76, y2 + 36, "Step 6 · the call")
    s.text(
        36,
        y2 + 72,
        "Gateway → tickets server, with the server's own token",
        15,
        "ink",
        700,
        DISPLAY,
    )
    s.text(
        36,
        y2 + 94,
        "Never the app's key. Time limit 30 s by default. Results over 1 MB refused. "
        "Secrets removed from errors.",
        13,
        "muted",
    )
    s.card(20, y2 + 124, 840, 58, r=12)
    s.tile(36, y2 + 138, "activity", "info", 30)
    kick = "Step 7 · the call log"
    s.kicker(76, y2 + 158, kick)
    s.text(
        76 + width_of(kick.upper(), 13, MONO) + len(kick) * 1.2 + 18,
        y2 + 158,
        "app, server, tool, result, time; never arguments or results",
        13,
        "muted",
    )
    return s


# -- company login ------------------------------------------------------------------------


def login_flows(theme: str) -> Svg:
    """Company tokens for apps on /mcp, and company login for the console."""
    s = Svg(
        theme,
        880,
        560,
        "Two uses of your company login. Top, apps: a service gets a token from the company "
        "login, for example with the client credentials grant, and sends it to /mcp. The "
        "gateway checks the signature, issuer, audience and expiry, maps the client ID to an "
        "app, and, only when the preset says a person is behind the token, reads the "
        "person and their groups for group rules. Bottom, the console: the browser is sent "
        "to the login with PKCE, comes back to /api/auth/oidc/callback, the ID token is "
        "checked, and the person's groups decide the role: admin, viewer, or no access.",
    )
    # Apps.
    s.card(12, 12, 856, 250, r=16)
    s.icon("apps", 30, 30, 16, "accent")
    s.kicker(54, 43, "Apps on /mcp", "accent")
    s.text(186, 43, "company tokens instead of app keys", 14, "muted")
    y = 66
    cards = [
        ("apps", "info", "Service", "Your agent", ["client credentials", "or a person's login"]),
        ("key", "warn", "Company login", "Issues a token", ["aud: the gateway", "signed, expires"]),
        ("shield", "accent", "Gateway", "Checks it", ["signature, issuer,", "audience, expiry"]),
        (
            "users",
            "accent",
            "Identity",
            "App + person",
            ["client ID → app;", "person only if sure"],
        ),
    ]
    w, gap = 196, 18
    for i, (icon, tone, k, t, lines) in enumerate(cards):
        x = 30 + i * (w + gap)
        node(s, x, y, w, 120, icon, tone, k, t, lines, card_tone="accent" if i == 2 else None)
        if i < 3:
            arrow(s, f"M{x + w + 2} {y + 60} H {x + w + gap - 2}", "accent")
    bx = 30 + s.badge(30, 202, "Unknown client ID: 401, shown under Unknown apps", "warn", "pause")
    s.badge(bx + 12, 202, "Group rules match only a person in the group", "info", "users")
    s.text(
        30,
        248,
        "Presets: keycloak, entra, okta, auth0, generic. No default: a wrong guess could "
        "read an app's token as a person's.",
        13,
        "muted",
    )
    # Console.
    oy = 276
    s.card(12, oy, 856, 270, r=16)
    s.icon("browser", 30, oy + 18, 16, "info")
    s.kicker(54, oy + 31, "The console", "info")
    s.text(168, oy + 31, "authorization code flow with PKCE", 14, "muted")
    y = oy + 54
    cards = [
        ("browser", "info", "Browser", "Sign in with Acme", ["/api/auth/oidc/start"]),
        ("key", "warn", "Company login", "Person logs in", ["code + PKCE (S256)"]),
        (
            "shield",
            "accent",
            "Control",
            "Checks ID token",
            ["state, nonce, iss,", "aud, azp, expiry"],
        ),
        (
            "users",
            "accent",
            "Groups",
            "Decide the role",
            ["MCPGW_ADMIN_GROUPS", "MCPGW_VIEWER_GROUPS"],
        ),
    ]
    for i, (icon, tone, k, t, lines) in enumerate(cards):
        x = 30 + i * (w + gap)
        node(s, x, y, w, 120, icon, tone, k, t, lines, card_tone="accent" if i == 2 else None)
        if i < 3:
            arrow(s, f"M{x + w + 2} {y + 60} H {x + w + gap - 2}", "info")
    by = oy + 190
    bx = 30
    for text, tone, icon in (
        ("Admin: changes everything", "ok", "check"),
        ("Viewer: sees all, changes nothing", "info", "pause"),
        ("Neither: no access, no session", "bad", "cross"),
    ):
        bx += s.badge(bx, by, text, tone, icon) + 12
    s.text(
        30,
        by + 46,
        "The local admin stays: the way in when the company login is down (mcpgw admin-link).",
        13,
        "muted",
    )
    return s


# -- configuration in Git -----------------------------------------------------------------


def gitops(theme: str) -> Svg:
    """Plan on a pull request, apply on main, propose before a release, export a lockfile."""
    s = Svg(
        theme,
        880,
        500,
        "Configuration in Git. A pull request runs mcpgw apply --dry-run with a plan key, "
        "which can only show the plan. Merging to main runs mcpgw apply --prune with an "
        "apply key kept in a protected environment; control applies the whole folder in one "
        "transaction, and the console shows those entries read-only with a Git badge. "
        "Before a release, mcpgw propose sends the next version's tools to Approvals for "
        "review. mcpgw export writes the approved definitions to a lockfile you commit.",
    )
    # Repo column.
    node(
        s,
        20,
        30,
        200,
        130,
        "git",
        "info",
        "Repository",
        "gateway/*.yaml",
        ["servers, sign-ins,", "apps and rules"],
        mono_title=True,
    )
    node(
        s,
        20,
        330,
        200,
        130,
        "doc",
        "info",
        "Repository",
        "approved.lock.yaml",
        ["what reviewers", "approved, sorted"],
        mono_title=True,
    )
    # Pipeline column.
    s.card(260, 20, 340, 300, r=16)
    s.icon("play", 278, 38, 16, "muted")
    s.kicker(302, 51, "Your pipeline")
    rows = [
        ("Pull request", "mcpgw apply --dry-run", "plan key", "info", "the plan, nothing changes"),
        ("Push to main", "mcpgw apply --prune", "apply key", "accent", "one transaction"),
        ("Before a release", "mcpgw propose", "propose key", "warn", "tools wait on Approvals"),
    ]
    for i, (when, cmd, key, tone, what) in enumerate(rows):
        y = 70 + i * 82
        s.add(
            f'<rect x="276" y="{y}" width="308" height="70" rx="10" fill="{s.c("bg")}" '
            f'fill-opacity="0.55" stroke="{s.c(tone)}" stroke-opacity="0.45"/>'
        )
        s.kicker(290, y + 22, when, tone)
        s.text(290, y + 44, cmd, 13.5, "ink", 500, MONO)
        s.text(290, y + 62, what, 12.5, "muted")
        s.badge(584 - width_of(key, 13) - 30, y + 10, key, tone, "key")
    node(
        s,
        260,
        340,
        340,
        120,
        "doc",
        "info",
        "Export",
        "mcpgw export -o approved.lock.yaml",
        ["the same text for the same approvals;", "a diff shows what changed"],
        mono_title=True,
    )
    # Gateway column.
    node(
        s,
        650,
        30,
        210,
        150,
        "gear",
        "accent",
        "Control",
        "Applies the files",
        ["checks like the UI,", "refuses another", "source's entries"],
        card_tone="accent",
    )
    node(
        s,
        650,
        200,
        210,
        130,
        "approvals",
        "warn",
        "Console",
        "Approvals",
        ["a person reviews", "the word diff"],
    )
    s.badge(650, 350, "Git: support-platform", "info", "git")
    s.text(650, 392, "Entries from files are", 13, "muted")
    s.text(650, 410, "read-only in the console.", 13, "muted")
    s.text(650, 434, "An admin can still switch", 13, "muted")
    s.text(650, 452, "any entry off.", 13, "muted")
    # Connectors.
    arrow(s, "M220 95 C 245 95, 250 105, 274 105", "info")
    arrow(s, "M584 187 C 620 187, 620 105, 648 105", "accent")
    arrow(s, "M584 269 H 648", "warn")
    arrow(s, "M650 175 C 560 330, 450 330, 440 338", "muted", dash="4 4")
    arrow(s, "M260 400 H 222", "info")
    return s


# -- Kubernetes ---------------------------------------------------------------------------


def kubernetes(theme: str) -> Svg:
    """What deploy/overlays/kubernetes creates, and what you bring."""
    s = Svg(
        theme,
        880,
        560,
        "Kubernetes topology from deploy/. In the namespace mcp-gateway: an Ingress (Routes on "
        "OpenShift) sends /mcp to the gateway Service and the console to control. The gateway "
        "Deployment has 2 to 10 pods, autoscaled on CPU with a disruption budget; control has "
        "2. Every pod runs migrations in an init container. NetworkPolicies let in only the "
        "namespace itself and namespaces labelled mcp-gateway/client=true, and let only "
        "these pods reach MCP server pods labelled mcp-gateway/server=true. You bring "
        "Postgres and two Secrets: the database address and the encryption key.",
    )
    # Clients.
    node(
        s,
        20,
        30,
        180,
        112,
        "apps",
        "info",
        "Namespace label",
        "Ingress controller",
        ["mcp-gateway/", "client=true"],
    )
    node(
        s,
        20,
        160,
        180,
        112,
        "activity",
        "info",
        "Namespace label",
        "Prometheus",
        ["scrapes /metrics", "with a bearer token"],
    )
    # Namespace.
    s.card(230, 14, 420, 532, r=16)
    s.icon("cube", 248, 30, 16, "accent")
    s.kicker(272, 43, "Namespace mcp-gateway", "accent")
    s.add(
        f'<rect x="250" y="58" width="380" height="44" rx="10" fill="{s.c("bg")}" '
        f'fill-opacity="0.55" stroke="{s.c("rule_strong")}"/>'
    )
    s.icon("globe", 264, 70, 18, "muted")
    s.text(290, 85, "Ingress or Routes", 14, "ink", 600)
    s.text(616, 85, "TLS, 60 s for /mcp", 12.5, "muted", anchor="end")
    node(
        s,
        250,
        120,
        182,
        168,
        "apps",
        "accent",
        "Deployment",
        "gateway",
        ["2\u201310 pods (HPA, CPU)", "spread over nodes", "PodDisruptionBudget", "serves /mcp"],
        card_tone="accent",
        mono_title=True,
    )
    node(
        s,
        448,
        120,
        182,
        168,
        "gear",
        "accent",
        "Deployment",
        "control",
        ["2 pods", "console, admin API,", "checks, notifications"],
        mono_title=True,
    )
    arrow(s, "M340 102 V 118", "accent")
    arrow(s, "M540 102 V 118", "accent")
    s.add(
        f'<rect x="250" y="304" width="380" height="68" rx="10" fill="{s.c("bg")}" '
        f'fill-opacity="0.55" stroke="{s.c("rule_strong")}"/>'
    )
    s.icon("db", 264, 316, 18, "muted")
    s.text(290, 330, "Init container: mcpgw migrate", 13.5, "ink", 500, MONO)
    s.text(290, 352, "behind a database lock; 60 s grace to drain", 12.5, "muted")
    s.add(
        f'<rect x="250" y="384" width="380" height="68" rx="10" fill="{s.c("bg")}" '
        f'fill-opacity="0.55" stroke="{s.c("warn")}" stroke-opacity="0.5"/>'
    )
    s.icon("lock", 264, 396, 18, "warn")
    s.text(290, 410, "Secrets you create", 13.5, "ink", 600)
    s.text(290, 432, "mcp-gateway-db (url), mcp-gateway-key", 12.5, "muted", 400, MONO)
    s.add(
        f'<rect x="250" y="464" width="380" height="66" rx="10" fill="{s.c("bg")}" '
        f'fill-opacity="0.55" stroke="{s.c("info")}" stroke-opacity="0.5"/>'
    )
    s.icon("shield", 264, 476, 18, "info")
    s.text(290, 490, "NetworkPolicies, restricted pods", 13.5, "ink", 600)
    s.text(290, 512, "non-root, read-only, no capabilities", 12.5, "muted")
    # Right side.
    node(
        s,
        680,
        30,
        180,
        130,
        "servers",
        "info",
        "Pod label",
        "MCP servers",
        ["mcp-gateway/", "server=true: only", "gateway + control"],
    )
    node(
        s,
        680,
        200,
        180,
        112,
        "db",
        "info",
        "You bring",
        "Postgres 16+",
        ["direct connection", "(for LISTEN)"],
    )
    node(
        s,
        680,
        330,
        180,
        112,
        "key",
        "warn",
        "Outside",
        "Token services",
        ["company login,", "webhooks, proxy"],
    )
    arrow(s, "M200 86 C 225 86, 225 80, 248 80", "info")
    arrow(s, "M200 216 C 236 216, 236 230, 248 230", "info", dash="4 4")
    arrow(s, "M630 150 C 655 150, 655 100, 678 100", "accent")
    arrow(s, "M630 250 C 655 250, 655 256, 678 256", "info")
    arrow(s, "M630 270 C 660 300, 660 380, 678 386", "warn", dash="4 4")
    return s


# -- notifications ------------------------------------------------------------------------


def outbox(theme: str) -> Svg:
    """How a notification is queued with its event and delivered by control copies."""
    s = Svg(
        theme,
        880,
        440,
        "The notification outbox. An event, such as a server going down, and one message per "
        "channel commit in the same Postgres transaction, so a restart loses none and a "
        "rolled-back event sends nothing; repeats of the same alert within "
        "MCPGW_NOTIFY_REPEAT are dropped. Control copies claim due rows with FOR UPDATE SKIP "
        "LOCKED and a 60 second lease, send within 15 seconds to Slack or a webhook, signed "
        "with HMAC-SHA256 when the channel has a secret, and retry failures with doubling "
        "waits until MCPGW_NOTIFY_ATTEMPTS, then mark the row failed.",
    )
    node(
        s,
        20,
        30,
        190,
        150,
        "activity",
        "warn",
        "Event",
        "Server down",
        ["or tools to review,", "sign-in refused,", "key expiring"],
    )
    s.card(250, 20, 260, 170, "accent", r=14)
    s.tile(266, 36, "db", "accent", 30)
    s.kicker(306, 56, "One transaction")
    s.text(266, 94, "event + outbox rows", 15, "ink", 700, DISPLAY)
    s.text(266, 116, "one row per channel", 13, "muted")
    s.text(266, 135, "same alert again within", 13, "muted")
    s.text(266, 154, "MCPGW_NOTIFY_REPEAT: dropped", 12.5, "muted", 400, MONO)
    node(
        s,
        550,
        30,
        310,
        150,
        "gear",
        "accent",
        "Control copies",
        "Claim and send",
        ["FOR UPDATE SKIP LOCKED, 60 s lease,", "15 s per send, never from a", "gateway copy"],
    )
    arrow(s, "M210 105 H 248", "warn")
    arrow(s, "M510 105 H 548", "accent")
    # Channels.
    node(
        s,
        550,
        220,
        145,
        120,
        "send",
        "info",
        "Slack",
        "Slack",
        ["its webhook URL", "is the secret"],
    )
    node(
        s,
        715,
        220,
        145,
        120,
        "send",
        "info",
        "Webhook",
        "Your service",
        ["signed: HMAC-", "SHA256, v1="],
    )
    arrow(s, "M640 180 V 218", "info")
    arrow(s, "M790 180 V 218", "info")
    # Retries.
    s.card(20, 220, 490, 120, r=12)
    s.tile(36, 236, "clock", "warn", 30)
    s.kicker(76, 256, "When a send fails")
    steps = ["30s", "1m", "2m", "4m", "8m", "failed"]
    for i, step in enumerate(steps):
        x = 36 + i * 78
        tone = "bad" if step == "failed" else "warn"
        s.badge(x, 286, step, tone)
        if i < len(steps) - 1:
            arrow(s, f"M{x + width_of(step, 13) + 20} 298 H {x + 74}", "faint", width=1.2)
    s.text(
        36,
        328,
        "Waits double from MCPGW_NOTIFY_RETRY, up to 1 h; 6 attempts by default.",
        12.5,
        "muted",
    )
    s.icon("check", 24, 372, 15, "accent")
    s.text(
        46,
        384,
        "Messages name things only: never arguments, results or secrets. Each body has "
        "an id, so a receiver can drop a repeat.",
        13,
        "muted",
    )
    s.icon("check", 24, 402, 15, "accent")
    s.text(
        46,
        414,
        "Links point to MCPGW_UI_URL. Every outcome shows on the channel in "
        "Settings \u203a Notifications.",
        13,
        "muted",
    )
    return s


# -- token renewal ------------------------------------------------------------------------


def token_renewal(theme: str) -> Svg:
    """How every expiring token is renewed: early, once, and under a Postgres lock."""
    s = Svg(
        theme,
        900,
        440,
        "How the gateway keeps tokens fresh. A call that needs a token uses the one in memory "
        "if it is not close to expiry. In the last 20 percent of its life the call still uses "
        "it and a renewal starts in the background. When it has expired or is missing, the "
        "gateway locks the token's row in Postgres. If another gateway copy already renewed "
        "it, it uses theirs. Otherwise it asks the token service, with a 10 second limit, and "
        "saves the token, its expiry and any new refresh token together before unlocking. If "
        "that fails it keeps the old token while it is still valid, waits longer each time, "
        "and shows the problem in the console.",
    )
    node(
        s,
        20,
        30,
        190,
        120,
        "tools",
        "muted",
        "A tool call",
        "Needs a token",
        ["for its server's", "sign-in"],
    )
    node(
        s,
        250,
        30,
        220,
        120,
        "key",
        "accent",
        "In memory?",
        "Check its age",
        ["not close to expiry,", "or in its last 20%?"],
    )
    arrow(s, "M210 90 H 248", "muted")
    # Three outcomes on the right.
    node(s, 560, 20, 150, 120, "check", "ok", "Fresh", "Use it", ["from memory"], card_tone="ok")
    node(
        s,
        730,
        20,
        150,
        120,
        "activity",
        "accent",
        "Last 20%",
        "Use it",
        ["and renew in the", "background"],
    )
    arrow(s, "M470 70 C 515 70 515 66 558 66", "ok")
    label(s, 515, 60, "fresh", "ok")
    arrow(s, "M805 140 V 170 H 440 V 196", "accent", dash="5 4")
    # Lock and renew, second row.
    node(
        s,
        250,
        200,
        220,
        140,
        "lock",
        "info",
        "Expired or missing",
        "Lock its row",
        ["in Postgres, so one copy", "renews and the rest wait"],
    )
    arrow(s, "M360 150 V 198", "info")
    label(s, 360, 172, "expired", "info")
    node(
        s,
        510,
        200,
        170,
        140,
        "servers",
        "muted",
        "Another copy?",
        "Renewed it?",
        ["then use theirs", "and unlock"],
    )
    arrow(s, "M470 270 H 508", "info")
    node(
        s,
        720,
        200,
        160,
        140,
        "send",
        "accent",
        "Token service",
        "Ask, 10 s limit",
        ["saves token, expiry", "and refresh token,", "then unlocks"],
        card_tone="accent",
    )
    arrow(s, "M680 270 H 718", "accent")
    label(s, 699, 252, "no", "muted")
    # Failure.
    s.card(20, 200, 190, 140, "bad", r=12)
    s.tile(34, 214, "cross", "bad", 30)
    s.kicker(74, 233, "If it fails")
    for i, line in enumerate(
        ["keep the old token", "while still valid,", "wait longer each", "time, show it in the UI"]
    ):
        s.text(34, 266 + i * 18, line, 13, "muted")
    arrow(s, "M800 340 V 382 H 115 V 342", "bad", dash="5 4")
    label(s, 460, 382, "token service refused or timed out", "bad")
    s.icon("check", 24, 408, 15, "accent")
    s.text(
        46,
        420,
        "Services that cancel the old refresh token on each renewal stay safe: two copies "
        "never renew at once.",
        13,
        "muted",
    )
    return s


# -- observability ------------------------------------------------------------------------


def observability(theme: str) -> Svg:
    """The three signals and where each goes: traces, the call log and metrics."""
    s = Svg(
        theme,
        880,
        400,
        "Where the gateway's signals go. Traces go over OpenTelemetry (OTLP) to a collector or "
        "agent you already run, which also receives the same trace from your MCP servers and "
        "forwards it to your tracing backend. The call log is one JSON line per call on "
        "standard output, for your log system. Metrics are served on /metrics with a bearer "
        "token, for Prometheus, with a ready Grafana dashboard and five alert rules.",
    )
    node(
        s,
        20,
        20,
        240,
        110,
        "servers",
        "muted",
        "Your MCP servers",
        "Same trace",
        ["trace context is passed on"],
    )
    node(
        s,
        20,
        190,
        240,
        130,
        "cube",
        "accent",
        "One image",
        "Gateway and control",
        ["names only: never arguments,", "results or secrets"],
        card_tone="accent",
    )
    rows = [
        (
            20,
            "activity",
            "info",
            "Traces",
            "Collector or agent",
            "you run, then any tracing backend",
            "OTLP",
        ),
        (150, "doc", "muted", "Call log", "Your log system", "one JSON line per call", "stdout"),
        (280, "bell", "ok", "Metrics", "Prometheus", "Grafana dashboard, five alerts", "/metrics"),
    ]
    for y, icon, tone, kicker, title, line, via in rows:
        node(s, 580, y, 280, 110, icon, tone, kicker, title, [line])
        end = y + 75
        arrow(s, f"M260 255 C 420 255 420 {end} 578 {end}", tone)
        label(s, 420, (255 + end) / 2, via, tone, mono=True)
    arrow(s, "M260 50 H 578", "info", dash="5 4")
    s.icon("check", 24, 358, 15, "accent")
    s.text(
        46,
        370,
        "Span fields come from one allowlist; the call log never holds arguments or results.",
        13,
        "muted",
    )
    return s


#: Name → drawing. The README's own diagrams are drawn here too, in the site's colours.
DOCS_DIAGRAMS = {
    "why": diagrams.why,
    "approval": diagrams.approval,
    "architecture": architecture,
    "request-path": request_path,
    "login-flows": login_flows,
    "gitops": gitops,
    "kubernetes": kubernetes,
    "outbox": outbox,
    "token-renewal": token_renewal,
    "observability": observability,
}

_IDS = re.compile(r'\bid="([^"]+)"')


def render_all() -> dict[str, str]:
    """Every docs diagram as inline-ready SVG text, with ids unique to the diagram.

    Several diagrams can sit on one page, and ids are global in an HTML page, so
    each id (and every reference to it) gets the diagram's name in front. The fixed
    width and height go too: the page's CSS sizes the drawing.
    """
    out = {}
    for name, draw in DOCS_DIAGRAMS.items():
        svg = draw("css").render()
        # Arrow heads in colours the README's diagrams don't use.
        accent = re.search(r'<marker id="arrow-accent".*?</marker>', svg)
        for tone in ("info", "ok"):
            if f"url(#arrow-{tone})" in svg and f'id="arrow-{tone}"' not in svg and accent:
                extra = accent[0].replace("arrow-accent", f"arrow-{tone}")
                extra = extra.replace("var(--mg-accent)", f"var(--mg-{tone})")
                svg = svg.replace("</defs>", extra + "</defs>", 1)
        for found in sorted(set(_IDS.findall(svg)), key=len, reverse=True):
            new = f"{name}-{found}"
            svg = svg.replace(f'id="{found}"', f'id="{new}"')
            svg = svg.replace(f"url(#{found})", f"url(#{new})")
            svg = svg.replace(f'aria-labelledby="{found}"', f'aria-labelledby="{new}"')
        svg = re.sub(r' width="\d+" height="\d+" role=', " role=", svg, count=1)
        svg = svg.replace("<svg ", f'<svg class="mg-diagram" data-diagram="{escape(name)}" ', 1)
        out[name] = svg
    return out
