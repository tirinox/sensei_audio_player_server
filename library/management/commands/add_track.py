import os

from django.core.management.base import BaseCommand

from library.models import Chapter
from library.pipeline import add_track


class Command(BaseCommand):
    help = 'Queue an audio file for processing into a draft track of the chapter'

    def add_arguments(self, parser):
        parser.add_argument('file')
        parser.add_argument('--chapter', type=int, required=True, help='chapter id')
        parser.add_argument('--title', help='default: the file name')

    def handle(self, *args, file, chapter, title=None, **options):
        with open(file, 'rb') as f:
            track = add_track(Chapter.objects.get(pk=chapter), title or os.path.splitext(os.path.basename(file))[0],
                              f, file)
        self.stdout.write(f'track {track.id} queued')
