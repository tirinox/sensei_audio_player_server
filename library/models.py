import re
import secrets

from django.db import models
from django.db.models import Q

FURIGANA = re.compile(r'\[([^\]]+)\]\(([^)]+)\)')
CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'  # no 0/O, 1/I


def strip_furigana(text):
    """'[漢字](かんじ)' -> '漢字'"""
    return FURIGANA.sub(r'\1', text)


def generate_code():
    return ''.join(secrets.choice(CODE_ALPHABET) for _ in range(8))


def normalize_code(code):
    return code.strip().upper()


class Textbook(models.Model):
    title = models.CharField(max_length=200, unique=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'title']

    def __str__(self):
        return self.title


class Chapter(models.Model):
    textbook = models.ForeignKey(Textbook, on_delete=models.CASCADE, related_name='chapters')
    title = models.CharField(max_length=200)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['textbook', 'order', 'title']
        constraints = [models.UniqueConstraint(fields=['textbook', 'title'], name='unique_chapter_title')]

    def __str__(self):
        return f'{self.textbook} / {self.title}'


class Track(models.Model):
    # processing -> draft (the teacher checks it) -> published (students see it); failed: a step broke, see log
    STATUSES = ['processing', 'failed', 'draft', 'published']
    # the processing steps, in order (library/pipeline.py)
    STEPS = ['convert', 'split', 'transcribe', 'correct', 'furigana']

    chapter = models.ForeignKey(Chapter, on_delete=models.CASCADE, related_name='tracks')
    title = models.CharField(max_length=300)
    order = models.PositiveIntegerField(default=0)
    audio = models.FileField(upload_to='audio/', blank=True, help_text='what students hear; made by the convert step')
    original = models.FileField(upload_to='originals/', blank=True, help_text='the uploaded file, kept as is')
    status = models.CharField(max_length=20, choices=[(s, s) for s in STATUSES], default='published')
    step = models.CharField(max_length=20, choices=[(s, s) for s in STEPS], blank=True,
                            help_text='the next processing step to run')
    log = models.TextField(blank=True)
    length = models.FloatField(default=0, help_text='seconds')
    # Where the track came from in the old audio DB, e.g. "JPLTX/lb_12-A.mp3": the key for re-import
    source = models.CharField(max_length=300, unique=True, null=True, blank=True)

    class Meta:
        ordering = ['chapter', 'order', 'title']

    def __str__(self):
        return self.title


class Segment(models.Model):
    track = models.ForeignKey(Track, on_delete=models.CASCADE, related_name='segments')
    start_ms = models.PositiveIntegerField()
    end_ms = models.PositiveIntegerField()
    text = models.TextField(blank=True, help_text='shown to students; may contain [漢字](かんじ) furigana')
    raw_text = models.TextField(blank=True, help_text='transcript before AI correction')

    class Meta:
        ordering = ['track', 'start_ms']

    @property
    def plain_text(self):
        return strip_furigana(self.text)


class Student(models.Model):
    name = models.CharField(max_length=200)
    code = models.CharField(max_length=32, unique=True, default=generate_code)
    is_active = models.BooleanField(default=True)
    comment = models.TextField(blank=True)
    textbooks = models.ManyToManyField(Textbook, blank=True, help_text='all tracks of these textbooks')
    tracks = models.ManyToManyField(Track, blank=True, help_text='single tracks in addition to the textbooks')
    favorites = models.ManyToManyField(Track, blank=True, related_name='favorited_by')

    def save(self, *args, **kwargs):
        self.code = normalize_code(self.code)
        super().save(*args, **kwargs)

    def available_tracks(self):
        return Track.objects.filter(Q(chapter__textbook__in=self.textbooks.all()) | Q(pk__in=self.tracks.all()),
                                    status='published').distinct()

    def __str__(self):
        return self.name


class AiAnswer(models.Model):
    """The cache of AI answers for students, shared by all: a translation or a grammar explanation of a segment"""
    KINDS = ['translation', 'grammar']

    segment = models.ForeignKey(Segment, on_delete=models.CASCADE, related_name='ai_answers')
    kind = models.CharField(max_length=20, choices=[(k, k) for k in KINDS])
    language = models.CharField(max_length=10)
    source_hash = models.CharField(max_length=40, help_text='of the segment text the answer is for: an edit makes it stale')
    answer = models.TextField()
    model = models.CharField(max_length=100)
    created = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['segment', 'kind', 'language'], name='unique_ai_answer')]

    def __str__(self):
        return f'{self.kind} {self.language} of segment {self.segment_id}'
