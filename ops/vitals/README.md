# Host Vitals

<!-- prose-check: mode=tech-informal -->

This script reads a server's vital signs every 10 s and sends Sentinel one summary a minute over HTTPS. It covers load, memory, disks, network, NFS delay, blocked processes, and failed services. It needs Python 3.6 or later, systemd 219 or later, and no packages.

It is built to stay out of the way of a server in trouble:

1. It never opens a path on a network mount. NFS figures come from the kernel's own counters, so a stalled file server can't hang it.
2. It keeps up to 7 days of unsent rows in a file on the server's own disk (about 40 MB, and up to about 170 MB with many disks and mounts), and sends them with their original times once Sentinel answers.
3. It only sends. It listens on no port and takes no commands or settings from Sentinel.
4. It sends process names and never command lines, because an argument can hold a password.

## Limits of the Readings

1. Several mounts of one NFS export share the kernel's counters and show the same numbers. Don't add them up.
2. The number of waiting NFS requests is an estimate. If the script starts during a stall, the requests that already hang aren't counted. If only some requests hang while others are answered, they drop out after 10 minutes on an NFSv3 mount and don't show at all on an NFSv4 mount. The blocked processes still show them.
3. A row has at most 16 filesystems, disks, network cards, and NFS mounts of each kind, or fewer if their names are very long. The fullest and busiest are kept, and `disks_seen` and the like give the real number.
4. If the server's own disk stops answering, the samples stop too, because the script writes its rows there. Sentinel then shows that the server isn't reporting.

## Look First

This command samples for about 20 s and prints the row that would be sent. It writes and sends nothing, and it needs no settings.

```
cd ops/vitals && python3 -B -m host_vitals --print
```

## Install

Run these as root on the server, from a copy of this folder.

1. Make the account and the folders.

```
useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin host-vitals
install -d -o root -g root -m 755 /opt/host-vitals /opt/host-vitals/host_vitals
install -d -o root -g host-vitals -m 750 /etc/host-vitals
install -d -o host-vitals -g host-vitals -m 700 /var/lib/host-vitals
```

2. Copy the program and the unit.

```
install -o root -g root -m 644 host_vitals/*.py /opt/host-vitals/host_vitals/
install -o root -g root -m 644 host-vitals.service /etc/systemd/system/
```

3. Make the token. The first command writes it to a file that only root and the service can read. The second prints its SHA-256 hash, which goes in Sentinel's settings. The token itself never leaves the server except in the script's own HTTPS requests.

```
(umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(32), end="")' > /etc/host-vitals/token)
sha256sum < /etc/host-vitals/token
chown root:host-vitals /etc/host-vitals/token && chmod 0440 /etc/host-vitals/token
```

4. Write `/etc/host-vitals/settings.ini` with Sentinel's address.

```
[vitals]
url = https://sentinel.example.org/api/vitals
token_file = /etc/host-vitals/token
state_dir = /var/lib/host-vitals
```

```
chown root:host-vitals /etc/host-vitals/settings.ini && chmod 0640 /etc/host-vitals/settings.ini
```

5. Start it and look at its log. A running script logs nothing until Sentinel's answer changes.

```
systemctl daemon-reload
systemctl enable --now host-vitals
systemctl status host-vitals
```

The unit names the memory limit twice, because old and new versions of systemd use different names for it. The log can therefore have a harmless warning about the other name.

## Remove

```
systemctl disable --now host-vitals
rm /etc/systemd/system/host-vitals.service
rm -r /opt/host-vitals /etc/host-vitals /var/lib/host-vitals
userdel host-vitals
```

Then take the server's hash out of Sentinel's settings.

## Refused Rows

Rows that Sentinel refuses go to a side table with the reason, and the last 1,000 are kept. To see them:

```
python3 -c 'import sqlite3; [print(*r) for r in sqlite3.connect("/var/lib/host-vitals/unsent.sqlite").execute("SELECT datetime(t, \"unixepoch\"), reason FROM aside ORDER BY id DESC LIMIT 20")]'
```

## Tests

```
cd ops/vitals && python3 -m pytest
```

The tests workflow runs them on Python 3.6 and on Sentinel's own version.
