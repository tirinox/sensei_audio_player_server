"""OpenRouter: speech recognition and chat (https://openrouter.ai/docs). Plain HTTP, no SDK."""
import base64
import json
import time
import urllib.error
import urllib.request

from django.conf import settings

API = 'https://openrouter.ai/api/v1'
# providers must not keep or train on the recordings and texts
PRIVACY = {'data_collection': 'deny'}


def _post(path, body, timeout=120, attempts=3):
    if not settings.OPENROUTER_KEY:
        raise RuntimeError('OPENROUTER_KEY is not set')
    request = urllib.request.Request(f'{API}{path}', json.dumps(body).encode(), {
        'Authorization': f'Bearer {settings.OPENROUTER_KEY}',
        'Content-Type': 'application/json',
        'X-Title': 'Sensei Audio Player',
    })
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError as e:
            # rate limits and provider hiccups pass; a bad request or a bad key do not
            if e.code not in (408, 429, 500, 502, 503, 504, 524, 529) or attempt == attempts:
                raise RuntimeError(f'OpenRouter {path}: HTTP {e.code} {e.read().decode(errors="replace")[:500]}') from e
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == attempts:
                raise RuntimeError(f'OpenRouter {path}: {e}') from e
        time.sleep(2 * attempt)


def transcribe(wav_bytes, language='ja'):
    """Text of a short recording (WAV bytes)"""
    answer = _post('/audio/transcriptions', {
        'model': settings.ASR_MODEL,
        'input_audio': {'data': base64.b64encode(wav_bytes).decode(), 'format': 'wav'},
        'language': language,
        'temperature': 0,
        'provider': PRIVACY,
    })
    return answer['text'].strip()


def chat(prompt, temperature=0.2, max_tokens=8000, model=None, timeout=300, attempts=3):
    """The LLM's answer to one user message"""
    model = model or settings.LLM_MODEL
    answer = _post('/chat/completions', {
        'model': model,
        'messages': [{'role': 'user', 'content': prompt}],
        'temperature': temperature,
        'max_tokens': max_tokens,
        # a plain answer, as deepseek-chat gave: thinking models would spend the tokens on reasoning
        'reasoning': {'enabled': False},
        'provider': PRIVACY,
    }, timeout=timeout, attempts=attempts)
    choice = answer['choices'][0]
    if not choice['message'].get('content'):
        raise RuntimeError(f'Empty answer of {model}, finish_reason={choice.get("finish_reason")}')
    return choice['message']['content']
