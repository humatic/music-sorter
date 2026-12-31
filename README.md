# music-sorter

[![Check](https://github.com/humatic/music-sorter/actions/workflows/check.yml/badge.svg?branch=main)](https://github.com/humatic/music-sorter/actions/workflows/check.yml)

Turn a folder of badly named music files into a tidy, tagged library.

```
Before                                        After
unsorted/                                     Music/
  03_-_daft_punk_-_one_more_time_(HQ).mp3       Daft Punk/2001 - Discovery/
  track07.mp3                                     01 - Daft Punk - One More Time.mp3
  Aerodynamic (1).mp3                             02 - Daft Punk - Aerodynamic.mp3
  queen radio gaga.mp3                            03 - Daft Punk - Digital Love.mp3
                                                Various Artists/
                                                  Queen - Radio Ga Ga.mp3
```

Songs are recognized by their sound as well as their names, and you confirm each match. Three songs from
an album, or by an artist, earn a folder of their own; the rest go in `Various Artists`. Your original
files are never changed: the library is a separate copy.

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

Files are identified in the background, and come up for review as soon as they are ready. Press
Enter to accept a match, or `r` to send it back for another try, with a hint if you have one. Quit at any
time; the same command carries on where you left off. The keys are at the bottom of the screen, and `?` explains them.

Each song is copied, tagged and filed as soon as you accept it, and `z` undoes that.

## Songs that you have twice

If a song that you accept seems to be in your library already, you choose what to keep: one, the other or
both. The files are shown with their length, quality and folder, and `p` plays them. This happens if they
are the same recording, or if they have the same artist and title. If you keep both and they would have the
same name, the later one gets a `(2)`.

You aren't asked about exact copies, which are filed once, or about a song that is on two albums that you
have, as both albums keep theirs. Add `--keep-duplicates` to keep everything without being asked.

## Your own tags and folders

Songs that were in one folder, under one album, are compared with MusicBrainz together and offered as one
list. The release that explains most of them is used for all, so an album stays on one edition, and a song
that is better known from a greatest hits stays where you had it. An album that MusicBrainz doesn't have is
kept as it is.

Every tag is then decided by itself:

- **Missing** ones are filled in. The same goes for cover art.
- **Likely errors** are fixed, such as `Led Zepplin`, if the sound or the rest of the album agrees.
- **Clearly different** titles, artists and albums are kept, and marked with a `?` for you to look at. Press
  `t` to use the names from MusicBrainz instead, or `a` for the name of the album.
- **Genres** are replaced if people on MusicBrainz voted for something else. Yours is kept if it is a fair
  description, such as Rock for alternative rock, or if there are hardly any votes.

The list shows what changes for each song. Songs with a `?` come up by themselves after you accept the rest;
press Space to accept them with the others.

An album comes up for review when all its songs are identified. Other songs do so one by one.

Services such as MusicBrainz are often too busy to answer a request. It is then tried again after a while,
as the other files carry on. If nothing gets through at all, everything waits, for up to 30 seconds at a
time. After 10 minutes of that, the run stops and tells you.

Files that fail are tried again. If some still don't work, you get a clear notice at the end, and a list in
`~/.music-sorter/failed.txt`. Run the same command again to retry them.

To check that everything arrived:

```bash
music-sort verify ~/Downloads/unsorted
```

This compares the audio of every song with its copy in the library, byte for byte, and checks the tags. It
says VERIFIED only if every song passes, and lists anything that isn't in the library, such as songs you skipped.
To review a skipped song again, use `music-sort run FILE --rescan`.

## Songs that got separated from their album

A song is often on several releases, so one from your copy of an album may end up on a greatest hits, in
another artist's folder or in `Various Artists`. Once your library is filled, look for such songs with:

```bash
music-sort albums
```

It shows the albums that miss some songs, with the songs elsewhere in your library that seem to belong to
them. Those that were in the same folder or had the album in their tags before are ticked. Press Enter to
move the ticked songs, or `x` to leave them all. As always, `z` undoes it.

This uses the songs that you have already accepted, and the track lists saved while scanning, so there is no
need to scan again. Add `--dry-run` to only list what it finds. Songs that you leave where they are aren't
offered again, unless you add `--rescan`.

## Other commands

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

## Where things are kept

Settings and progress are in `~/.music-sorter`. Files are recognized by their contents, so exact copies are
only filed once, and moving or renaming a file doesn't lose your progress.

## Develop

```bash
just setup    # create the environment
just check    # lint and test
just fmt      # fix formatting
```

The version comes from the latest git tag. To release one:

```bash
git tag v1.0.0
git push origin v1.0.0
```

## License

[MIT](LICENSE)
