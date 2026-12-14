import os
import re
from itertools import groupby

from django.conf import settings
from django.http import FileResponse, HttpResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.urls import reverse
from ninja import NinjaAPI, Schema
from ninja.errors import HttpError
from ninja.security import APIKeyCookie

from . import tutor
from .models import Segment, Student, normalize_code, strip_furigana
from .search import FoundTrackOut, search_tracks


class StudentAuth(APIKeyCookie):
    """The student from the session; writes need the X-CSRFToken header (the csrftoken cookie is set by /login and /me)"""
    param_name = settings.SESSION_COOKIE_NAME

    def authenticate(self, request, key):
        student_id = request.session.get('student_id')
        return student_id and Student.objects.filter(pk=student_id, is_active=True).first()


api = NinjaAPI(title='Sensei Audio Player', auth=StudentAuth(), urls_namespace='api')


class LoginIn(Schema):
    code: str


class StudentOut(Schema):
    id: int
    name: str


class TrackOut(Schema):
    id: int
    title: str
    length: float
    n_segments: int
    digest: str  # plain text of all phrases, for search
    favorite: bool


class ChapterOut(Schema):
    id: int
    title: str
    tracks: list[TrackOut]


class TextbookOut(Schema):
    id: int
    title: str
    chapters: list[ChapterOut]


class SegmentOut(Schema):
    id: int
    start_ms: int
    end_ms: int
    text: str
    plain_text: str


class TrackDetailOut(Schema):
    id: int
    title: str
    length: float
    textbook: str
    chapter: str
    audio_url: str
    segments: list[SegmentOut]


@api.post('/login', auth=None, response=StudentOut)
def login(request, data: LoginIn):
    # ponytail: no brute-force limit here; add nginx limit_req on /api/login at deploy
    student = Student.objects.filter(code=normalize_code(data.code), is_active=True).first()
    if not student:
        raise HttpError(401, 'Wrong access code')
    request.session.cycle_key()
    request.session['student_id'] = student.pk
    get_token(request)
    return student


@api.post('/logout', auth=None)
def logout(request):
    request.session.flush()
    return {'ok': True}


@api.get('/me', response=StudentOut)
def me(request):
    get_token(request)
    return request.auth


@api.get('/library', response=list[TextbookOut])
def library(request):
    """Textbooks -> chapters -> tracks available to the student"""
    tracks = request.auth.available_tracks().select_related('chapter__textbook').prefetch_related('segments')
    favorite_ids = set(request.auth.favorites.values_list('id', flat=True))
    for track in tracks:
        track.favorite = track.id in favorite_ids
        segments = track.segments.all()
        track.n_segments = len(segments)
        track.digest = ' '.join(strip_furigana(s.text) for s in segments)
    textbooks = []
    for textbook, textbook_tracks in groupby(tracks, lambda t: t.chapter.textbook):
        chapters = [{'id': chapter.id, 'title': chapter.title, 'tracks': list(chapter_tracks)}
                    for chapter, chapter_tracks in groupby(textbook_tracks, lambda t: t.chapter)]
        textbooks.append({'id': textbook.id, 'title': textbook.title, 'chapters': chapters})
    return textbooks


@api.get('/search', response=list[FoundTrackOut])
def search(request, q: str):
    """Available tracks by title and phrases: kanji, kana or romaji"""
    if not q.strip():
        return []
    return search_tracks(q, request.auth.available_tracks().select_related('chapter__textbook'))


@api.put('/favorites/{track_id}')
def add_favorite(request, track_id: int):
    request.auth.favorites.add(get_object_or_404(request.auth.available_tracks(), pk=track_id))
    return {'favorite': True}


@api.delete('/favorites/{track_id}')
def remove_favorite(request, track_id: int):
    request.auth.favorites.remove(track_id)
    return {'favorite': False}


@api.get('/tracks/{track_id}', response=TrackDetailOut)
def track_detail(request, track_id: int):
    track = get_object_or_404(request.auth.available_tracks().select_related('chapter__textbook'), pk=track_id)
    return {
        'id': track.id,
        'title': track.title,
        'length': track.length,
        'textbook': track.chapter.textbook.title,
        'chapter': track.chapter.title,
        'audio_url': reverse('api:track_audio', args=[track.id]),
        'segments': list(track.segments.all()),
    }


class TranslationOut(Schema):
    segment_id: int
    text: str


class GrammarOut(Schema):
    segment_id: int
    text: str  # Markdown


def ai_language(lang):
    if lang not in settings.AI_LANGUAGES:
        raise HttpError(400, f'Unknown language; known: {", ".join(settings.AI_LANGUAGES)}')
    return lang


def ask_ai(function, *args):
    try:
        return function(*args)
    except (RuntimeError, ValueError) as e:  # OpenRouter failed, or the LLM answered in a wrong form
        raise HttpError(502, f'AI is not available now: {e}')


@api.get('/tracks/{track_id}/translation', response=list[TranslationOut])
def track_translation(request, track_id: int, lang: str = 'ru'):
    """Translation of every phrase of the track; made on the first request for the track and language, then kept"""
    track = get_object_or_404(request.auth.available_tracks().select_related('chapter__textbook'), pk=track_id)
    return [{'segment_id': s.id, 'text': text} for s, text in ask_ai(tutor.translate_track, track, ai_language(lang))]


@api.get('/segments/{segment_id}/grammar', response=GrammarOut)
def segment_grammar(request, segment_id: int, lang: str = 'ru'):
    """Grammar explanation of the phrase (Markdown), with the whole track as context; made once, then kept"""
    segment = get_object_or_404(Segment.objects.select_related('track__chapter__textbook')
                                .filter(track__in=request.auth.available_tracks()), pk=segment_id)
    if not segment.text:
        raise HttpError(400, 'The phrase has no text')
    return {'segment_id': segment.id, 'text': ask_ai(tutor.explain_grammar, segment, ai_language(lang))}


@api.get('/tracks/{track_id}/audio', url_name='track_audio')
def track_audio(request, track_id: int):
    return audio_response(request, get_object_or_404(request.auth.available_tracks(), pk=track_id))


def audio_response(request, track):
    if settings.AUDIO_X_ACCEL:
        # nginx sends the file itself, with Range support
        response = HttpResponse(content_type='audio/mpeg')
        response['X-Accel-Redirect'] = settings.AUDIO_X_ACCEL_PREFIX + track.audio.name
        return response
    return file_response(request, track.audio.path)


def file_response(request, path):
    """Dev server only (nginx does this in production): the MP3 with Range support, which <audio> needs to seek"""
    size = os.path.getsize(path)
    match = re.fullmatch(r'bytes=(\d*)-(\d*)', request.headers.get('Range', ''))
    if not match or not (match[1] or match[2]):
        response = FileResponse(open(path, 'rb'), content_type='audio/mpeg')
    else:
        if match[1]:
            start, end = int(match[1]), min(int(match[2] or size - 1), size - 1)
        else:  # bytes=-N: the last N bytes
            start, end = max(size - int(match[2]), 0), size - 1
        if start > end:
            return HttpResponse(status=416, headers={'Content-Range': f'bytes */{size}'})
        with open(path, 'rb') as f:
            f.seek(start)
            response = HttpResponse(f.read(end - start + 1), status=206, content_type='audio/mpeg')
        response['Content-Range'] = f'bytes {start}-{end}/{size}'
    response['Accept-Ranges'] = 'bytes'
    return response
