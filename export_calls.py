#!/usr/bin/env python3
"""Rootless Pixel call recording export via the authorized Android share UI."""
import argparse
import contextlib
import fcntl
import hashlib
import json
import pathlib
import re
import shlex
import sqlite3
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET

import os
import stat
import sys
import private_paths as paths

DIALER = "com.google.android.dialer"
FILES = "com.google.android.apps.nbu.files"
ROOT = pathlib.Path.home() / ".local/share/pixel-call-recording-export"

def run(*args, binary=False):
    p = subprocess.run(args, capture_output=True, timeout=30, check=False)
    if p.returncode:
        raise RuntimeError(f"{args[0]} failed (exit {p.returncode})")
    return p.stdout if binary else p.stdout.decode(errors="replace").strip()

def parse_ui(s):
    i, j = s.find("<?xml"), s.find("</hierarchy>")
    if i < 0 or j < 0:
        raise RuntimeError("UI hierarchy missing")
    return ET.fromstring(s[i:j+12])

def rid(n):
    return n.get("resource-id", "").rsplit("/", 1)[-1]

def nodes(root, name):
    return [n for n in root.iter("node") if rid(n) == name]

def bounds(n):
    a = [int(x) for x in re.findall(r"\d+", n.get("bounds", ""))]
    if len(a) != 4 or a[2] <= a[0] or a[3] <= a[1]:
        raise RuntimeError("Invalid UI bounds")
    return a

def clipped_bounds(node, viewport):
    a,b=bounds(node),bounds(viewport)
    rect=(max(a[0],b[0]),max(a[1],b[1]),min(a[2],b[2]),min(a[3],b[3]))
    return rect if rect[2]-rect[0]>=24 and rect[3]-rect[1]>=24 else None

def rows(root):
    for n in root.iter("node"):
        m = re.fullmatch(r"call_log_item_(\d+)", rid(n))
        h = nodes(n, "call_log_header")
        if m and len(h) == 1:
            yield m[1], h[0], n

def call_row(root, id_):
    matches = nodes(root, "call_log_item_" + id_)
    return matches[0] if len(matches) == 1 else None

def recorded(header):
    return "in call recording" in header.get("content-desc", "").lower()

def find_download(root):
    for item in nodes(root, "item"):
        labels = {n.get("text") for n in item.iter("node")}
        if {"Files by Google", "Download"} <= labels:
            return item
    return None

class Pixel:
    def __init__(self, serial=None, model="akita"):
        authorized = []
        for line in run("adb", "devices", "-l").splitlines()[1:]:
            fields = line.split()
            if len(fields) >= 2 and fields[1] == "device":
                authorized.append(fields[0])
        if serial is None and len(authorized) == 1:
            serial = authorized[0]
        if serial not in authorized:
            raise RuntimeError("Select exactly one authorized Android device with --serial")
        self.base = ("adb", "-s", serial)
        if self.shell("getprop ro.product.device") != model or self.shell("am get-current-user") != "0":
            raise RuntimeError("Device codename or active user does not match the requested configuration")
        self.unlocked()

    def shell(self, cmd):
        return run(*self.base, "shell", cmd)

    def unlocked(self):
        s = self.shell("dumpsys window policy")
        if not re.search(r"\bshowing=false\b", s) or "mWakefulness=Awake" not in self.shell("dumpsys power"):
            raise RuntimeError("Pixel must be awake and unlocked")

    def ui(self):
        self.unlocked()
        return parse_ui(run(*self.base, "exec-out", "uiautomator", "dump", "/dev/tty"))

    def tap(self, n, header=False):
        x1,y1,x2,y2 = bounds(n)
        x = x1 + (x2-x1)*2//5 if header else (x1+x2)//2
        self.shell(f"input tap {x} {(y1+y2)//2}")
        time.sleep(.25)

    def tap_in_list(self, node, root, header=False):
        viewport = nodes(root,"call_log_lazy_list")
        if len(viewport)!=1:
            raise RuntimeError("Call log viewport unavailable")
        rect=clipped_bounds(node,viewport[0])
        if rect is None or tuple(bounds(node)) != rect:
            return False
        x1,y1,x2,y2=rect
        x=x1+(x2-x1)*2//5 if header else (x1+x2)//2
        self.shell(f"input tap {x} {(y1+y2)//2}")
        time.sleep(.25)
        return True

    def swipe(self, node, reverse=False, short=False):
        x1,y1,x2,y2 = bounds(node)
        # The middle of an expanded row contains a seek bar and playback
        # controls which consume vertical gestures. Stay within the list's
        # left margin, outside both playback and call buttons.
        x = x1 + min(55,(x2-x1)//10)
        a,b = y1+(y2-y1)*9//10, y1+(y2-y1)*14//100
        if short:
            a,b=y1+(y2-y1)*6//10,y1+(y2-y1)*4//10
        if reverse:
            a,b=b,a
        self.shell(f"input swipe {x} {a} {x} {b} 950")
        time.sleep(.3)

    def scroll(self, root, reverse=False, short=False):
        v = nodes(root, "call_log_lazy_list")
        if len(v) != 1:
            raise RuntimeError("Call log scroll area unavailable")
        self.swipe(v[0], reverse=reverse, short=short)
        return self.ui()

    def open(self):
        self.shell(f"am start -a android.intent.action.DIAL -p {DIALER}")
        u = self.ui()
        home = nodes(u, "tab_call_history")
        if len(home) != 1:
            raise RuntimeError("Home tab unavailable")
        if not nodes(u, "call_log_lazy_list"):
            self.tap(home[0])
            u = self.ui()
        if not nodes(u, "call_log_lazy_list"):
            raise RuntimeError("Call log unavailable")
        # Starting from an arbitrary prior position could skip newer recordings.
        for _ in range(250):
            filters = nodes(u, "call_log_filter_row")
            if filters:
                all_tabs = [n for n in filters[0].iter("node") if n.get("text") == "All"]
                if len(all_tabs) != 1:
                    raise RuntimeError("All calls filter unavailable")
                if all_tabs[0].get("class") != "android.widget.RadioButton":
                    self.tap(all_tabs[0])
                    u = self.ui()
                    if not nodes(u, "call_log_filter_row"):
                        raise RuntimeError("Could not select All calls")
                return u
            u = self.scroll(u, reverse=True)
        raise RuntimeError("Could not reach top of call history")

    def collapse(self, root, id_):
        row = call_row(root, id_)
        for _ in range(3):
            if row is None or not nodes(row,"call_recording_container"):
                return root
            headers = nodes(row,"call_log_header")
            if len(headers)==1 and self.tap_in_list(headers[0],root,header=True):
                return self.ui()
            root = self.scroll(root, reverse=True, short=True)
            row = call_row(root,id_)
        raise RuntimeError("Expanded row could not be collapsed safely")

    def expected_call_ids(self):
        # Standard call log provider, no private recording paths requested.
        # If shell lacks access, coverage is still reported from visible UI.
        out = self.shell("content query --uri content://call_log/calls --projection _id")
        ids = set(re.findall(r"^Row: \d+ _id=(\d+)",out,re.M))
        return ids or None

    def files(self):
        return set(self.shell("find /sdcard/Download -maxdepth 1 -type f -print").splitlines())

    def back_to_dialer(self):
        for _ in range(3):
            focus = self.shell("dumpsys window").split("mCurrentFocus=",1)[-1].splitlines()[0]
            if DIALER in focus:
                return
            if FILES not in focus and "intentresolver" not in focus:
                raise RuntimeError("Unexpected foreground; stopping")
            self.shell("input keyevent BACK")
            time.sleep(.3)
        raise RuntimeError("Could not return to dialer")

    def share(self, id_, root):
        row = call_row(root, id_)
        if row is None:
            raise RuntimeError("Call row disappeared")
        # A clipped node can have coordinates outside the actual viewport.
        # Move it into view instead of touching the navigation bar.
        for _ in range(8):
            row=call_row(root,id_)
            if row is None:
                raise RuntimeError("Target call row moved outside the viewport")
            share=nodes(row,"playback_share")
            if len(share)==1 and share[0].get("content-desc")=="Share audio file":
                viewport=nodes(root,"call_log_lazy_list")[0]
                if clipped_bounds(share[0],viewport)==tuple(bounds(share[0])):
                    before=self.files()
                    if not self.tap_in_list(share[0],root):
                        raise RuntimeError("Share control clipped")
                    break
            headers=nodes(row,"call_log_header")
            expanded=bool(nodes(row,"call_recording_container"))
            if not expanded and len(headers)==1 and self.tap_in_list(headers[0],root,header=True):
                root=self.ui()
                continue
            viewport=nodes(root,"call_log_lazy_list")[0]
            box=bounds(share[0] if share else (headers[0] if headers else row))
            vb=bounds(viewport)
            root=self.scroll(root,reverse=box[1]<vb[1],short=True)
        else:
            raise RuntimeError("Share audio button not available for this call")
        u = self.ui()
        target = find_download(u)
        if target is None:
            chooser = nodes(u, "chooser_container")
            if len(chooser) != 1:
                raise RuntimeError("Android share chooser not found")
            # Expand the known sharesheet using its header, not another target.
            header = nodes(u, "chooser_header")
            if len(header) != 1:
                raise RuntimeError("Share chooser header not found")
            x1,y1,x2,y2 = bounds(header[0])
            self.shell(f"input swipe {(x1+x2)//2} {y1+15} {(x1+x2)//2} 380 280")
            u = self.ui()
            target = find_download(u)
        if target is None:
            raise RuntimeError("Local Files by Google Download target not found")
        self.tap(target)
        # Verify the exact success message before transferring, not any unrelated file.
        u = self.ui()
        if not any(n.get("text") == "1 file saved to Downloads" for n in u.iter("node")):
            raise RuntimeError("Files did not confirm a single saved file")
        new = self.files() - before
        if len(new) != 1:
            raise RuntimeError("Ambiguous Download change; no file copied")
        return new.pop()

    def pull(self, source, dest):
        run(*self.base, "pull", source, str(dest))
        return self.shell("sha256sum "+shlex.quote(source)).split()[0]

def sha(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def verified(db, store, id_):
    result = db.execute("SELECT sha256, filename FROM recordings WHERE call_id=?", (id_,)).fetchone()
    if not result:
        return False
    name = result[1]
    if not name or pathlib.PurePath(name).name != name or name in {".", ".."}:
        raise ValueError("Invalid archive entry")
    p = paths.private(paths.directory(store, create=False) / name)
    return p.is_file() and sha(p) == result[0]

def audio_suffix(format_name, source):
    formats=set(format_name.split(","))
    if "wav" in formats:
        return ".wav"
    if formats & {"mov","mp4","m4a"}:
        return ".m4a"
    ext=pathlib.PurePosixPath(source).suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,6}",ext):
        raise RuntimeError("Audio extension unavailable for this format")
    return ext

def probe_audio(path):
    info=json.loads(run("ffprobe","-v","error","-select_streams","a:0",
                        "-show_entries","stream=codec_name:format=format_name","-of","json",str(path)))
    if not info.get("streams"):
        raise RuntimeError("No audio stream")
    return info["format"]["format_name"]

def archive(pixel, db, store, id_, description, source):
    store = paths.directory(store, create=False)
    with tempfile.TemporaryDirectory(dir=store) as tmp:
        p = pathlib.Path(tmp) / "audio"
        expected = pixel.pull(source,p)
        with os.fdopen(os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as transfer:
            info = os.fstat(transfer.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
                raise RuntimeError("Unexpected transfer file")
            os.fchmod(transfer.fileno(), 0o600)
        digest = sha(paths.private(p, required=True))
        if digest != expected or not p.stat().st_size:
            raise RuntimeError("Transfer integrity mismatch")
        name = digest+audio_suffix(probe_audio(p),source)
        dest = paths.private(store / name)
        size = p.stat().st_size
        if dest.exists():
            if sha(dest) != digest:
                raise RuntimeError("Existing archive is corrupt")
        else:
            p.replace(dest)
        with db:
            db.execute("INSERT INTO recordings(call_id,description,sha256,filename,bytes,exported_at_utc) VALUES (?,?,?,?,?,datetime('now')) ON CONFLICT(call_id) DO UPDATE SET description=excluded.description,sha256=excluded.sha256,filename=excluded.filename,bytes=excluded.bytes,exported_at_utc=excluded.exported_at_utc",(id_,description,digest,name,size))
        print("Recording archived and SHA256 verified", flush=True)

def init_db(path):
    c = sqlite3.connect(paths.database(path))
    c.execute("CREATE TABLE IF NOT EXISTS recordings(call_id TEXT PRIMARY KEY, description TEXT NOT NULL, sha256 TEXT NOT NULL, filename TEXT NOT NULL, bytes INTEGER NOT NULL CHECK(bytes>0), exported_at_utc TEXT NOT NULL)")
    return c

def scan(pixel, db, store, limit, max_scroll, resume=False, reverse=False, strict_coverage=False):
    root = pixel.ui() if resume else pixel.open()
    if not nodes(root,"call_log_lazy_list"): raise RuntimeError("Resume requires the call log in foreground")
    expected = None if resume else pixel.expected_call_ids()
    done, previous_view, stagnant = 0, None, 0
    seen, marked = set(), set()
    for step in range(max_scroll):
        batch = list(rows(root))
        if not batch:
            raise RuntimeError("No call log rows found; UI changed")
        seen.update(i for i,_,_ in batch)
        marked.update(i for i,h,_ in batch if recorded(h))
        if (step+1)%10 == 0:
            print(f"Scanned {len(seen)} unique rows; {len(marked)} marked recordings; {done} newly archived",flush=True)
        for id_,h,_ in batch:
            if not recorded(h) or verified(db,store,id_):
                continue
            description = h.get("content-desc","")
            source = pixel.share(id_,root)
            archive(pixel,db,store,id_,description,source)
            done += 1
            pixel.back_to_dialer()
            if limit and done >= limit:
                return done,"limit reached"
            root = pixel.collapse(pixel.ui(), id_)
            # Returning from sharing may advance the viewport. Backtrack once
            # before resuming so intervening rows remain eligible.
            root = pixel.scroll(root, reverse=not reverse)
            previous_view, stagnant = None, 0
            break
        else:
            view = tuple(i for i,_,_ in batch)
            stagnant = stagnant+1 if view == previous_view else 0
            previous_view = view
            if stagnant >= 2:
                missing = sum(not verified(db,store,i) for i in marked)
                print(f"Scanned {len(seen)} unique rows; {len(marked)} marked recordings; {missing} missing from archive",flush=True)
                if expected is not None:
                    unseen = expected - seen
                    print(f"System call log: {len(expected)} IDs; UI coverage: {len(expected & seen)}; unobserved: {len(unseen)}",flush=True)
                if missing:
                    raise RuntimeError("Marked recordings remain unarchived; another pass required")
                if expected is not None and unseen:
                    if strict_coverage:
                        raise RuntimeError("System call log contains IDs not individually exposed; complete coverage unverified")
                    return done,"visible history exhausted; system IDs not individually exposed"
                return done,"partial history exhausted" if resume else "visible history exhausted"
            previous_ids={i for i,_,_ in batch}
            next_root=pixel.scroll(root,reverse=reverse)
            next_ids={i for i,_,_ in rows(next_root)}
            # Recover a gap between consecutive viewports without tapping
            # arbitrary elements or silently skipping history.
            if previous_ids and next_ids and not previous_ids & next_ids:
                next_root=pixel.scroll(next_root,reverse=not reverse,short=True)
            root=next_root
    raise RuntimeError("Scan safety limit reached; resume to continue")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", help="authorized ADB device serial")
    parser.add_argument("--device-codename", default="akita",
                        help="expected ro.product.device (default: akita for Pixel 8a)")
    parser.add_argument("--limit",type=int,default=0,help="stop after N new recordings (0=all visible)")
    parser.add_argument("--max-scroll",type=int,default=1000)
    parser.add_argument("--resume-current",action="store_true",help="resume partial scan from current call-log viewport")
    parser.add_argument("--reverse",action="store_true",help="scan toward newer calls; requires --resume-current")
    parser.add_argument("--strict-coverage",action="store_true",help="fail if system call IDs are not independently exposed")
    parser.add_argument("--data-dir",type=pathlib.Path,default=ROOT)
    args = parser.parse_args()
    if args.limit < 0 or args.max_scroll < 1 or (args.reverse and not args.resume_current):
        parser.error("invalid limits")
    os.umask(0o077)
    args.data_dir = paths.directory(args.data_dir)
    store = paths.directory(args.data_dir / "audio")
    path = paths.private(args.data_dir / "export.lock")
    fd = os.open(path, os.O_APPEND | os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with contextlib.closing(init_db(args.data_dir/"recordings.sqlite")) as db:
            done,status=scan(Pixel(args.serial, args.device_codename),db,store,args.limit,args.max_scroll,args.resume_current,args.reverse,args.strict_coverage)
            print(f"Exported {done}; {status}",flush=True)

def cli():
    try:
        main()
    except Exception as exc:
        # Child process exceptions can contain a serial, a phone number or a path.
        print(f"Export stopped ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
