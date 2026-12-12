import csv
import hashlib
import json
import os
import shutil

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from library.models import Chapter, Segment, Textbook, Track


def copy_audio(mp3_path):
    """Copies the MP3 into MEDIA_ROOT under a content-hash name (ASCII, safe for X-Accel-Redirect); returns that name"""
    with open(mp3_path, 'rb') as f:
        digest = hashlib.sha1(f.read()).hexdigest()[:16]
    name = f'audio/{digest}.mp3'
    dest = os.path.join(settings.MEDIA_ROOT, name)
    if not os.path.exists(dest):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(mp3_path, dest)
    return name


class Command(BaseCommand):
    help = ('Import the old audio DB by the CSV from audio_mapping. Re-running updates tracks by their source '
            'and rewrites their segments; tracks missing from the CSV are left alone.')

    def add_arguments(self, parser):
        parser.add_argument('audio_db', help='the old audio DB folder (AUDIO_SOURCE_PATH)')
        parser.add_argument('csv_path', metavar='csv', help='the mapping CSV')

    @transaction.atomic
    def handle(self, audio_db, csv_path, **options):
        with open(csv_path, encoding='utf-8-sig', newline='') as f:
            rows = list(csv.DictReader(f))

        # Order of textbooks, chapters and tracks = where they first appear in the CSV
        first_row = {}
        n_segments = 0
        for i, row in enumerate(rows):
            textbook_title, chapter_title = row['textbook'].strip(), row['chapter'].strip()
            textbook, _ = Textbook.objects.update_or_create(
                title=textbook_title, defaults={'order': first_row.setdefault(textbook_title, i)})
            chapter, _ = Chapter.objects.update_or_create(
                textbook=textbook, title=chapter_title,
                defaults={'order': first_row.setdefault((textbook_title, chapter_title), i)})

            mp3_path = os.path.join(audio_db, row['source'])
            with open(mp3_path + '_segments.json') as f:
                data = json.load(f)
            segments = data['segments']

            track, _ = Track.objects.update_or_create(source=row['source'], defaults={
                'chapter': chapter,
                'title': row['title'].strip(),
                'order': i,
                'audio': copy_audio(mp3_path),
                'length': data.get('length') or max((s['end'] for s in segments), default=0) / 1000,
            })
            track.segments.all().delete()
            Segment.objects.bulk_create(Segment(
                track=track, start_ms=s['start'], end_ms=s['end'], text=s.get('text', ''), raw_text=s.get('raw_text', ''),
            ) for s in segments)
            n_segments += len(segments)

        self.stdout.write(f'Imported {len(rows)} tracks, {n_segments} segments. '
                          f'Total: {Textbook.objects.count()} textbooks, {Chapter.objects.count()} chapters, '
                          f'{Track.objects.count()} tracks')
