import subprocess
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def partition_uuid(device: str) -> uuid.UUID:
    value = subprocess.check_output(
        ["blkid", "-s", "PARTUUID", "-o", "value", device], text=True
    )
    try:
        return uuid.UUID(value.strip())
    except ValueError as error:
        raise ValueError(f"Invalid PARTUUID for {device}") from error


class AppDisk:
    data_partition = "/dev/disk/by-partlabel/app"
    hash_partition = "/dev/disk/by-partlabel/app-verity"
    mapper = "app"
    mount_point = Path("/mnt/app")

    def root_hash(self) -> bytes:
        return partition_uuid(self.data_partition).bytes + partition_uuid(self.hash_partition).bytes

    @contextmanager
    def mounted(self, root_hash: bytes) -> Iterator[Path]:
        existing = subprocess.run(
            ["dmsetup", "info", self.mapper],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if existing.returncode == 0:
            print("dm-verity mapping already exists, skipping setup")
        else:
            subprocess.check_call(
                ["veritysetup", "open", self.data_partition, self.mapper, self.hash_partition, root_hash.hex()]
            )

        try:
            subprocess.check_call(["dmsetup", "mknodes", self.mapper])
            if not self.mount_point.is_mount():
                self.mount_point.mkdir(parents=True, exist_ok=True)
                subprocess.check_call(
                    ["mount", "-t", "squashfs", "--read-only", f"/dev/mapper/{self.mapper}", str(self.mount_point)]
                )
            try:
                yield self.mount_point
            finally:
                subprocess.check_call(["umount", str(self.mount_point)])
        finally:
            subprocess.check_call(["veritysetup", "close", self.mapper])
