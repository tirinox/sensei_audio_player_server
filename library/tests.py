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
        self.assertEqual(detail['segments'][0], {'id': minna_track.segments.first().id, 'start_ms': 0, 'end_ms': 1500, 'text': '[練習](れんしゅう)A', 'plain_text': '練習A'})
        audio = self.client.get(detail['audio_url'])
        self.assertEqual(b''.join(audio.streaming_content), b'lb_12-A.mp3')
        partial = self.client.get(detail['audio_url'], HTTP_RANGE='bytes=3-5')
        self.assertEqual((partial.status_code, partial.content, partial['Content-Range']), (206, b'12-', 'bytes 3-5/11'))
        self.assertEqual(self.client.get(detail['audio_url'], HTTP_RANGE='bytes=-3').content, b'mp3')
        self.assertEqual(self.client.get(detail['audio_url'], HTTP_RANGE='bytes=20-').status_code, 416)

        # search: only available tracks, phrases by kana or romaji, numbered as in the player
        found = lambda q: [(t['title'], [s['index'] for s in t['segments']]) for t in self.client.get(f'/api/search?q={q}').json()]
        self.assertEqual(found('renshuu'), [('12-A', [1])])
        self.assertEqual(found('kaiwa'), [('２．Kaiwa', [])])
        self.assertEqual(found('nihon'), [])  # other textbook
        # not granted
        self.assertEqual(self.client.get(f'/api/tracks/{other_track.id}').status_code, 404)
        self.assertEqual(self.client.get(f'/api/tracks/{other_track.id}/audio').status_code, 404)
        # a single track can be granted
        student.tracks.add(other_track)
        self.assertEqual(self.client.get(f'/api/tracks/{other_track.id}').status_code, 200)
        self.assertEqual(found('にほん'), [('P146 日本食', [1])])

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


class EditorApiTest(TestCase):
    def setUp(self):
        from django.contrib.auth.models import User
        from library.models import Chapter
        User.objects.create_user('boss', password='pw', is_staff=True)
        User.objects.create_user('nobody', password='pw')
        book = Textbook.objects.create(title='Book')
        self.track = Track.objects.create(chapter=Chapter.objects.create(textbook=book, title='Ch'), title='T', audio='a.mp3')
        for start, end, text in [(0, 1000, '[日本](にほん)'), (1200, 2000, 'です。'), (2100, 3000, 'はい。')]:
            self.track.segments.create(start_ms=start, end_ms=end, text=text, raw_text=text[-3:])
        self.student = Student.objects.create(name='me', code='ABCD2345')
        self.client = Client(enforce_csrf_checks=True)

    def call(self, method, path, body=None):
        return getattr(self.client, method)('/api/editor' + path, body, content_type='application/json',
                                            HTTP_X_CSRFTOKEN=self.client.cookies['csrftoken'].value)

    def login(self, username):
        return self.client.post('/api/editor/login', {'username': username, 'password': 'pw'}, content_type='application/json')

    def test_access(self):
        self.assertEqual(self.client.get('/api/editor/tree').status_code, 401)
        self.assertEqual(self.login('nobody').status_code, 401)
        # a logged-in student is not an editor
        self.client.post('/api/login', {'code': 'abcd2345'}, content_type='application/json')
        self.assertEqual(self.client.get('/api/editor/students').status_code, 401)
        self.assertEqual(self.login('boss').status_code, 200)
        tree = self.client.get('/api/editor/tree').json()
        self.assertEqual(tree[0]['chapters'][0]['tracks'], [{'id': self.track.id, 'title': 'T', 'n_segments': 3, 'status': 'published'}])

    def test_edit_and_merge(self):
        self.login('boss')
        first, second, third = self.track.segments.all()
        self.assertEqual(self.client.patch(f'/api/editor/segments/{first.id}', {'text': 'x'}, content_type='application/json').status_code, 403)  # no CSRF token
        self.assertEqual(self.call('patch', f'/segments/{first.id}', {'text': ' [日本](にっぽん) '}).json()['text'], '[日本](にっぽん)')
        segments = self.call('post', f'/segments/{first.id}/merge-next').json()['segments']
        self.assertEqual([(s['start_ms'], s['end_ms'], s['text']) for s in segments],
                         [(0, 2000, '[日本](にっぽん)です。'), (2100, 3000, 'はい。')])
        self.assertEqual(segments[0]['raw_text'], 'ほん)です。')
        self.assertEqual(self.call('post', f'/segments/{third.id}/merge-next').status_code, 400)

    def test_students(self):
        self.login('boss')
        created = self.call('post', '/students', {'name': 'New', 'textbook_ids': [self.track.chapter.textbook_id]}).json()
        self.assertEqual(len(created['code']), 8)
        self.assertEqual(created['textbook_ids'], [self.track.chapter.textbook_id])
        taken = self.call('put', f'/students/{created["id"]}', {'name': 'New', 'code': 'abcd2345'})
        self.assertEqual(taken.status_code, 409)
        updated = self.call('put', f'/students/{created["id"]}', {'name': 'New', 'code': 'zz', 'is_active': False}).json()
        self.assertEqual((updated['code'], updated['is_active'], updated['textbook_ids']), ('ZZ', False, []))
        self.assertEqual([s['name'] for s in self.call('get', '/students').json()], ['New', 'me'])

    def test_bounds_and_delete(self):
        self.login('boss')
        first, second, third = self.track.segments.all()
        self.assertEqual(self.call('patch', f'/segments/{second.id}', {'start_ms': 1100, 'end_ms': 2050}).json()['start_ms'], 1100)
        self.assertEqual(self.call('patch', f'/segments/{second.id}', {'start_ms': 900}).status_code, 400)  # over #1
        self.assertEqual(self.call('patch', f'/segments/{second.id}', {'end_ms': 2200}).status_code, 400)  # over #3
        self.assertEqual(self.call('patch', f'/segments/{second.id}', {'end_ms': 1100}).status_code, 400)  # empty
        second.refresh_from_db()
        self.assertEqual((second.start_ms, second.end_ms, second.text), (1100, 2050, 'です。'))
        segments = self.call('delete', f'/segments/{second.id}').json()['segments']
        self.assertEqual([s['id'] for s in segments], [first.id, third.id])

    def test_move_and_delete_track(self):
        from library.models import Chapter
        self.login('boss')
        other = Chapter.objects.create(textbook=Textbook.objects.create(title='Other'), title='Ch2')
        self.student.tracks.add(self.track)
        moved = self.call('patch', f'/tracks/{self.track.id}', {'chapter_id': other.id}).json()
        self.assertEqual((moved['textbook'], moved['chapter'], moved['chapter_id']), ('Other', 'Ch2', other.id))
        self.assertEqual(self.call('patch', f'/tracks/{self.track.id}', {'chapter_id': 999}).status_code, 404)
        self.assertEqual(self.call('delete', f'/tracks/{self.track.id}').status_code, 200)
        self.assertFalse(Track.objects.exists())
        self.assertFalse(self.student.tracks.exists())

    def test_split(self):
        self.login('boss')
        first = self.track.segments.first()
        self.assertEqual(self.call('post', f'/segments/{first.id}/split', {'at_ms': 1000, 'text_first': 'a', 'text_second': 'b'}).status_code, 400)
        self.assertEqual(self.call('post', f'/segments/{first.id}/split', {'at_ms': 600, 'resume_ms': 500, 'text_first': 'a', 'text_second': 'b'}).status_code, 400)
        segments = self.call('post', f'/segments/{first.id}/split', {
            'at_ms': 400, 'resume_ms': 550, 'text_first': ' [日](に) ', 'text_second': '[本](ほん)'}).json()['segments']
        self.assertEqual([(s['start_ms'], s['end_ms'], s['text'], s['raw_text']) for s in segments[:2]],
                         [(0, 400, '[日](に)', 'ほん)'), (550, 1000, '[本](ほん)', '')])
        self.assertEqual(len(segments), 4)

    def test_search(self):
        from library.search import fold, loose, romaji_to_hiragana
        for romaji, kana in [('kaiwa', 'かいわ'), ('kitte', 'きって'), ('matcha', 'まっちゃ'), ('konnichiwa', 'こんにちわ'),
                             ("kon'ya", 'こんや'), ('shinkansen', 'しんかんせん'), ('kyouto', 'きょうと'), ('mira-', 'みらー')]:
            self.assertEqual(romaji_to_hiragana(romaji), kana)
        self.assertEqual(fold('ミラーさん　ＡＢ'), 'みらーさんab')
        self.assertEqual(loose('とうきょう'), loose(romaji_to_hiragana('tokyo')))
        self.assertEqual(loose('こんにちは'), loose(romaji_to_hiragana('konnichiwa')))

        self.track.segments.create(start_ms=4000, end_ms=5000, text='[会話](かいわ)の[練習](れんしゅう)。ミラーさん')
        self.login('boss')
        found = lambda q: [(t['title'], t['title_match'], [s['index'] for s in t['segments']])
                           for t in self.call('get', f'/search?q={q}').json()]
        self.assertEqual(found('会話'), [('T', False, [4])])
        self.assertEqual(found('かいわ'), [('T', False, [4])])
        self.assertEqual(found('カイワ'), [('T', False, [4])])
        self.assertEqual(found('kaiwa'), [('T', False, [4])])
        self.assertEqual(found('renshuu'), [('T', False, [4])])
        self.assertEqual(found('mira-'), [('T', False, [4])])
        self.assertEqual(found('miraa'), [('T', False, [4])])
        self.assertEqual(found('にほん'), [('T', False, [1])])
        self.assertEqual(found('t'), [('T', True, [])])
        self.assertEqual(found('xyz'), [])
        self.assertEqual(found(' '), [])


    def test_upload_and_publish(self):
        from library.models import Chapter
        self.login('boss')
        with tempfile.TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            upload, data = 'ab' * 16, b'ID3 fake mp3 bytes'
            chunk = lambda offset, body: self.client.post(
                f'/api/editor/uploads/{upload}?offset={offset}', body, content_type='application/octet-stream',
                HTTP_X_CSRFTOKEN=self.client.cookies['csrftoken'].value)
            self.assertEqual(chunk(0, data[:10]).json(), {'size': 10})
            self.assertEqual(chunk(0, data[10:]).status_code, 409)  # not where the upload ends
            self.assertEqual(chunk(10, data[10:]).json(), {'size': len(data)})
            self.assertEqual(self.client.post('/api/editor/uploads/../x?offset=0', b'x', content_type='application/octet-stream',
                                              HTTP_X_CSRFTOKEN=self.client.cookies['csrftoken'].value).status_code, 404)

            chapter = self.call('post', '/chapters', {'textbook_id': self.track.chapter.textbook_id, 'title': ' New '}).json()
            self.assertEqual(chapter['title'], 'New')
            self.assertEqual(self.call('post', '/chapters', {'textbook_id': self.track.chapter.textbook_id, 'title': 'New'}).json(), chapter)

            new = self.call('post', '/tracks', {'upload_id': upload, 'filename': 'lesson 5.mp3', 'title': '', 'chapter_id': chapter['id']}).json()
            self.assertEqual((new['title'], new['status'], new['step'], new['chapter']), ('lesson 5', 'processing', 'convert', 'New'))
            track = Track.objects.get(pk=new['id'])
            with open(track.original.path, 'rb') as f:
                self.assertEqual(f.read(), data)
            self.assertFalse(os.path.exists(os.path.join(media, 'uploads', f'{upload}.part')))
            self.assertEqual(self.client.get(f'/api/editor/tracks/{track.id}/audio').status_code, 404)  # not converted yet

            self.assertEqual(self.call('patch', f'/tracks/{track.id}', {'status': 'published'}).status_code, 400)  # processing
            self.assertEqual(self.call('post', f'/tracks/{track.id}/process', {'step': 'split'}).status_code, 409)
            Track.objects.filter(pk=track.id).update(status='failed')
            self.assertEqual(self.call('post', f'/tracks/{track.id}/process', {'step': 'nope'}).status_code, 400)
            self.assertEqual(self.call('post', f'/tracks/{track.id}/process', {'step': 'convert'}).json()['status'], 'processing')
            Track.objects.filter(pk=track.id).update(status='draft', step='')
            self.student.tracks.add(track)
            self.assertFalse(self.student.available_tracks().filter(pk=track.id).exists())
            self.assertEqual(self.call('patch', f'/tracks/{track.id}', {'status': 'published'}).json()['status'], 'published')
            self.assertTrue(self.student.available_tracks().filter(pk=track.id).exists())
            self.assertEqual(self.call('patch', f'/tracks/{track.id}', {'status': 'processing'}).status_code, 400)


class PipelineTest(TestCase):
    """A synthetic recording through all the steps; speech recognition and the LLM are stubs"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings_override = override_settings(MEDIA_ROOT=self.tmp.name)
        self.settings_override.enable()

    def tearDown(self):
        self.settings_override.disable()
        self.tmp.cleanup()

    def recording(self):
        """4 phrases of a tone; long pauses (1.2 s) between them, short ones (0.15 s) inside two of them"""
        import numpy as np
        from library.pipeline import RATE, wav_bytes
        tone = lambda s: (np.sin(np.arange(int(s * RATE)) * 2 * np.pi * 440 / RATE) * 9000).astype(np.int16)
        quiet = lambda s: np.zeros(int(s * RATE), dtype=np.int16)
        parts = [quiet(0.5), tone(1), quiet(0.15), tone(0.8), quiet(1.2), tone(1.5), quiet(1.2),
                 tone(0.7), quiet(0.15), tone(0.7), quiet(1.2), tone(1.2), quiet(0.5)]
        path = os.path.join(self.tmp.name, 'lesson.wav')
        with open(path, 'wb') as f:
            f.write(wav_bytes(np.concatenate(parts)))
        return path

    def test_all_steps(self):
        from unittest import mock
        from library.models import Chapter
        from library.pipeline import add_track
        chapter = Chapter.objects.create(textbook=Textbook.objects.create(title='Book'), title='Ch')
        with open(self.recording(), 'rb') as f:
            track = add_track(chapter, 'Lesson', f, 'lesson.wav')
        student = Student.objects.create(name='me', code='ABCD2345')
        student.textbooks.add(chapter.textbook)
        self.assertFalse(student.available_tracks().exists())  # not published

        def chat(prompt, **kwargs):
            lines = prompt.rsplit('\n\n', 1)[1].split(':\n')[-1].strip().splitlines()  # the numbered list at the end
            if 'Lines to correct' in prompt:
                return '\n'.join(line.replace('雨です', '雨です。') for line in lines)
            return '\n'.join(line.replace('雨', '[雨](あめ)') for line in lines)

        with mock.patch('library.openrouter.transcribe', return_value='雨です'), \
                mock.patch('library.openrouter.chat', side_effect=chat):
            call_command('process_jobs', '--once', stdout=open(os.devnull, 'w'))

        track.refresh_from_db()
        self.assertEqual((track.status, track.step), ('draft', ''), track.log)
        self.assertAlmostEqual(track.length, 10.8, places=1)
        self.assertTrue(os.path.exists(track.audio.path))
        segments = list(track.segments.all())
        self.assertEqual(len(segments), 4, track.log)  # the short pauses stay inside the phrases
        self.assertTrue(all(a.end_ms < b.start_ms for a, b in zip(segments, segments[1:])) and segments[-1].end_ms <= 10800)
        self.assertTrue(segments[0].end_ms < segments[1].start_ms)
        self.assertEqual({(s.text, s.raw_text) for s in segments}, {('[雨](あめ)です。', '雨です')})

        with mock.patch('library.openrouter.transcribe', side_effect=RuntimeError('no key')):
            track.status, track.step = 'processing', 'transcribe'
            track.save()
            track.segments.update(text='')
            call_command('process_jobs', '--once', stdout=open(os.devnull, 'w'))
        track.refresh_from_db()
        self.assertEqual((track.status, track.step), ('failed', 'transcribe'))
        self.assertIn('ОШИБКА no key', track.log)


class TutorApiTest(TestCase):
    def setUp(self):
        from library.models import Chapter
        book = Textbook.objects.create(title='Book')
        chapter = Chapter.objects.create(textbook=book, title='Ch')
        self.track = Track.objects.create(chapter=chapter, title='T')
        self.hidden = Track.objects.create(chapter=chapter, title='Hidden', status='draft')
        for start, text in [(0, '[日本](にほん)です。'), (1000, ''), (2000, 'はい。')]:
            self.track.segments.create(start_ms=start, end_ms=start + 900, text=text)
        self.hidden.segments.create(start_ms=0, end_ms=900, text='秘密。')
        student = Student.objects.create(name='me', code='ABCD2345')
        student.textbooks.add(book)
        self.client.post('/api/login', {'code': 'abcd2345'}, content_type='application/json')

    def test_translation_and_grammar(self):
        from unittest import mock
        first, empty, last = self.track.segments.all()
        with mock.patch('library.openrouter.chat', return_value='1. Это Япония.\n2. Да.') as chat:
            url = f'/api/tracks/{self.track.id}/translation'
            expected = [{'segment_id': first.id, 'text': 'Это Япония.'}, {'segment_id': empty.id, 'text': ''},
                        {'segment_id': last.id, 'text': 'Да.'}]
            self.assertEqual(self.client.get(url).json(), expected)
            self.assertIn('1. 日本です。\n2. はい。', chat.call_args.args[0])  # plain text, no empty lines
            self.assertEqual(self.client.get(url).json(), expected)
            self.assertEqual(chat.call_count, 1)  # the second time from the cache
            first.text = '[日本](にっぽん)です。'  # furigana only: the translation stays
            first.save()
            self.client.get(url)
            self.assertEqual(chat.call_count, 1)
            last.text = 'いいえ。'  # the text changed: asked again
            last.save()
            self.client.get(url)
            self.assertEqual(chat.call_count, 2)
            self.assertEqual(self.client.get(url + '?lang=xx').status_code, 400)
            self.assertEqual(self.client.get(f'/api/tracks/{self.hidden.id}/translation').status_code, 404)

        with mock.patch('library.openrouter.chat', return_value='**です** — связка') as chat:
            url = f'/api/segments/{first.id}/grammar?lang=en'
            self.assertEqual(self.client.get(url).json(), {'segment_id': first.id, 'text': '**です** — связка'})
            self.client.get(url)
            self.assertEqual(chat.call_count, 1)
            self.assertIn('English', chat.call_args.args[0])
            self.assertEqual(self.client.get(f'/api/segments/{empty.id}/grammar').status_code, 400)
            self.assertEqual(self.client.get(f'/api/segments/{self.hidden.segments.get().id}/grammar').status_code, 404)

        with mock.patch('library.openrouter.chat', side_effect=RuntimeError('HTTP 402')):
            self.assertEqual(self.client.get(f'/api/segments/{last.id}/grammar').status_code, 502)
