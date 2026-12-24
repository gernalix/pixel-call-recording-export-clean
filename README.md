# Pixel call recording export

Export recordings already available in the Google Phone app through Android’s share interface. The exporter uses an authorized ADB connection, Files by Google and FFprobe on Linux. It saves audio and a SQLite index on the local machine. Use it only for recordings you are authorized to keep.

1. Install Python 3.11 or newer, ADB and FFprobe.
2. Connect an unlocked Pixel through USB. Authorize the computer on the device and open the Google Phone app. Use the primary Android user.
3. Run a small export first.

```sh
python3 export_calls.py --limit 1
```

The default Android codename is `akita` for Pixel 8a. Use `--device-codename` for another device if its Google Phone and Files interfaces are compatible. With multiple authorized devices, pass `--serial`. Run `python3 export_calls.py --help` for scroll limits, resuming and coverage verification.

By default the archive goes under `~/.local/share/pixel-call-recording-export`. Keep it outside Git. Audio, contact names, call metadata and the database are private.

Run `python3 -B -m unittest -v test_export_calls` for tests using simulated ADB output, screens and calls. GitHub Actions also checks the command-line interface, workflows and source. Real-device compatibility depends on Android and app versions.
