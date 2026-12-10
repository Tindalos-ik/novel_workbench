import re


MAX_PUBLIC_TEXT = 4 * 1024 * 1024
_REPLACEMENT = '[已脱敏]'
_KEYS = ('authorization', 'proxy-authorization', 'api-key', 'api_key', 'apikey', 'api key',
         'x-api-key', 'x_api_key', 'password', 'secret', 'client-secret', 'client_secret',
         'access-token', 'access_token', 'refresh-token', 'refresh_token', 'id-token', 'id_token',
         'cookie', 'set-cookie')
_BARE = ('sk-', 'ghp_', 'gho_', 'ghu_', 'ghs_', 'ghr_', 'github_pat_', 'aiza', 'ya29.', 'eyj')
_HEADS = (*_KEYS, *_BARE, 'bearer', 'basic', 'http://', 'https://')
_PREFIXES = {word[:n] for word in _HEADS for n in range(1, len(word))}
_LOOKBACK = max(map(len, _PREFIXES))
_HEAD = re.compile(r'(?i)(?<![A-Za-z0-9_])(?:'
                   + '|'.join(re.escape(s) for s in (*_BARE, 'http://', 'https://'))
                   + r'|(?:' + '|'.join(re.escape(s) for s in (*_KEYS, 'bearer', 'basic'))
                   + r')(?![A-Za-z0-9_]))')
_TOKEN_END = re.compile(r'''[\s,;"'<>\]}]''')
_BASIC_VALUE = re.compile(r'[A-Za-z0-9+/=]{16,}\Z')
_URL_END = re.compile(r'''[\s"'<>)\]}]''')
_WS = re.compile(r'\s*')
_AUTH_SCHEME = re.compile(r'(?i)(?:bearer|basic)\s+')
_ASSIGN = re.compile(r'''["']?\s*[:=]\s*''')
_PENDING_ASSIGN = re.compile(r'''["']?\s*[:=]?\s*\Z''')
_QUOTED_END = {quote: re.compile(rf'(?<!\\){quote}') for quote in ('"', "'")}
_END_HEADER = re.compile('\n')
_ANSI = re.compile(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|.)')
_CONTROL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]')


def controls(text):
    return _CONTROL.sub('', _ANSI.sub('', text))


def _boundary(char):
    return not (char.isascii() and (char.isalnum() or char == '_'))


class TextFilter:
    """Stream public text without publishing partial recognized credential syntaxes."""

    __slots__ = ('tail', 'discard', 'previous')

    def __init__(self):
        self.tail = ''
        self.discard = None
        self.previous = ' '

    def feed(self, data, *, final=False):
        text, self.tail = self.tail + controls(data), ''
        out = []
        pos = 0
        end = len(text)

        def hold(start, terminator, prefix=''):
            if end - start <= 2048:
                self.tail = text[start:]
            else:
                out.extend((prefix, _REPLACEMENT))
                self.discard = terminator

        while pos < end:
            if self.discard is not None:
                stop = self.discard.search(text, pos)
                if stop is None:
                    break
                self.discard = None
                pos = stop.start()
            match = _HEAD.search(text, pos)
            while match and match.start() == 0 and not _boundary(self.previous):
                match = _HEAD.search(text, 1)
            if match is None:
                tail = end
                if not final:
                    for i in range(max(pos, end - _LOOKBACK), end):
                        if _boundary(text[i - 1] if i else self.previous) and text[i:].lower() in _PREFIXES:
                            tail = i
                            self.tail = text[i:]
                            break
                out.append(text[pos:tail])
                break

            a, b = match.span()
            out.append(text[pos:a])
            head = match[0].lower()
            if head.startswith('http'):
                stop = _URL_END.search(text, b)
                if stop is None and not final:
                    hold(a, _URL_END)
                    break
                pos = stop.start() if stop else end
                url = text[a:pos]
                host_start = b - a
                host_end = url.find('/', host_start)
                limit = len(url) if host_end < 0 else host_end
                for delimiter in ('?', '#'):
                    end_of_host = url.find(delimiter, host_start, limit)
                    if end_of_host >= 0:
                        limit = end_of_host
                if (userinfo := url.find('@', host_start, limit)) >= 0:
                    url = url[:host_start] + _REPLACEMENT + url[userinfo:]
                if delimiter := re.search(r'[?#]', url):
                    url = url[:delimiter.end()] + _REPLACEMENT
                out.append(url)
                continue

            prefix = ''
            start = b
            if head in _KEYS:
                assignment = _ASSIGN.match(text, b)
                if assignment is None:
                    if not final and _PENDING_ASSIGN.fullmatch(text, b):
                        hold(a, _END_HEADER)
                        break
                    out.append(text[a:b])
                    pos = b
                    continue
                start = assignment.end()
                possible = text[start:start + 6].lower()
                if not final and end - start <= 6 and any(s.startswith(possible) for s in ('bearer', 'basic')):
                    hold(a, _TOKEN_END, text[a:start])
                    break
                if auth := _AUTH_SCHEME.match(text, start):
                    start = auth.end()
                prefix = text[a:assignment.end()]
                if start < end and text[start] in ('"', "'"):
                    quote = text[start]
                    found = _QUOTED_END[quote].search(text, start + 1)
                    if found is None and not final:
                        hold(a, _QUOTED_END[quote], prefix)
                        break
                    out.extend((prefix, quote, _REPLACEMENT))
                    if found is not None:
                        out.append(quote)
                    pos = found.end() if found is not None else end
                    continue
            elif head in ('bearer', 'basic'):
                start = _WS.match(text, b).end()
                if start == b and start < end:
                    out.append(text[a:b])
                    pos = b
                    continue
                if start == end and not final:
                    hold(a, _TOKEN_END)
                    break

            terminator = _END_HEADER if head in ('cookie', 'set-cookie') else _TOKEN_END
            stop = terminator.search(text, start)
            if stop is None and not final:
                hold(a, terminator, prefix)
                break
            pos = stop.start() if stop else end
            if (start == pos and (head in _KEYS or head in ('bearer', 'basic'))
                    or head == 'basic' and not _BASIC_VALUE.fullmatch(text, start, pos)):
                out.append(text[a:pos])
            else:
                out.extend((prefix, _REPLACEMENT))
        committed = end - len(self.tail)
        if committed:
            self.previous = text[committed - 1]
        return ''.join(out)


def redact(text, limit=24000):
    return TextFilter().feed(text[:limit], final=True)
