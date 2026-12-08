"""Verify saved live evaluation answers in the running local React app using a fresh Chrome profile."""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.request import urlopen
from uuid import UUID

from dotenv import dotenv_values
from websockets.sync.client import connect


class Page:
    """Minimal Chrome DevTools client for reading and interacting with one local tab."""

    def __init__(self, ws):
        self.ws = ws
        self.serial = 0

    def call(self, method, **params):
        self.serial += 1
        self.ws.send(json.dumps(dict(id=self.serial, method=method, params=params)))
        while True:
            message = json.loads(self.ws.recv(timeout=15))
            if message.get('id') == self.serial:
                if 'error' in message:
                    raise RuntimeError(f'{method} failed')
                return message['result']

    def js(self, expression):
        result = self.call('Runtime.evaluate', expression=expression, returnByValue=True)
        if 'exceptionDetails' in result:
            raise RuntimeError('Browser expression failed')
        return result['result'].get('value')

    def wait(self, expression):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.js(expression):
                return
            time.sleep(.1)
        raise RuntimeError(f'Browser timed out waiting for {expression}')


def words(text):
    # Markdown punctuation, list markers and table dividers disappear when rendered.
    return re.findall(r'[\w]+', text.casefold())


def verify(page, threads):
    base = 'http://127.0.0.1:5173'
    page.call('Page.navigate', url=base)
    page.wait("document.querySelector('#credential') !== null")
    page.js("document.querySelector('#credential').focus()")
    page.call('Input.insertText', text=dotenv_values(Path(__file__).resolve().parents[1] / '.env')['LOCAL_LOGIN_SECRET'])
    page.js("document.querySelector('form button').click()")
    page.wait("document.querySelector('.app-shell') !== null")
    for cid, expected in threads.items():
        previous = page.js('performance.timeOrigin')
        page.call('Page.navigate', url=f'{base}/?conversation={UUID(cid)}')
        page.wait(f'performance.timeOrigin !== {previous}')
        # The URL query can change within the same document on subsequent navigation.
        page.wait(f"document.querySelectorAll('.message.assistant').length >= {len(expected)}")
        actual = page.js("Array.from(document.querySelectorAll('.message.assistant .message-bubble'), e=>e.innerText)")
        for index, answer in enumerate(expected):
            if words(actual[index]) != words(answer):
                raise ValueError(f'Rendered answer differs in {cid} turn {index + 1}')
        page.js("document.querySelector('.message.assistant .view-evidence').click()")
        page.wait("document.querySelector('.evidence-content') !== null")
    page.js("document.querySelector('button[aria-label=\"Sign out\"]').click()")
    page.wait("document.querySelector('#credential') !== null")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('responses', type=Path)
    parser.add_argument('--chrome', default='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    args = parser.parse_args()
    threads = defaultdict(list)
    for line in args.responses.read_text().splitlines():
        row = json.loads(line)
        threads[row['conversation_id']].append(row['answer'])
    with tempfile.TemporaryDirectory() as profile:
        chrome = subprocess.Popen([args.chrome, '--headless=new', '--disable-background-networking', '--no-first-run',
            '--remote-debugging-port=0', f'--user-data-dir={profile}', 'about:blank'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            port_file = Path(profile) / 'DevToolsActivePort'
            for _ in range(100):
                if port_file.is_file():
                    break
                time.sleep(.1)
            port = int(port_file.read_text().splitlines()[0])
            with urlopen(f'http://127.0.0.1:{port}/json/list', timeout=5) as response:
                tab = next(t for t in json.load(response) if t['type'] == 'page')
            with connect(tab['webSocketDebuggerUrl'], proxy=None) as ws:
                verify(Page(ws), threads)
        finally:
            chrome.terminate()
            chrome.wait(timeout=15)
    print(f'Checked {sum(map(len, threads.values()))} rendered answers across {len(threads)} reopened conversations.')


if __name__ == '__main__':
    main()
