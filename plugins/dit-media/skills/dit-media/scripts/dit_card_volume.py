"""Verify an SD mount and open card paths without following filesystem links."""
from contextlib import contextmanager
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import sys

from dit_fs import directory_identity, relative_parts, require, stat_identity


USB_SD_READERS = {(0x21C4, 0xB067): 'Lexar RW310'}


def mac_plist(command):
    try:
        return plistlib.loads(subprocess.run(command, check=True, capture_output=True, timeout=15).stdout)
    except (subprocess.SubprocessError, plistlib.InvalidFileException) as exc:
        raise ValueError(f'Cannot verify the mounted SD card with {Path(command[0]).name}') from exc


def usb_reader_disk(nodes, disk):
    pending = [(node, None) for node in nodes]
    owners = set()
    while pending:
        node, reader = pending.pop()
        if 'idVendor' in node and 'idProduct' in node:
            reader = USB_SD_READERS.get((node['idVendor'], node['idProduct']))
        if node.get('BSD Name') == disk:
            owners.add(reader)
        pending.extend((child, reader) for child in node.get('IORegistryEntryChildren', []))
    require(len(owners) == 1 and None not in owners, 'The mounted USB disk is not bound to a supported SD card reader')
    return owners.pop()


def mac_sd(root):
    def info_for(value):
        return mac_plist(['/usr/sbin/diskutil', 'info', '-plist', str(value)])

    info = info_for(root)
    protocol = info.get('BusProtocol', info.get('Protocol'))
    node = info.get('DeviceNode', '')
    require(info.get('MountPoint') == str(root) and info.get('RemovableMedia') is True and
            not (info.get('VolumeReadOnly') or info.get('MediaReadOnly') or info.get('ReadOnlyVolume') or
                 info.get('ReadOnlyMedia')) and info.get('VolumeUUID') and
            re.fullmatch(r'/dev/disk\d+(?:s\d+)?', node),
            'A mounted, writable physical SD card with a volume UUID is required')
    if protocol == 'USB':
        disk = info.get('ParentWholeDisk', info.get('PartOfWhole', ''))
        require(info.get('WholeDisk') is False and info.get('Internal') is False and
                info.get('Ejectable') is True and info.get('FilesystemType', '').lower() in ('exfat', 'msdos') and
                re.fullmatch(r'disk\d+', disk) and re.fullmatch(f'/dev/{disk}s\\d+', node),
                'USB card clear requires an ejectable FAT/exFAT partition on a known physical SD reader')
        parent = info_for(disk)
        require(parent.get('DeviceIdentifier') == disk and parent.get('WholeDisk') is True and
                parent.get('VirtualOrPhysical') == 'Physical' and parent.get('BusProtocol') == 'USB' and
                parent.get('Internal') is False and parent.get('RemovableMedia') is True and
                parent.get('Ejectable') is True, 'Cannot verify the removable physical USB parent of this card')
        tree = mac_plist(['/usr/sbin/ioreg', '-a', '-r', '-c', 'IOUSBHostDevice', '-l', '-w0'])
        reader = usb_reader_disk(tree, disk)
        require(directory_identity(root / 'DCIM')['device'] == directory_identity(root)['device'],
                'USB SD card clear requires a camera DCIM directory on the same card volume')
    else:
        require(protocol == 'Secure Digital' and
                ('VirtualOrPhysical' not in info or info['VirtualOrPhysical'] == 'Physical'),
                'A mounted physical SD card or a supported USB card reader is required')
        if 'VirtualOrPhysical' not in info:
            # Native SD partitions can report physical status only on their whole disk.
            disk = info.get('ParentWholeDisk', '')
            require(info.get('WholeDisk') is False and re.fullmatch(r'disk\d+', disk) and
                    re.fullmatch(rf'/dev/{disk}s\d+', node), 'Cannot identify the whole disk of this SD partition')
            parent = info_for(disk)
            require(parent.get('DeviceIdentifier') == disk and parent.get('WholeDisk') is True and
                    parent.get('VirtualOrPhysical') == 'Physical' and parent.get('RemovableMedia') is True and
                    parent.get('BusProtocol', parent.get('Protocol')) == 'Secure Digital',
                    'Cannot verify the removable physical parent of this SD partition')
        reader = 'native SD'
    return {'device_node': node, 'volume_uuid': info['VolumeUUID'], 'reader': reader}


def linux_sd(root, device):
    def unescape(value):
        return re.sub(r'\\([0-7]{3})', lambda match: chr(int(match[1], 8)), value)

    records = []
    for line in Path('/proc/self/mountinfo').read_text(encoding='utf-8').splitlines():
        before, after = line.split(' - ', 1)
        fields, filesystem = before.split(), after.split()
        point = Path(unescape(fields[4]))
        if point.is_relative_to(root):
            records.append((point, fields, filesystem))
    require(len(records) == 1 and records[0][0] == root, 'The SD card must be a mount root with no nested mounts')
    _, fields, filesystem = records[0]
    device_number = f'{os.major(device)}:{os.minor(device)}'
    node = Path(filesystem[1])
    require(fields[2] == device_number and fields[3] == '/' and 'rw' in fields[5].split(',') and
            re.fullmatch(r'/dev/mmcblk\d+(?:p\d+)?', str(node)), 'A writable native SD block mount is required')
    info = node.stat()
    require(stat.S_ISBLK(info.st_mode) and info.st_rdev == device, 'The mounted block device changed')
    block = (Path('/sys/dev/block') / device_number).resolve(strict=True)
    require(block.name == node.name, 'The mounted SD partition does not match sysfs')
    disk = block.parent if (block / 'partition').exists() else block
    card = disk / 'device'
    require((card / 'type').read_text().strip() == 'SD', 'The block device is not an SD card')
    cid = (card / 'cid').read_text().strip()
    require(re.fullmatch(r'[0-9a-fA-F]{32}', cid), 'Cannot verify the SD card identification register')
    return {'device_node': str(node), 'mount_id': fields[0], 'sd_cid': cid}


def card_volume(root):
    require(sys.platform == 'darwin' or sys.platform.startswith('linux'),
            'Safe card removal requires a verifiable SD mount on macOS or Linux')
    require(os.stat in os.supports_dir_fd and os.unlink in os.supports_dir_fd and
            os.open in os.supports_dir_fd and hasattr(os, 'O_NOFOLLOW'),
            'This Python runtime cannot safely address card entries by directory handle')
    require(root.is_absolute() and root.resolve(strict=True) == root and root != Path(root.anchor) and
            os.path.ismount(root) and os.access(root, os.W_OK), 'Specify the writable canonical mount root of the original SD card')
    identity = directory_identity(root)
    require(not os.path.lexists(root / '.dit-stage.json'), 'A DIT staging root is not an original card')
    device = mac_sd(root) if sys.platform == 'darwin' else linux_sd(root, identity['device'])
    require(directory_identity(root) == identity, 'The card mount changed during identification')
    return {'root_identity': identity, **device}


def same_inode(info, expected):
    return (info.st_dev, info.st_ino) == (expected['device'], expected['inode'])


@contextmanager
def card_directory(root, identity):
    descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        require(same_inode(os.fstat(descriptor), identity) and directory_identity(root) == identity,
                'Card mount changed before opening')
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def card_parent(root_fd, relative, device):
    *parents, name = relative_parts(relative)
    descriptor = os.dup(root_fd)
    try:
        for part in parents:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
            require(os.fstat(descriptor).st_dev == device, 'Card path crossed a mounted volume')
        yield descriptor, name
    finally:
        os.close(descriptor)


def card_file(parent_fd, name, device):
    info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    require(stat.S_ISREG(info.st_mode) and info.st_dev == device and info.st_ino != 0 and info.st_nlink == 1,
            'Card file is an alias, link, or outside the mounted volume')
    return stat_identity(info)


def sqlite_guard(parent_fd, names, device, database_name):
    """Confirm rollback-journal DB identity and committed-change token without rereading all pages."""
    found = {}
    for name in names:
        try:
            identity = card_file(parent_fd, name, device)
        except FileNotFoundError:
            continue
        token = ''
        if identity['size']:
            require(name.casefold() == database_name, f'PhotoPicker transaction is active: {name}')
            with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd), 'rb') as stream:
                header = stream.read(100)
                require(len(header) == 100 and header[:16] == b'SQLite format 3\x00' and header[18:20] == b'\x01\x01' and
                        stat_identity(os.fstat(stream.fileno())) == identity and card_file(parent_fd, name, device) == identity,
                        f'Cannot establish stable rollback-journal PhotoPicker evidence: {name}')
                token = header.hex()
        found[name] = {'identity': identity, 'header': token}
    return found


def appledouble(parent_fd, name, device):
    try:
        identity = card_file(parent_fd, name, device)
    except FileNotFoundError:
        return None
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd), 'rb') as stream:
        require(stat_identity(os.fstat(stream.fileno())) == identity, 'AppleDouble candidate changed at open')
        header = stream.read(26)
        count = int.from_bytes(header[24:26], 'big')
        table_end = 26 + count * 12
        require(header[:8] == b'\x00\x05\x16\x07\x00\x02\x00\x00' and count and
                table_end <= identity['size'], f'Unsafe same-name hidden companion: {name}')
        entries = {}
        for _ in range(count):
            field = stream.read(12)
            kind = int.from_bytes(field[:4], 'big')
            offset = int.from_bytes(field[4:8], 'big')
            length = int.from_bytes(field[8:12], 'big')
            require(len(field) == 12 and kind in (2, 9) and kind not in entries and
                    (kind != 9 or length >= 32) and table_end <= offset <= identity['size'] - length,
                    f'Invalid AppleDouble directory: {name}')
            entries[kind] = (offset, offset + length)
        spans = sorted((start, end) for start, end in entries.values() if start != end)
        require(all(left[1] <= right[0] for left, right in zip(spans, spans[1:])),
                f'Overlapping AppleDouble entries: {name}')
        require(stat_identity(os.fstat(stream.fileno())) == identity and
                card_file(parent_fd, name, device) == identity, 'AppleDouble candidate changed during verification')
    return identity
