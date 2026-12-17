# syn-disks

A disk utility: what drives are in the machine, what is on them, how healthy
they are, and the partitioning and formatting to change that.

## Looking

```bash
syn-disks list               # every drive in this machine
syn-disks parts /dev/sda     # partitions, and anything unlocked on top
syn-disks info /dev/sda2     # everything known about one
syn-disks smart /dev/sda     # drive health, from smartmontools
syn-disks table /dev/sda     # the table, and the free space between
syn-disks gui                # the window
```

`table` shows the gaps as well as the partitions, which is what you need
before making one, and says what is protecting each partition.

## Changing things

```bash
syn-disks mount /dev/sdb1    # through udisks2, no root needed
syn-disks unmount /dev/sdb1
syn-disks eject /dev/sdb     # unmount, lock, flush, power it down
```

`eject` unmounts every filesystem on the drive and locks every encrypted
volume, then powers the drive down. If anything cannot be unmounted, it stops
there and says what is still in use; the drive stays on. It does not touch the
drive the system runs from, live swap, or an LVM group or RAID array on the
drive.

## Partitioning and formatting

Every destructive command takes `--yes` and `-n`. `-n` prints the exact
command it would run instead of running it, so you can read it first.

```bash
syn-disks mkpart /dev/sdb --size=32G --fs=ext4 --label=data -n
syn-disks format /dev/sdb1 --fs=btrfs --label=backup --yes
```

Formatting the disk the running system is on is refused rather than
confirmed — there is no flag for it.

Supported filesystems are ext4, btrfs, xfs, vfat, exfat and ntfs; each needs
its own userspace tools, which are pulled in as dependencies.

## Copying a partition

```bash
syn-disks copypart /dev/sdb1 /dev/sdc1 -n              # what it would do
syn-disks copypart /dev/sdb1 /dev/sdc1 --yes           # a straight copy
syn-disks copypart /dev/sdb1 /dev/sdc1 --rescue --yes  # from a failing drive
```

Both partitions must already exist, and the destination must be at least as
large. Everything on the destination is replaced, including its filesystem
UUID and label, which become the source's.

A straight copy stops at the first part of the source it cannot read. When it
does, the destination is wiped, so the unfinished copy is not recognised as a
filesystem, and the message says how far it got and points at rescue mode.

`--rescue` copies with GNU ddrescue (install `ddrescue`). It copies around the
parts that cannot be read, fills them with zeros on the destination, and says
how much was lost; it exits 4 when anything was. On a failing drive it can take
hours. Check the filesystem on the copy before trusting it, and copy the files
you need off it.

## Notes

SMART needs root; `--elevate` asks for authorisation through polkit rather
than requiring the whole command to be run as root. A mountpoint reported by
`lsblk` is not proof a filesystem is mounted where you think, so syn-disks
asks udisks2 rather than parsing that column.
