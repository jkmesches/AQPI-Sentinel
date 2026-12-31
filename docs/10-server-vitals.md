<!-- prose-check: mode=tech-informal -->
# Server Vitals

Servers can push their vital signs (load, memory, disks, NFS, and network) to Sentinel once a minute. Signed-in users get a page with each server's readings over time. Everyone else sees one generic row per server on the timeline, such as "Server 4: a disk is filling up".

The feature is off until servers are named in `SENTINEL_VITALS_SERVERS`. Without them, the routes, the checks, and the page don't exist.

## Setup

A server needs a number, a name, and a token that no other server has.

1. Make the token on the server, as the script's `ops/vitals/README.md` describes, and copy its SHA-256 hash. The token itself stays on the server.
2. Add the server to Sentinel's env file as `number:name:hash`, separated from the others by a comma, with the whole setting on one line.

    ```bash
    SENTINEL_VITALS_SERVERS=1:node-alpha:<hash>,2:node-beta:<hash>
    ```

3. Recreate the backend, since the setting is only read when it starts.
4. Start the script on the server.

The number is public, and the name is not. Rows are stored under the number, so a server can be renamed, but a number should never be given to another server. To withdraw a token, take its entry out and recreate the backend. The rows stay in the database.

A bad entry is left out and logged, and the page shows it to signed-in users. The message gives the entry's place in the list and never its text. Two entries with the same number, name, or token are both left out.

## Public and Private Parts

| Where | Who can read it | What it shows |
|---|---|---|
| Timeline, alarms, `/api/status`, `/api/checks`, history | anyone | "Server 4", its status, and a general message |
| `/servers` and `GET /api/vitals/*` | signed-in users | names, disks, mounts, process names, and readings |
| `POST /api/vitals` | a server with its token | counts of its own rows, and nothing stored |

A server's token can only add rows for that server. It can't read anything, and a login can't push.

## Checks

`servers.vitals.<number>` runs once a minute for each server, in the stage "Servers" (`SRV`).

| Status | When |
|---|---|
| fail | no message for 10 minutes, or a filesystem is 95% full by space or inodes |
| warn | a filesystem is 90% full, the server's clock is more than 2 minutes off, its filesystems can't be read, or all its rows have been refused for 10 minutes |
| skip | the server has never reported or is sending readings over 10 minutes old, or Sentinel itself just started |
| pass | anything else |

For the first 14 days after a server's check first runs, its alarms are recorded and notify nobody. Blocked tasks and slow NFS are stored and plotted but have no limits yet, because the normal range has to be measured first. The daily report leaves these checks out.

## Message

The script sends JSON with a `format` of 1, its `script` version, `sent_at`, and up to 60 `rows` of one minute each.

```json
{
  "format": 1,
  "script": "1.0",
  "sent_at": "2026-12-31T01:01:12Z",
  "rows": [
    {
      "t": "2026-12-31T01:00:00Z",
      "n": 6,
      "boot_id": "6f1c",
      "values": {"load1": [8.1, 8.9]},
      "nfs": {"/net/data": {"rtt_ms": [2.1, 48], "retrans_total": 0}},
      "failed_units": ["example.service"]
    }
  ]
}
```

A pair is the mean and the maximum over the minute. A single number is the last value, or a sum over the minute when its name ends in `_total`. Any other name or group is stored as it comes, up to 3 levels deep, and gets a chart of its own.

Sentinel answers 200 with how many rows were `stored`, how many it already `known`, and which were `refused`. A refused row has its `index` in the message, its `t`, and a `reason`:

| Reason | Meaning |
|---|---|
| `future` | more than 2 minutes ahead of Sentinel's clock |
| `old` | more than 8 days old |
| `bad_time` | `t` isn't a whole minute written like `2026-12-31T01:00:00Z` |
| `too_large` | the row's readings are over 16 KB, or there are more than 1,000 |
| `invalid` | something in it can't be stored, such as NaN, a null, or a list of three numbers |

| Answer | Meaning |
|---|---|
| 401 | no token, or not one of ours |
| 404 | no servers are set up |
| 409 | a `format` this version doesn't read |
| 413 | over 256 KB or 60 rows |
| 422 | not a message, or data the database refuses |
| 429 | over 12 messages in a minute from this server |
| 503 | the database is busy or down |

## Storage

One-minute rows go in `vitals_minutes` and are deleted after 90 days by the nightly sweep, without a copy in cold storage. `vitals_10min` keeps 10-minute averages for good, and they're updated in the same transaction as the rows they cover. In the averages, means are weighted by samples, maxima stay maxima, and totals add up.

Thirteen servers make about 19,000 one-minute rows a day. A row from a server with 6 filesystems and 9 NFS mounts takes about 3 KB in the database, so that's about 5 GB for 90 days, and the averages add about 2 GB a year. Both are in the nightly database backup.

The server's page plots up to 24 hours from the one-minute rows and longer periods from the averages, with at most 361 points and 1,000 readings. A gap in a line is time without readings.
