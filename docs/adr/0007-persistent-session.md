# ADR-0007: A persistent search session

Status: **proposed**, M5 (26 December 2026). Accepting it changes `docs/SPEC.md`
§2.6, which rules out a daemon and a Linux-kernel corpus.

## Context

M4 found that a warm trigrep query costs about 175 ms more than ripgrep before
the index does anything (`results/wrapper_control/`). The session pilot
(`scripts/pilot_session.py`, `results/session_pilot/`) splits that cost. It is
one Kaggle session per corpus and 24 synthetic queries (3 per stratum), so it
sizes the work and is not a benchmark result.

| p50 over all pilot samples, ms | CPython | Kubernetes |
| --- | --- | --- |
| ripgrep | 70 | 240 |
| trigrep CLI today | 239 | 235 |
| persistent process, Python client | 61 | 63 |
| persistent process, C client | 29 | 35 |
| persistent process, caller already running | 20 | 28 |

- Interpreter start-up and imports take about 190 ms of the CLI's 239 ms on
  that host; an empty isolated interpreter alone takes 23 ms.
- Search imports the index writer, and with it `concurrent.futures` and
  `multiprocessing`, which it never uses.
- Every query hashes the 5 MB ripgrep executable: 6 to 19 ms.
- On Linux v7.4 (8 hand-picked queries) ripgrep takes 941 ms p50, the CLI 332 ms
  and the persistent process 112 to 145 ms, depending on the client.
- Full scans only reach parity with ripgrep. Some common literals on CPython
  stay slower than ripgrep in every form.

## Decision

1. **`trigrep serve --index DIR --backend B --socket PATH`** runs in the
   foreground and answers one request at a time through the existing `Search`
   use case. It holds the open index and nothing else: no result cache.
2. **Output stays ripgrep's own.** The client passes its standard output and
   error to the server as file descriptors, and the ripgrep child writes to
   them directly. The server never touches result bytes.
3. **Transport.** A Unix `SOCK_SEQPACKET` socket, created with mode 0600, and
   a peer-credential check for the same user. Linux only; elsewhere `serve`
   exits 2 and the one-shot CLI is unchanged. No TCP listener.
4. **Clients.** `trigrep.client` for a program that is already running, and
   a small C client built from source for shell use. `trigrep search
   --socket PATH` is the pure-Python equivalent and needs no compiler. The C
   client only forwards arguments and descriptors.
5. **Trust.** The ripgrep hash is checked once at start. Every request then
   compares device, inode, size, `mtime_ns` and `ctime_ns` of the executable,
   `snapshot.json` and `meta.json` with their values at start; a difference
   ends the server with exit 2. Candidate files are still checked on every
   query. Exactness is claimed for a trusted session only, as in ADR-0002.
6. **No silent fallback.** A missing or dead server is an error with exit 2,
   so a slow path cannot pass for a fast one.
7. **The one-shot CLI is trimmed too**: search stops importing build code. It
   keeps hashing ripgrep on every launch, because it has no earlier check to
   rely on.

## Alternatives

- **Trim the one-shot CLI only.** Worth doing, but the interpreter floor and
  the remaining imports still precede every query.
- **Rewrite the CLI in a compiled language.** It would remove start-up without
  a server, at the price of a second planner to prove sound. The costs left
  after start-up (posting decode and candidate checks, `docs/design.md`) can be
  cut in Python first.
- **Start the server automatically on first use.** Hides the first query's
  cost and leaves processes behind. Not now.
- **Send output back over the socket.** Portable, but copies every byte
  through Python and changes how a closed pipe behaves.

## Consequences

- A new long-lived process, with failure modes the CLI never had: see the M5
  table in `docs/design.md`.
- ripgrep keeps nothing in memory between runs and the session does, so every
  comparison states the server's memory and start-up time next to latency.
- Results name the client they were measured with. The headline is the
  complete C client process, because it is what replaces an `rg` command; the
  already-running caller is reported beside it.
- The first C source in the repository: compiled in CI with warnings as
  errors, and never required.
