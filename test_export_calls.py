import tempfile,unittest,sqlite3,pathlib,hashlib
from unittest.mock import patch
import export_calls as e
class ExportTests(unittest.TestCase):
    def test_ui_rows(self):
        root=e.parse_ui('''<?xml version="1.0"?><hierarchy><node resource-id="com.google.android.dialer:id/call_log_item_7"><node resource-id="com.google.android.dialer:id/call_log_header" content-desc="Incoming, In call recording"/></node></hierarchy>''')
        i,h,_=next(e.rows(root))
        self.assertEqual(i,"7")
        self.assertTrue(e.recorded(h))
    def test_share_target_exact(self):
        root=e.ET.fromstring('<hierarchy><node resource-id="x:id/item"><node text="Files by Google"/><node text="Download"/></node><node resource-id="x:id/item"><node text="Drive"/><node text="Download"/></node></hierarchy>')
        self.assertEqual(e.find_download(root),root[0])
    def test_dedup_and_corruption(self):
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d); db=e.init_db(root/"index.sqlite")
            p=root/"a.m4a"; p.write_bytes(b"audio"); p.chmod(0o600)
            db.execute("INSERT INTO recordings VALUES (?,?,?,?,?,?)",("1","test",e.sha(p),p.name,5,"now"));db.commit()
            self.assertTrue(e.verified(db,root,"1"))
            self.assertFalse(e.verified(db,root,"2"))
            p.write_bytes(b"corrupted")
            self.assertFalse(e.verified(db,root,"1")); db.close()
    def test_scan_scrolls_after_multiple_exports(self):
        def view(ids):
            r=e.ET.Element("hierarchy")
            e.ET.SubElement(r,"node",{"resource-id":"x:id/call_log_lazy_list"})
            for i in ids:
                n=e.ET.SubElement(r,"node",{"resource-id":f"x:id/call_log_item_{i}"})
                e.ET.SubElement(n,"node",{"resource-id":"x:id/call_log_header","content-desc":"In call recording"})
            return r
        class FakePixel:
            index=0
            views=[view(["1","2","3"]),view(["4"])]
            def expected_call_ids(self): return {"1","2","3","4"}
            def collapse(self,r,i): return r
            def open(self): return self.ui()
            def ui(self): return self.views[self.index]
            def share(self,i,r): return i
            def back_to_dialer(self): pass
            def scroll(self,r,reverse=False,short=False):
                if not reverse: self.index=1
                return self.ui()
        visited=set()
        def archive(pixel,db,store,i,desc,source): visited.add(i)
        with patch.object(e,"archive",archive),patch.object(e,"verified",lambda db,store,i:i in visited):
            count,status=e.scan(FakePixel(),None,None,0,20)
        self.assertEqual(count,4)
        self.assertEqual(status,"visible history exhausted")
    def test_expanded_row_without_visible_header(self):
        before=e.ET.fromstring('<hierarchy><node resource-id="x:id/call_log_lazy_list" bounds="[0,0][100,300]"/><node resource-id="x:id/call_log_item_1"><node resource-id="x:id/call_log_header" content-desc="In call recording"/></node></hierarchy>')
        expanded=e.ET.fromstring('<hierarchy><node resource-id="x:id/call_log_lazy_list" bounds="[0,0][100,300]"/><node resource-id="x:id/call_log_item_1"><node resource-id="x:id/playback_share" content-desc="Share audio file" bounds="[5,5][65,65]"/></node></hierarchy>')
        chooser=e.ET.fromstring('<hierarchy><node resource-id="x:id/item"><node text="Files by Google"/><node text="Download"/></node></hierarchy>')
        saved=e.ET.fromstring('<hierarchy><node text="1 file saved to Downloads"/></hierarchy>')
        class FakePixel:
            stages=iter([expanded,chooser,saved])
            entries=iter([set(),{"/sdcard/Download/one.m4a"}])
            def ui(self): return next(self.stages)
            def tap(self,n,header=False): pass
            def tap_in_list(self,n,r,header=False): return True
            def files(self): return next(self.entries)
        self.assertEqual(e.Pixel.share(FakePixel(),"1",before),"/sdcard/Download/one.m4a")
    def test_swipe_does_not_start_on_player(self):
        calls=[]
        class Shell:
            def shell(self,c): calls.append(c)
        n=e.ET.fromstring('<node bounds="[0,289][1080,2168]"/>')
        with patch.object(e.time,"sleep"):
            e.Pixel.swipe(Shell(),n)
        self.assertEqual(calls[0].split()[2],"55")
    def test_clipped_header_never_taps_navigation(self):
        viewport=e.ET.fromstring('<node bounds="[0,289][1080,2168]"/>')
        header=e.ET.fromstring('<node bounds="[64,2140][1016,2267]"/>')
        self.assertEqual(e.clipped_bounds(header,viewport),(64,2140,1016,2168))
        offscreen=e.ET.fromstring('<node bounds="[64,2168][1016,2295]"/>')
        self.assertIsNone(e.clipped_bounds(offscreen,viewport))
    def test_audio_suffix_matches_container(self):
        self.assertEqual(e.audio_suffix("wav","existing.m4a"),".wav")
        self.assertEqual(e.audio_suffix("mov,mp4,m4a,3gp,3g2,mj2","export.m4a"),".m4a")
        self.assertEqual(e.audio_suffix("mp3","export.MP3"),".mp3")
class StorageTests(unittest.TestCase):
    def test_external_only_before_creating_database(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            (root / ".git").write_text("gitdir: elsewhere")
            with self.assertRaises(ValueError):
                e.init_db(root / "private" / "data.sqlite")
            self.assertFalse((root / "private").exists())

    def test_lockdown_and_reopen(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            path = root / "data.sqlite"
            with e.contextlib.closing(e.init_db(path)) as db:
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                db.execute("INSERT INTO recordings VALUES ('7','example','abc','x',1,'now')")
                db.commit()
            with e.contextlib.closing(e.init_db(path)) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM recordings").fetchone()[0], 1)
            (root / "data.sqlite-wal").symlink_to(root / "missing")
            with self.assertRaises(ValueError):
                e.init_db(path)

    def test_invalid_archive_entry(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d)
            with e.contextlib.closing(e.init_db(root / "data.sqlite")) as db:
                db.execute("INSERT INTO recordings VALUES ('7','test','abc','../out',1,'now')")
                with self.assertRaises(ValueError):
                    e.verified(db, root, "7")
                db.execute("UPDATE recordings SET filename='x'")
                (root / "x").symlink_to(root / "other")
                with self.assertRaises(ValueError):
                    e.verified(db, root, "7")

    def test_only_aggregate_output(self):
        import io

        class Fixture:
            def pull(self, source, dest):
                dest.write_bytes(b"synthetic")
                dest.chmod(0o644)
                return e.sha(dest)

        output = io.StringIO()
        with tempfile.TemporaryDirectory() as d, e.contextlib.redirect_stdout(output):
            root = pathlib.Path(d)
            with e.contextlib.closing(e.init_db(root / "data.sqlite")) as db:
                with patch.object(e, "probe_audio", return_value="wav"):
                    e.archive(Fixture(), db, root, "sample-id", "sample-title", "sample-file")
                self.assertTrue(e.verified(db, root, "sample-id"))
                self.assertEqual(next(root.glob("*.wav")).stat().st_mode & 0o777, 0o600)
        self.assertNotIn("sample-", output.getvalue())
        with patch.object(e, "main", side_effect=RuntimeError("sample-secret")):
            with e.contextlib.redirect_stderr(output):
                self.assertEqual(e.cli(), 1)
        self.assertNotIn("sample-", output.getvalue())


class DeviceSelectionTests(unittest.TestCase):
    def test_selects_an_authorized_device_and_verifies_its_model(self):
        def adb(*args, **kwargs):
            if args == ("adb", "devices", "-l"):
                return "List of devices attached\nUNAUTHORIZED unauthorized\nDEMO device product:demo"
            if args[-1] == "getprop ro.product.device":
                self.assertEqual(args[:3], ("adb", "-s", "DEMO"))
                return "demo"
            if args[-1] == "am get-current-user":
                return "0"
            self.fail(f"Unexpected stubbed command {args[-1]}")

        with patch.object(e, "run", side_effect=adb), patch.object(e.Pixel, "unlocked"):
            self.assertEqual(e.Pixel(model="demo").base[-1], "DEMO")
            with self.assertRaises(RuntimeError):
                e.Pixel("UNAUTHORIZED", "demo")
            with self.assertRaises(RuntimeError):
                e.Pixel("DEMO", "another-device")

if __name__ == "__main__":
    unittest.main()
