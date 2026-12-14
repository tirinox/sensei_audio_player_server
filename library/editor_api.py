"""Editor API (/api/editor/...): staff users (Django is_staff) edit segments and student codes"""
from django.contrib.auth import authenticate, login as django_login
from django.db import IntegrityError, transaction
from django.db.models import Count, Prefetch
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from django.urls import reverse
from ninja import Router, Schema
from ninja.errors import HttpError
from ninja.security import SessionAuthIsStaff

from .api import audio_response
from .models import Chapter, Segment, Student, Textbook, Track, generate_code
from .search import search_tracks

router = Router(auth=SessionAuthIsStaff(), tags=['editor'])


class EditorLoginIn(Schema):
    username: str
    password: str


class EditorOut(Schema):
    username: str


class TreeTrackOut(Schema):
    id: int
    title: str
    n_segments: int


class TreeChapterOut(Schema):
    id: int
    title: str
    tracks: list[TreeTrackOut]


class TreeTextbookOut(Schema):
    id: int
    title: str
    chapters: list[TreeChapterOut]


class EditorSegmentOut(Schema):
    id: int
    start_ms: int
    end_ms: int
    text: str
    raw_text: str


class EditorTrackOut(Schema):
    id: int
    title: str
    textbook: str
    chapter: str
    chapter_id: int
    length: float
    audio_url: str
    segments: list[EditorSegmentOut]


class SegmentIn(Schema):
    text: str | None = None
    start_ms: int | None = None
    end_ms: int | None = None


class FoundSegmentOut(Schema):
    id: int
    index: int  # 1-based position in the track
    text: str


class FoundTrackOut(Schema):
    id: int
    title: str
    textbook: str
    chapter: str
    title_match: bool
    n_matches: int  # matching phrases; only the first few are in segments
    segments: list[FoundSegmentOut]


class SplitIn(Schema):
    at_ms: int  # the first part ends here
    resume_ms: int | None = None  # the second starts here (later than at_ms: the pause between is dropped)
    text_first: str
    text_second: str


class TrackIn(Schema):
    chapter_id: int


class StudentIn(Schema):
    name: str
    code: str = ''  # empty: a new random code
    is_active: bool = True
    comment: str = ''
    textbook_ids: list[int] = []
    track_ids: list[int] = []


class StudentOut(Schema):
    id: int
    name: str
    code: str
    is_active: bool
    comment: str
    textbook_ids: list[int]
    track_ids: list[int]


@router.post('/login', auth=None, response=EditorOut)
def login(request, data: EditorLoginIn):
    # ponytail: no brute-force limit, same nginx limit_req as /api/login covers it
    user = authenticate(request, username=data.username, password=data.password)
    if not user or not user.is_staff:
        raise HttpError(401, 'Wrong username or password')
    django_login(request, user)
    get_token(request)
    return user


@router.get('/me', response=EditorOut)
def me(request):
    get_token(request)
    return request.auth


@router.get('/tree', response=list[TreeTextbookOut])
def tree(request):
    """All textbooks -> chapters -> tracks, empty ones too"""
    tracks = Track.objects.annotate(n_segments=Count('segments')).order_by('order', 'title')
    chapters = Chapter.objects.prefetch_related(Prefetch('tracks', tracks))
    return Textbook.objects.prefetch_related(Prefetch('chapters', chapters))


@router.get('/search', response=list[FoundTrackOut])
def search(request, q: str):
    """Tracks by title and phrases: kanji, kana or romaji"""
    if not q.strip():
        return []
    tracks = Track.objects.select_related('chapter__textbook').order_by(
        'chapter__textbook__order', 'chapter__textbook__title', 'chapter__order', 'chapter__title', 'order', 'title')
    return search_tracks(q, tracks)


def track_out(track):
    return {
        'id': track.id,
        'title': track.title,
        'textbook': track.chapter.textbook.title,
        'chapter': track.chapter.title,
        'chapter_id': track.chapter_id,
        'length': track.length,
        'audio_url': reverse('api:editor_track_audio', args=[track.id]),
        'segments': list(track.segments.all()),
    }


@router.get('/tracks/{track_id}', response=EditorTrackOut)
def track_detail(request, track_id: int):
    return track_out(get_object_or_404(Track.objects.select_related('chapter__textbook'), pk=track_id))


@router.get('/tracks/{track_id}/audio', url_name='editor_track_audio')
def track_audio(request, track_id: int):
    return audio_response(request, get_object_or_404(Track, pk=track_id))


@router.patch('/tracks/{track_id}', response=EditorTrackOut)
def move_track(request, track_id: int, data: TrackIn):
    """Move the track to another chapter (of any textbook)"""
    track = get_object_or_404(Track, pk=track_id)
    track.chapter = get_object_or_404(Chapter, pk=data.chapter_id)
    track.save(update_fields=['chapter'])
    return track_detail(request, track_id)


@router.delete('/tracks/{track_id}')
def delete_track(request, track_id: int):
    # ponytail: the MP3 stays in media/ (FileField does not delete it): a mistaken delete can still be rebuilt by hand
    get_object_or_404(Track, pk=track_id).delete()
    return {'ok': True}


@router.patch('/segments/{segment_id}', response=EditorSegmentOut)
def update_segment(request, segment_id: int, data: SegmentIn):
    with transaction.atomic():
        segment = get_object_or_404(Segment.objects.select_for_update().select_related('track'), pk=segment_id)
        if data.text is not None:
            segment.text = data.text.strip()
        start = segment.start_ms if data.start_ms is None else data.start_ms
        end = segment.end_ms if data.end_ms is None else data.end_ms
        siblings = segment.track.segments.exclude(pk=segment.pk)
        previous = siblings.filter(start_ms__lt=segment.start_ms).last()
        following = siblings.filter(start_ms__gte=segment.start_ms).first()
        if not 0 <= start < end or (segment.track.length and end > segment.track.length * 1000 + 1):
            raise HttpError(400, 'The segment must start before it ends and stay inside the track')
        if (previous and start < previous.end_ms) or (following and end > following.start_ms):
            raise HttpError(400, 'The segment would overlap its neighbour')
        segment.start_ms, segment.end_ms = start, end
        segment.save()
    return segment


@router.post('/segments/{segment_id}/split', response=EditorTrackOut)
def split_segment(request, segment_id: int, data: SplitIn):
    """Cut the segment in two; the transcript before AI correction stays with the first part"""
    resume = data.at_ms if data.resume_ms is None else data.resume_ms
    with transaction.atomic():
        segment = get_object_or_404(Segment.objects.select_for_update(), pk=segment_id)
        if not segment.start_ms < data.at_ms <= resume < segment.end_ms:
            raise HttpError(400, 'The cut must be inside the segment')
        Segment.objects.create(track_id=segment.track_id, start_ms=resume, end_ms=segment.end_ms,
                               text=data.text_second.strip())
        segment.end_ms = data.at_ms
        segment.text = data.text_first.strip()
        segment.save()
    return track_detail(request, segment.track_id)


@router.delete('/segments/{segment_id}', response=EditorTrackOut)
def delete_segment(request, segment_id: int):
    segment = get_object_or_404(Segment, pk=segment_id)
    segment.delete()
    return track_detail(request, segment.track_id)


@router.post('/segments/{segment_id}/merge-next', response=EditorTrackOut)
def merge_next(request, segment_id: int):
    """Glue the segment with the one after it: one segment from the first start to the second end"""
    with transaction.atomic():
        segment = get_object_or_404(Segment.objects.select_for_update(), pk=segment_id)
        following = segment.track.segments.filter(start_ms__gt=segment.start_ms).first()
        if not following:
            raise HttpError(400, 'This is the last segment')
        segment.end_ms = max(segment.end_ms, following.end_ms)
        segment.text += following.text  # Japanese: no space between sentences
        segment.raw_text += following.raw_text
        segment.save()
        following.delete()
    return track_detail(request, segment.track_id)


def student_out(student):
    return {
        'id': student.id,
        'name': student.name,
        'code': student.code,
        'is_active': student.is_active,
        'comment': student.comment,
        'textbook_ids': [t.id for t in student.textbooks.all()],
        'track_ids': [t.id for t in student.tracks.all()],
    }


@router.get('/students', response=list[StudentOut])
def students(request):
    return [student_out(s) for s in Student.objects.order_by('name').prefetch_related('textbooks', 'tracks')]


def save_student(student, data):
    student.name = data.name.strip()
    student.code = data.code.strip() or generate_code()
    student.is_active = data.is_active
    student.comment = data.comment
    try:
        with transaction.atomic():
            student.save()
            student.textbooks.set(Textbook.objects.filter(pk__in=data.textbook_ids))
            student.tracks.set(Track.objects.filter(pk__in=data.track_ids))
    except IntegrityError:
        raise HttpError(409, 'This code is taken by another student')
    return student_out(student)


@router.post('/students', response=StudentOut)
def create_student(request, data: StudentIn):
    return save_student(Student(), data)


@router.put('/students/{student_id}', response=StudentOut)
def update_student(request, student_id: int, data: StudentIn):
    return save_student(get_object_or_404(Student, pk=student_id), data)
