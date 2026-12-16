# UmbraDB (Preprod)

The Veritee project for UmbraDB on Midnight preprod: `projects/umbradb-preprod`. It is `projects/umbradb-preview` with
the network, node, hostnames, database name and disk size changed and the `node-url` service added. It runs the same
pinned image and base OS.
[umbradb-preview.md](umbradb-preview.md) describes the services, what is measured, the snapshot restore, readiness and
the trust limits; all of it applies here. This page covers only what differs. When one project's Compose file or
Caddyfile changes, change the other's too.

## The node's URL

Preprod's node, `rpc.midnight-preprod.blockfrost.io`, needs an API key in its URL. The Compose file is measured, sent at
registration and in a public repository, so the URL is not in it. The operator sends it to the running deployment,
through the attested channel, after registration. This is interim: once Veritee lets a project extend `run.d/main`, the
URL can come from Key Vault.

- **`node-url`** (Compose file) takes the URL at `/ops/node-url`. Only the attested proxy reaches that path; the public
  site answers 404. The message is signed with the operator's Ed25519 key, whose public half is `OPERATOR_PUBLIC_KEY` in
  the Compose file, over a nonce used once.
- It keeps a URL only if it is `wss://` on the measured host and the node accepts a WebSocket with it. A wrong URL or
  key is refused with the reason, and nothing changes.
- `snapshot-restore` and `app` wait for the URL, so nothing is restored or synced before it is sent.
- The URL is in `/mnt/persist/umbradb/node/url`, so a reboot does not need it again. That disk is not encrypted yet, so
  the operators can read the key; that is accepted.

The host is measured (`outbound` in `metadata.json`, `NODE_HOST`, the forwarder's `DESTINATION` and its network alias).
A new key needs only a new message; another provider needs a new package, deployment and registration.

### Sending it

```sh
# Once: the operator's key. Put the printed public half in OPERATOR_PUBLIC_KEY before packaging.
cli/env/bin/python scripts/umbradb-preprod-node-url.py keygen

# The whole URL, wss://rpc.midnight-preprod.blockfrost.io/?project_id=..., in ~/.config/veritee/umbradb-preprod-node-url
# (mode 0600).
cli/env/bin/python scripts/umbradb-preprod-node-url.py send \
  --server https://attestation.preprod.umbradb-tee.zkdojo.com/tee_attestation \
  --warden https://staging.warden.wastedp.io \
  --dapp-id <registered entry> --expected-application-id <application id>
```

`send` stops before sending anything unless the Warden verifies the deployment against that registration. So the order
is: `create-vm`, DNS, register, send the URL, wait for the restore.

Send the URL again, the same or a new one, to replace the key or to restart UmbraDB. UmbraDB stops for good when the
node refuses its key, and this is the way to start it again without a VM shell.

## Measured on 2026-12-15

The local test, with the pinned image, the snapshot at height 3,847,562 and a development machine's CPU and network:

- **Restore:** 160 s to download and decompress (4.6 GB to 36.6 GB), 747 s to restore.
- **Disk:** 56 GiB at the peak, while the decompressed snapshot and the database share the disk; 23 GiB at the tip.
  `persist_size` is 100G.
- **Catch-up:** 10,372 blocks in about 18 minutes, on runtime 2.1.300 at the tip.
- **Node calls** (Blockfrost, 2026-12-16): at the tip, two calls a block (`chain_getBlock`, `state_getStorage`) in one
  WebSocket message: about 29,000 calls in 14,400 messages a day at one block every 6 s, plus the new-head notifications
  the node sends. Catching up 8,799 blocks took 13 minutes and 26,421 calls in about 2,350 messages.
- **Memory:** about 1 GB for UmbraDB and 0.7 GB for PostgreSQL.

`holdings-passport` and `holdings-evm-rpc` are not in this snapshot, so they start at the height after it and have no
earlier activity. `holdings-oz-cft` starts at 3,762,640.

## Local test

`scripts/umbradb-preprod-local-test/run.sh` has the preview test's commands. It uses its own Compose project and ports
(18444 and 18081), so both can run at once. The scratch directory is in `/var/tmp` (`TMPDIR` overrides it) and needs
room for the decompressed snapshot and the database.

```sh
UMBRADB_BUILD=0 UMBRADB_IMAGE=ghcr.io/midnightntwrk/umbradb-veritee@sha256:<digest> \
  scripts/umbradb-preprod-local-test/run.sh up
scripts/umbradb-preprod-local-test/run.sh node      # send the node's URL (from the file above), without attestation
scripts/umbradb-preprod-local-test/run.sh restore   # wait for "outcome":"restored"
scripts/umbradb-preprod-local-test/run.sh check
scripts/umbradb-preprod-local-test/run.sh down
```
