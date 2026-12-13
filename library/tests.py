import json
import os
import tempfile

from django.core.management import call_command
from django.test import Client, TestCase, override_settings

from library.models import Student, Textbook, Track


def make_track(code_dir, name, segments):
    with open(os.path.join(code_dir, name), 'wb') as f:
        f.write(name.encode())  # fake MP3, unique content per file
    with open(os.path.join(code_dir, name + '_segments.json'), 'w') as f:
        json.dump({'filename': name, 'length': 5.0, 'version': 3, 'segments': segments}, f, ensure_ascii=False)


class ImportAndApiTest(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        media = os.path.join(self.tmp.name, 'media')
        self.settings_override = override_settings(MEDIA_ROOT=media)
        self.settings_override.enable()

        audio_db = os.path.join(self.tmp.name, 'audio_db')
        os.makedirs(os.path.join(audio_db, 'JPLTX'))
        os.makedirs(os.path.join(audio_db, 'JPLEVELC'))
        make_track(os.path.join(audio_db, 'JPLTX'), 'lb_12-A.mp3', [
            {'start': 0, 'end': 1500, 'text': '[練習](れんしゅう)A', 'original_text': '練習A'},
            {'start': 1700, 'end': 3000, 'text': 'はい。', 'raw_text': 'はい'},
        ])
        make_track(os.path.join(audio_db, 'JPLTX'), 'lb_２．Kaiwa.mp3', [{'start': 0, 'end': 900, 'text': 'どうぞ。'}])
        make_track(os.path.join(audio_db, 'JPLEVELC'), 'lb_P146 日本食.mp3', [{'start': 0, 'end': 900, 'text': '[日本](にほん)'}])
        with open(os.path.join(audio_db, 'JPLTX', 'lb_no_segments.mp3'), 'wb') as f:
            f.write(b'x')  # not split yet: not imported

        csv_path = os.path.join(self.tmp.name, 'mapping.csv')
        call_command('audio_mapping', audio_db, csv_path, stdout=open(os.devnull, 'w'))
        call_command('import_audio', audio_db, csv_path, stdout=open(os.devnull, 'w'))
        call_command('import_audio', audio_db, csv_path, stdout=open(os.devnull, 'w'))  # re-import updates, no duplicates

    def tearDown(self):
        self.settings_override.disable()
        self.tmp.cleanup()

    def test_import(self):
        self.assertEqual(Track.objects.count(), 3)
        minna = Textbook.objects.get(title='Minna no Nihongo')
        # chapters by lesson number (full-width digits too), ordered by it
        self.assertEqual([c.title for c in minna.chapters.all()], ['Урок 2', 'Урок 12'])
        track = Track.objects.get(source='JPLTX/lb_12-A.mp3')
        self.assertEqual(track.title, '12-A')
        self.assertEqual([s.plain_text for s in track.segments.all()], ['練習A', 'はい。'])
        self.assertEqual(track.segments.last().raw_text, 'はい')
        self.assertEqual(Track.objects.get(source='JPLEVELC/lb_P146 日本食.mp3').chapter.title, 'Разное')

    def test_access(self):
        minna_track = Track.objects.get(source='JPLTX/lb_12-A.mp3')
        other_track = Track.objects.get(source='JPLEVELC/lb_P146 日本食.mp3')
        student = Student.objects.create(name='me', code='abcd2345')
        student.textbooks.add(minna_track.chapter.textbook)
        Student.objects.create(name='blocked', code='ZZZZ2345', is_active=False)

        self.assertEqual(self.client.get('/api/library').status_code, 401)
        self.assertEqual(self.client.post('/api/login', {'code': 'nope'}, content_type='application/json').status_code, 401)
        self.assertEqual(self.client.post('/api/login', {'code': 'zzzz2345'}, content_type='application/json').status_code, 401)
        response = self.client.post('/api/login', {'code': ' abcd2345 '}, content_type='application/json')
        self.assertEqual(response.json(), {'id': student.id, 'name': 'me'})

        library = self.client.get('/api/library').json()
        self.assertEqual([t['title'] for t in library], ['Minna no Nihongo'])
        self.assertEqual([[t['title'] for t in c['tracks']] for c in library[0]['chapters']], [['２．Kaiwa'], ['12-A']])
        self.assertEqual(library[0]['chapters'][1]['tracks'][0]['digest'], '練習A はい。')

        detail = self.client.get(f'/api/tracks/{minna_track.id}').json()
        self.assertEqual(detail['segments'][0], {'start_ms': 0, 'end_ms': 1500, 'text': '[練習](れんしゅう)A', 'plain_text': '練習A'})
        audio = self.client.get(detail['audio_url'])
        self.assertEqual(b''.join(audio.streaming_content), b'lb_12-A.mp3')
        partial = self.client.get(detail['audio_url'], HTTP_RANGE='bytes=3-5')
        self.assertEqual((partial.status_code, partial.content, partial['Content-Range']), (206, b'12-', 'bytes 3-5/11'))
        self.assertEqual(self.client.get(detail['audio_url'], HTTP_RANGE='bytes=-3').content, b'mp3')
        self.assertEqual(self.client.get(detail['audio_url'], HTTP_RANGE='bytes=20-').status_code, 416)

        # not granted
        self.assertEqual(self.client.get(f'/api/tracks/{other_track.id}').status_code, 404)
        self.assertEqual(self.client.get(f'/api/tracks/{other_track.id}/audio').status_code, 404)
        # a single track can be granted
        student.tracks.add(other_track)
        self.assertEqual(self.client.get(f'/api/tracks/{other_track.id}').status_code, 200)

        # favorites: only available tracks, flag in the library, writes need the CSRF token
        self.assertEqual(self.client.put(f'/api/favorites/{minna_track.id}').json(), {'favorite': True})
        self.client.put(f'/api/favorites/{minna_track.id}')  # twice is fine
        student.tracks.remove(other_track)
        self.assertEqual(self.client.put(f'/api/favorites/{other_track.id}').status_code, 404)
        flags = {t['title']: t['favorite'] for c in self.client.get('/api/library').json()[0]['chapters'] for t in c['tracks']}
        self.assertEqual(flags, {'２．Kaiwa': False, '12-A': True})
        self.assertEqual(self.client.delete(f'/api/favorites/{minna_track.id}').json(), {'favorite': False})
        self.assertFalse(student.favorites.exists())

        strict = Client(enforce_csrf_checks=True)
        strict.post('/api/login', {'code': 'abcd2345'}, content_type='application/json')
        self.assertEqual(strict.put(f'/api/favorites/{minna_track.id}').status_code, 403)
        token = strict.cookies['csrftoken'].value
        self.assertEqual(strict.put(f'/api/favorites/{minna_track.id}', HTTP_X_CSRFTOKEN=token).status_code, 200)

        with self.settings(AUDIO_X_ACCEL=True):
            self.assertTrue(self.client.get(detail['audio_url'])['X-Accel-Redirect'].startswith('/protected-media/audio/'))

        self.client.post('/api/logout')
        self.assertEqual(self.client.get('/api/me').status_code, 401)
