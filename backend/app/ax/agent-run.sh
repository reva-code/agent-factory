#!/bin/sh
# Agent Factory step inside an AX / Agent Substrate sandbox (adapted from the AX demo's agent-run.sh).
# Clones the repo, lets Claude Code do $TASK_PROMPT as the agent described by $ROLE_INSTRUCTIONS, shows the diff,
# then either finishes (PUSH=0) or waits for approval and commits/pushes (PUSH=1).
#
# Progress for the Agent Factory: "AX-STEP: <marker> [detail]", "AX-SAY: <text>", "AX-DIFF: <diff line>".
# Credentials: $REPO_URL carries the GitHub token and stays in this shell; Claude runs without it.
set -eu

step() { echo "AX-STEP: $*"; }
say() { echo "AX-SAY: $*"; }
mask() { sed -E 's#//[^/@]+@#//***@#g'; }
# Connections don't survive a pause/suspend; bound every network git call so it can be retried.
gitnet() { timeout 90 git -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=15 "$@"; }

export HOME=/tmp/ax-home
mkdir -p "$HOME"

if [ -n "${AF_SKILLS_B64:-}" ]; then
  # The agent's skills (SKILL.md files), so Claude Code loads them natively.
  mkdir -p "$HOME/.claude/skills"
  printf %s "$AF_SKILLS_B64" | base64 -d | tar -xzf - -C "$HOME/.claude/skills"
  say "Loaded skills: $(ls "$HOME/.claude/skills" | tr '\n' ' ')"
fi

step clone
say "Cloning the repository."
n=0
until gitnet clone --quiet "$REPO_URL" repo 2>/tmp/clone.err; do
  n=$((n + 1))
  if [ "$n" -ge 30 ]; then mask </tmp/clone.err; step failed clone; exit 1; fi
  rm -rf repo
  sleep 4
done
cd repo

PUSH_URL=$REPO_URL
git remote set-url origin "$(printf %s "$REPO_URL" | sed -E 's#//[^/@]+@#//#')"
printf '__pycache__/\n*.pyc\n.pytest_cache/\n' >>.git/info/exclude
export PYTHONDONTWRITEBYTECODE=1
git config user.email "agent-factory@ax-demo.local"
git config user.name "Agent Factory ($AGENT_NAME)"
git checkout -q -b "$TASK_BRANCH"

step claude
say "Repository ready. $AGENT_NAME is working."
PROMPT="$ROLE_INSTRUCTIONS

Task: $TASK_PROMPT

When you are done, reply with a short summary of what you changed and why."
MODEL_ARGS=""
if [ -n "${CLAUDE_MODEL:-}" ]; then MODEL_ARGS="--model $CLAUDE_MODEL"; fi
env -u REPO_URL -u PUSH_URL -u AX_TASK_YAML -u AX_WORKSPACES_YAML -u AF_SKILLS_B64 \
  claude -p "$PROMPT" $MODEL_ARGS \
    --permission-mode acceptEdits \
    --allowedTools "$ALLOWED_TOOLS" \
    --output-format stream-json --verbose

step summary
if [ -z "$(git status --porcelain)" ]; then step done "no changes"; exit 0; fi
git add -A
stat=$(git diff --cached --shortstat | sed 's/^ *//')
git diff --cached --stat | sed 's/^/AX-SAY: /'
git diff --cached | head -400 | mask | sed 's/^/AX-DIFF: /'

if [ "${AI_REVIEW:-0}" = "1" ]; then
  step ai-review
  say "A read-only reviewer is checking the change."
  verdict=$(git diff --cached | head -400 | env -u REPO_URL -u PUSH_URL -u AX_TASK_YAML -u AX_WORKSPACES_YAML -u AF_SKILLS_B64 \
    claude -p "You are a careful code reviewer. The diff on stdin was made for this task: $TASK_PROMPT
Check that it does what the task asks and nothing risky. Reply with exactly one line:
APPROVE: <short reason>   or   CONCERN: <short reason>" \
      --model "${REVIEW_MODEL:-haiku}" --allowedTools "Read,Glob,Grep" --output-format text 2>/dev/null \
    | tr '\n' ' ' | sed 's/  */ /g; s/^ //' | cut -c1-240)
  [ -n "$verdict" ] || verdict="CONCERN: the reviewer did not answer"
  step verdict "$verdict"
fi

if [ "${PUSH:-0}" != "1" ]; then
  step done "diff only · $stat"
  exit 0
fi

# Wait for a human. The Agent Factory suspends the sandbox meanwhile (no CPU/RAM) and delivers the
# decision through `ax ssh` as /tmp/ax-approved containing "push" or "nopush".
step review "$stat"
until [ -f /tmp/ax-approved ]; do sleep 2; done
decision=$(cat /tmp/ax-approved)
step approved "$decision"

step commit
git commit -q -F - <<MSG
Agent Factory: $AGENT_NAME

Task: $TASK_PROMPT

Made by Claude Code in an Agent Substrate gVisor sandbox, orchestrated by AX
for the Agent Factory (task $AF_TASK_ID, step $AF_STEP_ID).
MSG

if [ "$decision" != "push" ]; then
  step done "committed, not pushed · $(git rev-parse --short HEAD) · $stat"
  exit 0
fi

step push
n=0
for wait in 3 5 10 15 20 30 40 60; do
  gitnet push -q "$PUSH_URL" "HEAD:refs/heads/$TASK_BRANCH" >/tmp/push.log 2>&1 && break
  if grep -qE "\[rejected\]|\[remote rejected\]" /tmp/push.log; then mask </tmp/push.log; step failed "push rejected: branch $TASK_BRANCH already exists"; exit 1; fi
  n=$((n + 1))
  if [ "$n" -ge 8 ]; then mask </tmp/push.log; step failed push; exit 1; fi
  step retry "push $n/8"
  sleep "$wait"
done
step done "pushed $(git rev-parse --short HEAD) $TASK_BRANCH · $stat"
