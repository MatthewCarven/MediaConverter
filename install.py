"""Add "Convert" to the right-click menu of sound and video files, or take it away again.

    python install.py
    python install.py --remove

It only writes under HKEY_CURRENT_USER\\Software\\Classes, so it needs no administrator and affects
only you. Run it again after moving this folder or changing Python.
"""

import ctypes
import os
import shutil
import sys
import winreg

import converter

HERE = os.path.dirname(os.path.abspath(__file__))
CLASSES = r"Software\Classes"
VERB = "MediaConverter"

# (order and name, words, what convert.pyw is told, line above it, for several files too)
MP3 = ("1mp3", "MP3", "mp3", False, True)
MP4 = ("2mp4", "MP4", "mp4", False, True)
CUSTOM = ("3custom", "Custom...", "custom", True, True)
# Frame numbers only mean something in one file. Windows still shows the item for several, though.
SLICE = ("4slice", "Slice...", "slice", False, False)
MENUS = {
    "MediaConverter.Video": (converter.VIDEO_EXTS, (MP3, MP4, CUSTOM, SLICE)),
    "MediaConverter.Audio": (converter.AUDIO_EXTS, (MP3, CUSTOM)),
}


def write(path, values):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"{CLASSES}\\{path}") as key:
        for name, value in values.items():
            kind = winreg.REG_DWORD if isinstance(value, int) else winreg.REG_SZ
            winreg.SetValueEx(key, name, 0, kind, value)


def delete_tree(path):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_ALL_ACCESS) as key:
            while True:
                try:
                    child = winreg.EnumKey(key, 0)
                except OSError:
                    break
                delete_tree(f"{path}\\{child}")
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
    except FileNotFoundError:
        pass


def delete_if_empty(path):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            keys, values, _ = winreg.QueryInfoKey(key)
        if not keys and not values:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
    except FileNotFoundError:
        pass


def remove():
    for menu, (extensions, _) in MENUS.items():
        for ext in extensions:
            base = f"{CLASSES}\\SystemFileAssociations\\{ext}"
            delete_tree(f"{base}\\shell\\{VERB}")
            delete_if_empty(f"{base}\\shell")
            delete_if_empty(base)
        delete_tree(f"{CLASSES}\\{menu}")


def install():
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(pythonw):
        sys.exit(f"There's no pythonw.exe beside {sys.executable}.")
    try:
        import tkinter  # noqa: F401  (the windows need it, and some Pythons leave it out)
    except ImportError:
        sys.exit("This Python has no tkinter, which the windows need.")
    for name in ("ffmpeg", "ffprobe"):
        if not shutil.which(name):
            sys.exit(f"{name} isn't on your PATH.")

    remove()  # whatever an older version put there
    icon = os.path.join(HERE, "icon.ico")
    script = os.path.join(HERE, "convert.pyw")
    for menu, (extensions, verbs) in MENUS.items():
        for name, words, mode, line_above, several in verbs:
            # Player: without it Explorer hides the menu when more than 15 files are selected.
            values = {"MUIVerb": words, "MultiSelectModel": "Player" if several else "Single"}
            if line_above:
                values["CommandFlags"] = 0x20
            write(f"{menu}\\shell\\{name}", values)
            write(f"{menu}\\shell\\{name}\\command", {"": f'"{pythonw}" "{script}" {mode} "%1"'})
        for ext in extensions:
            write(f"SystemFileAssociations\\{ext}\\shell\\{VERB}",
                  {"MUIVerb": "Convert", "Icon": icon, "ExtendedSubCommandsKey": menu, "MultiSelectModel": "Player"})


def main():
    removing = "--remove" in sys.argv[1:]
    remove() if removing else install()
    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)  # tell Explorer to look again
    if removing:
        print("Convert is gone from the right-click menu.")
    else:
        count = sum(len(extensions) for extensions, _ in MENUS.values())
        print(f"Convert is on the right-click menu of {count} kinds of file. To take it away: python install.py --remove")


if __name__ == "__main__":
    main()
