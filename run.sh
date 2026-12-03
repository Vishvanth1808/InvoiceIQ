#!/usr/bin/env bash
# Local run.  Usage:  ./run.sh            (offline rules extractor)
#                     ANTHROPIC_API_KEY=sk-ant-... ./run.sh   (LLM extractor)
set -e
cd "$(dirname "$0")"
python3 -m uvicorn app.main:app --port "${PORT:-8000}"
