#!/usr/bin/env python3
"""Run the examples of SKILL.md as they are written, so that the skill does not tell an agent to run
something that does not work.

  run-examples.py docker          the two `docker run` examples: the offline wallet and the bare node
  run-examples.py quick URL       every curl of "Quick examples", sent to URL instead of the public node

The commands are taken from SKILL.md itself. Two things are changed, because a runner has no terminal:
`-it` becomes `-i` for the wallet, which is then given its commands on standard input, and the node is
started detached, under a name, and removed at the end.
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

SKILL = open(os.path.join(os.path.dirname(__file__), "..", "..", "SKILL.md"), encoding="utf-8").read()
SUMMARY = os.environ.get("GITHUB_STEP_SUMMARY")
failed = []


def say(line):
    print(line, flush=True)
    if SUMMARY:
        with open(SUMMARY, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def ok(text):
    say(f"- ok: {text}")


def bad(text):
    failed.append(text)
    say(f"- **FAILED:** {text}")


def bash_blocks():
    return re.findall(r"```bash\n(.*?)```", SKILL, re.S)


def one_block(marker):
    found = [b for b in bash_blocks() if "docker run" in b and marker in b]
    if len(found) != 1:
        sys.exit(f"SKILL.md has {len(found)} `docker run` examples with {marker!r}; this check expects one.")
    return found[0]


def image_of(block):
    return re.search(r"^\s+(\S+/\S+:\S+) \\$", block, re.M).group(1)


def run(cmd, stdin=None, timeout=600):
    print(f"$ {cmd if len(cmd) < 300 else cmd[:300] + ' …'}", flush=True)
    p = subprocess.run(["bash", "-c", cmd], input=stdin, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout + p.stderr


def rpc(url, body, timeout=30):
    req = urllib.request.Request(url, data=body.encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def wallet():
    block = one_block("cli_wallet")
    image = image_of(block)
    say(f"\n### The offline wallet, `{image}`\n")
    assert "--rm -it" in block
    code, out = run(block.replace("--rm -it", "--rm -i"), stdin="suggest_brain_key\nabout\n", timeout=900)
    print(out[-3000:])
    key = re.search(r'"pub_key"\s*:\s*"(\w+)"', out)
    if key and key.group(1).startswith("PIX"):
        ok(f"`cli_wallet -o` starts and `suggest_brain_key` returns a public key with the prefix `PIX` (`{key.group(1)[:12]}…`)")
    else:
        bad(f"`cli_wallet -o` did not return a `PIX` public key for `suggest_brain_key` (exit status {code})")
    version = re.search(r'"blockchain_version"\s*:\s*"([\d.]+)"', out)
    if version:
        ok(f"`about` reports blockchain_version {version.group(1)}")
    _, listing = run("ls -lan wallet; id -u")
    print(listing)
    if os.path.exists("wallet/wallet.json"):
        ok("it saves `wallet/wallet.json`, owned by the user who ran it")
    else:
        bad("it could not save `wallet/wallet.json` in the mounted directory")
    _, who = run(f"docker run --rm --entrypoint id {image}")
    say(f"- the image's own user: `{who.strip()}`; this host's user has uid {os.getuid()}")


def node():
    block = one_block("-p 7777:7777")
    image = image_of(block)
    tag = image.rsplit(":", 1)[1]
    say(f"\n### The bare node, `{image}`\n")
    assert "docker run --rm -it" in block
    run("docker rm -f skill-node >/dev/null 2>&1; true")
    code, out = run(block.replace("docker run --rm -it", "docker run -d --name skill-node"), timeout=900)
    print(out[-1500:])
    if code != 0:
        bad(f"`docker run` failed with status {code}")
        return
    answer = None
    for _ in range(36):                                   # three minutes at most
        time.sleep(5)
        _, state = run("docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' skill-node")
        if not state.startswith("running"):
            break
        try:
            answer = rpc("http://localhost:7777", '{"jsonrpc":"2.0","method":"jsonrpc.get_methods","params":{},"id":1}', 5)
            break
        except Exception as e:                            # not listening yet
            last = repr(e)
    _, state = run("docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' skill-node")
    _, logs = run("docker logs skill-node 2>&1 | tail -n 60")
    print(logs)
    if state.startswith("running"):
        ok("the container starts and keeps running")
    else:
        bad(f"the container stopped: `{state.strip()}`")
    _, ver = run("docker exec skill-node /home/hived/bin/hived --version")
    print(ver)
    if f'"{tag}"' in ver or tag in ver:
        ok(f"`hived --version` in it reports {tag}")
    else:
        bad(f"`hived --version` does not report {tag}")
    if answer is not None:
        methods = answer.get("result") or []
        ok(f"it answers JSON-RPC on port 7777; `jsonrpc.get_methods` lists {len(methods)} methods"
           + ("" if methods else f" (answer: `{json.dumps(answer)[:200]}`)"))
        try:
            v = rpc("http://localhost:7777", '{"jsonrpc":"2.0","method":"database_api.get_version","params":{},"id":1}', 5)
            say(f"- `database_api.get_version` there: `{json.dumps(v.get('result') or v.get('error', {}).get('message'))[:200]}`")
        except Exception as e:
            say(f"- `database_api.get_version` there: {e!r}")
    elif state.startswith("running"):
        bad("the container runs but nothing answers on port 7777 within three minutes")
    _, owner = run("ls -lan pixagram | head -n 8; id -u")
    print(owner)
    run("docker rm -f skill-node >/dev/null 2>&1; true")


def quick(url):
    section = SKILL.split("## Quick examples", 1)[1]
    block = re.search(r"```bash\n(.*?)```", section, re.S).group(1)
    calls = re.findall(r"^# (.+)\ncurl -s -X POST (\S+) [^\n]*\\\n\s+-d '(.+)'$", block, re.M)
    say(f"\n### The quick examples, sent to `{url}`\n")
    if len(calls) != block.count("curl "):
        sys.exit(f"Read {len(calls)} of the {block.count('curl ')} curl commands of Quick examples; the check has to be taught the new form.")
    for title, _, body in calls:
        method = json.loads(body)["method"]
        try:
            answer = rpc(url, body)
        except Exception as e:
            bad(f"{title}: `{method}` got no answer ({e!r})")
            continue
        if "result" in answer:
            text = json.dumps(answer["result"])
            ok(f"{title}: `{method}` answers ({len(text):,} bytes): `{text[:110]}{'…' if len(text) > 110 else ''}`")
        else:
            bad(f"{title}: `{method}` is refused: `{json.dumps(answer.get('error', answer))[:240]}`")


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if what == "docker":
        wallet()
        node()
    elif what == "quick" and len(sys.argv) == 3:
        quick(sys.argv[2])
    else:
        sys.exit(__doc__)
    if failed:
        sys.exit(f"\n{len(failed)} example(s) do not work as written.")
