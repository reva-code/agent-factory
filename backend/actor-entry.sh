#!/bin/sh
# AX starts /usr/local/bin/ax-task-runner as PID 1. Here that is the Agent Factory actor server on port 80.
mkdir -p "${AF_DATA_DIR:-/workspace/af-data}" "${AF_WORK_DIR:-/workspace/tasks}"
cd "${AF_DATA_DIR:-/workspace/af-data}"
exec python3 -m uvicorn app.actor.server:app --host 0.0.0.0 --port 80 --no-access-log --timeout-graceful-shutdown 5
