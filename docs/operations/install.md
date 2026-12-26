# Installing the server

One machine in the shop runs the whole stack with Docker Compose: PostgreSQL 18, the API, the
background worker and Caddy (HTTPS and the web interface). Requirements: Linux x86_64 with
Docker Engine and the Compose plugin, ports 80 and 443 free.

## First run

```bash
git clone <repository> supermarket && cd supermarket
cp .env.example .env
```

Edit `.env`: replace every `CHANGE_ME` with its own strong value (`openssl rand -hex 32`;
hex because the passwords go into database URLs). Set `SITE_ADDRESS` (below). The database
refuses to initialise while a password is still a placeholder. Keep `.env` out of version
control and readable by the administrator only (`chmod 600 .env`).

```bash
docker compose build
docker compose run --rm keytool        # creates the backup key pair, prints the public key
```

Put the printed public key into `.env` as `SUPERMARKET_BACKUP_RECIPIENT=age1...`, then read
[backup-and-restore.md](backup-and-restore.md) before going further: print and store the
private identity now. Then:

```bash
docker compose up -d
docker compose run --rm api supermarket init \
  --store-code MAIN --store-name "My Supermarket" --timezone Asia/Baghdad \
  --currency IQD --exponent 0 --prices-include-tax --locale ar \
  --admin-username admin --admin-display-name "Administrator"
docker compose restart worker
```

This is the setup for a shop in Iraq: Baghdad time, Iraqi dinar, and `--exponent 0` because
dinar prices have no fractional part (a price is typed as `1500`, never `1500.00` or
`1,500`). Other currencies use their own minor-unit digits (e.g. `--exponent 2` for USD,
`--exponent 3` for KWD). **The currency and its exponent cannot be changed after `init`**:
every stored amount is an integer in that minor unit. Check them before you run it.

`init` asks for the administrator's password on a hidden prompt (it is never a command-line
flag). For scripts, set `SUPERMARKET_INIT_ADMIN_PASSWORD` in the environment of that command.

Restart the worker after `init` (the `docker compose restart worker` line above): it reads
the store's time zone once when it starts, and before `init` there is no store, so its
scheduled jobs would otherwise run on the wrong clock.

Check `https://<SITE_ADDRESS>/api/health`: it should answer `{"status":"ok","database":"ok"}`.

The database is not published to the host; only Caddy listens (80 and 443). Services restart
automatically (`restart: unless-stopped`), including after a reboot. `docker compose ps`
shows their state; `supermarket worker` jobs and the last backup are on the operations status
page in the web interface.

PostgreSQL's passwords and `pg_hba.conf` are written when the data volume is first created.
Changing `POSTGRES_PASSWORD`, `SM_OWNER_PASSWORD` or `SM_APP_PASSWORD` in `.env` afterwards
does not change the roles: use `ALTER ROLE ... PASSWORD` in `docker compose exec db psql -U postgres`
and update `.env` to match, then `docker compose up -d` to recreate the services.

### Tax classes

Every product needs a tax class, and a fresh install has none. Create at least one right
after `init`:

```bash
docker compose run --rm api supermarket create-tax-class --code STD --name Standard --rate 0
```

`--rate` is a percentage written as a decimal (`15`, `7.5`; at most two decimals, 0 to 100).
Use `--rate 0` for zero-rated goods; create as many classes as the shop needs (e.g. `ZERO`,
`STD`). Product imports refer to a class by its `--code`. Later rate changes are made in the
web interface by a user with the tax permission.

## SITE_ADDRESS and HTTPS

`SITE_ADDRESS` is the name tills and back-office PCs type in the browser, e.g.
`supermarket.local` (the default) or `pos.shop.example`. Each client must resolve it to the
server's address: add a DNS record on the shop router, or a line in each PC's hosts file
(`192.168.1.10 supermarket.local`). Prefer a fixed IP address for the server.

Caddy uses `tls internal`: it creates its own certificate authority and signs the site's
certificate. Browsers do not trust that authority until you install its root certificate on
each till and back-office PC:

```bash
docker compose cp web:/caddy/data/caddy/pki/authorities/local/root.crt ./caddy-root.crt
```

Copy `caddy-root.crt` to each PC and install it as a trusted root:

- Windows: double-click, *Install Certificate*, *Local Machine*, place in *Trusted Root
  Certification Authorities*.
- macOS: add it to *Keychain Access* (System), open it and set *Always Trust*.
- Linux: copy to `/usr/local/share/ca-certificates/` and run `update-ca-certificates`
  (Firefox and Chrome keep their own store: import it in their settings).

The root certificate lives in the `caddy-data` volume; back that volume up (or keep
`caddy-root.crt`) so a rebuilt server keeps the same authority and the PCs do not need
re-enrolling. For a publicly resolvable domain, Caddy can use Let's Encrypt instead: remove
`tls internal` from `deploy/Caddyfile` (the server must then be reachable on ports 80/443
from the internet).

The session cookie is `Secure`, so the application only works over HTTPS.

## Upload size

Caddy rejects request bodies on `/api/*` larger than `MAX_UPLOAD_MB` (default 50 MiB) and the
API enforces the same value (`SUPERMARKET_MAX_UPLOAD_MB`). Compose feeds both from
`MAX_UPLOAD_MB` in `.env`; change it only there.

## WAL segment size

The worker uploads a WAL segment offsite only when its size equals
`SUPERMARKET_WAL_SEGMENT_SIZE` (default 16 MiB, PostgreSQL's default). Do not initialise the
cluster with a different `--wal-segsize`; if you ever do, set the variable to match.

## Updating

**Close the tills first**: every shift is closed, and nobody sells until the update is done. Then:

```bash
git pull
docker compose build
docker compose up -d      # the migrate service applies database migrations first
```

Right after the update that brings suppliers and deliveries, run a backup:

```bash
docker compose exec worker supermarket backup
```

A restore check of a backup made before that update fails, so without a new backup the weekly
check may report one false alarm. What staff do next is in
[Stock, suppliers and deliveries](stock-and-suppliers.md).

## Keeping the server running: UPS (§7.10)

While the server is down the tills stop (until offline mode exists), so:

- Put the server, the network switch and the router on an uninterruptible power supply (UPS)
  that gives at least 15 minutes. A USB-connected UPS lets the server shut down cleanly:
  install `apcupsd` (APC) or `nut` (other brands) on the host, and configure it to run
  `shutdown -h now` when the battery is low. Docker stops the containers on host shutdown
  and PostgreSQL recovers cleanly even from a sudden power cut, but a clean shutdown is
  better.
- Keep a spare machine and a recent copy of `.env`, the backup identity and the latest
  backups ready (see backup-and-restore.md), and keep the manual fallback procedure for
  trading without the system where staff can find it.
