# Security

GroundCheck handles documents a company may treat as confidential (policies, call transcripts), so it is built to be safe by default and to stay safe when someone exposes it on a network.

## Threat model

| Who | Can do | Main risks | Controls |
|---|---|---|---|
| **A website you visit** while GroundCheck runs on your machine | make your browser send requests to `127.0.0.1` | cross-site request forgery (add or delete documents, read results via DNS rebinding) | Host allowlist, same-origin check on every change, JSON-only writes, strict CSP, no CORS |
| **Someone on your network** (when started with `--host 0.0.0.0`) | reach the port directly | read your documents and history; abuse the service | access key required, signed HttpOnly SameSite=Strict session cookie, login lockout, rate limits, optional HTTPS |
| **A hostile file** you upload | is parsed by GroundCheck | zip bombs, PDF bombs, path tricks in file names, script in names | decompression budgets, ratio checks, object limits, magic-byte checks, name sanitising, escaping in the UI |
| **A hostile answer or document text** | is shown in the UI | stored XSS | every value is HTML-escaped; CSP forbids inline and injected scripts (`script-src 'self'`, no `unsafe-eval`) |
| **A heavy client** | sends large or many requests | denial of service | body and field size caps, per-address token bucket, cap on concurrent requests, read timeout (slow-loris), stream length cap |

Out of scope: an attacker who already controls your user account or machine; physical access to the database file (use full-disk encryption such as BitLocker or FileVault).

## Controls in detail

**Browser hardening (every response):** `Content-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'`, plus `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, a restrictive `Permissions-Policy`, `Cross-Origin-Opener-Policy` and `Cross-Origin-Resource-Policy: same-origin`, `Cache-Control: no-store`, and `Strict-Transport-Security` over HTTPS. The server header carries no version. Inline style *attributes* are allowed for data-driven widths and colours; style elements, inline scripts and `eval` are not.

**Request checks (`security.py`, in this order):**
1. **Host allowlist:** requests for unknown host names get `421`, which defeats DNS rebinding.
2. **Rate limit:** a token bucket per client address (uploads and batches cost more) gets `429` with `Retry-After`.
3. **Access key:** required automatically when bound to anything other than loopback, or with `--auth` / `--token`. Keys are compared in constant time. A successful sign-in sets a random, HMAC-signed, server-side session id in an `HttpOnly; SameSite=Strict` cookie (`Secure` over HTTPS) that lasts 12 hours. After 5 wrong keys from one address in 5 minutes, sign-in is blocked. API clients can send `Authorization: Bearer <key>`.
4. **CSRF:** `POST`/`DELETE` must be same-origin (`Origin`, else `Sec-Fetch-Site`) and `POST` must be `application/json`, which HTML forms cannot send.
5. **Limits:** 4 MB JSON bodies (80 MB for uploads), 200,000-character answers, 50 documents / facts / speakers per request, 5,000 batch items, 200 live sessions, 10-minute streams, 30-second read timeout, 64 requests in flight.
6. **Errors:** unexpected exceptions are logged on the server and answered with a generic `500 internal error`, with no stack traces or paths.

**Files (`loaders.py`):** Office files are refused if they would unpack to more than 120 MB or have a compression ratio above 250:1. PDFs have a 200 MB total inflate budget and a 500,000-object limit. Formats are checked by content, not just the extension. Names are reduced to a safe base name (no folders, control or reserved characters, at most 150 characters). XML is read with regular expressions, never an entity-expanding XML parser, so XXE is impossible.

**Storage (`store.py`):** SQLite with parameterised queries only. Search escapes `LIKE` wildcards. The database folder is created `0700` and the file `0600` on Linux and macOS, and lives in your home folder, outside the project.

**Supply chain:** no third-party runtime dependencies (`pypdf` is optional). GitHub Actions run the full test suite on Python 3.10 to 3.13 and CodeQL static analysis on every push.

## Running it safely on a network

```bash
# create a certificate once (or use one from your organisation)
openssl req -x509 -newkey rsa:2048 -nodes -keyout key.pem -out cert.pem -days 365 -subj "/CN=my-pc.local"

python -m groundcheck serve --host 0.0.0.0 --cert cert.pem --key key.pem --allow-host my-pc.local --token "<a long random key>"
```

Without `--cert`, traffic (including the access key) crosses the network unencrypted, and GroundCheck warns you about this at start-up.

## Proof

`tests/test_security.py` exercises each control with real HTTP requests: headers on every response, DNS rebinding, cross-site and form posts, path traversal, oversized bodies, error leakage, SQL injection and wildcard search, hostile file names, the access key (locked pages, bearer tokens, cookie flags, forged and logged-out cookies, brute-force lockout), rate limiting, zip and PDF bombs, disguised files, and HTTPS with HSTS and a `Secure` cookie.

## Reporting a problem

Please open a private security advisory on this repository (Security, then "Report a vulnerability") rather than a public issue.
