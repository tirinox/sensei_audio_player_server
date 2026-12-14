"""Search of tracks by title and phrases: kanji, kana (hiragana = katakana) or romaji ("kaiwa" finds 会話 read かいわ)"""
import re
import unicodedata

from ninja import Schema

from .models import FURIGANA, Segment, strip_furigana

# Hepburn and kunrei-shiki; longer spellings are tried first
ROMAJI = {
    'a': 'あ', 'i': 'い', 'u': 'う', 'e': 'え', 'o': 'お',
    'ka': 'か', 'ki': 'き', 'ku': 'く', 'ke': 'け', 'ko': 'こ',
    'ga': 'が', 'gi': 'ぎ', 'gu': 'ぐ', 'ge': 'げ', 'go': 'ご',
    'sa': 'さ', 'shi': 'し', 'si': 'し', 'su': 'す', 'se': 'せ', 'so': 'そ',
    'za': 'ざ', 'ji': 'じ', 'zi': 'じ', 'zu': 'ず', 'ze': 'ぜ', 'zo': 'ぞ',
    'ta': 'た', 'chi': 'ち', 'ti': 'ち', 'tsu': 'つ', 'tu': 'つ', 'te': 'て', 'to': 'と',
    'da': 'だ', 'di': 'ぢ', 'du': 'づ', 'de': 'で', 'do': 'ど',
    'na': 'な', 'ni': 'に', 'nu': 'ぬ', 'ne': 'ね', 'no': 'の',
    'ha': 'は', 'hi': 'ひ', 'fu': 'ふ', 'hu': 'ふ', 'he': 'へ', 'ho': 'ほ',
    'ba': 'ば', 'bi': 'び', 'bu': 'ぶ', 'be': 'べ', 'bo': 'ぼ',
    'pa': 'ぱ', 'pi': 'ぴ', 'pu': 'ぷ', 'pe': 'ぺ', 'po': 'ぽ',
    'ma': 'ま', 'mi': 'み', 'mu': 'む', 'me': 'め', 'mo': 'も',
    'ya': 'や', 'yu': 'ゆ', 'yo': 'よ',
    'ra': 'ら', 'ri': 'り', 'ru': 'る', 're': 'れ', 'ro': 'ろ',
    'la': 'ら', 'li': 'り', 'lu': 'る', 'le': 'れ', 'lo': 'ろ',
    'wa': 'わ', 'wo': 'を',
    'sha': 'しゃ', 'shu': 'しゅ', 'sho': 'しょ', 'she': 'しぇ',
    'cha': 'ちゃ', 'chu': 'ちゅ', 'cho': 'ちょ', 'che': 'ちぇ',
    'ja': 'じゃ', 'ju': 'じゅ', 'jo': 'じょ', 'je': 'じぇ',
    'fa': 'ふぁ', 'fi': 'ふぃ', 'fe': 'ふぇ', 'fo': 'ふぉ',
    '-': 'ー',
}
for consonant, kana in {'k': 'き', 'g': 'ぎ', 's': 'し', 'z': 'じ', 't': 'ち', 'c': 'ち', 'n': 'に', 'h': 'ひ',
                        'b': 'び', 'p': 'ぴ', 'm': 'み', 'r': 'り', 'j': 'じ'}.items():
    for vowel, small in {'a': 'ゃ', 'u': 'ゅ', 'o': 'ょ'}.items():
        ROMAJI.setdefault(f'{consonant}y{vowel}', kana + small)  # kya, sya, tya, cya, jya...
VOWELS = set('aiueo')

# Readings that sound alike: long vowels (とうきょう ~ ときょ ~ tokyo), particles は/へ/を, ぢ/づ
LONG_VOWELS = [
    (re.compile('(?<=[あかがさざただなはばぱまやらわゃ])あ'), ''),
    (re.compile('(?<=[いきぎしじちぢにひびぴみり])い'), ''),
    (re.compile('(?<=[おこごそぞとどのほぼぽもよろょを])[うお]'), ''),
    (re.compile('(?<=[うくぐすずつづぬふぶぷむゆるゅ])う'), ''),
    (re.compile('(?<=[えけげせぜてでねへべぺめれ])い'), ''),
]
SOUND_ALIKE = str.maketrans({'は': 'わ', 'へ': 'え', 'を': 'お', 'ぢ': 'じ', 'づ': 'ず', 'ー': None})


def romaji_to_hiragana(text):
    """'kaiwa' -> 'かいわ', 'kitte' -> 'きって', 'konnichiwa' -> 'こんにちわ'; other characters are kept"""
    out, i = [], 0
    while i < len(text):
        rest = text[i:]
        if rest[0] == 'n' and (len(rest) == 1 or rest[1] not in VOWELS | {'y'}):
            out.append('ん')
            # n' always, nn when not followed by a vowel (konnichiwa: ん + に)
            i += 2 if rest[1:2] == "'" or rest[1:2] == 'n' and rest[2:3] not in VOWELS | {'y'} else 1
            continue
        if len(rest) > 1 and rest[0] == rest[1] and rest[0] not in VOWELS | {'n', '-'} or rest.startswith('tch'):
            out.append('っ')  # kitte, matcha
            i += 1
            continue
        for size in (3, 2, 1):
            if rest[:size] in ROMAJI:
                out.append(ROMAJI[rest[:size]])
                i += size
                break
        else:
            out.append(rest[0])
            i += 1
    return ''.join(out)


def fold(text):
    """Comparable form: NFKC (full-width -> ASCII), lower case, katakana -> hiragana, no spaces"""
    text = unicodedata.normalize('NFKC', text).lower()
    text = ''.join(chr(ord(c) - 0x60) if 'ァ' <= c <= 'ヶ' else c for c in text)
    return re.sub(r'\s+', '', text)


def loose(text):
    for pattern, replacement in LONG_VOWELS:
        text = pattern.sub(replacement, text)
    return text.translate(SOUND_ALIKE)


def reading(text):
    """'[会話](かいわ)の練習' -> 'かいわの練習'"""
    return FURIGANA.sub(r'\2', text)


def matcher(query):
    """A function telling whether a text (with furigana markup) matches the query"""
    query = fold(query)
    forms = {query}
    if re.search('[a-z]', query):
        forms.add(romaji_to_hiragana(query))
    loose_forms = {loose(f) for f in forms if f}

    def matches(text):
        plain, kana = fold(strip_furigana(text)), fold(reading(text))
        return any(f in plain or f in kana for f in forms) or any(f in loose(kana) for f in loose_forms)

    return matches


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


def search_tracks(query, tracks, limit=100, per_track=5):
    """Tracks (with chapter__textbook selected) whose title or phrases match, in the given order"""
    matches = matcher(query)
    # ponytail: scans every segment per query (~10k rows, well under 0.1 s); add a precomputed folded column if it grows
    hits = {}
    for track_id, segment_id, index_text in Segment.objects.order_by('track_id', 'start_ms').values_list('track_id', 'id', 'text'):
        positions = hits.setdefault(track_id, {'count': 0, 'segments': []})
        positions['count'] += 1
        if matches(index_text):
            positions['segments'].append({'id': segment_id, 'index': positions['count'], 'text': index_text})
    results = []
    for track in tracks:
        found = hits.get(track.id, {'segments': []})['segments']
        title_match = matches(track.title)
        if title_match or found:
            results.append({
                'id': track.id, 'title': track.title, 'textbook': track.chapter.textbook.title,
                'chapter': track.chapter.title, 'title_match': title_match,
                'n_matches': len(found), 'segments': found[:per_track],
            })
            if len(results) == limit:
                break
    return results

