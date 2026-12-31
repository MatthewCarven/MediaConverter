"""What the right-click menu starts: convert.pyw mp3|mp4|custom|slice FILE...

Explorer starts one of these per selected file, all at once. Each leaves a note of its file in an
inbox folder, and the first to take the lock opens the window and works through the inbox. The
rest just leave.
"""

import ctypes
import hashlib
import json
import os
import sys
import tempfile
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
# Explorer starts us inside the file's own folder. Leave it: Windows looks for programs in the
# current folder first, so an ffmpeg.exe sitting in Downloads would be run instead of yours.
os.chdir(HERE)

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateMutexW.restype = ctypes.c_void_p
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
kernel32.ReleaseMutex.argtypes = [ctypes.c_void_p]


class Inbox:
    STALE = 120  # seconds; older notes are left over from a crash, not something just clicked

    def __init__(self, folder):
        self.folder = folder
        os.makedirs(folder, exist_ok=True)
        key = hashlib.sha256(os.path.normcase(folder).encode()).hexdigest()[:16]
        self._mutex = kernel32.CreateMutexW(None, False, f"Local\\MediaConverter-{key}")

    def post(self, mode, files):
        name = os.path.join(self.folder, uuid.uuid4().hex)
        with open(name + ".tmp", "w", encoding="utf-8") as f:
            json.dump({"mode": mode, "files": files}, f)
        os.replace(name + ".tmp", name + ".json")

    def _notes(self):
        return [e for e in os.scandir(self.folder) if e.name.endswith(".json")]

    def empty(self):
        return not self._notes()

    def take(self):
        """Everything that has arrived, as [(mode, file)], in file name order."""
        got = []
        for entry in self._notes():
            try:
                fresh = time.time() - entry.stat().st_mtime < self.STALE
                with open(entry.path, encoding="utf-8") as f:
                    note = json.load(f)
                os.remove(entry.path)
            except (OSError, ValueError):
                continue  # still being written or scanned; it'll be there next time
            if fresh:
                got += [(note["mode"], path) for path in note["files"]]
        return sorted(got, key=lambda item: item[1].lower())

    def claim(self):
        return kernel32.WaitForSingleObject(self._mutex, 0) in (0, 0x80)  # ours, or its owner died

    def release(self):
        kernel32.ReleaseMutex(self._mutex)


def main():
    if len(sys.argv) < 3 or sys.argv[1] not in ("mp3", "mp4", "custom", "slice"):
        raise SystemExit("Usage: convert.pyw mp3|mp4|custom|slice FILE...")
    state = os.environ.get("MEDIA_CONVERTER_STATE")  # the tests use one of their own
    inbox = Inbox(os.path.join(state or tempfile.gettempdir(), "MediaConverter-inbox"))
    inbox.post(sys.argv[1], [os.path.abspath(p) for p in sys.argv[2:]])
    # Look again after letting go of the lock: a file posted while the window was closing found
    # the lock taken and left it to us.
    while not inbox.empty() and inbox.claim():
        try:
            import app
            app.run(inbox, os.path.join(state or HERE, "last-custom.json"))
        finally:
            inbox.release()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        ctypes.windll.user32.MessageBoxW(None, traceback.format_exc(), "Media Converter", 0x10)
        raise
