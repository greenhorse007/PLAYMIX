"""PLAYMIX engine: plays one file on several earphones in sync and
decodes video frames with FFmpeg. No UI code in this file."""

import os
import queue
import shutil
import subprocess
import sys
import threading
import time

import numpy as np
import sounddevice as sd

BLOCK = 2048              # frames per audio chunk
AUDIO_QUEUE = 40          # buffered chunks per earphone
VIDEO_QUEUE = 24          # buffered video frames
WARMUP_SEC = 3            # ignore the first seconds when measuring decoder lag
RATE_OPTIONS = (48000, 44100, 32000, 22050, 16000, 8000)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def find_tool(name):
    local = os.path.join(app_dir(), name + ".exe")
    if os.path.exists(local):
        return local
    return shutil.which(name)


def _run(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=20,
                          creationflags=NO_WINDOW).stdout


def _even(x):
    return max(2, int(x) // 2 * 2)


def get_duration(path):
    tool = find_tool("ffprobe")
    if not tool:
        return 0.0
    try:
        out = _run([tool, "-v", "error", "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1", path])
        return max(0.0, float(out.strip()))
    except Exception:
        return 0.0


def probe_info(path):
    """Movie frame rate and picture size. Falls back to 25 fps and 16:9."""
    tool = find_tool("ffprobe")
    if not tool:
        return 25.0, 16, 9
    try:
        out = _run([tool, "-v", "error", "-select_streams", "v:0",
                    "-show_entries", "stream=r_frame_rate,width,height",
                    "-of", "default=nw=1", path])
        vals = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        num, _, den = vals.get("r_frame_rate", "25/1").partition("/")
        fps = float(num) / float(den or 1)
        if not 1 <= fps <= 120:
            fps = 25.0
        w, h = int(vals.get("width", 16)), int(vals.get("height", 9))
        if w < 2 or h < 2:
            w, h = 16, 9
        return fps, w, h
    except Exception:
        return 25.0, 16, 9


def wasapi_outputs():
    result = []
    for i, d in enumerate(sd.query_devices()):
        if d["max_output_channels"] > 0 and \
                sd.query_hostapis(d["hostapi"])["name"] == "Windows WASAPI":
            result.append((i, d["name"]))
    return result


def negotiate(indices):
    """One sample rate and channel count that every earphone accepts."""
    accepted_sets = []
    for idx in indices:
        accepted = {}
        for rate in RATE_OPTIONS:
            for ch in (2, 1):
                try:
                    sd.check_output_settings(device=idx, samplerate=rate,
                                             channels=ch, dtype="float32")
                    accepted[rate] = ch
                    break
                except Exception:
                    pass
        accepted_sets.append(accepted)
    common = set(accepted_sets[0])
    for acc in accepted_sets[1:]:
        common &= set(acc)
    if not common:
        raise ValueError("The selected earphones do not share a sample rate.\n"
                         "Put them in Headphones (music) mode and try again.")
    rate = max(common)
    channels = 2 if all(acc[rate] == 2 for acc in accepted_sets) else 1
    return rate, channels


class Mixer:
    """Volume and mute shared by every earphone."""

    def __init__(self):
        self.volume = 1.0
        self.muted = False

    def apply(self, block):
        gain = 0.0 if self.muted else self.volume
        return np.clip(block * np.float32(gain), -1.0, 1.0)


class Clock:
    """Position of the sound that is really going out to the earphones."""

    def __init__(self):
        self.lock = threading.Lock()
        self.base = 0.0
        self.frames = 0
        self.silence = 0
        self.latency = 0.0
        self.rate = 48000
        self.running = False

    def start(self, base, rate):
        with self.lock:
            self.base, self.frames, self.silence = base, 0, 0
            self.latency, self.rate, self.running = 0.0, rate, True

    def stop(self):
        with self.lock:
            self.running = False

    def add(self, n):
        with self.lock:
            self.frames += n

    def set_silence(self, n):
        with self.lock:
            self.silence = n

    def set_latency(self, sec):
        with self.lock:
            self.latency = sec

    def position(self):
        with self.lock:
            if not self.running:
                return self.base
            content = max(0, self.frames - self.silence) / self.rate
            return self.base + max(0.0, content - self.latency)


def _put(q, item, evt):
    while not evt.is_set():
        try:
            q.put(item, timeout=0.2)
            return
        except queue.Full:
            pass


class AudioOut:
    """One output stream per earphone. All of them start together."""

    def __init__(self, mixer):
        self.mixer = mixer
        self.proc = None
        self.threads = []
        self.errors = []
        self.evt = threading.Event()

    def start(self, path, devices, rate, channels, start_sec, clock):
        ffmpeg = find_tool("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("ffmpeg.exe not found. Keep it next to the app.")
        self.stop()
        evt = threading.Event()
        self.errors = []
        cmd = [ffmpeg, "-loglevel", "error"]
        if start_sec > 0:
            cmd += ["-ss", f"{start_sec:.3f}"]
        cmd += ["-i", path, "-vn", "-f", "f32le",
                "-ac", str(channels), "-ar", str(rate), "-"]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, creationflags=NO_WINDOW)
        queues = [queue.Queue(maxsize=AUDIO_QUEUE) for _ in devices]
        barrier = threading.Barrier(len(devices))
        threads = []
        for i, ((dev, delay), q) in enumerate(zip(devices, queues)):
            threads.append(threading.Thread(
                target=self._worker,
                args=(dev, delay, q, barrier, rate, channels,
                      clock if i == 0 else None, evt),
                daemon=True))
        threads.append(threading.Thread(
            target=self._feeder, args=(proc, queues, channels, evt), daemon=True))
        self.proc = proc
        self.threads = threads
        self.evt = evt
        for t in threads:
            t.start()

    def _feeder(self, proc, queues, channels, evt):
        frame_bytes = channels * 4
        try:
            while not evt.is_set():
                raw = proc.stdout.read(BLOCK * frame_bytes)
                raw = raw[: len(raw) // frame_bytes * frame_bytes]
                if not raw:
                    break
                block = np.frombuffer(raw, dtype=np.float32).reshape(-1, channels)
                for q in queues:
                    _put(q, block, evt)
        finally:
            for q in queues:
                _put(q, None, evt)

    def _worker(self, device, delay_ms, q, barrier, rate, channels, clock, evt):
        silence = np.zeros((int(rate * delay_ms / 1000), channels), dtype=np.float32)
        try:
            with sd.OutputStream(device=device, samplerate=rate, channels=channels,
                                 dtype="float32", blocksize=BLOCK) as out:
                barrier.wait()  # every earphone starts at the same moment
                if clock is not None:
                    lat = out.latency
                    if isinstance(lat, tuple):
                        lat = lat[-1]
                    clock.set_latency(float(lat or 0.0))
                    clock.set_silence(len(silence))
                for i in range(0, len(silence), BLOCK):
                    chunk = silence[i:i + BLOCK]
                    out.write(chunk)
                    if clock is not None:
                        clock.add(len(chunk))
                while not evt.is_set():
                    try:
                        block = q.get(timeout=0.2)
                    except queue.Empty:
                        continue
                    if block is None:
                        out.stop()  # let the last audio finish
                        break
                    out.write(self.mixer.apply(block))
                    if clock is not None:
                        clock.add(len(block))
        except threading.BrokenBarrierError:
            evt.set()
        except Exception as e:
            self.errors.append(str(e))
            evt.set()
            barrier.abort()

    def active(self):
        return any(t.is_alive() for t in self.threads)

    def stop(self):
        self.evt.set()
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
        for t in self.threads:
            t.join(timeout=0.5)
        self.threads = []
        self.proc = None


class VideoFeed:
    """Decodes frames in the background. Each frame has its own timestamp.
    It also measures how late the decoder is, so the UI can lower quality."""

    def __init__(self):
        self.proc = None
        self.q = None
        self.pending = None
        self.ended = False
        self.evt = threading.Event()
        self.lock = threading.Lock()
        self.worst_lag = 0.0

    def start(self, path, start_sec, height, fps, src_w, src_h):
        self.stop()
        ffmpeg = find_tool("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("ffmpeg.exe not found. Keep it next to the app.")
        self.evt = threading.Event()
        self.q = queue.Queue(maxsize=VIDEO_QUEUE)
        self.pending = None
        self.ended = False
        h = _even(height)
        w = _even(round(h * src_w / src_h))
        with self.lock:
            self.worst_lag = 0.0
        vf = f"fps={fps:.3f},scale={w}:{h}:flags=lanczos"
        cmd = [ffmpeg, "-loglevel", "error", "-hwaccel", "auto"]
        if start_sec > 0:
            cmd += ["-ss", f"{start_sec:.3f}"]
        cmd += ["-i", path, "-an", "-vf", vf,
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, creationflags=NO_WINDOW)
        threading.Thread(target=self._reader,
                         args=(self.proc, self.q, self.evt, start_sec, fps, w, h),
                         daemon=True).start()

    def _reader(self, proc, q, evt, start_sec, fps, w, h):
        size = w * h * 3
        t0 = time.perf_counter()
        i = 0
        try:
            while not evt.is_set():
                raw = proc.stdout.read(size)
                if len(raw) < size:
                    break
                if i >= fps * WARMUP_SEC:
                    lag = time.perf_counter() - (t0 + i / fps)
                    with self.lock:
                        self.worst_lag = max(self.worst_lag, lag)
                _put(q, (start_sec + i / fps, raw, w, h), evt)
                i += 1
        finally:
            _put(q, None, evt)

    def take_worst_lag(self):
        with self.lock:
            value = self.worst_lag
            self.worst_lag = 0.0
            return value

    def due(self, target):
        """Newest frame whose timestamp is at or before target, or None."""
        if self.q is None:
            return None
        result = None
        while True:
            if self.pending is None:
                if self.ended:
                    break
                try:
                    item = self.q.get_nowait()
                except queue.Empty:
                    break
                if item is None:
                    self.ended = True
                    break
                self.pending = item
            pts, raw, w, h = self.pending
            if pts > target:
                break
            result = (raw, w, h)
            self.pending = None
        return result

    def stop(self):
        self.evt.set()
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
        self.proc = None
        self.q = None
        self.pending = None
        self.ended = False
def grab_frame(path, pos, height, src_w, src_h):
    """One still picture at position pos (seconds). Returns (raw, w, h) or None."""
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        return None
    h = _even(height)
    w = _even(round(h * src_w / src_h))
    cmd = [ffmpeg, "-loglevel", "error", "-ss", f"{max(0.0, pos):.3f}",
           "-i", path, "-an", "-frames:v", "1",
           "-vf", f"scale={w}:{h}:flags=lanczos",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    try:
        raw = subprocess.run(cmd, capture_output=True, timeout=20,
                             creationflags=NO_WINDOW).stdout
    except Exception:
        return None
    if len(raw) != w * h * 3:
        return None
    return raw, w, h