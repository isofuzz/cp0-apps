#!/usr/bin/env python3
"""usbctl: the privileged engine behind the `usb` app. Runs as root (via sudo);
emits JSON. The UI (running as the user) shells out to it.

It presents the CardputerZero to a host computer over the right-side USB-C
(physical USB-SW switch in SLAVE) as:
  * a USB drive       -- a FAT image the host mounts (hand off firmware, drop files)
  * USB Ethernet      -- share the Zero's uplink to the host, or just a link
  * a USB serial port -- /dev/ttyGS0 here, a COM/tty on the host

One gadget owns the single UDC at a time, so starting one mode stops the others.
State lives in /run (cleared at reboot, like the gadget itself).

  usbctl status
  usbctl stick-init [size_mb]     create the drive image if missing
  usbctl stick-reset [size_mb]    erase: build a new blank image, then swap it in
  usbctl stick [ro|rw]
  usbctl eth [--share] [--rndis]
  usbctl serial
  usbctl stop
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdk", "python"))
import cp0gadget as gad  # noqa: E402


def _device_user():
    """The device's login user: whoever ran sudo, else the first normal account (uid 1000)."""
    import pwd
    u = os.environ.get("SUDO_USER")
    if u and u != "root":
        return u
    try:
        return pwd.getpwuid(1000).pw_name
    except KeyError:
        return os.environ.get("USER") or "pi"


OWNER = _device_user()
GADGET = "cp0usb"
STICK_DIR = os.path.join(os.path.expanduser("~" + OWNER), ".local/share/cp0-usb")
STICK_IMG = os.path.join(STICK_DIR, "stick.img")
DEFAULT_SIZE_MB = 256
USB_IP = "10.55.0.1"
USB_CIDR = USB_IP + "/24"
DHCP_RANGE = ("10.55.0.50", "10.55.0.150")
RUN_DIR = "/run/cp0-usb"
STATE = os.path.join(RUN_DIR, "state.json")
NFT_TABLE = "cp0usb"


def run(*argv, **kw):
    return subprocess.run(argv, capture_output=True, text=True, **kw)


def _load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_state(d):
    os.makedirs(RUN_DIR, exist_ok=True)
    with open(STATE, "w") as f:
        json.dump(d, f)


def _uplink():
    """The interface with the default route (what we'd share to the host)."""
    r = run("ip", "route", "show", "default")
    for tok in r.stdout.split():
        if tok == "dev":
            return r.stdout.split("dev", 1)[1].split()[0]
    return None


def _owner_ids():
    try:
        import pwd
        pw = pwd.getpwnam(OWNER)
        return pw.pw_uid, pw.pw_gid
    except KeyError:
        return None, None


# ----------------------------------------------------------------- safe image access
# STICK_DIR lives in the owner's home, which the owner can rewrite while this runs as
# root. So every step goes through file descriptors: the directory is walked from /
# with O_NOFOLLOW (a symlinked path component is refused), the image is opened
# O_NOFOLLOW and checked by fstat (regular file, one link, owned by the owner or
# root), and mkfs/mcopy/the gadget get /proc/self/fd/N, never the path, so a name
# swapped after the check can't redirect root to another file.
MAX_SIZE_MB = 32768
MIN_SIZE_MB = 8


def _open_dir(path, create=False):
    """fd for directory `path`, walked component by component without following
    symlinks. Missing components are created (0700, owner-owned) when create=True."""
    uid, gid = _owner_ids()
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        parts = [p for p in path.split("/") if p]
        for i, part in enumerate(parts):
            try:
                nfd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(part, 0o700, dir_fd=fd)
                nfd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                if uid is not None:
                    os.fchown(nfd, uid, gid)
            except OSError as e:
                os.close(fd)
                fd = None
                raise RuntimeError("unsafe path %s (symlink or not a directory): %s"
                                   % ("/" + "/".join(parts[:i + 1]), e.strerror or e))
            os.close(fd)
            fd = nfd
        return fd
    except BaseException:
        if fd is not None:
            os.close(fd)
        raise


def _check_image_fd(fd):
    import stat
    st = os.fstat(fd)
    uid, _gid = _owner_ids()
    if not stat.S_ISREG(st.st_mode):
        raise RuntimeError("drive image is not a regular file")
    if st.st_nlink != 1:
        raise RuntimeError("drive image has extra hard links; refusing")
    if st.st_uid not in (0, uid):
        raise RuntimeError("drive image is owned by uid %d, not %s" % (st.st_uid, OWNER))
    return st


def _open_image(dfd, name=None, flags=os.O_RDWR):
    """fd of the image `name` in directory fd `dfd`, refusing symlinks/odd files."""
    fd = os.open(name or os.path.basename(STICK_IMG), flags | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dfd)
    try:
        _check_image_fd(fd)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _fdpath(fd):
    return "/proc/self/fd/%d" % fd


def _valid_size(size_mb):
    try:
        n = int(size_mb)
    except (TypeError, ValueError):
        raise RuntimeError("size must be a whole number of MB")
    if not MIN_SIZE_MB <= n <= MAX_SIZE_MB:
        raise RuntimeError("size must be %d-%d MB" % (MIN_SIZE_MB, MAX_SIZE_MB))
    return n


def _build_image(dfd, size_mb, old_bytes=0):
    """Create + format a fresh image under a temp name in `dfd`, then rename it over
    stick.img. On any failure the temp file is removed and the old image is untouched."""
    size_mb = _valid_size(size_mb)
    vfs = os.fstatvfs(dfd)
    free = vfs.f_bavail * vfs.f_frsize + old_bytes
    if free < size_mb * 1024 * 1024:
        raise RuntimeError("not enough free space for a %d MB drive (%d MB free)"
                           % (size_mb, free // (1024 * 1024)))
    tmp = ".stick.img.new-%d" % os.getpid()
    try:
        os.unlink(tmp, dir_fd=dfd)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                 dir_fd=dfd)
    ok = False
    try:
        os.ftruncate(fd, size_mb * 1024 * 1024)
        r = subprocess.run(["mkfs.vfat", "-n", "CP0STICK", _fdpath(fd)], pass_fds=(fd,),
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError("mkfs.vfat failed: %s" % ((r.stderr or r.stdout).strip()[:100] or r.returncode))
        # drop a README in via mtools if present, else skip (host sees empty drive)
        if run("which", "mcopy").returncode == 0:
            os.makedirs(RUN_DIR, exist_ok=True)
            rd = os.path.join(RUN_DIR, "README.txt")
            with open(rd, "w") as f:
                f.write("CardputerZero USB stick. Drop files here from the host.\r\n")
            subprocess.run(["mcopy", "-i", _fdpath(fd), rd, "::README.txt"], pass_fds=(fd,),
                           capture_output=True, text=True)
        uid, gid = _owner_ids()
        if uid is not None:
            os.fchown(fd, uid, gid)
        os.fsync(fd)
        os.replace(tmp, os.path.basename(STICK_IMG), src_dir_fd=dfd, dst_dir_fd=dfd)
        ok = True
        return size_mb
    finally:
        os.close(fd)
        if not ok:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass


def _image_info():
    try:
        dfd = _open_dir(STICK_DIR)
    except (OSError, RuntimeError):
        return False, 0
    try:
        fd = _open_image(dfd, flags=os.O_RDONLY)
    except (OSError, RuntimeError):
        return False, 0
    finally:
        os.close(dfd)
    try:
        return True, os.fstat(fd).st_size // (1024 * 1024)
    finally:
        os.close(fd)


# ----------------------------------------------------------------- status
def status():
    active = gad.active_gadgets()
    st = _load_state()
    mode = st.get("mode") if GADGET in active else (None if not active else "other")
    net = {}
    if mode == "eth":
        r = run("ip", "-br", "addr", "show", "usb0")
        net = {"iface": "usb0", "addr": r.stdout.split()[2] if len(r.stdout.split()) > 2 else "",
               "share": bool(st.get("share"))}
    exists, size_mb = _image_info()
    return {"ok": True, "udc": gad.udc_name(), "udc_state": gad.udc_state(),
            "host_attached": gad.host_attached(), "mode": mode,
            "active_gadgets": active, "net": net,
            "stick": {"path": STICK_IMG, "exists": exists, "size_mb": size_mb, "ro": st.get("ro")}}


# ----------------------------------------------------------------- stick
def stick_init(size_mb=DEFAULT_SIZE_MB):
    """Create the drive image if there is none (an existing one is left alone)."""
    size_mb = _valid_size(size_mb)
    dfd = _open_dir(STICK_DIR, create=True)
    try:
        try:
            fd = _open_image(dfd, flags=os.O_RDONLY)
        except FileNotFoundError:
            _build_image(dfd, size_mb)
            fd = _open_image(dfd, flags=os.O_RDONLY)
        try:
            return {"ok": True, "path": STICK_IMG, "size_mb": os.fstat(fd).st_size // (1024 * 1024)}
        finally:
            os.close(fd)
    finally:
        os.close(dfd)


def stick_reset(size_mb=DEFAULT_SIZE_MB):
    """Erase the drive: build a new blank image of size_mb, then swap it in. The old
    image is only replaced once the new one is formatted; any failure leaves it."""
    size_mb = _valid_size(size_mb)
    stop()
    if GADGET in gad.active_gadgets():
        raise RuntimeError("couldn't stop the USB gadget; drive left as it was")
    dfd = _open_dir(STICK_DIR, create=True)
    try:
        old_bytes = 0
        try:
            fd = _open_image(dfd, flags=os.O_RDONLY)
            old_bytes = os.fstat(fd).st_blocks * 512
            os.close(fd)
        except FileNotFoundError:
            pass
        _build_image(dfd, size_mb, old_bytes=old_bytes)
        fd = _open_image(dfd, flags=os.O_RDONLY)
        try:
            return {"ok": True, "path": STICK_IMG, "size_mb": os.fstat(fd).st_size // (1024 * 1024)}
        finally:
            os.close(fd)
    finally:
        os.close(dfd)


def stick(ro=False):
    stop()
    stick_init()
    dfd = _open_dir(STICK_DIR)
    try:
        fd = _open_image(dfd, flags=os.O_RDONLY if ro else os.O_RDWR)
    finally:
        os.close(dfd)
    try:
        g = gad.Gadget(GADGET, product="cp0 USB drive", serial="cp0usb")
        # the kernel opens the backing file when "file" is written; via our fd it
        # gets exactly the inode we checked, whatever the name points at by now.
        g.add_mass_storage(_fdpath(fd), ro=ro)
        info = g.bind()
    finally:
        os.close(fd)
    _save_state({"mode": "stick", "ro": bool(ro)})
    return {"ok": True, "mode": "stick", "ro": bool(ro), "image": STICK_IMG, "info": info}


# ----------------------------------------------------------------- ethernet
def _must(what, *argv):
    """Run a required setup command; raise with its error if it fails."""
    r = run(*argv)
    if r.returncode != 0:
        raise RuntimeError("%s failed: %s" % (what, (r.stderr or r.stdout).strip()[:100] or r.returncode))
    return r


def eth(share=False, rndis=False):
    stop()
    uplink = _uplink() if share else None
    if share and not uplink:
        # nothing to share: refuse before touching forwarding or the firewall
        return {"ok": False, "error": "no internet uplink to share (no default route)"}
    g = gad.Gadget(GADGET, product="cp0 USB Ethernet", serial="cp0usb")
    g.add_ecm()
    if rndis:
        g.add_rndis(inst="usb1")
    info = g.bind()
    state = {"mode": "eth", "share": False}
    try:
        r = run("ip", "addr", "add", USB_CIDR, "dev", "usb0")
        if r.returncode != 0 and "File exists" not in r.stderr:
            raise RuntimeError("usb0 address failed: %s" % r.stderr.strip()[:100])
        _must("usb0 up", "ip", "link", "set", "usb0", "up")
        if share:
            state.update(_enable_share(uplink))
            state["share"] = True
    except Exception:
        g.teardown()
        if os.path.exists(STATE):
            os.remove(STATE)
        raise
    _save_state(state)
    return {"ok": True, "mode": "eth", "share": bool(share), "iface": "usb0",
            "addr": USB_CIDR, "info": info, "share_detail": state.get("share_detail")}


def _enable_share(uplink):
    """NAT the host out through our uplink + hand it an address via dnsmasq.
    Every step is checked; on failure all of it is undone (firewall table, dnsmasq,
    ip_forward back to what it was) and the error is raised."""
    detail = {"uplink": uplink}
    prev = run("sysctl", "-n", "net.ipv4.ip_forward").stdout.strip()
    detail["ip_forward_prev"] = prev
    run("nft", "delete", "table", "ip", NFT_TABLE)  # leftovers from a crashed run
    try:
        # nft masquerade in our own table (easy to flush)
        _must("firewall table", "nft", "add", "table", "ip", NFT_TABLE)
        _must("firewall nat chain", "nft", "add", "chain", "ip", NFT_TABLE, "post",
              "{ type nat hook postrouting priority 100 ; }")
        _must("firewall masquerade", "nft", "add", "rule", "ip", NFT_TABLE, "post",
              "ip", "saddr", "10.55.0.0/24", "oifname", uplink, "masquerade")
        _must("firewall forward chain", "nft", "add", "chain", "ip", NFT_TABLE, "fwd",
              "{ type filter hook forward priority 0 ; }")
        _must("firewall forward rule", "nft", "add", "rule", "ip", NFT_TABLE, "fwd", "iifname", "usb0", "accept")
        _must("firewall forward rule", "nft", "add", "rule", "ip", NFT_TABLE, "fwd", "oifname", "usb0", "accept")
        # dnsmasq scoped to usb0 only (if installed; without it the host needs a static IP)
        if run("which", "dnsmasq").returncode == 0:
            os.makedirs(RUN_DIR, exist_ok=True)
            pid = os.path.join(RUN_DIR, "dnsmasq.pid")
            if os.path.exists(pid):
                os.remove(pid)
            _must("DHCP server (dnsmasq)", "dnsmasq", "--interface=usb0", "--bind-interfaces",
                  "--except-interface=lo",
                  "--dhcp-range=%s,%s,12h" % DHCP_RANGE, "--dhcp-option=3,%s" % USB_IP,
                  "--dhcp-option=6,%s" % USB_IP, "--no-resolv", "--server=1.1.1.1",
                  "--pid-file=%s" % pid, "--log-facility=/dev/null")
            if not os.path.exists(pid):
                raise RuntimeError("DHCP server (dnsmasq) did not start")
            detail["dnsmasq"] = True
        else:
            detail["dnsmasq"] = False
        # forwarding last, once everything it depends on is in place
        _must("ip forwarding", "sysctl", "-w", "net.ipv4.ip_forward=1")
    except Exception:
        _disable_share({"share_detail": detail})
        raise
    return {"share_detail": detail}


def _disable_share(st):
    run("nft", "delete", "table", "ip", NFT_TABLE)
    pid = os.path.join(RUN_DIR, "dnsmasq.pid")
    try:
        with open(pid) as f:
            os.kill(int(f.read().strip()), 15)
        os.remove(pid)
    except (OSError, ValueError):
        pass
    prev = (st.get("share_detail") or {}).get("ip_forward_prev")
    if prev in ("0", "1"):
        run("sysctl", "-w", "net.ipv4.ip_forward=%s" % prev)


# ----------------------------------------------------------------- serial
def serial():
    stop()
    g = gad.Gadget(GADGET, product="cp0 USB serial", serial="cp0usb")
    g.add_acm()
    info = g.bind()
    _save_state({"mode": "serial"})
    return {"ok": True, "mode": "serial", "tty": info.get("tty"), "info": info}


# ----------------------------------------------------------------- stop
def stop():
    st = _load_state()
    if st.get("mode") == "eth" and st.get("share"):
        _disable_share(st)
    gad.Gadget(GADGET).teardown()
    if os.path.exists(STATE):
        os.remove(STATE)
    return {"ok": True, "mode": None}


# ----------------------------------------------------------------- dispatch
def main(argv):
    cmd = argv[0] if argv else "status"
    rest = argv[1:]
    try:
        if cmd == "status":
            out = status()
        elif cmd == "stick-init":
            out = stick_init(rest[0] if rest else DEFAULT_SIZE_MB)
        elif cmd == "stick-reset":
            out = stick_reset(rest[0] if rest else DEFAULT_SIZE_MB)
        elif cmd == "stick":
            out = stick(ro=(rest and rest[0] == "ro"))
        elif cmd == "eth":
            out = eth(share=("--share" in rest), rndis=("--rndis" in rest))
        elif cmd == "serial":
            out = serial()
        elif cmd == "stop":
            out = stop()
        else:
            out = {"ok": False, "error": "unknown command: %s" % cmd}
    except Exception as e:  # noqa: BLE001
        out = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
    print(json.dumps(out))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
