# music-sorter

Identify, review, tag and file a messy music collection. Your original files are only ever read;
everything is written to a separate library folder.

## Install

You need [uv](https://docs.astral.sh/uv/), [just](https://just.systems/) and `fpcalc` (Chromaprint):

```bash
brew install chromaprint                  # Mac
sudo apt install libchromaprint-tools     # Linux
```

Then, from this folder:

```bash
just install
```

## Run

Get a free [AcoustID application key](https://acoustid.org/new-application), then save it and check
your setup:

```bash
music-sort check --key YOURKEY
```

The key is saved as plain text in `~/.music-sorter/config.json`, so you only give it once. To keep it
out of that file, set the `ACOUSTID_KEY` environment variable instead.

Choose where your library goes. This is saved too, in the same file:

```bash
music-sort check -l ~/Music
```

Then fill it from a folder of unsorted files, which must be outside the library:

```bash
music-sort run ~/Downloads/unsorted
```

To use another library for one run, add `-l FOLDER`. That doesn't change the default.

Files are identified in the background, and each one comes up for review as soon as it is ready. Press
Enter to accept a match, or `r` to send it back for another try, with a hint if you have one. Quit at any
time; the same command carries on where you left off. The keys are at the bottom of the screen, and `?` explains them.

Each song is copied, tagged and filed as soon as you accept it, and `z` undoes that. A song moves to its
artist's or album's own folder once there are enough songs for one.

Files that fail are tried again. If some still don't work, you get a clear notice at the end, and a list in
`~/.music-sorter/failed.txt`. Run the same command again to retry them.

To check that everything arrived:

```bash
music-sort verify ~/Downloads/unsorted
```

This compares the audio of every song with its copy in the library, byte for byte, and checks the tags. It
says VERIFIED only if every song passes, and lists anything that isn't in the library, such as songs you skipped.
To review a skipped song again, use `music-sort run FILE --rescan`.

`run` does two steps at once. To do them apart, use `music-sort scan` to identify files unattended, such as
overnight, and `music-sort review` to go through them later.

See `music-sort --help` for all options.

## AI

If [Ollama](https://ollama.com/) is running, a local model reads every file's name and tags, and checks
every match. A match only counts as strong if the sound, the names and the AI all agree.

```bash
ollama pull gemma4:12b
music-sort check --model gemma4:12b
```

`check` shows how accurately and how fast the model reads a few messy names, so you can compare models.
The last one you give is remembered. Use `--ai off` to do without.

## If it is slow

While it works, you see which service each file is waiting for, and at the end the average time spent on
each. MusicBrainz allows one request per second, so a few seconds per file is normal.

## Where things are kept

Settings, progress and caches are in `~/.music-sorter`. `cache.db` only saves repeated lookups, so you can
delete it; `state.db` holds what you have reviewed. Files are recognized by their contents: exact copies
are only identified and filed once, and moving or renaming a file doesn't lose your progress.

## Develop

```bash
just setup    # create the environment
just check    # lint and test
just fmt      # fix formatting
```
