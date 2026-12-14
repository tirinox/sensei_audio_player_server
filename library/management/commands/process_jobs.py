import time

from django.core.management.base import BaseCommand

from library.models import Track
from library.pipeline import run_step


class Command(BaseCommand):
    help = 'The processing worker: runs the steps of the tracks being processed, one at a time, forever'

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true', help='stop when nothing is left to do')

    def handle(self, *args, once=False, **options):
        # ponytail: one worker, no locks between workers; run a single instance
        while True:
            track = Track.objects.filter(status='processing').order_by('id').first()
            if track:
                self.stdout.write(f'{track.id} {track.title}: {track.step}')
                run_step(track)
            elif once:
                return
            else:
                time.sleep(2)
