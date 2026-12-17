#!/usr/bin/python3 -I
"""Prepare declared app secrets on the guest before the shared launcher runs."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


FIELD = "startup_secrets"
AZURE_KEY_VAULT = "azure_key_vault"
APPROVAL_TAG = "temenos_startup_secrets_sha256"
VAULT_TAG = "temenos_startup_secrets_vault_id"
SECRETS_USER_ROLE_ID = "4633458b-17de-408a-b874-0445c86b69e6"
CONFIG_FILE = ".veritee-startup-secrets.json"
SHARED_LAUNCHER = ".veritee-main"
RUNTIME_DIR = Path("/run/veritee/startup-secrets")
IMDS = "http://169.254.169.254/metadata"
IMDS_HEADERS = {"Metadata": "true"}


def parse_config(metadata):
    """Validate the measured declaration. Values and credentials are runtime inputs."""
    if FIELD not in metadata:
        return None

    config = metadata[FIELD]
    if not isinstance(config, dict) or set(config) != {"provider", "vault_name", "secret_names"}:
        raise ValueError(f"{FIELD} must contain provider, vault_name and secret_names")
    if config["provider"] != AZURE_KEY_VAULT:
        raise ValueError(f"{FIELD}.provider must be {AZURE_KEY_VAULT}")

    vault_name = config["vault_name"]
    if (
        not isinstance(vault_name, str)
        or not re.fullmatch(r"[a-z][a-z0-9-]{1,22}[a-z0-9]", vault_name)
        or "--" in vault_name
    ):
        raise ValueError(f"{FIELD}.vault_name must be a valid Azure Key Vault name")
    if vault_name == metadata.get("tls_keyvault_name"):
        raise ValueError(f"{FIELD} requires a separate app secret store from the TLS Key Vault")

    names = config["secret_names"]
    if not isinstance(names, list) or not names or any(
        not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,127}", name)
        for name in names
    ):
        raise ValueError(f"{FIELD}.secret_names must be a nonempty list of Azure secret names")
    if len({name.lower() for name in names}) != len(names):
        raise ValueError(f"{FIELD}.secret_names must be unique")

    return {**config, "secret_names": sorted(names)}


def config_bytes(config):
    return json.dumps(config, sort_keys=True, separators=(",", ":")).encode("ascii")


def approval_digest(config):
    return hashlib.sha256(config_bytes(config)).hexdigest()


def require_deployment_approval(config, approved):
    expected = (
        {f"{config['vault_name']}/{name}" for name in config["secret_names"]}
        if config is not None
        else set()
    )
    if expected != set(approved or ()):
        raise ValueError(
            "--startup-secret must approve exactly the vault/name pairs in packaged startup_secrets"
        )


def stage_launcher(directory, launcher, config):
    main = directory / "main"
    if directory.is_symlink() or main.is_symlink():
        raise ValueError("startup_secrets requires the shared run.d/main launcher")
    shared = launcher.read_bytes()
    if main.exists() and (not main.is_file() or main.read_bytes() != shared):
        raise ValueError("startup_secrets requires the shared run.d/main launcher")
    for name in (CONFIG_FILE, SHARED_LAUNCHER):
        path = directory / name
        if path.exists() or path.is_symlink():
            raise ValueError(f"run.d/{name} is reserved for startup secrets")

    (directory / SHARED_LAUNCHER).write_bytes(shared)
    (directory / CONFIG_FILE).write_bytes(config_bytes(config))
    main.write_bytes(Path(__file__).read_bytes())


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_json(url, headers, *, timeout, direct=False):
    handlers = [NoRedirects()]
    if direct:
        handlers.append(ProxyHandler({}))
    with build_opener(*handlers).open(Request(url, headers=headers), timeout=timeout) as response:
        try:
            data = json.load(response)
        except (UnicodeError, ValueError) as error:
            raise RuntimeError("Azure returned an invalid secret or identity response") from error
    if not isinstance(data, dict):
        raise RuntimeError("Azure returned an invalid secret or identity response")
    return data


def verify_approval(config, *, timeout):
    metadata = read_json(
        f"{IMDS}/instance/compute?api-version=2021-02-01",
        IMDS_HEADERS,
        timeout=timeout,
        direct=True,
    )
    digest = approval_digest(config)
    tags = metadata.get("tagsList")
    if not isinstance(tags, list) or not any(
        isinstance(tag, dict) and tag.get("name") == APPROVAL_TAG and tag.get("value") == digest
        for tag in tags
    ):
        raise RuntimeError("The deployment approval for startup secrets does not match the app disk")


def read_vault_secrets(config, *, timeout):
    token = read_json(
        f"{IMDS}/identity/oauth2/token?api-version=2018-02-01&resource=https%3A%2F%2Fvault.azure.net",
        IMDS_HEADERS,
        timeout=timeout,
        direct=True,
    ).get("access_token")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token):
        raise RuntimeError("Azure managed identity did not return a usable token")

    headers = {"Authorization": f"Bearer {token}"}
    vault = config["vault_name"]
    values = {}
    for name in config["secret_names"]:
        value = read_json(
            f"https://{vault}.vault.azure.net/secrets/{name}?api-version=2025-07-01",
            headers,
            timeout=timeout,
        ).get("value")
        if not isinstance(value, str):
            raise RuntimeError("Key Vault did not return a text secret value")
        values[name] = value
    return values


def fetch_for_boot(config, *, retry_seconds=120):
    deadline = time.monotonic() + retry_seconds
    while True:
        try:
            verify_approval(config, timeout=10)
            return read_vault_secrets(config, timeout=10)
        except HTTPError as error:
            identity_pending = error.code == 400 and error.url.startswith(f"{IMDS}/identity/")
            if not identity_pending and error.code not in (401, 403, 429) and not 500 <= error.code < 600:
                raise RuntimeError(f"Azure rejected the startup secret request (HTTP {error.code})") from None
        except (URLError, TimeoutError):
            pass

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError("Timed out fetching startup secrets. Check the VM's vault grants.")
        time.sleep(min(5, remaining))


def install_for_boot(config, directory=RUNTIME_DIR):
    directory.parent.mkdir(parents=True, exist_ok=True)
    storage = directory if directory.exists() else directory.parent
    filesystem = subprocess.check_output(
        ["/usr/bin/stat", "-f", "-c", "%T", "--", str(storage)],
        text=True,
    ).strip()
    if filesystem != "tmpfs":
        raise RuntimeError("Startup secret files require a tmpfs runtime directory")
    if directory.is_dir():
        # A previous attempt in this boot published the complete set atomically.
        verify_approval(config, timeout=10)
        return

    values = fetch_for_boot(config)
    with TemporaryDirectory(prefix=".startup-secrets-", dir=directory.parent) as scratch:
        for name, value in values.items():
            path = Path(scratch) / name
            path.write_bytes(value.encode("utf-8"))
            # The guest directory is private. Compose mounts the file into the
            # selected service, including apps that run as a non-root UID.
            path.chmod(0o444)
        Path(scratch).rename(directory)


def write_compose_override(config, directory=RUNTIME_DIR):
    mounts = [
        {
            "type": "bind",
            "source": str(directory / name),
            "target": f"/run/secrets/{name}",
            "read_only": True,
            "bind": {"create_host_path": False},
        }
        for name in config["secret_names"]
    ]
    override = directory.parent / "startup-secrets.compose.json"
    override.write_text(
        json.dumps({"services": {"app": {"volumes": mounts}}}),
        encoding="utf-8",
    )
    return override


def main():
    launcher_dir = Path(__file__).resolve().parent
    try:
        config = parse_config({FIELD: json.loads((launcher_dir / CONFIG_FILE).read_bytes())})
        install_for_boot(config)
        override = write_compose_override(config)
    except RuntimeError as error:
        sys.exit(f"Startup secret setup failed: {error}")
    except (OSError, ValueError, subprocess.CalledProcessError):
        sys.exit("Startup secret setup failed. Check the deployment approval and Key Vault configuration.")

    compose_files = os.environ.get("COMPOSE_FILE", "docker-compose.yml")
    os.environ["COMPOSE_FILE"] = f"{compose_files}:{override}"
    launcher = str(launcher_dir / SHARED_LAUNCHER)
    os.execv("/bin/bash", ["/bin/bash", launcher, *sys.argv[1:]])


if __name__ == "__main__":
    main()
