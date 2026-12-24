# Installation

This guide takes a blank Raspberry Pi to a working box. Steps I have not tried on real hardware are marked
**(unverified)**.

## Requirements

- Raspberry Pi with a 40-pin header and Wi-Fi or Ethernet.
- **Raspberry Pi OS based on Debian 13 "Trixie"** (Lite is enough). Reason: the GPIO code uses the Python
  bindings of libgpiod 2. Trixie ships `python3-libgpiod` 2.2.1, Bookworm only 1.6.3, which has a different
  API. On Bookworm, 2.1.3 is available from `bookworm-backports`.
- A **Spotify Premium account**. Playback does not work with a free account.
- HiFiBerry MiniAmp (or another DAC profile, see [HARDWARE.md](HARDWARE.md)).
- A computer with SSH to set the box up.

**Pi Zero (ARMv6):** The MiniAmp is built for the Pi Zero. I have not checked whether go-librespot offers
prebuilt binaries for it **(unverified)**. Look at the
[release page](https://github.com/devgianlu/go-librespot/releases/latest). If `uname -m` prints `armv6l` and
there is no binary, you have to build the program yourself.

**Prefer a ready-made image?** [image/README.md](../image/README.md) builds an SD-card image with steps 1, 2, 5 and 7
below already done, and sets the hostname and box configuration on the first boot. The steps here remain the
way to set up a box by hand.

## 1. Prepare the system

Use the Raspberry Pi Imager to write Raspberry Pi OS Lite (Trixie) to the SD card. In the Imager settings,
set hostname, user, Wi-Fi and SSH. The commands below use the user you are logged in as (`$USER`). The service files in `packaging/`
name the user `pi`; the commands that install them replace it with your user and home folder.

```
sudo apt update && sudo apt full-upgrade -y
sudo apt install -y python3-venv python3-libgpiod python3-evdev mpv alsa-utils git
```

You only need `python3-evdev` for USB readers. I have not checked the package name **(unverified)**; if apt
cannot find it, search with `apt search evdev`.

## 2. Install the jukebox

```
git clone https://github.com/thomas-wolf/spotify-jukebox ~/spotify-jukebox
cd ~/spotify-jukebox
sudo python3 -m venv --system-site-packages /opt/jukebox/venv
sudo /opt/jukebox/venv/bin/pip install .
```

`--system-site-packages` makes the apt-installed modules `gpiod` and `evdev` visible inside the venv. Check:

```
/opt/jukebox/venv/bin/jukebox --help
```

## 3. Create the configuration

```
mkdir -p ~/.config/jukebox ~/music
cp examples/config.toml examples/cards.toml ~/.config/jukebox/
nano ~/.config/jukebox/config.toml
```

At least adjust these parts: the reader (`[readers.usb]` or `[readers.rdm6300]`, set unused ones to
`enabled = false`), the `[[gpio.*]]` entries (remove hardware you do not have) and `[boot]`. All keys are
explained in [CONFIG.md](CONFIG.md).

The example cards in `cards.toml` are placeholders. Delete or replace them later.

## 4. Set the overlays and reboot

`jukebox setup` first only shows what it would change:

```
/opt/jukebox/venv/bin/jukebox setup
```

For the MiniAmp (`audio = "hifiberry-miniamp"`) the diff looks like this: `dtparam=audio=on` is commented
out and a marked block with `dtoverlay=hifiberry-dac` (plus `dtparam=spi=on` if `spi = true`) is added. The
overlay and turning off the on-board audio match HiFiBerry's own documentation. Apply it:

```
sudo /opt/jukebox/venv/bin/jukebox setup --apply
sudo reboot
```

Writing `/boot/firmware/config.txt` needs root. Without `sudo` you get a "permission denied" message that shows
the command to use. Under `sudo`, `~` still means your own home, so the default configuration file
is found. If you keep it somewhere else, add `-c /full/path/config.toml` (before `setup`). Before the first
change the tool puts `config.txt.jukebox.bak` next to the original. To roll back, copy the backup back.

After the reboot the DAC must show up as a sound card:

```
aplay -l
```

A card named `sndrpihifiberry` should appear. A quick test:

```
speaker-test -t sine -f 440 -l 1
```

No sound? See [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

## 5. Install go-librespot

1. On the [release page](https://github.com/devgianlu/go-librespot/releases/latest) download the Linux
   archive for your Pi. `uname -m` and `cat /proc/device-tree/model` tell you which: `aarch64` is 64-bit ARM
   (Pi 3 and newer with a 64-bit system), `armv7l` is 32-bit ARM, `armv6l` is the Pi Zero and Pi 1.
   One known file name is `go-librespot_linux_armv6_rpi.tar.gz` (seen in release v0.10.5, for ARMv6). I could not
   load the list of the other files, so the names for the other architectures are **unverified**. Download
   directly on the Pi, for example:
   ```
   cd /tmp && wget https://github.com/devgianlu/go-librespot/releases/download/v0.10.5/go-librespot_linux_armv6_rpi.tar.gz
   mkdir go-librespot && tar -xzf go-librespot_linux_armv6_rpi.tar.gz -C go-librespot && ls go-librespot
   ```
2. Unpack it and put the program in `/usr/local/bin/` (`sudo install -m 755 ... /usr/local/bin/`). If the
   file is not called `go-librespot`, adjust `ExecStart` in `packaging/go-librespot.service`.
3. Create the configuration:
   ```
   mkdir -p ~/.config/go-librespot
   cp ~/spotify-jukebox/packaging/go-librespot-config.yml ~/.config/go-librespot/config.yml
   ```
   go-librespot reads this folder by default (`~/.config/go-librespot` of the service user), so the service
   needs no option for it. The important parts are `credentials.type: device_auth` (login with a code, no browser needed on the
   box) and `server.enabled: true`. The REST API then listens on `localhost:3678`.
4. Set up the service:
   ```
   sed "s|/home/pi|$HOME|g; s|^User=pi|User=$USER|" ~/spotify-jukebox/packaging/go-librespot.service \
     | sudo tee /etc/systemd/system/go-librespot.service >/dev/null
   sudo systemctl daemon-reload
   sudo systemctl enable --now go-librespot
   journalctl -u go-librespot -f
   ```
5. **One-time login:** The log shows a link and a code. Open <https://www.spotify.com/pair> on any device,
   enter the code and confirm. The daemon stores the credentials itself. Afterwards "Jukebox" shows up as a
   device in your Spotify app.

## Soloist instead of go-librespot

Since late 2025 Spotify refuses the audio key to go-librespot (and every other librespot-based client) for a growing
set of accounts, mostly new ones, including members of a Family plan ([TROUBLESHOOTING.md](TROUBLESHOOTING.md)).
**Soloist**, Spotify's own headless client for Linux and Raspberry Pi (released August 2026), is not affected.

Status: works on a Pi 4 (Trixie, PipeWire, HiFiBerry MiniAmp) with a new Family member: pairing, playback,
card scan, pause, restart on the same card, `jukebox spotify-check`. Still to check on hardware: previous/next,
volume from the knob, behaviour after a cold boot without a phone. What the Pi needs, from Spotify's documentation:

- A 64-bit or 32-bit ARM build (not ARMv6, so not the Pi 1 or Pi Zero 1) and a recent glibc (Trixie).
- PipeWire or PulseAudio; plain ALSA is not enough. With PipeWire the user needs the group `audio`.
- An **API key** from Spotify for Developers. It belongs to the account that creates it, which needs Premium.
  Every start of Soloist needs it, also when it restores a session.
- **A build expires 90 days after it was made** and then exits (exit code 10). The box must update it before that.
- Spotify forbids passing the binaries on, so they cannot be part of an image: download from Spotify's page.

The image does all of this except the download, the key and the pairing ([image/README.md](../image/README.md)).
On a Pi you set up yourself (user `pi`, repo checked out in `~/spotify-jukebox`):

```
sudo apt install pipewire pipewire-alsa wireplumber
sudo loginctl enable-linger pi        # PipeWire and Soloist run in the user session without a login
cd ~/spotify-jukebox/packaging
sudo install -m 755 jukebox-soloist /usr/local/bin/ && sudo install -m 755 jukebox-soloist-update /usr/local/sbin/
sudo jukebox-soloist-update           # downloads the binary into /opt/soloist (Spotify's server)
sudo install -m 644 soloist.service soloist-update.service soloist-update.timer /etc/systemd/system/
```

Put the key and the device name into a private file (mode 600, never into git):

```
mkdir -p ~/.config/jukebox && install -m 600 /dev/null ~/.config/jukebox/soloist.env
printf 'SOLOIST_API_KEY=...\nSOLOIST_NAME=Pferdeanhaenger\n' > ~/.config/jukebox/soloist.env
```

Pair once (phone and Pi in the same network; the Spotify app must be logged in with the account the box should play
with; the device then shows up in the app's device list, choose it). Pairing stores the login and exits:

```
set -a; . ~/.config/jukebox/soloist.env; set +a
/opt/soloist/soloist --device-name "$SOLOIST_NAME" --api-key "$SOLOIST_API_KEY" --ws 127.0.0.1:9090 --pair
```

Then start the services and set the backend in `config.local.toml`:

```
sudo systemctl daemon-reload && sudo systemctl enable --now soloist soloist-update.timer
sudo systemctl disable --now go-librespot   # only one Spotify receiver
```

```toml
[spotify]
backend = "soloist"
```

`jukebox spotify-check` prints the login state and the current track. The WebSocket API has no authentication:
it only listens on `127.0.0.1`. The API key is a command line argument of Soloist and therefore visible in `ps`
to every local user; that is acceptable on a box without other users, not on a shared computer.

`soloist-update.timer` checks for a current build 10 minutes after boot and then daily, so the 90 days never run
out as long as the box is online now and then. Installing a build restarts Soloist, so the updater skips its run while
the jukebox reports playback (`active` in `/api/state`, port from `JUKEBOX_WEB_PORT`, default 8080), unless the
installed build is 80 days old or older (`SOLOIST_FORCE_AGE_DAYS`) or `--force` is given. A restarted Soloist comes
back paused; the jukebox then resumes it by itself. `sudo journalctl -u soloist-update` shows what it did; `sudo
systemctl start soloist-update` runs it right away (`sudo jukebox-soloist-update --force` even while music plays).

## 6. Check the Spotify connection

```
/opt/jukebox/venv/bin/jukebox spotify-check
```

Output without `FAILED` means the daemon answers. The calls the jukebox makes match go-librespot's
`api-spec.yml` (v0.10.5), but they have not been run against a real daemon yet. If nothing happens when you put a
card on the reader, see [TROUBLESHOOTING.md](TROUBLESHOOTING.md#spotify).

## 7. Set up the service

Hardware permissions:

```
sudo usermod -aG audio,gpio,i2c,spi,dialout,input "$USER"
```

Install and start the service:

```
sed "s|/home/pi|$HOME|g; s|^User=pi|User=$USER|" ~/spotify-jukebox/packaging/jukebox.service \
  | sudo tee /etc/systemd/system/jukebox.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now jukebox
journalctl -u jukebox -f
```

To try things out you can start the box in the foreground first (Ctrl-C ends it):

```
/opt/jukebox/venv/bin/jukebox -v run
```

**Shutting down or restarting by card, button or web page:** A service often may not run `systemctl poweroff` and
`systemctl reboot` as is. Allow them specifically for the user:

```
echo "$USER ALL=NOPASSWD: /usr/bin/systemctl poweroff, /usr/bin/systemctl reboot" | sudo tee /etc/sudoers.d/jukebox
sudo chmod 440 /etc/sudoers.d/jukebox
```

and set in `config.toml`:

```toml
[system]
shutdown_command = ["sudo", "systemctl", "poweroff"]
reboot_command = ["sudo", "systemctl", "reboot"]
```

## 8. Add cards

Put an unknown card on the reader. The log shows `unknown card <ID>`. Then:

```
/opt/jukebox/venv/bin/jukebox cards add 0123456789 --play spotify:playlist:PLAYLIST-ID --name "Good night"
/opt/jukebox/venv/bin/jukebox cards add 0123456790 --play folder:audiobooks/pumuckl
/opt/jukebox/venv/bin/jukebox cards add 0123456791 --action volume_up
/opt/jukebox/venv/bin/jukebox cards list
sudo systemctl restart jukebox
```

Cards are read at startup. Restart the service after every change to `cards.toml` that you make by hand.
(Changes made through the web interface, step 10, take effect at once.)

You already have cards in use with Phoniebox v2? Do not add them one by one: `jukebox import-v2` imports
them all at once, see [MIGRATION.md](MIGRATION.md).

You find the Spotify URI in the Spotify app under "Share" -> "Copy link". `https://open.spotify.com/playlist/ABC123?si=...`
becomes `spotify:playlist:ABC123`. Local folders live under the `root` from the configuration (default
`~/music`) and are written as `folder:<relative path>`.

## 9. Several boxes

Every box has its own folder in `boxes/<name>/` with `config.toml` (pinout, readers, sounds) and optionally
`hooks.py`. The code is the same everywhere. See [boxes/README.md](../boxes/README.md) for adding a box and for
linking its files into `~/.config/jukebox/`. `jukebox -c <config> pins` checks the pinout for conflicts.

## 10. Web interface (optional)

Switch it on in `config.toml`:

```toml
[web]
enabled = true
port = 8080
```

After a restart it is at `http://<name-of-the-box>.local:8080/` (or the IP address of the Pi). Put a card on
the reader and the ID appears on the page; paste a Spotify link or pick a folder and save. The card works
immediately, no restart. See [CONFIG.md](CONFIG.md#web) for details.

**There is no password.** Everybody in your network can change cards and control the box. Do not forward the
port to the internet.

## 11. Cloud synchronisation (optional)

To keep cards, configuration and music in Dropbox or OneDrive and share them between boxes, see
[SYNC.md](SYNC.md). It needs `rclone` (`sudo apt install rclone`).

## Updating

```
cd ~/spotify-jukebox && git pull
sudo rm -rf build src/*.egg-info
sudo /opt/jukebox/venv/bin/pip install --upgrade --force-reinstall --no-deps .
sudo systemctl restart jukebox
```

The `rm` matters: a leftover `build/` folder from an earlier install makes pip reinstall the old files.

You update go-librespot by replacing the binary with one from a newer release and restarting the service. If
Spotify suddenly stops playing after a protocol change, this is the first thing to try.

## Uninstalling

```
sudo systemctl disable --now jukebox go-librespot
sudo rm /etc/systemd/system/jukebox.service /etc/systemd/system/go-librespot.service
sudo rm -r /opt/jukebox
```

Remove the marked block from `config.txt` by hand or restore `config.txt.jukebox.bak`.
