# To do

## For Matthew
- [ ] Slice: once it's merged, run `python install.py` in the main folder, or the menu won't have it.
- [ ] Slice: is it on the menu for one video, and gone when several are selected? Only the registry entries are tested.
- [ ] Slice: try it on a real phone clip and a real film. So far only made-up clips have been sliced.
- [ ] Use it by hand: MP3, MP4 and Custom on real files. So far only tests have.
- [ ] A real HDR video (phone or 4K film) to MP4: do the colours look right? Only a made-up one has been tried.

## Ideas, not started
- GIF, as a source and as a result.
- Convert on a folder: everything inside it.
- Cancelling one file out of a list, rather than all of them.

Slicing, kept basic on purpose:
- Several slices of one video in one go, each its own file or joined together.
- A slider under each picture, or typing a time, to get to the right place quicker in a long video.
- Slicing without encoding, at the nearest keyframes, for speed.
- Only the sound of a slice, and Custom's other choices (codec, size, NVIDIA).
- A subtitle already on screen when the slice begins: ffmpeg drops it, so it would need shortening beforehand.
