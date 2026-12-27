# Security policy

## Reporting a vulnerability

Please report privately to the project owner (ARO Motors) rather than opening a public issue. Include steps to reproduce, affected version and impact. We aim to acknowledge within a few days.

## What the Studio does (and does not) protect against

Implemented and tested (`tests/test_security.py`, `tests/test_api_integration.py`):

* upload validation by **content** (magic bytes), streamed size limits, pixel limits, decode validation;
* filename sanitisation; storage paths derived from validated ids only; path-traversal and symlink-escape guard (`safe_join`);
* safe zip extraction (traversal, absolute paths, symlinks, encryption, member-count/size/compression-ratio limits);
* no unpickling of stored data (`allow_pickle=False`); no code execution from uploaded files;
* closed by default: without a password (`ARO_ACCESS_TOKEN`) only a browser on the same computer can use the Studio; with one, every route except the page files and `/api/health` needs it (constant-time compare, at most 10 wrong guesses per address per minute; `tests/test_access_lock.py` checks every route);
* sliding-window rate limiting, job timeouts, resource preflight;
* CSP, `nosniff`, `no-referrer`, `no-store`; error responses never contain tracebacks; log redaction of tokens/passwords;
* audit log of destructive/security-relevant actions; secrets only from environment variables.

Known limitations (be aware before exposing publicly):

* Access control is a **single shared password**, not per-user accounts or roles. Changing it means changing `ARO_ACCESS_TOKEN` and restarting.
* **Always set a password behind a proxy or tunnel.** Requests that a proxy passed on are recognised by their headers or host name. A proxy on the same computer that removes both (nginx's plain `proxy_pass` does) looks like a local browser, and without a password it would let its visitors in.
* The browser keeps the password in the tab's `sessionStorage` until the tab is closed. Use HTTPS, or it can be read on the way.
* Rate limits are in-process and keyed by client address/token.
* Native libraries (xatlas, trimesh parsers, Pillow) process untrusted files: xatlas is isolated in a subprocess; keep dependencies updated (CI runs `pip-audit` and `bandit`).
* The Unity importer script and Unity package are generated artefacts that run inside your Unity Editor: review them before use.
* AI model weights are third-party; verify licences (see `docs/models/model-licenses.md`).

## Secrets

Never commit tokens, Hugging Face access tokens, passwords, private keys or cloud credentials. Use `.env` locally (git-ignored) and Space/host secrets in deployment. `.env.example` contains no secrets.
