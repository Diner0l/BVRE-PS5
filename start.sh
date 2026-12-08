#!/bin/sh
cd "$(dirname "$0")"
exec python3 recorder/server.py "$@"
