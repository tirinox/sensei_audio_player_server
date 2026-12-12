import os
import re
from itertools import groupby

from django.conf import settings
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from ninja import NinjaAPI, Schema
from ninja.errors import HttpError

from .models import Student, normalize_code, strip_furigana


def student_auth(request):
    student_id = request.session.get('student_id')
    return student_id and Student.objects.filter(pk=student_id, is_active=True).first()


# ponytail: no CSRF check — the API is read-only for now and the session cookie is SameSite=Lax;
# turn on csrf=True when students start writing (favorites, stats)
api = NinjaAPI(title='Sensei Audio Player', auth=student_auth, urls_namespace='api')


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


class ChapterOut(Schema):
    id: int
    title: str
    tracks: list[TrackOut]


class TextbookOut(Schema):
    id: int
    title: str
    chapters: list[ChapterOut]


class SegmentOut(Schema):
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
    return student


@api.post('/logout', auth=None)
def logout(request):
    request.session.flush()
    return {'ok': True}


@api.get('/me', response=StudentOut)
def me(request):
    return request.auth


@api.get('/library', response=list[TextbookOut])
def library(request):
    """Textbooks -> chapters -> tracks available to the student"""
    tracks = request.auth.available_tracks().select_related('chapter__textbook').prefetch_related('segments')
    for track in tracks:
        segments = track.segments.all()
        track.n_segments = len(segments)
        track.digest = ' '.join(strip_furigana(s.text) for s in segments)
    textbooks = []
    for textbook, textbook_tracks in groupby(tracks, lambda t: t.chapter.textbook):
        chapters = [{'id': chapter.id, 'title': chapter.title, 'tracks': list(chapter_tracks)}
                    for chapter, chapter_tracks in groupby(textbook_tracks, lambda t: t.chapter)]
        textbooks.append({'id': textbook.id, 'title': textbook.title, 'chapters': chapters})
    return textbooks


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


@api.get('/tracks/{track_id}/audio', url_name='track_audio')
def track_audio(request, track_id: int):
    track = get_object_or_404(request.auth.available_tracks(), pk=track_id)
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
