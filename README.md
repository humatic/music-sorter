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

The key is saved as plain text in `~/.music_sorter.json`, so you only give it once. To keep it out of
that file, set the `ACOUSTID_KEY` environment variable instead.

Scan, review and build a library:

```bash
music-sort run ~/Music -l ~/Sorted
```

See `music-sort --help` for the individual steps and options. If [Ollama](https://ollama.com/) is
running, it is used to decipher messy file names.

## Develop

```bash
just setup    # create the environment
just check    # lint and test
just fmt      # fix formatting
```
