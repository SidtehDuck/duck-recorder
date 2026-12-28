# Duck Recorder

A small window with four buttons that records a MIDI keyboard into [LMMS](https://lmms.io): Start, Pause, Discard, Done.

- Three parts: left hand, right hand, bass.
- The first part you record sets the tempo from how fast you play. No click needed.
- The next parts are played over the song, looping, after 8 clicks.
- Done snaps your notes to the grid, puts them in the song and reloads it in the same LMMS window. Chords work.
- Every take is also saved as raw notes, and the song as it was before the last take is kept.

## Needs

- Linux
- LMMS 1.2.2
- Python 3 with PyQt6 (including QtMultimedia), numpy and python-gobject
- at-spi2-core, alsa-utils, ffmpeg

On Arch: `sudo pacman -S lmms python-pyqt6 qt6-multimedia python-numpy python-gobject at-spi2-core alsa-utils ffmpeg`

## Run

1. Open LMMS once, finish its first-run setup, pick ALSA-Sequencer as the MIDI interface, and close it.
2. Plug in and switch on the keyboard.
3. `python3 recorder.py`

Options:

- `--songs DIR`: where songs go (default `~/Music/duck-recorder`). Takes are in `takes/`, the backup in `backup/`.
- `--midi NAME`: which keyboard, if the first hardware MIDI input is the wrong one. `aconnect -i` lists them.

## Limits

- Linux only.
- LMMS 1.2 has no remote control, so the recorder presses LMMS's own buttons through the desktop's accessibility layer. Let the recorder start LMMS, and close any dialog LMMS has open.
- Tested with one keyboard, a Yamaha PSR-E373, on Arch Linux.
- Velocity is not kept: every note has the same loudness.

## Who made it

Built with AI: Claude wrote the code, under Sid's direction.

MIT licence.
