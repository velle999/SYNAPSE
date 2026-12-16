#!/bin/sh
# vibe-wake-restart — put a running hands-free listener onto the code that was
# just installed. Run by 74-vibe-wake-restart.hook after vibe or synapse-voice
# is upgraded.
#
# ⛔ WITHOUT THIS AN UPGRADE NEVER REACHES THE LISTENER. `vibe wake run` is a
# user service that stays up for the whole session, and Python keeps the code
# it imported at start. On 2026-11-30 vibe 38 changed how assistant.state is
# shared between processes, and the listener started under vibe 37 went on
# writing the old shape. The first vibe 38 window to write the file did not
# recognise the old service's line and replaced it, so the file said
# `wake = off` while the microphone was open. The control panel read Off, and
# pressing the row ran `vibe wake on`, which does nothing to a unit that is
# already running. The switch could not be turned on. The same day's
# synapse-voice 2 leak fix also missed the running listener until a restart.
#
# try-restart, never restart or start: the unit holds a microphone open, and
# only a person turns it on. try-restart touches it only where it is running.
#
# vibe-channel.service, the chat app's listener (vibe 45), is the same case: a
# long-running user unit on the code it started with. It is try-restarted too;
# the tasks it started run in units of their own and are not touched.
# vibe-hooks.service, the webhook listener (vibe 52), likewise: try-restart
# touches it only while a call has it running, and the socket stays as it is.
#
# The listener is a USER unit, and pacman runs as root, so each running user
# manager is asked in turn. A failure is not reported: a listener left on the
# old code is the situation without this hook, not a broken upgrade.
#
# SynapseOS Project
# SPDX-License-Identifier: GPL-2.0-or-later

# pacstrap and the ISO build run hooks in a chroot with no systemd running.
[ -d "${VIBE_SYSTEMD_RUN:-/run/systemd/system}" ] || exit 0

systemctl list-units 'user@*.service' --state=active --no-legend --plain 2>/dev/null |
while read -r unit _; do
    uid=${unit#user@}
    uid=${uid%.service}
    case $uid in ''|*[!0-9]*) continue ;; esac
    user=$(id -nu "$uid" 2>/dev/null) || continue
    systemctl --user -M "$user@" try-restart vibe-wake.service >/dev/null 2>&1 || true
    systemctl --user -M "$user@" try-restart vibe-channel.service >/dev/null 2>&1 || true
    systemctl --user -M "$user@" try-restart vibe-hooks.service >/dev/null 2>&1 || true
done
exit 0
