import csv
import os
import re
import unicodedata

from django.core.management.base import BaseCommand

# Course code of the old audio DB -> textbook
TEXTBOOKS = {'JPLTX': 'Minna no Nihongo', 'JPLEVELC': 'New Approach'}
LESSON_NUMBER = re.compile(r'^第?(\d+)')
COLUMNS = ['source', 'textbook', 'chapter', 'title']


def track_title(file_name):
    return re.sub(r'^lb_', '', file_name)[:-len('.mp3')]


def lesson_number(title):
    # NFKC turns full-width digits (１４) into ASCII
    match = LESSON_NUMBER.match(unicodedata.normalize('NFKC', title))
    return int(match[1]) if match else None


def mapping_rows(audio_db):
    rows = []
    for code in sorted(os.listdir(audio_db)):
        code_dir = os.path.join(audio_db, code)
        if not code.startswith('JP') or not os.path.isdir(code_dir):
            continue
        for name in os.listdir(code_dir):
            if not name.lower().endswith('.mp3') or not os.path.exists(os.path.join(code_dir, name + '_segments.json')):
                continue
            title = track_title(name)
            number = lesson_number(title)
            rows.append({
                'source': f'{code}/{name}',
                'textbook': TEXTBOOKS.get(code, code),
                'chapter': f'Урок {number}' if number is not None else 'Разное',
                'title': title,
                '_sort': (code, number if number is not None else 10 ** 6, unicodedata.normalize('NFKC', title)),
            })
    rows.sort(key=lambda r: r.pop('_sort'))
    return rows


class Command(BaseCommand):
    help = ('Write a CSV that maps the old audio DB (<CODE>/lb_*.mp3 + _segments.json) to textbooks and chapters. '
            'Edit it (row order = display order, delete a row to skip the file), then run import_audio.')

    def add_arguments(self, parser):
        parser.add_argument('audio_db', help='the old audio DB folder (AUDIO_SOURCE_PATH)')
        parser.add_argument('csv_path', metavar='csv', help='CSV file to write')

    def handle(self, audio_db, csv_path, **options):
        rows = mapping_rows(audio_db)
        write_csv(csv_path, rows)
        self.stdout.write(f'{len(rows)} tracks written to {csv_path}')


def write_csv(path, rows):
    # utf-8-sig: Excel and Numbers open it with the right encoding
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
