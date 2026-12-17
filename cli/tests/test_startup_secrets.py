import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock
from urllib.error import HTTPError

from veritee import startup_secrets as secrets


CONFIG = {
    "provider": "azure_key_vault",
    "vault_name": "app-vault",
    "secret_names": ["node-token", "backup-key"],
}


class StartupSecretsTests(unittest.TestCase):
    def test_names_are_validated_and_sorted(self):
        config = secrets.parse_config({secrets.FIELD: CONFIG})
        self.assertEqual(config["secret_names"], ["backup-key", "node-token"])
        self.assertIsNone(secrets.parse_config({}))
        for invalid in (
            {**CONFIG, "provider": "veritee_vault"},
            {**CONFIG, "value": "forbidden"},
            {**CONFIG, "secret_names": ["../tls"]},
            {**CONFIG, "secret_names": ["node-token", "NODE-TOKEN"]},
        ):
            with self.subTest(config=invalid), self.assertRaises(ValueError):
                secrets.parse_config({secrets.FIELD: invalid})
        with self.assertRaisesRegex(ValueError, "separate app secret store"):
            secrets.parse_config({secrets.FIELD: CONFIG, "tls_keyvault_name": "app-vault"})

    def test_deployment_must_approve_the_exact_references(self):
        secrets.require_deployment_approval(CONFIG, ["app-vault/backup-key", "app-vault/node-token"])
        for names in (None, ["app-vault/node-token"], ["tls-vault/backup-key", "app-vault/node-token"]):
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, "must approve exactly"):
                secrets.require_deployment_approval(CONFIG, names)
        with self.assertRaisesRegex(ValueError, "must approve exactly"):
            secrets.require_deployment_approval(None, ["app-vault/node-token"])

    def test_unapproved_guest_requests_no_token_or_secret(self):
        with mock.patch.object(secrets, "read_json", return_value={"tagsList": []}) as read:
            with self.assertRaisesRegex(RuntimeError, "approval.*does not match"):
                secrets.fetch_for_boot(CONFIG)
        read.assert_called_once()
        self.assertTrue(read.call_args.kwargs["direct"])

    def test_fetch_uses_approved_secret_names_and_the_current_version(self):
        config = secrets.parse_config({secrets.FIELD: CONFIG})
        approval = {"name": secrets.APPROVAL_TAG, "value": secrets.approval_digest(config)}
        with mock.patch.object(secrets, "read_json", side_effect=[
            {"tagsList": [approval]}, {"access_token": "fixture-token"},
            {"value": "backup value"}, {"value": "current token\n"},
        ]) as read:
            self.assertEqual(secrets.fetch_for_boot(config), {
                "backup-key": "backup value", "node-token": "current token\n",
            })
        calls = read.call_args_list
        self.assertTrue(calls[1].kwargs["direct"])
        self.assertEqual(calls[1].args[1], {"Metadata": "true"})
        self.assertEqual(
            [call.args[0] for call in calls[2:]],
            [
                "https://app-vault.vault.azure.net/secrets/backup-key?api-version=2025-07-01",
                "https://app-vault.vault.azure.net/secrets/node-token?api-version=2025-07-01",
            ],
        )
        self.assertEqual(calls[3].args[1], {"Authorization": "Bearer fixture-token"})

    def test_failed_or_unpublished_values_leave_no_runtime_files(self):
        with tempfile.TemporaryDirectory(dir="/dev/shm") as scratch:
            directory = Path(scratch) / "secrets"
            with mock.patch.object(secrets, "fetch_for_boot", side_effect=RuntimeError("denied")):
                with self.assertRaisesRegex(RuntimeError, "denied"):
                    secrets.install_for_boot(CONFIG, directory)
            self.assertFalse(directory.exists())

    def test_refuses_to_fetch_values_for_a_disk_backed_directory(self):
        with tempfile.TemporaryDirectory() as scratch:
            directory = Path(scratch) / "secrets"
            with mock.patch.object(secrets.subprocess, "check_output", return_value="ext2/ext3\n"), \
                    mock.patch.object(secrets, "fetch_for_boot") as fetch:
                with self.assertRaisesRegex(RuntimeError, "require a tmpfs"):
                    secrets.install_for_boot(CONFIG, directory)
            fetch.assert_not_called()
            self.assertFalse(directory.exists())

    def test_values_are_private_read_only_and_refetched_after_a_reboot(self):
        for value in ("initial", "rotated"):
            with self.subTest(value=value), tempfile.TemporaryDirectory(dir="/dev/shm") as scratch:
                directory = Path(scratch) / "secrets"
                with mock.patch.object(secrets, "fetch_for_boot", return_value={
                    "node-token": value,
                    "backup-key": "file\n",
                }):
                    secrets.install_for_boot(CONFIG, directory)
                self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE((directory / "node-token").stat().st_mode), 0o444)
                self.assertEqual((directory / "node-token").read_text(), value)
                self.assertEqual((directory / "backup-key").read_bytes(), b"file\n")
                override = json.loads(secrets.write_compose_override(CONFIG, directory).read_bytes())
                self.assertEqual(set(override["services"]), {"app"})
                mount = override["services"]["app"]["volumes"][0]
                self.assertEqual(mount["source"], str(directory / "node-token"))
                self.assertEqual(mount["target"], "/run/secrets/node-token")
                self.assertTrue(mount["read_only"])
                self.assertNotIn(value, json.dumps(override))

    def test_retry_handles_role_propagation_and_fails_closed_for_missing_secret(self):
        forbidden = HTTPError("https://example.invalid", 403, "", None, None)
        missing = HTTPError("https://example.invalid", 404, "", None, None)
        with mock.patch.object(secrets, "verify_approval"), mock.patch.object(secrets.time, "sleep") as sleep:
            with mock.patch.object(secrets, "read_vault_secrets", side_effect=[forbidden, {"node-token": "ready"}]):
                self.assertEqual(secrets.fetch_for_boot(CONFIG), {"node-token": "ready"})
            sleep.assert_called_once()
            with mock.patch.object(secrets, "read_vault_secrets", side_effect=missing):
                with self.assertRaisesRegex(RuntimeError, "HTTP 404"):
                    secrets.fetch_for_boot(CONFIG)
