"""Half-integration: real-schema Node mock server <-> Python GameClient.
Skips cleanly when tsx/ws tooling is unavailable."""
import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from openfront_client.discovery import Endpoint
from openfront_client.transport import GameClient

ROOT = Path(__file__).resolve().parents[1]
VECGEN = ROOT / "tools" / "vecgen"


def tsx_cmd():
    cli = VECGEN / "node_modules" / "tsx" / "dist" / "cli.mjs"
    node = shutil.which("node")
    if cli.exists() and node and (VECGEN / "node_modules" / "ws").exists():
        return [node, str(cli), "--tsconfig", str(VECGEN / "tsconfig.json"), str(VECGEN / "mock_server.ts")]
    return None


@pytest.mark.asyncio
async def test_mock_server_real_schemas_flow():
    cmd = tsx_cmd()
    if cmd is None:
        pytest.skip("tsx/ws tooling not installed (tools/vecgen); see tests/vectors/README.md")
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, cwd=str(VECGEN))
    try:
        line = await asyncio.wait_for(proc.stdout.readline(), timeout=30)
        ready = json.loads(line.decode())
        port = ready["port"]
        ep = Endpoint(ws_base=f"ws://127.0.0.1:{port}", http_base=f"http://127.0.0.1:{port}", num_workers=1)
        transport = GameClient(
            game_id="aAb3dEf7H9", username="Alice", clan_tag=None,
            token="11111111-1111-4111-8111-111111111111",
            endpoint_resolver=lambda gid: ep, git_commit="5593bffd28beb3b8af6e5a84c4b4566c64bff059")
        task = asyncio.create_task(transport.run())
        try:
            await asyncio.wait_for(transport.started.wait(), timeout=15)
            assert transport.my_client_id == "Ab3dEf7H"
            assert transport.game_start_info["players"][0]["username"] == "Alice"
            turns = []
            while len(turns) < 1:
                turns.append(await asyncio.wait_for(transport.turn_queue.get(), timeout=15))
            assert transport.send_intent({"type": "spawn", "tile": 4242})
            # turn bundled in start + turn2 may arrive first; collect until turn 3 echo
            for _ in range(6):
                t = await asyncio.wait_for(transport.turn_queue.get(), timeout=15)
                if t.get("intents") and t["intents"][0].get("tile") == 4242:
                    assert t["intents"][0]["clientID"] == "Ab3dEf7H"
                    assert t["intents"][0]["type"] == "spawn"
                    break
            else:
                pytest.fail("spawn echo turn never arrived")
            assert transport.decode_errors == 0
        finally:
            await transport.stop()
            await asyncio.wait_for(task, timeout=10)
    finally:
        if proc.returncode is None:
            proc.kill()
            try:
                await proc.wait()
            except Exception:
                pass


@pytest.mark.asyncio
async def test_cfsolve_provider_mock(tmp_path):
    from openfront_client.turnstile_cfsolve import CfsolveProvider
    fake = tmp_path / "fake_challenge.py"
    fake.write_text(
        "import sys\n"
        "print('progress', file=sys.stderr)\n"
        "print('0.fakeTurnstileTokenFromMockSolver9999')\n")
    p = CfsolveProvider(page_url="https://openfront.io", sitekey="0xTESTKEY",
                        binary=str(fake), timeout=30)
    tok = await p.get_token()
    assert tok == "0.fakeTurnstileTokenFromMockSolver9999"


def test_cfsolve_missing_binary_clear_error():
    from openfront_client.turnstile_cfsolve import CfsolveProvider
    import asyncio as aio
    p = CfsolveProvider(sitekey="0xX", binary=str(Path("Z:/nope/challenge.exe")), timeout=5)
    # find_binary falls through to which()/tmp default; if a real binary exists
    # on this machine the call may proceed — only assert when none exists.
    from openfront_client.turnstile_cfsolve import find_binary
    try:
        find_binary(str(Path("Z:/nope/challenge.exe")))
        pytest.skip("a cfsolve binary exists on this machine")
    except Exception as e:
        assert "cfsolve" in str(e).lower()
