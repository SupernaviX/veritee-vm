#!/usr/bin/env python3
"""Sends the Midnight node's URL, which holds an API key, to a running umbradb-preprod deployment.

The deployment's node-url service takes it (projects/umbradb-preprod/run.d/docker-compose.yml; docs/umbradb-preprod.md,
"The node's URL"). Run it with the CLI's Python, from the checkout:

  cli/env/bin/python scripts/umbradb-preprod-node-url.py keygen     make the operator's signing key, print its public half
  cli/env/bin/python scripts/umbradb-preprod-node-url.py send ...   check the deployment with the Warden, send the URL

The URL is read from a file and never printed or passed as an argument.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

CONFIG = Path.home() / ".config/veritee"
PATH = "/ops/node-url"


def public_hex(key):
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


def keygen(args):
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    # O_EXCL: never replace a key that a running deployment expects.
    with os.fdopen(os.open(args.key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(pem)
    print(f"wrote {args.key}\nOPERATOR_PUBLIC_KEY: {public_hex(key)}")


def attested(args):
    """A request function over the attested channel, once the Warden has confirmed the deployment."""
    from veritee.attested_channel import AttestedChannelClient, HttpTransport, make_warden_verifier

    verifier = make_warden_verifier(
        args.warden.rstrip("/") + "/dapps/verify_attestation", args.dapp_id,
        expected_application_id=args.expected_application_id)
    client = AttestedChannelClient(HttpTransport(args.server), verifier=verifier)
    session = client.create_session()

    def request(method, body=b""):
        response = client.request(session, method, PATH, body, headers={"content-type": "application/json"})
        return response.status, response.body
    return request


def local(args):
    """The same requests without attestation, for the local test only."""
    import requests

    def request(method, body=b""):
        response = requests.request(method, args.local.rstrip("/") + PATH, data=body, timeout=60)
        return response.status_code, response.content
    return request


def send(args):
    if args.local:
        if not args.local.startswith("http://127.0.0.1:"):
            sys.exit("--local is for the local test: http://127.0.0.1:<port>")
        request = local(args)
    else:
        missing = [name for name in ("server", "warden", "dapp_id", "expected_application_id") if not getattr(args, name)]
        if missing:
            sys.exit("missing: " + ", ".join("--" + name.replace("_", "-") for name in missing))
    key = serialization.load_pem_private_key(args.key.read_bytes(), None)
    url = args.url_file.read_text().strip()
    if not args.local:
        request = attested(args)
    status, body = request("GET")
    if status != 200:
        sys.exit(f"the deployment answered HTTP {status} to the first request")
    payload = json.dumps({"version": 1, "nonce": json.loads(body)["nonce"], "url": url}, sort_keys=True)
    signature = base64.b64encode(key.sign(payload.encode())).decode()
    status, body = request("POST", json.dumps({"payload": payload, "signature": signature}).encode())
    if status != 202:
        sys.exit(f"refused (HTTP {status}): {body.decode(errors='replace')[:300]}")
    print("accepted: the node took the URL, and UmbraDB starts (or restarts) with it")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--key", type=Path, default=CONFIG / "umbradb-preprod-operator.pem")
    commands = parser.add_subparsers(required=True)
    commands.add_parser("keygen").set_defaults(run=keygen)
    sender = commands.add_parser("send")
    sender.set_defaults(run=send)
    sender.add_argument("--url-file", type=Path, default=CONFIG / "umbradb-preprod-node-url")
    sender.add_argument("--server", help="https://<attestation host>/tee_attestation")
    sender.add_argument("--warden", default=os.environ.get("VERITEE_WARDEN_URL"), help="default: $VERITEE_WARDEN_URL")
    sender.add_argument("--dapp-id", help="the registration's entry")
    sender.add_argument("--expected-application-id")
    sender.add_argument("--local", help="the local test's proxy hop, without attestation")
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
