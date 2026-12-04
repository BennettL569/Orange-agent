"""External / removable drive detection for the storage warnings (plan §7)."""

from __future__ import annotations

from orange_core import workspace as workspace_mod
from orange_core.workspace import STORAGE_WARNING_CODES, detect_storage_warnings


def test_external_drive_from_the_probe():
    mounts = [("/", "apfs", "/dev/disk3s1"), ("/Volumes/CF700", "apfs", "/dev/disk5s1")]
    seen = []

    def probe(mount_point, fstype, device):
        seen.append((mount_point, fstype, device))
        return mount_point == "/Volumes/CF700"

    assert detect_storage_warnings("/Volumes/CF700/Work/x", mounts=mounts, is_external=probe) == [
        "storage.external_drive"
    ]
    assert seen == [("/Volumes/CF700", "apfs", "/dev/disk5s1")]
    assert detect_storage_warnings("/Users/me/x", mounts=mounts, is_external=probe) == []
    assert "storage.external_drive" in STORAGE_WARNING_CODES


def test_external_drive_guessed_from_the_mount():
    mounts = [
        ("/", "apfs"),
        ("/Volumes/STICK", "msdos"),
        ("/media/me/usb", "ext4"),
        ("/Volumes/data", "apfs"),
    ]
    assert detect_storage_warnings("/Volumes/STICK/research", mounts=mounts) == ["storage.external_drive"]
    assert detect_storage_warnings("/media/me/usb/research", mounts=mounts) == ["storage.external_drive"]
    assert detect_storage_warnings("/Volumes/data/research", mounts=mounts) == []


def test_network_drive_is_not_probed_and_sync_markers_combine():
    def probe(*_args):
        raise AssertionError("network shares are not probed")

    mounts = [("/", "apfs"), ("/Volumes/lab", "smbfs")]
    assert detect_storage_warnings("/Volumes/lab/x", mounts=mounts, is_external=probe) == [
        "storage.network_fs"
    ]
    assert detect_storage_warnings(
        "/Volumes/T7/Dropbox/x", mounts=[("/", "apfs"), ("/Volumes/T7", "exfat")]
    ) == ["storage.dropbox", "storage.external_drive"]


def test_a_failing_probe_never_breaks_opening():
    def probe(*_args):
        raise OSError("diskutil vanished")

    assert detect_storage_warnings("/Volumes/x/y", mounts=[("/Volumes/x", "apfs")], is_external=probe) == []


def test_darwin_probe_reads_diskutil(monkeypatch):
    monkeypatch.setattr(workspace_mod.sys, "platform", "darwin")
    infos = {
        "/Volumes/ext": {"Internal": False, "RemovableMediaOrExternalDevice": True},
        "/Volumes/int": {"Internal": True, "RemovableMediaOrExternalDevice": False},
        "/Volumes/card": {"Internal": True, "RemovableMedia": True},
    }
    monkeypatch.setattr(workspace_mod, "_darwin_disk_info", lambda mnt: infos.get(mnt))
    assert workspace_mod._probe_external("/Volumes/ext", "apfs", None)
    assert not workspace_mod._probe_external("/Volumes/int", "apfs", None)
    assert workspace_mod._probe_external("/Volumes/card", "apfs", None)
    assert not workspace_mod._probe_external("/", "apfs", None)
    # diskutil unavailable: fall back to the mount-based guess
    assert workspace_mod._probe_external("/Volumes/unknown", "exfat", None)
    assert not workspace_mod._probe_external("/Volumes/unknown", "apfs", None)
