# Worklog

## 2026-12-30: first version

Matthew asked for a right-click Convert menu using the ffmpeg on the PATH, with sensible MP3 and MP4 defaults and a custom
selection.

**Decisions**
- Python and tkinter, nothing to install or build. `pythonw` shows no console.
- Explorer starts one program per selected file. Each leaves a note in `%TEMP%\MediaConverter-inbox`, and whoever gets a
  named lock shows the one window and works through them. `MultiSelectModel=Player` lifts Explorer's 15-file limit.
- The menu is registered per file ending, for this user only. Sound files get MP3 and Custom, without MP4.
- `.ts` is left out (Windows has it as text here: TypeScript).
- MP4 uses the processor (x264), not the NVIDIA card: better quality for the size. The card is a tick box in Custom.
- Results are written as `converting-*.partial` and renamed when finished, so a half-made file never has a real name.
- The program leaves the file's folder at once. Windows looks for programs in the current folder first, so an `ffmpeg.exe`
  in Downloads would otherwise have been run.

**Found on the way**
- The window opens where the mouse often already is, so "stay open while the pointer is over it" could have kept it open for
  good. Only a moving pointer counts now.
- Tk ends the whole program if its objects are cleaned up on another thread. Two ways that could happen: Python's garbage
  collector running on a worker (it's off while a window is up), and a worker outliving a window it held on to (workers now
  get a queue and never a window). `test_background_checks_may_outlive_the_window` kills the old code.

**Checked**
- `tests/run.py`: real conversions to every format and codec, NVIDIA included, and the windows on a hidden desktop.
- `tests/MenuCheck.cs`, against the installed menu: MP4 on an AVI, and MP3 on 20 selected files.
- Uninstalling and installing again.
- Not yet used by hand. See TODO.

Matthew ran `git init`; this version is the first commit. On GitHub, public, as `MatthewCarven/MediaConverter`. Matthew is
thinking about a better name.

## 2026-12-31: licence

MIT, at Matthew's request. The same text as Unnamed Menu's.
