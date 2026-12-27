# Where a successful webhook can look like a failure

A receiver writes to its database. The connection closes before the sender reads an HTTP status. The sender sees the same symptom it might see if the receiver crashed before writing anything. A retry can now create a second effect.

Spool lets you inspect both sides of this failure. Run `python3 -m spool --demo` and, in a second terminal against a fresh demo inbox, use the seeded invoice.

```sh
curl -sS -X POST -H 'X-Spool: 1' \
  http://127.0.0.1:8787/api/events/10/experiment | python3 -m json.tool
```

## The experiment

[experiment.py](../spool/experiment.py) creates a temporary SQLite database and a receiver on an ephemeral loopback port. Both routes receive the same captured method, body bytes and generated idempotency key. Each route runs twice. The two routes differ in a single database constraint.

```sql
CREATE UNIQUE INDEX once_per_key
    ON effects(delivery_key)
    WHERE mode = 'idempotent';
```

1. The sender makes a real HTTP request. The receiver checks the key and compares the full body with the source.
2. The receiver tries to insert an effect and records a receipt in the same transaction. On a uniqueness conflict it looks up the earlier effect and checks for a conflicting payload.
3. After the transaction commits, the first request handler closes its socket without sending any HTTP response.
4. The sender retries once with the same key and bytes. This time the receiver replies.
5. Spool joins each observed HTTP outcome with a receipt and counts the committed effects. It removes the temporary ledger when the run ends.

| Route | First delivery | Retry | Expected effect rows |
| --- | --- | --- | ---: |
| Naive | Committed, reply lost | A new effect, 200 | 2 |
| Idempotent | Committed, reply lost | Prior effect reused, 200 | 1 |

Compare the two `effect_id` values **within each route**. On the idempotent path both receipts point at one row. The client still made two HTTP requests. The experiment never contacts the configured replay destination and leaves the main inbox and history unchanged.

The effect here is an SQLite insert. A separate external action, such as an email or payment, sits outside this transaction. A real system would need an appropriate delivery protocol, often an outbox with a downstream idempotency key. The experiment makes no claim about an external receiver's behavior. Its HTTP attempts are sequential. A separate concurrency test races 24 writes to the same ledger key.

## Capture and replay

[server.py](../spool/server.py) accepts fixed-length requests, serves a fixed set of assets and exposes the JSON API. [store.py](../spool/store.py) owns the persistent SQLite schema. [replay.py](../spool/replay.py) sends one request to the receiver selected at launch.

| Request | Result |
| --- | --- |
| `POST`, `PUT` or `PATCH /in/<channel>` | 201 with the new numeric ID. Use a channel of 1–64 ASCII letters, digits, hyphens or underscores, starting with a letter or digit. |
| `GET /api/events` | Newest records first, with the receiver address, demo flag and current count. |
| `GET /api/events/<id>` | Headers, body, encoding and replay history. Invalid UTF-8 is represented as base64. |
| `POST /api/events/<id>/replay` | One attempt, including receiver status or transport error and a response preview. |
| `POST /api/events/<id>/experiment` | Isolated lost-acknowledgement experiment, available even without a configured receiver. |
| `DELETE /api/events/<id>` | Removes the event and all associated attempts. |

Send an empty body and `X-Spool: 1` on mutations under `/api`. Dashboard requests also pass the inbox response’s `session` in `X-Spool-Session`. A stale session gets 409 before any action, even if a restarted process has reused the same numeric ID. This optional check prevents stale actions and is not an authentication mechanism. All timestamps are UTC. Durations use a monotonic clock. A successful API response to replay means the attempt was recorded. Inspect the top-level `status` and `error` to learn the outcome. In an event summary, a null `last_status` with nonzero `attempts` means the last request encountered a transport error. An HTTP status and a transport error can coexist if the receiver stops sending the body after headers. Check `last_error` too. The client reads at most 4,097 bytes, so truncation beyond this preview cannot be detected.

### Storage and concurrency

- Each operation uses a separate SQLite connection. Write-ahead logging allows an inbox reader to observe a consistent snapshot while another thread is writing. Event metadata, its body and replay history are read in one transaction.
- A capture and eviction of excess records commit together. The database retains the latest 100 events and the latest 25 completed attempts per event. IDs are never recycled within the same database. Deletion and eviction cascade to attempts.
- The network call runs outside the database transaction. A second concurrent replay of the same event in the same server process gets 409. A later intentional replay still sends a fresh request.
- A deletion while a send is pending cannot undo delivery. An attempt that loses its parent returns 409 without recreating the event. A crash between delivery and history insertion can also leave no record. Check the receiver before retrying.
- New inbox files request mode `0600`. Spool refuses to initialize a populated database without its application ID. Existing permissions are left unchanged. The demo uses a fresh temporary database with synthetic events and example histories.

### Data boundary

Use sanitized development data on a trusted machine. The service binds to IPv4 loopback. It checks host, browser origin and fetch metadata, and accepts no cross-origin API access. Local processes can call the HTTP API. There is no login, encryption at rest or tunnel for public senders.

- Maximums are 1 MiB per body and 16 KiB across header names and values. Chunked uploads are rejected. Incoming query strings are discarded. HTTP access logging is disabled.
- The inbox keeps printable ASCII values for `Accept`, `Content-Encoding`, `Content-Length`, `Content-Type`, `Host`, `User-Agent`, `X-Delivery-ID`, `X-Event`, `X-Request-ID` and `X-Retry-Count`. Other header values, including cookies, signatures and authorization, are replaced before storage. Header names are normalized and repeated names collapse to the last value.
- **Request bodies and receiver response previews are unredacted.** The response preview covers up to 4,096 bytes decoded as UTF-8 with replacement. Avoid credentials or personal data in any field. Database deletion does not guarantee secure erasure.
- Manual replay preserves method and body bytes. It forwards only allowed values of `Content-Type`, `Content-Encoding`, `X-Event`, `X-Delivery-ID` and `X-Request-ID`. The client supplies transport headers and its own user agent. Original signature and idempotency headers are omitted. The body travels unchanged. A receiver requiring signed webhooks will need a separate test configuration.
- Select the receiver at launch with `--target http://127.0.0.1:4000/hooks`. The parser accepts HTTP, a literal localhost or IPv4 loopback host, an explicit port and a simple optional path. It rejects queries, credentials and fragments. The connection uses 127.0.0.1 directly, has a three-second socket timeout and follows no redirects. A replay may produce real changes in that local service.

## Checking the failure cases

```sh
python3 -m unittest discover -s tests -v
```

[Ledger tests](../tests/test_experiment.py) cover a failed receipt write rolling back the effect, conflicting key reuse, concurrent duplicate submissions and simultaneous experiments. [HTTP tests](../tests/test_http.py) exercise loopback requests, dropped responses, exact binary replay, deletion races, retention and the receiver boundary.
