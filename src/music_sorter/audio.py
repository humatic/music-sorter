"""Tells whether two files hold exactly the same audio, whatever their tags are."""

import hashlib
import os

from mutagen.ogg import OggPage
from mutagen.ogg import error as OggError


def audio_hash(path):
    """A hash of the audio data only. Raises ValueError if there is none to be found."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        start = _after_id3(f)
        f.seek(start)
        magic = f.read(16)
        if magic[:4] == b"OggS":
            return _ogg(f, start)
        if magic[:4] == b"fLaC":
            parts = _flac(f, start + 4, size)
        elif magic[:4] == b"RIFF" and magic[8:12] == b"WAVE":
            parts = _chunks(f, start + 12, size, "little", (b"fmt ", b"data"))
        elif magic[:4] == b"FORM" and magic[8:11] == b"AIF":
            parts = _chunks(f, start + 12, size, "big", (b"COMM", b"SSND"))
        elif magic[4:8] == b"ftyp":
            parts = _mp4(f, start, size)
        elif magic == bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c"):  # WMA
            f.seek(start + 16)
            parts = [(start + int.from_bytes(f.read(8), "little"), size)]
        else:  # MP3, WavPack, Monkey's Audio, Musepack: tags are only at the ends
            parts = [(start, _before_tags(f, start, size))]
        digest, total = hashlib.blake2b(digest_size=20), 0
        for begin, end in parts:
            f.seek(begin)
            left = min(end, size) - begin
            while left > 0:
                data = f.read(min(left, 1 << 20))
                if not data:
                    break
                digest.update(data)
                total += len(data)
                left -= len(data)
    if not total:
        raise ValueError("no audio data found")
    return digest.hexdigest()


def _after_id3(f):
    at = 0
    while True:
        f.seek(at)
        head = f.read(10)
        if len(head) < 10 or head[:3] != b"ID3":
            return at
        length = 0
        for byte in head[6:]:
            length = length << 7 | byte & 0x7F
        at += 10 + length + (10 if head[5] & 0x10 else 0)


def _before_tags(f, start, end):
    """Where the audio stops: before any ID3v1 and APEv2 tags at the end."""
    while True:
        f.seek(max(start, end - 128))
        if end - start >= 128 and f.read(3) == b"TAG":
            end -= 128
            continue
        f.seek(max(start, end - 32))
        foot = f.read(32)
        if len(foot) == 32 and foot[:8] == b"APETAGEX":
            length = int.from_bytes(foot[12:16], "little")
            length += 32 if foot[23] & 0x80 else 0  # it has a header as well
            if 32 <= length <= end - start:
                end -= length
                continue
        return end


def _flac(f, at, size):
    parts, last = [], False
    while not last:
        f.seek(at)
        head = f.read(4)
        if len(head) < 4:
            raise ValueError("damaged FLAC file")
        last, length = head[0] & 0x80, int.from_bytes(head[1:], "big")
        if head[0] & 0x7F == 0:  # STREAMINFO
            parts.append((at + 4, at + 4 + length))
        at += 4 + length
    if at >= size:
        raise ValueError("no audio data found")
    return [*parts, (at, size)]


def _chunks(f, at, size, order, wanted):
    parts, names = [], set()
    while at + 8 <= size:
        f.seek(at)
        name, length = f.read(4), int.from_bytes(f.read(4), order)
        if name in wanted:
            names.add(name)
            parts.append((at + 8, at + 8 + length))
        at += 8 + length + length % 2
    if names != set(wanted):
        raise ValueError("no audio data found")
    return parts


def _mp4(f, at, size):
    parts = []
    while at + 8 <= size:
        f.seek(at)
        length, name, head = int.from_bytes(f.read(4), "big"), f.read(4), 8
        if length == 1:
            length, head = int.from_bytes(f.read(8), "big"), 16
        elif length == 0:
            length = size - at
        if length < head:
            raise ValueError("damaged MP4 file")
        if name == b"mdat":
            parts.append((at + head, at + length))
        at += length
    return parts


def _ogg(f, at):
    """Tagging renumbers the pages, so compare the packets. The second one is the tags."""
    f.seek(at)
    digest, count, partial = hashlib.blake2b(digest_size=20), {}, {}

    def packet(serial):
        data = partial.pop(serial)
        n = count[serial] = count.get(serial, 0) + 1
        if n != 2:
            digest.update(b"%d:" % len(data) + data)

    while True:
        try:
            page = OggPage(f)
        except EOFError:
            break
        except OggError as e:
            raise ValueError(f"damaged Ogg file: {e}")
        for n, data in enumerate(page.packets):
            if n or not page.continued:
                partial[page.serial] = b""
            partial[page.serial] = partial.get(page.serial, b"") + data
            if n < len(page.packets) - 1 or page.complete:
                packet(page.serial)
    for serial in list(partial):
        packet(serial)
    if max(count.values(), default=0) < 3:
        raise ValueError("no audio data found")
    return digest.hexdigest()
