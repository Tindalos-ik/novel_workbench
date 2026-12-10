"""Opt in with NOVEL_WORKBENCH_OMP_LIVE=1. Uses the local OMP login unchanged."""

import asyncio
import base64
import json
import os
import socket
import struct
import threading
import urllib.request
import zlib
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import pytest
import uvicorn

from app.agents.providers.omp import PROVIDER, OmpError


pytestmark = pytest.mark.skipif(os.getenv('NOVEL_WORKBENCH_OMP_LIVE') != '1', reason='requires local OMP authorization')


def _blue_image():
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))

    image = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>2I5B', 64, 64, 8, 2, 0, 0, 0))
             + chunk(b'IDAT', zlib.compress((b'\0' + b'\0\0\xff' * 64) * 64)) + chunk(b'IEND', b''))
    return {'type':'image', 'name':'blue.png', 'mimeType':'image/png', 'data':base64.b64encode(image).decode()}


def test_live_omp_approval_stream_and_native_memory_inside_uvicorn():
    exe = Path(os.environ.get('NOVEL_WORKBENCH_OMP_EXE', Path.home() / '.omp-bin' / 'omp.exe'))
    assert exe.is_absolute() and exe.is_file(), 'Set NOVEL_WORKBENCH_OMP_EXE to the existing native OMP executable.'
    config = {'model':'openai-codex/gpt-6.2-sol', 'thinking':'low', 'autoCompaction':False}
    marker = 'WORKBENCH_' + uuid4().hex[:12].upper()
    error = []
    evidence = {}

    async def exercise():
        with TemporaryDirectory(prefix='wb-omp-live-') as temp:
            root, state = Path(temp)/'synthetic-novel', Path(temp)/'native-state'
            root.mkdir()
            state.mkdir()
            (root/'project.json').write_text(json.dumps({'id':uuid4().hex,'title':'Synthetic'}), encoding='utf-8')
            events, approvals = [], asyncio.Queue()

            async def emit(kind, data):
                events.append((kind, data))
                if kind == 'approval.request':
                    approvals.put_nowait(data)

            async def request_for(path):
                request = await asyncio.wait_for(approvals.get(), 18)
                assert path in request['description'] and 'Allow tool: write' in request['description']
                return request

            first = await PROVIDER.open(exe, root, state, None, config, emit)
            sid = first.native_id
            try:
                assert (await first.action('state', {}))['modelId'] == config['model']
                evidence['rpcReady'] = True
                catalog = (await first.action('models', {}))['models']
                assert any(row['id'] == config['model'] and 'image' in row['modalities'] for row in catalog)
                for level in ('medium', 'low'):
                    chosen = await first.action('configure', {'values': {'thinking': level}})
                    assert chosen['thinkingLevel'] == level
                evidence['nativeCatalogAndEffort'] = True
                turn = asyncio.create_task(first.send(
                    f'Remember this exact marker for the next conversation turn: {marker}. '
                    'Use the native write tool once to create approval-proof.txt in the current synthetic project, '
                    'with the content WORKBENCH_WRITE_OK. Use no other tools or paths. '
                    'After the tool completes, respond with just the marker.', []))
                try:
                    approval = await request_for('approval-proof.txt')
                    option = next(x['id'] for x in approval['options'] if x['label'] == 'Approve')
                    await first.approve(approval['requestId'], option)
                    await asyncio.wait_for(turn, 23)
                finally:
                    if not turn.done():
                        turn.cancel()
                        await asyncio.gather(turn, return_exceptions=True)
                assert (root/'approval-proof.txt').read_text(encoding='utf-8') == 'WORKBENCH_WRITE_OK'
                assert any(k == 'file.change' and v == {'path':'approval-proof.txt','operation':'write'} for k,v in events)
                reply = [v for k,v in events if k == 'message.end' and v.get('text')][-1]
                deltas = [v['text'] for k,v in events if k == 'text.delta' and v['messageId'] == reply['messageId']]
                assert deltas and ''.join(deltas) == reply['text'] == marker
                evidence['firstDeltaCount'] = len(deltas)
            finally:
                await first.close()
            assert first.rpc.process.returncode == 0
            events.clear()
            resumed = await PROVIDER.open(exe, root, state, sid, config, emit)
            try:
                assert resumed.native_id == sid and (await resumed.action('state', {}))['modelId'] == config['model']
                await asyncio.wait_for(resumed.send(
                    'Recall the exact marker from the previous user turn. The attached image is solid RED or BLUE. '
                    'Reply only with the previous marker, a space, and the correct color in capitals. No tools.',
                    [_blue_image()]), 23)
                assert [v['text'] for k,v in events if k == 'message.end'][-1] == f'{marker} BLUE'
                evidence['rememberedWithImage'] = True
                turn = asyncio.create_task(resumed.send(
                    'Use only the native write tool, exactly once, to create cancel-proof.txt in cwd '
                    'with content WORKBENCH_CANCEL_PROBE. Do not do anything else.', []))
                try:
                    request = await request_for('cancel-proof.txt')
                    await resumed.cancel()
                    with pytest.raises(OmpError, match='取消'):
                        await asyncio.wait_for(turn, 10)
                    assert not (root/'cancel-proof.txt').exists()
                    assert any(k == 'approval.resolved' and v['requestId'] == request['requestId'] and
                               v['outcome'] == 'cancelled' for k,v in events)
                    evidence['nativeCancel'] = True
                finally:
                    if not turn.done():
                        turn.cancel()
                        await asyncio.gather(turn, return_exceptions=True)
            finally:
                await resumed.close()
            assert resumed.rpc.process.returncode == 0
            evidence['eofExitCodes'] = [first.rpc.process.returncode, resumed.rpc.process.returncode]

    async def app(scope, receive, send):
        try:
            async with asyncio.timeout(95):
                await exercise()
            status = 200
        except BaseException as exc:
            error.append(exc)
            status = 500
        finally:
            await send({'type':'http.response.start','status':status,'headers':[(b'content-type',b'application/json')]})
            await send({'type':'http.response.body','body':json.dumps(evidence).encode()})
            server.should_exit = True

    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, loop='asyncio', lifespan='off', log_level='error'))

        def request():
            try:
                import time

                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                end = time.monotonic() + 5
                while not server.started and time.monotonic() < end:
                    time.sleep(0.02)
                with opener.open(f'http://127.0.0.1:{port}/probe', timeout=102) as response:
                    response.read()
            except Exception as exc:
                error.append(exc)
                server.should_exit = True

        client = threading.Thread(target=request, daemon=True)
        client.start()
        server.run(sockets=[listener])
        client.join(timeout=3)
    print('OMP live proof:', evidence)
    if error:
        raise error[0]
    assert evidence['rememberedWithImage'] and evidence['nativeCancel']
