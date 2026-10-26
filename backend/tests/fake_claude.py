"""Stand-in for the `claude` CLI in tests: emits the same JSON envelope as `claude -p --output-format json`."""

import json
import os
import sys

args = sys.argv[1:]
prompt = sys.stdin.read()
system = args[args.index("--system-prompt") + 1] if "--system-prompt" in args else ""
log = os.environ.get("FAKE_CLAUDE_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps({"args": args, "prompt": prompt}) + "\n")

if "FAIL" in prompt:
    out = {"type": "result", "subtype": "success", "is_error": True, "result": "Claude usage limit reached"}
else:
    if "<tool_result" in prompt:
        result = "Done. Tool said: " + prompt.split("<tool_result", 1)[1].split(">", 1)[1].split("</tool_result>")[0].strip()
    elif "# Tools" in system and "run_python" in system and "python" in prompt.lower():
        result = 'Let me run it.\n<tool_call>{"name": "run_python", "arguments": {"code": "print(6*7)"}}</tool_call>\n<tool_result>fake</tool_result>'
    else:
        result = f"echo: {prompt[:200]}"
    out = {"type": "result", "subtype": "success", "is_error": False, "result": result, "total_cost_usd": 0.001,
           "usage": {"input_tokens": 100, "cache_read_input_tokens": 20, "output_tokens": 10}}
print("some warning line")
print(json.dumps(out))
