"""
Processing of a new recording, step by step (Track.STEPS): convert -> split -> transcribe -> correct -> furigana.
The worker (manage.py process_jobs) runs track.step and moves to the next one; after the last the track is a draft.
A step can be run again: it redoes only its own part. Splitting and AI prompts come from the old SenseiAudioPlayer.
"""
import hashlib
import io
import math
import os
import re
import subprocess
import traceback
import wave

import numpy as np
from django.conf import settings
from django.core.files import File
from django.db.models import Max
from django.utils import timezone

from . import openrouter, prompts
from .models import FURIGANA, Segment, Track, strip_furigana

RATE = 16000  # Hz: the analysis and the recognition work on mono 16 kHz
TARGET_DBFS = -19.0  # loudness after convert (RMS), as in the old pipeline
PEAK_LIMIT_DBFS = -1.0
PADDING_MS = 300  # speech keeps this much of the pause around it
SILENCE_DB = -40
PAUSE_MS = 700  # a pause this long ends a phrase (MIN_SILENCE_LEN_MS of the old pipeline)
CHUNK = 25  # lines per LLM request
CONTEXT = 4  # previous corrected lines shown to the next chunk


# --- audio ---

def load_samples(path):
    """The recording as mono 16 kHz int16 samples"""
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-ac', '1', '-ar', str(RATE), '-f', 's16le', '-'],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.int16)


def wav_bytes(samples):
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(samples.tobytes())
    return buffer.getvalue()


def detect_silence(samples, min_silence_len, silence_thresh):
    """
    [start_ms, end_ms] of the stretches where the RMS of every min_silence_len window is under silence_thresh dBFS:
    the same result as pydub.silence.detect_silence (which the old pipeline used), vectorized.
    """
    seg_len = len(samples) * 1000 // RATE
    if seg_len < min_silence_len:
        return []
    thresh = 10 ** (silence_thresh / 20) * 32768
    squares = samples.astype(np.int64) ** 2
    cumulative = np.concatenate(([0], np.cumsum(squares)))
    starts = np.arange(0, seg_len - min_silence_len + 1)
    first = (starts * RATE // 1000).astype(np.int64)
    last = ((starts + min_silence_len) * RATE // 1000).astype(np.int64)
    sums = cumulative[np.minimum(last, len(squares))] - cumulative[np.minimum(first, len(squares))]
    rms = np.floor(np.sqrt(sums / (last - first)))
    silent = starts[rms <= thresh]
    if not len(silent):
        return []
    breaks = np.nonzero(np.diff(silent) > min_silence_len)[0]
    range_starts = np.concatenate(([silent[0]], silent[breaks + 1]))
    range_ends = np.concatenate((silent[breaks], [silent[-1]])) + min_silence_len
    return [[int(s), int(e)] for s, e in zip(range_starts, range_ends)]


def detect_pieces(samples, min_silence_len, padding=PADDING_MS, silence_thresh=SILENCE_DB):
    """(start_ms, end_ms) of the phrases: the sound between pauses of min_silence_len, with padding of the pause"""
    length = len(samples) * 1000 // RATE
    pieces, voice_start = [], 0
    for silence_start, silence_end in detect_silence(samples, min_silence_len, silence_thresh):
        leading = silence_start == 0
        silence_start = max(0, silence_start + padding)
        silence_end = min(length, silence_end - padding)
        if silence_start > silence_end:  # a short pause: cut in its middle
            silence_start = silence_end = (silence_start + silence_end) // 2
        if not leading and silence_start - voice_start > padding * 2:
            pieces.append((voice_start, silence_start))
        voice_start = silence_end
    if length - voice_start > padding * 2:
        pieces.append((voice_start, length))
    return pieces


def db(value):
    return 20 * math.log10(value) if value > 0 else -math.inf


# --- steps ---

def say(track, message):
    track.log += f'{timezone.localtime():%H:%M:%S} {message}\n'
    track.save(update_fields=['log'])


def convert(track):
    """Loudness to TARGET_DBFS (peaks under PEAK_LIMIT_DBFS), MP3 128k into audio/; the original stays as it is"""
    samples = load_samples(track.original.path)
    if not len(samples):
        raise ValueError('No sound in the file')
    x = samples.astype(np.float64) / 32768
    rms, peak = db(math.sqrt(np.mean(x ** 2))), db(np.max(np.abs(x)))
    gain = min(TARGET_DBFS - rms, PEAK_LIMIT_DBFS - peak)
    with open(track.original.path, 'rb') as f:
        name = f'audio/{hashlib.sha1(f.read()).hexdigest()[:16]}.mp3'
    out = os.path.join(settings.MEDIA_ROOT, name)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', track.original.path, '-af', f'volume={gain:.2f}dB',
                    '-b:a', '128k', out], check=True)
    track.audio.name = name
    track.length = len(samples) / RATE
    track.save(update_fields=['audio', 'length'])
    say(track, f'convert: {track.length:.0f} s, громкость {rms:.1f} → {rms + gain:.1f} dBFS')


def split(track):
    """Segments by the pauses of PAUSE_MS. Replaces all segments"""
    # ponytail: one fixed pause length; the old editor could guess it per recording (suggest_min_silence_len)
    samples = load_samples(track.audio.path)
    pieces = detect_pieces(samples, PAUSE_MS)
    track.segments.all().delete()
    Segment.objects.bulk_create(Segment(track=track, start_ms=s, end_ms=e) for s, e in pieces)
    say(track, f'split: сегментов {len(pieces)}')


def transcribe(track):
    """Speech recognition of each segment without text, one by one (~1 s each), each saved as it comes"""
    # ponytail: sequential; parallel requests ran into OpenRouter's in-flight budget (HTTP 402) on a small balance
    samples = load_samples(track.audio.path)
    todo = list(track.segments.filter(text=''))
    for segment in todo:
        segment.text = openrouter.transcribe(wav_bytes(samples[segment.start_ms * RATE // 1000:segment.end_ms * RATE // 1000]))
        segment.save(update_fields=['text'])
    say(track, f'transcribe ({settings.ASR_MODEL}): сегментов {len(todo)}, пустых {sum(not s.text for s in todo)}')


def numbered(lines):
    return ''.join(f'{i}. {line}\n' for i, line in enumerate(lines, 1))


def parse_numbered(answer, expected):
    lines = [re.sub(r'^\s*\d+\.\s*', '', line).strip() for line in answer.splitlines() if line.strip()]
    if len(lines) != expected:
        raise ValueError(f'The LLM returned {len(lines)} lines for {expected}')
    return lines


def sane_correction(old, new):
    """A correction changes a few characters; anything else is the LLM rewriting instead of correcting"""
    return 0.6 <= len(new) / max(len(old), 1) <= 1.6 or abs(len(new) - len(old)) <= 4


def correct(track):
    """
    AI correction of the recognized text: homophones, kana/kanji, numbers, punctuation. The whole text goes for context,
    in chunks; only segments not corrected yet change. raw_text keeps the text before the correction (its mark).
    """
    segments = [s for s in track.segments.all() if s.text]
    texts = [strip_furigana(s.text) for s in segments]
    corrected = []
    for start in range(0, len(texts), CHUNK):
        chunk = texts[start:start + CHUNK]
        prompt = prompts.CORRECTION + '\n\n'
        if corrected:
            prompt += prompts.CORRECTION_CONTEXT + '\n' + '\n'.join(corrected[-CONTEXT:]) + '\n\n'
        prompt += prompts.CORRECTION_TASK + '\n' + numbered(chunk)
        answer = parse_numbered(openrouter.chat(prompt), len(chunk))
        corrected += [new if sane_correction(old, new) else old for old, new in zip(chunk, answer)]
    changed = 0
    for segment, old, new in zip(segments, texts, corrected):
        if segment.raw_text:
            continue  # corrected before
        segment.raw_text, segment.text = old, new
        segment.save(update_fields=['raw_text', 'text'])
        changed += old != new
    say(track, f'correct ({settings.LLM_MODEL}): исправлено {changed} из {len(segments)}')


def furigana(track):
    """[漢字](かんじ) for the segments without furigana; an answer that changes the text itself is not taken"""
    todo = [s for s in track.segments.all() if s.text and not FURIGANA.search(s.text)]
    rejected = 0
    for start in range(0, len(todo), CHUNK):
        chunk = todo[start:start + CHUNK]
        answer = parse_numbered(openrouter.chat(prompts.FURIGANA.strip() + '\n\n' + numbered(s.text for s in chunk),
                                                temperature=0.3), len(chunk))
        for segment, marked in zip(chunk, answer):
            if strip_furigana(marked) != segment.text:
                rejected += 1
                continue
            segment.text = marked
            segment.save(update_fields=['text'])
    say(track, f'furigana ({settings.LLM_MODEL}): сегментов {len(todo)}'
               + (f', не приняты (текст изменился бы): {rejected}' if rejected else ''))


STEP_FUNCTIONS = {'convert': convert, 'split': split, 'transcribe': transcribe, 'correct': correct, 'furigana': furigana}


def run_step(track):
    """Run track.step; then the next step, or the track becomes a draft. A failure stops it with the error in the log"""
    step = track.step
    try:
        STEP_FUNCTIONS[step](track)
    except Exception as e:
        say(track, f'{step}: ОШИБКА {e}\n{traceback.format_exc(limit=3)}')
        track.status = 'failed'
        track.save(update_fields=['status'])
        return
    following = Track.STEPS.index(step) + 1
    if following < len(Track.STEPS):
        track.step = Track.STEPS[following]
    else:
        track.step, track.status = '', 'draft'
        say(track, 'готово: черновик ждёт проверки')
    track.save(update_fields=['step', 'status'])


def add_track(chapter, title, file, filename):
    """A new track from an uploaded file; the worker picks it up"""
    track = Track(chapter=chapter, title=title, status='processing', step=Track.STEPS[0],
                  order=(chapter.tracks.aggregate(Max('order'))['order__max'] or 0) + 1)
    track.original.save(os.path.basename(filename), File(file), save=False)
    track.save()
    say(track, f'загружен {os.path.basename(filename)}')
    return track
