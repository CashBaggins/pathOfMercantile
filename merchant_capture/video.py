"""Bounded reads from settled OBS files. No audio or video is written to disk."""
from io import BytesIO
import os
from pathlib import Path
import subprocess
import struct

import numpy as np


def run(args, data=None, timeout=65):
    flags = (
        subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
        if os.name == "nt"
        else 0
    )
    result = subprocess.run(
        args,
        input=data,
        capture_output=True,
        creationflags=flags,
        env=dict(os.environ, OMP_THREAD_LIMIT="1"),
        timeout=timeout,
    )
    if result.returncode:
        raise ValueError(f"{Path(args[0]).name} failed ({result.returncode})")
    return result.stdout


def _atom(f, lo, hi, code):
    while lo + 8 <= hi:
        f.seek(lo)
        size, tag = struct.unpack(">I4s", f.read(8))
        if size == 1:
            (size,) = struct.unpack(">Q", f.read(8))
        if size < f.tell() - lo or lo + size > hi:
            raise ValueError("broken MP4 box")
        if tag == code:
            return f.tell(), lo + size
        lo += size
    raise KeyError(code)


def keyframes(path):
    """Use OBS remux sample tables instead of streaming gigabytes to skip P/B frames.

    Supported format is a single leading 1080p AVC video track
    with four-byte NAL lengths. Offsets are relative to the first video PTS.
    Unsupported containers defer to a supplied index or explicit timed windows.
    """
    with path.open("rb") as f:
        a, b = _atom(f, 0, path.stat().st_size, b"moov")
        a, b = _atom(f, a, b, b"trak")
        if b - a > 128 * 1024**2:
            raise ValueError("oversize index")
        buf = BytesIO(f.read(b - a))
    a, b = 0, b - a
    for tag in (b"mdia", b"minf", b"stbl"):
        a, b = _atom(buf, a, b, tag)
        if tag == b"mdia":
            _atom(buf, a, b, b"mdhd")
            h = buf.read(32)
            scale = int.from_bytes(h[12:16] if h[0] == 0 else h[20:24], "big")

    def box(tag):
        start, end = _atom(buf, a, b, tag)
        return buf.read(end - start)

    def ints(tag, dtype=">u4", offset=8):
        return np.frombuffer(box(tag), dtype, offset=offset).astype(np.int64)

    stsd = box(b"stsd")
    if (
        stsd[12:16] != b"avc1"
        or struct.unpack(">HH", stsd[40:44]) != (1920, 1080)
        or b"avcC" not in stsd
    ):
        raise ValueError("unsupported layout or codec")
    avc = stsd[stsd.index(b"avcC") + 4 :]
    if avc[4] & 3 != 3:
        raise ValueError("unexpected NAL size")
    header = bytearray()
    pos = 6
    for group in range(2):
        count = avc[pos - 1] if group else avc[pos - 1] & 31
        for _ in range(count):
            n = int.from_bytes(avc[pos : pos + 2], "big")
            pos += 2
            header.extend(b"\x00\x00\x00\x01" + avc[pos : pos + n])
            pos += n
        pos += 1
    sizes = ints(b"stsz", offset=12)
    try:
        chunks = ints(b"co64", ">u8")
    except KeyError:
        chunks = ints(b"stco")
    sc = ints(b"stsc").reshape(-1, 3)
    repeats = np.repeat(sc[:, 1], np.diff(np.r_[sc[:, 0], len(chunks) + 1]))
    if not len(sizes) or sum(repeats) != len(sizes) or not scale:
        raise ValueError("inconsistent video table")
    starts = np.cumsum(repeats) - repeats
    cumulative = np.cumsum(sizes) - sizes
    offsets = np.repeat(chunks - cumulative[starts], repeats) + cumulative
    keys = ints(b"stss") - 1
    if not len(keys) or keys[0] != 0 or keys[-1] >= len(sizes):
        raise ValueError("incomplete keyframe table")
    timing = ints(b"stts").reshape(-1, 2)
    if timing[:, 0].sum() != len(sizes):
        raise ValueError("inconsistent timing table")
    intervals = np.repeat(timing[:, 1], timing[:, 0])
    pts = (np.cumsum(intervals) - intervals)[keys]
    try:
        counts, delays = ints(b"ctts").reshape(-1, 2).T
        if box(b"ctts")[0] == 1:
            delays = delays.astype(np.int32)
        if sum(counts) != len(sizes):
            raise ValueError("incomplete composition table")
        pts = pts + np.repeat(delays, counts)[keys]
    except KeyError:
        pass
    if np.any(np.diff(pts) <= 0):
        raise ValueError("nonmonotonic keyframe time")
    return list(
        zip(
            ((pts - pts[0]) / scale).tolist(),
            offsets[keys].tolist(),
            sizes[keys].tolist(),
        )
    ), bytes(header)


def decode_keys(path, header, rows, ffmpeg="ffmpeg"):
    if not 1 <= len(rows) <= 16:
        raise ValueError("use small batches")
    payload = bytearray()
    with path.open("rb") as f:
        for _, offset, n in rows:
            if not 0 < n < 8_000_000:
                raise ValueError("unsafe sample size")
            f.seek(offset)
            sample = f.read(n)
            payload.extend(header)
            i = 0
            while i + 4 <= n:
                length = int.from_bytes(sample[i : i + 4], "big")
                if not length or i + 4 + length > len(sample):
                    raise ValueError("short packet")
                payload.extend(b"\x00\x00\x00\x01")
                payload.extend(sample[i + 4 : i + 4 + length])
                i += length + 4
            if i != n:
                raise ValueError("bad packet")
    out = run(
        [
            ffmpeg,
            "-v",
            "error",
            "-threads",
            "1",
            "-filter_threads",
            "1",
            "-f",
            "h264",
            "-i",
            "pipe:0",
            "-fps_mode",
            "passthrough",
            "-pix_fmt",
            "gray",
            "-f",
            "rawvideo",
            "pipe:1",
        ],
        payload,
    )
    return np.frombuffer(out, np.uint8).reshape(len(rows), 1080, 1920)


def window(path, lo, hi, *, earnings, fps, ffmpeg="ffmpeg"):
    """Nearest frame observations at fixed sample centres, up to 8 s per job."""
    if not (0 <= lo < hi <= lo + 8.001 and 1 <= fps <= 8):
        raise ValueError("window bounds")
    if earnings:
        vf = "split=2[l][r];[l]crop=660:810:0:0[a];[r]crop=660:280:1260:582[b];[a][b]vstack"
        shape = (1090, 660, 3)
    else:
        vf = "crop=1260:600:660:246"
        shape = (600, 1260)
    pix = "bgr24" if earnings else "gray"
    raw = run(
        [
            ffmpeg,
            "-v",
            "error",
            "-nostdin",
            "-threads",
            "2",
            "-ss",
            str(lo),
            "-t",
            str(hi - lo),
            "-i",
            str(path),
            "-an",
            "-sn",
            "-filter_complex_threads",
            "1",
            "-filter_complex",
            f"[0:v]fps={fps},{vf},format={pix}[out]",
            "-map",
            "[out]",
            "-threads",
            "1",
            "-f",
            "rawvideo",
            "pipe:1",
        ]
    )
    samples = np.frombuffer(raw, np.uint8).reshape((-1,) + shape)
    if (
        len(samples) != round((hi - lo) * fps)
        and abs(len(samples) - (hi - lo) * fps) > 0.51
    ):
        raise ValueError("incomplete window")
    for i, frame in enumerate(samples):
        yield lo + (i + 0.5) / fps, frame
