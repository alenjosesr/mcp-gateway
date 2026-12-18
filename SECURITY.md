# Security policy

The gateway holds sign-ins for other servers and decides which apps may call
which tools, so security reports matter more here than most bugs.

## Reporting a problem

Please report privately, through **Security → Report a vulnerability** on this
repository. Don't open a public issue.

Include what you found, how to reproduce it, and which version or commit you
tested. You will get an answer within a week.

## In scope

- An app reaching a tool its rules don't allow, or seeing a tool it shouldn't.
- Tokens, secrets or app keys leaking into logs, the API, the UI or errors.
- The gateway calling an address it shouldn't (SSRF, DNS rebinding, redirects).
- Getting into the admin UI or API without logging in, or across the Origin
  and CSRF checks.
- A server passing asks, metadata or content through that the gateway should
  screen.

The design and its known limits are in
[ADR 0001](docs/adr/0001-mcp-gateway-and-registry.md). Release 1 is meant for
one machine; don't expose it to the internet.
