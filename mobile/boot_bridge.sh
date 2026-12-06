#!/data/data/com.termux/files/usr/bin/sh
termux-wake-lock
mkdir -p "$HOME/friday"
sleep 5
pgrep -x sshd >/dev/null 2>&1 || sshd
nohup python "$HOME/friday/bridge_daemon.py" >> "$HOME/friday/bridge.log" 2>&1 &
