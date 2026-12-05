#!/bin/bash
# start_audiobooksdotcom.sh

cd "$(dirname "$0")"

if ! command -v python3 &> /dev/null
then
    echo "Python 3 could not be found. Please install it."
    exit 1
fi

echo "Checking requirements..."
python3 -m pip install -r requirements.txt --quiet

if ! python3 -c "import playwright" &> /dev/null
then
    echo "Installing Playwright..."
    python3 -m pip install playwright
    python3 -m playwright install chromium
fi

python3 audiobooksdotcom_dl.py "$@"
