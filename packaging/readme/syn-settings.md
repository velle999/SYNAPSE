# syn-settings

System settings: displays and resolution, keyboard and language, date and
time, network addresses, Bluetooth, power and sleep, kernels, the AI backend,
the screen reader, default applications, and where configuration actually
lives.

A window with panes, and a command line that answers each pane as records.

## The window

```bash
syn-settings gui             # open it
syn-settings gui network     # open it on one pane
```

Panes: `display`, `region`, `time`, `network`, `bluetooth`, `power`, `apps`,
`kernel`, `ai`, `assistant`, `fprint`, `speech`, `remote`, `scan`, `security`,
`users`, `system`.

## Reading the same answers from a script

```bash
syn-settings --rec display   # connectors: the kernel's state beside what
                             # the compositor is actually driving
syn-settings --rec time      # the clock, and how the desktop writes it
syn-settings --rec apps      # the default app per role, and WHICH file
                             # decided it
syn-settings --rec kernel    # every kernel on offer, installed, running
syn-settings --rec fprint    # the reader, and which fingers are enrolled
syn-settings --rec network   # interfaces, the MAC and addresses of each,
                             # the gateway, nameservers, and the firewall
syn-settings --rec network --reveal    # …with the addresses unmasked
```

The `network` pane reports a hardware address per interface, which is what
another machine needs in order to wake this one: a magic packet is addressed to
a MAC, not an IP. Only a wired card can be woken that way, and the Wi-Fi row
says so rather than leaving you to arm something that cannot work.

## Addresses are hidden until you ask

Every MAC and IP reads `••:••:••:••:••:••` — in the window and in the record —
so a screenshot or a stream does not carry them. The Bluetooth adapter's address
and every paired device's are masked the same way.

**Reveal addresses**, at the top right of the window, shows them; the button
reads **Hide addresses** while they are showing, and moving to another pane
hides them again. On the command line, `--reveal` does the same:

```bash
syn-settings --rec network --reveal | column -t -s$'\t'
```

## Malware scanning

The `scan` pane is the switch for the weekly sweep, and the answer to "has this
machine been scanned". `syn-scan` owns the engines, the schedule and the
quarantine; this pane reads its records and runs the units it ships.

```bash
syn-settings --rec scan | column -t -s$'\t'
syn-settings set malware-scan on        # the weekly sweep (syn-scan.timer)
syn-settings set signature-updates on   # freshclam
syn-settings set scan-daemon on         # clamd — instant scans, about a GB of RAM
```

⚠ **The sweep and your own scans are two records in two places.** The timer runs
as root and writes `/var/lib/syn-scan`; a scan you type yourself is recorded
under your own account. The pane shows both, each named for whose it is.

The engine rows separate *installed* from *runnable*. Arch ships `rkhunter`
`0700 root`, so the scheduled sweep can run it and a scan you start yourself
cannot; that row reads *needs root*.

`clamav-clamonacc.service` is listed with no switch. SynapseOS masks it —
`synguard` already watches every `open()` in the kernel.

## Security

```bash
syn-settings --rec security
syn-settings set kernel-enforce off   # synguard's deny rules act after the fact
syn-settings set apparmor on          # AppArmor, from the next restart
```

AppArmor is off by default. On adds `apparmor` to `lsm=` in the file the
bootloader builds its entries from — limine, GRUB or systemd-boot — keeping
every security module the kernel already runs, rebuilds the entries, and
enables `apparmor.service`. Snap apps need it for full confinement. Both
switches ask for an administrator.

The `apps` pane reports which file made each decision, because a deliberate
choice and a fallback look identical everywhere else — that is the difference
between "nothing is set" and "something set it and you did not".

## What it drives

`systemd` for `localectl`, `timedatectl` and `systemctl`; `networkmanager`
for the network pane; `bluez-utils` for Bluetooth; `wlr-randr` and `synctl`
for displays; `synpkg` and `pacman` for kernels; `fprintd` for fingerprints; `syn-scan`
for the malware pane; `apparmor` for the AppArmor switch.
Each pane says what is missing rather than showing an empty box, and changes
that need authorisation go through polkit instead of asking for a root shell.
