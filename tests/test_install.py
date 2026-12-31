"""What install.py writes, in a corner of the registry that Explorer never looks at.

The menu itself, as Explorer shows it, is MenuCheck.cs's job.
"""

import os
import sys
import unittest
import uuid
import winreg

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import install


class Install(unittest.TestCase):
    def setUp(self):
        self.home = rf"Software\MediaConverterTest-{uuid.uuid4().hex[:8]}"
        self.addCleanup(setattr, install, "CLASSES", install.CLASSES)
        self.addCleanup(install.delete_tree, self.home)
        install.CLASSES = self.home + r"\Classes"

    def read(self, path, name=""):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{install.CLASSES}\\{path}") as key:
            return winreg.QueryValueEx(key, name)[0]

    def items(self, menu):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{install.CLASSES}\\{menu}\\shell") as key:
            return [winreg.EnumKey(key, n) for n in range(winreg.QueryInfoKey(key)[0])]

    def test_menus(self):
        install.install()
        self.assertEqual(self.read(r"SystemFileAssociations\.mkv\shell\MediaConverter", "ExtendedSubCommandsKey"),
                         "MediaConverter.Video")
        video, audio = (self.items(f"MediaConverter.{kind}") for kind in ("Video", "Audio"))
        self.assertEqual(video, ["1mp3", "2mp4", "3custom", "4slice"])
        self.assertEqual(audio, ["1mp3", "3custom"])  # slicing is for videos
        item = r"MediaConverter.Video\shell\4slice"
        self.assertEqual(self.read(item, "MUIVerb"), "Slice...")
        self.assertEqual(self.read(item, "MultiSelectModel"), "Single")
        self.assertEqual(self.read(r"MediaConverter.Video\shell\2mp4", "MultiSelectModel"), "Player")
        self.assertTrue(self.read(item + r"\command").endswith('convert.pyw" slice "%1"'))

    def test_remove_leaves_nothing(self):
        install.install()
        install.remove()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, install.CLASSES + r"\SystemFileAssociations") as key:
            self.assertEqual(winreg.QueryInfoKey(key)[:2], (0, 0))
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, install.CLASSES) as key:
            self.assertEqual(winreg.QueryInfoKey(key)[0], 1)  # only the empty key above


if __name__ == "__main__":
    unittest.main()
