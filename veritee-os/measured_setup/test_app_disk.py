import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

from app_disk import AppDisk


class AppDiskTests(unittest.TestCase):
    def setUp(self):
        self.disk = AppDisk()
        self.disk.mount_point = Path(self.enterContext(tempfile.TemporaryDirectory())) / "app"
        self.root = bytes(range(32))
        self.mapper_status = self.enterContext(mock.patch("app_disk.subprocess.run", return_value=mock.Mock(returncode=1)))
        self.commands = self.enterContext(mock.patch("app_disk.subprocess.check_call"))
        self.is_mount = self.enterContext(mock.patch.object(Path, "is_mount", return_value=False))
        self.open_verity = ["veritysetup", "open", self.disk.data_partition, "app", self.disk.hash_partition, self.root.hex()]
        self.mknodes = ["dmsetup", "mknodes", "app"]
        self.mount = ["mount", "-t", "squashfs", "--read-only", "/dev/mapper/app", str(self.disk.mount_point)]
        self.umount = ["umount", str(self.disk.mount_point)]
        self.close_verity = ["veritysetup", "close", "app"]

    def test_root_hash_uses_the_data_then_hash_partition_uuid(self):
        part_uuids = [uuid.UUID(bytes=self.root[:16]), uuid.UUID(bytes=self.root[16:])]
        outputs = [str(part) + "\n" for part in part_uuids]
        with mock.patch("app_disk.subprocess.check_output", side_effect=outputs) as blkid:
            self.assertEqual(self.disk.root_hash(), self.root)
        self.assertEqual(blkid.call_args_list, [
            mock.call(["blkid", "-s", "PARTUUID", "-o", "value", partition], text=True)
            for partition in (self.disk.data_partition, self.disk.hash_partition)
        ])

    def test_cleans_up_in_reverse_order_when_staging_fails(self):
        with self.assertRaisesRegex(RuntimeError, "staging failed"):
            with self.disk.mounted(self.root) as mounted:
                self.assertEqual(mounted, self.disk.mount_point)
                raise RuntimeError("staging failed")
        self.assertEqual(self.commands.call_args_list, [
            mock.call(command) for command in
            (self.open_verity, self.mknodes, self.mount, self.umount, self.close_verity)
        ])

    def test_closes_verity_when_mount_fails(self):
        self.commands.side_effect = [None, None, subprocess.CalledProcessError(1, self.mount), None]
        with self.assertRaises(subprocess.CalledProcessError):
            with self.disk.mounted(self.root):
                self.fail("mount failed before entering the context")
        self.assertEqual(self.commands.call_args_list, [
            mock.call(command) for command in (self.open_verity, self.mknodes, self.mount, self.close_verity)
        ])

    def test_retry_reuses_and_releases_the_existing_mount(self):
        self.mapper_status.return_value.returncode = 0
        self.is_mount.return_value = True
        with self.disk.mounted(self.root) as mounted:
            self.assertEqual(mounted, self.disk.mount_point)
        self.assertEqual(self.commands.call_args_list, [
            mock.call(command) for command in (self.mknodes, self.umount, self.close_verity)
        ])
