"""Run with the upgraded venv's python -I. No checkout imports or persistent account."""

import json
import os
import re
import secrets
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import uvicorn

HERE = Path(__file__).resolve().parent
HOST = '127.0.0.1'
WEB = f'http://{HOST}:19041'
PROVIDER = f'http://{HOST}:19042'
MODEL = 'queue-fixture'
models = [MODEL, 'queue-alternate']
state = {'runs': [], 'titles': [], 'finished': [], 'errors': [], 'requests': [], 'closed': []}
gates = {f'hold-{key}': threading.Event() for key in (
    'first', 'stop', 'off', 'eof', 'mobile', 'edit', 'regenerate', 'inactive',
    'archive', 'delete', 'clone', 'auto', 'resume', 'missing', 'cancel',
)}


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, value):
        data = json.dumps(value).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/runs':
            return self.respond(state)
        if path == '/v1/models':
            data = [dict(id=model, object='model', created=1, owned_by='test') for model in models]
            return self.respond({'object': 'list', 'data': data})
        self.send_error(404)

    def do_POST(self):
        if self.path == '/hide-alternate':
            models.remove('queue-alternate')
            return self.respond(True)
        if self.path.startswith('/release/'):
            gates[self.path.split('/')[-1]].set()
            return self.respond(True)
        if self.path != '/v1/chat/completions':
            return self.send_error(404)
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if body['model'] not in models:
            state['errors'].append('unexpected model')
            return self.send_error(400)
        prompt = body['messages'][-1]['content']
        meta = dict(id='chatcmpl-' + uuid4().hex, created=int(time.time()), model=body['model'])
        if not body.get('stream'):
            answer = {}
            if 'title' in prompt.lower():
                title = 'Refined example' if 'Fixture reply' in prompt else 'First example'
                state['titles'].append(title)
                answer = dict(title=title)
            message = dict(role='assistant', content=json.dumps(answer))
            choice = dict(index=0, message=message, finish_reason='stop')
            return self.respond(dict(meta, object='chat.completion', choices=[choice]))

        # Exercise the legacy parser's deliberate early break, not a code engine.
        # A non-executable tag triggers a follow-up request without running Python.
        handoff = re.search(r'\bhandoff-(true|false)-(stop|eof|damaged)\b', str(body['messages']))
        if handoff:
            key = handoff.group(0)
            prompt = key + '-final' if key in state['runs'] else key
        state['requests'].append(dict(
            model=body['model'], context=[m['content'] for m in body['messages']],
            params={key: body.get(key) for key in ('temperature', 'top_p', 'seed', 'max_tokens')},
        ))
        state['runs'].append(prompt)
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()

        def delta(data, finish=None):
            choice = dict(index=0, delta=data, finish_reason=finish)
            chunk = dict(meta, object='chat.completion.chunk', choices=[choice])
            self.wfile.write(f'data: {json.dumps(chunk)}\n\n'.encode())
            self.wfile.flush()

        try:
            delta(dict(role='assistant', content='Fixture reply '))
            if handoff and prompt == key:
                if key.endswith('-damaged'):
                    self.wfile.write(b'data: {not-json}\n\n')
                delta(dict(content='<code_interpreter type="fixture">'))
                delta(dict(content='fixture marker</code_interpreter>'))
                return
            if handoff:
                delta(dict(content='final marker'))
                if key.endswith('-eof'):
                    return
            if prompt in gates and not gates[prompt].wait(180):
                state['errors'].append('timed out: ' + prompt)
                return
            if prompt == 'hold-eof':
                return  # Partial text and clean transport EOF, no successful finish.
            delta(dict(content='for ' + prompt))
            delta({}, 'stop')
            self.wfile.write(b'data: [DONE]\n\n')
            state['finished'].append(prompt)
        except ConnectionError:
            if prompt not in ('hold-off', 'hold-stop', 'hold-archive', 'hold-delete', 'hold-cancel'):
                state['errors'].append('unexpected disconnect: ' + prompt)
        finally:
            state['closed'].append(prompt)


def run(tmp, provider):
    expected = (HERE.parents[2] / 'FORK_VERSION').read_text().strip()
    if not sys.flags.isolated or version('open-webui') != expected:
        raise RuntimeError(f'Use python -I with installed open-webui=={expected}')
    browser_env = {k: os.environ[k] for k in ('PATH', 'PLAYWRIGHT_BROWSERS_PATH', 'LANG') if k in os.environ}
    browser_env.update(HOME=tmp, TMPDIR=tmp)
    os.chdir(tmp)
    os.environ.clear()
    os.environ.update(
        browser_env, DATA_DIR=tmp, DATABASE_URL=f'sqlite:///{tmp}/test.db', WEBUI_SECRET_KEY=secrets.token_hex(32),
        WEBUI_AUTH='False', WEBUI_URL=WEB, CORS_ALLOW_ORIGIN=WEB, FROM_INIT_PY='True', ENABLE_OLLAMA_API='False',
        ENABLE_OPENAI_API='True', OPENAI_API_BASE_URLS=PROVIDER + '/v1', OPENAI_API_KEYS='fixture-only',
        DEFAULT_MODELS=MODEL, GLOBAL_LOG_LEVEL='WARNING', OFFLINE_MODE='True', RAG_EMBEDDING_MODEL='',
        ENABLE_RAG_HYBRID_SEARCH='False',
        ENABLE_VERSION_UPDATE_CHECK='False', DO_NOT_TRACK='True', HF_HUB_OFFLINE='1', PYTHON_DOTENV_DISABLED='1',
    )
    import open_webui
    from open_webui.env import FRONTEND_BUILD_DIR

    package = Path(sysconfig.get_path('purelib')).resolve() / 'open_webui'
    if Path(open_webui.__file__).resolve().parent != package or FRONTEND_BUILD_DIR != package / 'frontend':
        raise RuntimeError('Backend and frontend must come from the installed wheel')
    print('Qualifying', expected, package, flush=True)
    threading.Thread(target=provider.serve_forever, daemon=True).start()
    server = uvicorn.Server(uvicorn.Config('open_webui.main:app', host=HOST, port=19041, access_log=False))
    worker = threading.Thread(target=server.run, daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 150
        while not server.started:
            if not worker.is_alive() or time.monotonic() > deadline:
                raise RuntimeError('Wheel failed to start')
            time.sleep(0.2)
        subprocess.run(['node', HERE / 'qualify.mjs', WEB, PROVIDER], env=browser_env, check=True, timeout=600)
    finally:
        for gate in gates.values():
            gate.set()
        server.should_exit = True
        worker.join(timeout=15)
        provider.shutdown()
        print('Provider:', {k: v for k, v in state.items() if k not in ('requests', 'closed')}, flush=True)
    if state['errors'] or worker.is_alive():
        raise RuntimeError('Fixture or shutdown failed')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as root, ThreadingHTTPServer((HOST, 19042), Provider) as fixture:
        run(root, fixture)
