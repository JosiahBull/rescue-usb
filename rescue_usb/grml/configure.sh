#!/bin/bash
set -euo pipefail
: "${target:?}" "${ROOTCMD:?}"

rm -f "$target/etc/dpkg/dpkg.cfg.d/build-io"
rm -f "$target/etc/apt/preferences.d/15grml.pref" "$target/etc/apt/apt.conf.d/20pdiffs"
rm -f "$target/usr/share/keyrings/grml-archive-keyring.gpg" "$target/etc/apt/apt.conf.d/15grml-live"
$ROOTCMD useradd -m -s /usr/bin/zsh -G sudo rescue
echo 'rescue ALL=(ALL:ALL) NOPASSWD: ALL' > "$target/etc/sudoers.d/rescue"
chmod 440 "$target/etc/sudoers.d/rescue"
home=$target/home/rescue
rsync -a --exclude=.git /home/builder/dots/ "$home/.dotfiles/"
# Only invoke the dotfiles installer. The full workstation setup also
# provisions credentials, cloud access and language toolchains.
$ROOTCMD bash -e <<'DOTFILES'
export HOME=/home/rescue
cd "$HOME/.dotfiles"
grep -Fxq 'main "$@"' configure.sh
sed '/^main "\$@"$/d' configure.sh > .live-setup
source ./.live-setup
setup_dotfiles
# Powerlevel10k verifies the archive against gitstatus/install.info. Seed its
# cache so the first login works with the network unplugged.
case "$(dpkg --print-architecture)" in
    arm64) cpu=aarch64 ;;
    amd64) cpu=x86_64 ;;
esac
powerlevel10k/gitstatus/install -s linux -m "$cpu"
powerlevel10k/gitstatus/install -n -s linux -m "$cpu"
rm .live-setup
DOTFILES
install -m755 /recipe/xinitrc "$home/.xinitrc"
$ROOTCMD chown -R rescue:rescue /home/rescue

install -d "$target/etc/systemd/system/getty@tty1.service.d"
cat > "$target/etc/systemd/system/getty@tty1.service.d/autologin.conf" <<'UNIT'
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin rescue --noclear %I $TERM
UNIT
echo rescue > "$target/etc/hostname"
echo '127.0.1.1 rescue' >> "$target/etc/hosts"
echo 'LANG=C.UTF-8' > "$target/etc/locale.conf"
echo 'Run startx for GNOME. Super opens Activities, Super+Space searches, Ctrl+Super+T opens a terminal. Use sudo for disk tools.' > "$target/etc/motd"
install -d "$target/etc/dconf/profile" "$target/etc/dconf/db/local.d"
printf 'user-db:user\nsystem-db:local\n' > "$target/etc/dconf/profile/user"
cp /recipe/desktop.conf "$target/etc/dconf/db/local.d/00-rescue"
$ROOTCMD dconf update
# The live user has no password to enter at GParted's authentication prompt.
install -d "$target/etc/polkit-1/rules.d"
cat > "$target/etc/polkit-1/rules.d/49-rescue.rules" <<'RULE'
polkit.addRule(function(action, subject) {
    if (action.id === "org.gnome.gparted" && subject.user === "rescue" &&
        subject.local && subject.active) {
        return polkit.Result.YES;
    }
});
RULE

# Fail the build if any of the core interactive tools are missing.
test -x "$target/usr/bin/startx"
$ROOTCMD firefox-esr --version
$ROOTCMD shred --version
$ROOTCMD sh -ec '
    sample=$(mktemp)
    echo test > "$sample"
    shred -u "$sample"
    test ! -e "$sample"
'
$ROOTCMD apt-get clean
rm -rf "$target"/var/lib/apt/lists/* "$target"/var/cache/apt/*.bin
rm -f "$target"/etc/debian_chroot "$target"/var/lib/dbus/machine-id
: > "$target/etc/machine-id"
# Let NetworkManager populate DNS at boot. Never ship the build host's resolver.
rm -f "$target/etc/resolv.conf"
touch "$target/etc/resolv.conf"
