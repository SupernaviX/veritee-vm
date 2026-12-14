# UmbraDB (Preview)

This is the Veritee project for [UmbraDB](https://github.com/midnightntwrk/umbradb), a Midnight indexer, following
Midnight preview: `projects/umbradb-preview`. The image is published by the umbradb repository from
`deploy/veritee/Dockerfile` and pinned by digest. Veritee does not rebuild or modify it. This document and the local
test in `scripts/umbradb-preview-local-test/` stay outside the measured disk.

The project uses the shared DApp template's file layout, including its unchanged `run.d/certs/README.md`, so the
registration protocol can reproduce it from the metadata, Caddyfile and Compose file. It may move back to the umbradb
repository once the deployment process is settled: `--app-dir` accepts a folder outside this checkout. Registration
must use the same `--app-dir` as packaging.

## What is measured where

- **The image** (digest in `metadata.json`) holds UmbraDB, PostgreSQL 18 and `/app/umbradb.config.ts`. The
  configuration fixes the modules, and with them what is stored.
- **The Compose file** sets the deployment's settings as `UMBRADB_*` variables in the `app` service's `environment`.
  The full list is at the top of `umbradb.config.ts` in the umbradb repository. Keep them in the Compose file, which
  is measured and sent at registration. Never read them from a file on the persistent disk.

## Services

- **`db`** runs PostgreSQL from the same image, because an application disk embeds one application image. It has no
  network and listens only on a socket in the `pg_socket` volume. Peer authentication maps the app's uid 10001 to the
  `umbradb` role (`LOGIN CREATEROLE`: UmbraDB creates its module roles). There is no password. On each start, the
  role and the `umbradb_preview` database are ensured on a private socket before the shared one exists.
- **`persist-init`** creates `/mnt/persist/umbradb/postgres`, owned by uid 70 (the image's `postgres`) with mode 0700.
- **`rpc-forwarder`** is the same adapter as the indexer project's, for `rpc.preview.midnight.network`. UmbraDB's
  WebSocket client does not use a proxy, so the forwarder answers for the node's name on the internal app network
  and tunnels through the measured egress proxy. TLS still ends at the node.
- **`snapshot-restore`** gives a new database the newest preview snapshot from the umbradb host. It runs the image's
  `restore-snapshot.mjs` once per boot (see "Starting from a snapshot" below).
- **`app`** waits for `snapshot-restore`'s done file and PostgreSQL's socket, then runs `umbradb run` through the
  image's `start.sh`, which first exports the database's history so a new image continues the existing database. `depends_on` orders only `docker compose up`.
  After a reboot, Docker restarts `db` and `app` together, and UmbraDB refuses and stays refused (by design) when its
  database is not there yet.
- **`caddy`** serves the module API at `/`, with Swagger UI at `/docs`, and the admin endpoints (`/status`,
  `/health/*`) at `/admin/`. `/admin/config` answers 404, as on the umbradb team's own host. The attested proxy
  reaches the API through Caddy's loopback port 8080.
- **Holdings** (`/holdings-rest-api/v1/…`, the cft-client test token by default, with the `oz-cft` and `passport`
  sources): opening a session (`POST /holdings-rest-api/v1/sessions/open`) carries a holder's secret keys (a
  Passport account's X25519 secrets among them). So the public site answers it 404, and `proxy_allowed_paths` admits
  it through the attested proxy only. The proxy also admits `sources`, `holdings` and `sessions/close`, which the
  public site serves too.
- **MetaMask** (`holdings-evm-rpc`): an open session's token binds it to an EVM address
  (`POST /holdings-evm-rpc/v1/bind`) and lists its tokens (`POST /holdings-evm-rpc/v1/tokens`). Both take the token
  in the body; the proxy admits them and the public site serves them. MetaMask then calls
  `POST /holdings-evm-rpc/v1/rpc/<token>`, which `bind` answers under `UMBRADB_PUBLIC_URL`. A wallet takes only a URL,
  so this route is on the public site only: `proxy_allowed_paths` matches whole paths. The token is in the path,
  which Caddy does not log by default.

Both `db` and `app` have a 60-second stop grace period, so the height in progress can finish.

## Before packaging

1. Check the image digest in `metadata.json`. It is pinned to the image published from umbradb's `b3c8deb4`
   (tag `umbradb-veritee/test-5`, publish run of 2026-12-14): the holdings modules, `holdings-passport`,
   `holdings-evm-rpc`, `/app/restore-snapshot.mjs` for `snapshot-restore`, and a configuration that loads every module
   the current snapshots name. A newer publish run's summary gives the digest to replace it with. The image is public
   on GHCR.
2. Check the hostnames in `run.d/Caddyfile.template` and the API's in `UMBRADB_PUBLIC_URL` in
   `run.d/docker-compose.yml`. They are set to the staging deployment of 2026-12-03:
   `attestation.preview.umbradb-tee.zkdojo.com` (the first site, the attestation endpoint) and
   `preview.umbradb-tee.zkdojo.com` (the API). Both must resolve to the deployment's public IP. For `azure_vault` TLS, the certificate must cover both. These files are measured:
   changing a hostname changes the root hash and needs a new deployment and registration.
3. Check that the deployment's Warden trusts the pinned `base_os_image` release.
4. Run the local test with the published image:

   ```sh
   UMBRADB_BUILD=0 UMBRADB_IMAGE=ghcr.io/midnightntwrk/umbradb-veritee@sha256:<digest> \
     scripts/umbradb-preview-local-test/run.sh up
   scripts/umbradb-preview-local-test/run.sh check
   scripts/umbradb-preview-local-test/run.sh down
   ```

   The test replaces only what needs the VM:
   - a scratch directory stands in for the persistent disk;
   - `egress-proxy.py` stands in for the egress proxy and allows only the node;
   - Python stands in for the guest-attestation image under the forwarder;
   - guest-attestation itself does not run.

## Packaging

`metadata.json` sets `persist_size` to 16G. On 2026-12-01, the umbradb team's preview database, caught up at height
355,791 with the same modules, was 1.45 GB. One instance uses about 1 GB of memory for UmbraDB, plus PostgreSQL's,
so `Standard_DC4ads_v5` leaves ample room.

```sh
veritee package-dapp-deployable-vm-image --app-dir projects/umbradb-preview \
  --tls-mode azure_vault --tls-keyvault-name <vault>
```

## Starting from a snapshot

A new deployment's database starts from the umbradb host's newest preview snapshot, not from height 0. The image's
`restore-snapshot.mjs` (documented in the umbradb repository's `deploy/veritee/README.md`) does the work:

1. `persist-init` creates `/mnt/persist/umbradb/snapshot`, owned by uid 10001.
2. `snapshot-restore` leaves a database that is not empty as it is. Otherwise it reads
   `https://snapshots.umbradb.zkdojo.com/snapshots.json` and downloads the file through the measured egress proxy;
   the index's links are signed and expire, so the file is not pinned. It decompresses the file as it arrives, checks
   the download's SHA-256 against the index's, and runs `umbradb restore`. The restore checks the chain's identity, the
   block at the snapshot's height and the ledger state root against the node.
3. It writes `done` in that directory, whatever the outcome. `app` waits for it. Every outcome but `restored` leaves
   the database empty, so `app` syncs from 0, as before. A reboot during the restore rolls the transaction back and
   leaves no `done` file. The next boot's `docker compose up` runs it again.

`app` does not `depends_on` the restore: `docker compose up -d` would then block the guest's run hook for the whole
restore. The two snapshot hosts are in `metadata.json`'s `outbound`; `snapshot-restore` sets `HTTPS_PROXY` and
`egress-proxy` itself, because the guest adds them only to `app`.

The image must load every module the snapshot's history names. Snapshot and image versions are coupled through that
history: when the umbradb host adds a module, publish an image that loads it before the next deployment.

The local test runs this against the real snapshot. `run.sh restore` shows the outcome, the log and the disk use.
On 2026-12-11, with an image built from those changes on `origin/main`, the local test gave these results:

- **Restore.** The preview snapshot at height 489,549 (360 MB, 2.6 GB decompressed) downloaded and decompressed in
  9 s and restored in 43 s. The database was 2.1 GB.
- **After the restore.** `app` resumed from 489,550 at about 600 heights a minute, with every module continuing the
  snapshot's revisions. `holdings-passport` continued from 457,230 and `holdings-evm-rpc` from 482,750, the umbradb
  host's heights; this was checked again with the configuration that runs them, on `sg/holdings-token-metadata`.
- **Reruns.** A rerun with `done` present did nothing. Without `done`, on a database that was not empty, it wrote
  `existing-database`.
- **Interruption.** A restore stopped mid-transaction left an empty database and no `done`; the next
  `docker compose up` restored it.

On 2026-12-14 the published `test-5` image (the pinned digest) was run the same way. The preview snapshot at
532,720 (390 MB) downloaded in 20 s and restored in 93 s; `done` said `restored`. The database was 3.1 GB. `app`
resumed from 532,721 with every module running and none stopped, the holdings modules from the host's heights, and
`run.sh check` passed. Every path in `proxy_allowed_paths` is in the API's OpenAPI document.

At that ratio, Preprod's 4.6 GB snapshot is about 33 GB decompressed. During its restore, that file and the restored
database share the disk. A Preprod project needs a `persist_size` of about 100G; this has not been measured.

## Readiness

`/admin/status` reports `state` (`syncing`, then `following`), `ready`, `cursor` and `head`. `/admin/health/ready`
answers 503 while UmbraDB is not ready. A responding API alone does not mean the indexer has caught up: check that
`cursor` keeps advancing toward `head`. A fresh sync starts at height 0.

## Persistent state and trust

The TEE attests the code, the module set and the settings. It does not attest the PostgreSQL data on the
unencrypted, unmeasured persistent disk. UmbraDB also trusts its upstream node for chain data. A new database's
first state is the umbradb host's snapshot. The host is not attested, and the snapshot is checked only for the chain
and the ledger state root, so the other tables up to the snapshot's height are the host's. Restoring also runs the
snapshot's SQL with the `umbradb` role's rights. Which snapshot was restored is in `snapshot/done` on the persistent
disk, which is not attested either. Do not describe the served data as protected against persistent-disk tampering,
a dishonest node or a dishonest snapshot host.

## Not covered yet

- **Recovery at run time.** A refusal or halt leaves UmbraDB up and not processing, and the VM has no operator
  shell. The right response depends on the cause: a `root-mismatch` needs a backup restore, not a restart loop.
- **Backups.** None are configured. `pg_dump` is in the image.
- **IPIR+SP modules (`mod-dust`, `mod-shielded`) and GPUs.** The image does not build the native add-on. GPU support
  would also need NVIDIA drivers in the base OS, the device in the container, and GPU attestation.
