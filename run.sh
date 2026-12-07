#!/bin/sh
set -eu
cd "$(dirname "$0")"
python=.venv/bin/python
if [ -f .venv/Scripts/python.exe ]; then python=.venv/Scripts/python.exe; fi
case "${1:-}" in
    setup)
        if [ ! -f "$python" ]; then
            if [ -x "$HOME/AppData/Local/Programs/Python/Python311/python.exe" ]; then
                "$HOME/AppData/Local/Programs/Python/Python311/python.exe" -m venv .venv
            elif command -v python3.11 >/dev/null; then
                python3.11 -m venv .venv
            elif command -v py >/dev/null; then
                py -3.11 -m venv .venv
            else
                echo "Python 3.11 is required." >&2
                exit 1
            fi
            if [ -f .venv/Scripts/python.exe ]; then python=.venv/Scripts/python.exe; fi
        fi
        exec "$python" -m pip install -r requirements.txt ;;
    pipeline) exec "$python" pipeline.py ;;
    day1) exec "$python" pipeline.py --day1 ;;
    dashboard) exec "$python" -m streamlit run app/Home.py ;;
    test) exec "$python" -m pytest ;;
    *) echo "Usage: sh run.sh {setup|pipeline|day1|dashboard|test}" >&2; exit 2 ;;
esac
