# Spool

**[Try the live fault lab](https://giletto.github.io/spool/)** · [Receiver code](spool/experiment.py) · [Failure tests](tests/test_http.py)

**What did the receiver commit before the connection dropped?** Spool is a local webhook debugger with a failure experiment you can run against any captured payload.

The sender gets no response, retries and sees HTTP 200. That sequence looks identical for two handlers. Check the database and one handler has written twice.

![Spool showing an invoice event with two inserts in the naive receiver and a reused effect in the idempotent receiver](docs/experiment.png)

## Try the experiment online

Select **Run experiment** and compare the effect IDs. The naive handler inserts a second row on retry. The idempotent handler points both receipts at one row. **Export JSON** saves the evidence. To repeat with a different input, use **New event** and enter a synthetic JSON body.

The browser demo runs the Python inbox and SQLite transaction code in a worker using [Pyodide](https://giletto.github.io/spool/runtime.html). The HTTP exchange is simulated, including a missing first acknowledgement and a successful retry. Recorded timings cover the SQLite calls. **Replay** simulates a 202 response and adds a history entry. The browser accepts up to 64 KiB of UTF-8 JSON. Reload to clear the temporary inbox. No payloads are sent to an external service.

## Reproduce it

The local version below drops a real loopback connection after the database commit.

From this directory with Python 3.11 or newer, including the standard SQLite module, run

```sh
python3 -m spool --demo
```

1. Open [127.0.0.1:8787](http://127.0.0.1:8787/) and select `invoice.paid`. The demo uses a temporary inbox and synthetic events.
2. In **Fault lab**, choose **Run experiment**. Compare the first and second effect IDs within each column. A filled dot marks a new row. An outlined dot marks a reused row.
3. Choose **Export JSON** to keep the measured timings, delivery key, status codes, receipts and counts. The temporary experiment database is gone by the time the UI gets the results.
4. Choose **Replay** to send a single copy to the demo receiver. Inspect the response in **Replays**. This is a separate operation from the experiment.

The experiment sends four HTTP requests over loopback. Each handler commits before deliberately closing its first connection. The retry uses the same body and delivery key. A partial unique index prevents the second handler from inserting a duplicate. Both attempts still get their own receipt.

Read the [transaction and failure analysis](docs/architecture.md) for the SQL, concurrency model, API and a terminal-only reproduction. The experiment demonstrates deduplication inside one database transaction. An external side effect, such as sending an email, would require a different delivery design.

## Inspect your own local service

Stop the demo with Ctrl+C. For an inbox that survives restarts, use a private database file. Omit `--target` to keep manual replay disabled. To test a disposable receiver you control on port 4000, run

```sh
python3 -m spool --db ./spool.db --target http://127.0.0.1:4000/hooks
```

Send a synthetic event from a second terminal.

```sh
curl -X POST http://127.0.0.1:8787/in/orders \
  -H 'Content-Type: application/json' \
  -d '{"type":"order.created","id":"ord_102","items":3}'
```

The inbox updates every three seconds while the tab is visible. Search by event name or channel. Inspect the raw payload, headers and receiver responses. Binary bodies appear as base64 when they cannot be decoded as UTF-8.

**Manual replay sends a real request** to the target chosen at launch. Confirm that it is safe to repeat the operation. The fault lab always uses isolated local handlers, even when you specify a target.

## Limits and data handling

- Local development only. The server binds to IPv4 loopback. Other local processes can access the inbox. Keep it off shared or public networks.
- Use sanitized payloads. Bodies and the first 4 KiB of replay responses are stored unredacted. Header values outside a short allowlist are redacted. Replay omits signature, authorization, cookie and idempotency headers. Any credentials in a body still travel with it.
- Capture accepts POST, PUT and PATCH with a fixed body length up to 1 MiB. The inbox retains the latest 100 events and 25 replay attempts per event. Removing an event also removes its replay history.
- A disconnect can hide a successful write. A missing history record cannot establish that a receiver did nothing.

## Development

There are no third-party runtime dependencies. Optionally install the `spool` command with `python3 -m pip install .` in a virtual environment. Packaging uses setuptools. The dashboard is served from the Python package with no frontend build step.

```sh
python3 -m unittest discover -s tests -v
```

The suite starts actual loopback receivers. It checks lost responses, rollback, concurrent writes to one key, binary payloads, capture bursts, retention and races between deletion and an in-flight replay.

The dashboard uses a local Latin subset of [IBM Plex Sans](https://github.com/IBM/plex) from Fontsource Variable 6.0.1 under the [SIL Open Font License](spool/static/OFL.txt).

For a portable copy, run `python3 scripts/portable.py` and then `python3 dist/spool.pyz --demo`. The archive includes the Python modules and all dashboard assets.

Optional browser tests use Playwright in a development virtual environment.

```sh
python3 -m pip install playwright==1.66.1
python3 -m playwright install chromium
python3 -m unittest discover -s browser -v
```

Set `BROWSER_CHANNEL=chrome` to use a local Chrome installation. These tests start their own temporary inbox and exercise the dashboard against the running server.

### Build the Pages demo

```sh
python3 demo/build.py
python3 demo/check_site.py
python3 -m http.server 8000 --bind 127.0.0.1 --directory dist/site
```

Open [the local demo](http://127.0.0.1:8000/). The first build downloads the Python runtime and license files and checks them against pinned SHA-256 digests. The test command uses the Playwright setup above. It compares the browser receipts with a real loopback experiment, checks offline interaction and exercises failure recovery. Set `DEMO_URL=https://giletto.github.io/spool/` to run it against the public site.

GitHub Pages receives only the static build. The Python HTTP listener stays local.
