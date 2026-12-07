# Demo GIF: recording guide

`docs/assets/demo.gif` (top of `README.md`, ~30 s, dark mode, no sound) is recorded with Playwright against a running
InfraChat and assembled with Pillow: no screen recorder or ffmpeg needed.

## What it shows

1. A combined request typed in the chat: *"Show me the VMs using the most RAM on Proxmox and check disk space on docker"*.
2. Routing to both MCP domains (`MCP: proxmox, linux`) and the tool calls streaming in live (sped up in the GIF).
3. The streamed answer.
4. The audit trail, filtered on that chat ("show only this chat").
5. The configuration page (MCP servers tab), held for 3 s.

## Recording

```bash
# 1. frames (JPEG + timings) -> /tmp/infrachat-demo
PROVIDER=nvidia MODEL=nvidia/nemotron-3.5-super-vl-120b-a12b \
  NODE_PATH=$(npm root -g) node scripts/record_demo.mjs
# 2. GIF; --fast speeds up a stretch of raw seconds (here: the tool calls, 6x)
python3 scripts/make_gif.py /tmp/infrachat-demo docs/assets/demo.gif --fast 3.6:59:6
```

- `scripts/record_demo.mjs` signs in as `DEMO_USER`/`DEMO_PASS`, or self-registers a throw-away `demo-xxxx` account
  (delete it from the Users page afterwards; registrations are limited to 10 per hour per address).
- `PROVIDER`/`MODEL` switch the LLM for the recording and are restored afterwards. They are **process-wide**: record
  when nobody else is using the instance. Use a fast model: with a small local model the first token can take minutes.
- `PROMPT` overrides the request; name an SSH server that really exists in your configuration.
- Pick the `--fast` window from the frame timings: from the moment the request is sent to the first answer token.

## Privacy

The script injects CSS that blurs anything that could reveal the infrastructure or the LLM account: provider, model
and endpoint in the sidebar, tool arguments and results, values in answer tables, inline code and any IPv4 address in
answers, configuration values, audit details and targets. Still, check the key frames before publishing:

```bash
ls /tmp/infrachat-demo/*.jpg   # open a few: answer, audit trail, configuration
```
