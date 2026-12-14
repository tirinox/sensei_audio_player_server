"""
AI help for students: translation of a track and grammar of a phrase, on request. Answers are kept in AiAnswer,
shared by all students; an answer is made again when the segment text or the prompt changes (source_hash).
"""
import hashlib

from django.conf import settings

from . import openrouter, prompts
from .models import AiAnswer, strip_furigana
from .pipeline import numbered, parse_numbered

# a student waits for the answer: nginx gives the API 60 s, so one try and no retries
INTERACTIVE = {'timeout': 55, 'attempts': 1}


PROMPTS = {'translation': prompts.TRANSLATION, 'grammar': prompts.GRAMMAR}


def source_hash(segment, kind):
    """Of the segment text and the prompt: a new text or a new prompt makes the answer again"""
    return hashlib.sha1((PROMPTS[kind] + strip_furigana(segment.text)).encode()).hexdigest()


def cached(segments, kind, language):
    """{segment_id: answer text} of the answers still valid for the segment texts"""
    answers = AiAnswer.objects.filter(segment__in=segments, kind=kind, language=language)
    hashes = {s.id: source_hash(s, kind) for s in segments}
    return {a.segment_id: a.answer for a in answers if a.source_hash == hashes[a.segment_id]}


def save(segment, kind, language, answer):
    AiAnswer.objects.update_or_create(segment=segment, kind=kind, language=language, defaults={
        'source_hash': source_hash(segment, kind), 'answer': answer, 'model': settings.AI_MODEL})


def about(track, language):
    return {'textbook': track.chapter.textbook.title, 'chapter': track.chapter.title, 'title': track.title,
            'language': settings.AI_LANGUAGES[language]}


def translate_track(track, language):
    """[(segment, translation)] of all segments; if any is missing, the whole track goes in one request"""
    segments = list(track.segments.all())
    with_text = [s for s in segments if s.text]
    done = cached(with_text, 'translation', language)
    if len(done) < len(with_text):
        # ponytail: one request per track (≤ ~120 lines today); chunk it like pipeline.correct if tracks grow
        prompt = prompts.TRANSLATION.format(**about(track, language)) + '\n' + numbered(s.plain_text for s in with_text)
        lines = parse_numbered(openrouter.chat(prompt, model=settings.AI_MODEL, **INTERACTIVE), len(with_text))
        for segment, line in zip(with_text, lines):
            save(segment, 'translation', language, line)
            done[segment.id] = line
    return [(s, done.get(s.id, '')) for s in segments]


def explain_grammar(segment, language):
    """Markdown explanation of the phrase, with the whole track as context"""
    if answer := cached([segment], 'grammar', language).get(segment.id):
        return answer
    track = segment.track
    context = '\n'.join(s.plain_text for s in track.segments.all() if s.text)
    prompt = prompts.GRAMMAR.format(**about(track, language), context=context, phrase=segment.plain_text)
    answer = openrouter.chat(prompt, temperature=0.3, max_tokens=3000, model=settings.AI_MODEL, **INTERACTIVE).strip()
    save(segment, 'grammar', language, answer)
    return answer
