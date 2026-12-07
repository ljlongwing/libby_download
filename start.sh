#!/bin/bash
# start.sh -- one launcher for every downloader. Extra args are passed through.
cd "$(dirname "$0")"

if ! command -v python3 &> /dev/null; then
    echo "Python 3 could not be found. Please install it."
    exit 1
fi

echo "==========================================="
echo "  Audiobook Downloaders"
echo "==========================================="
echo "  1. Libby   (library loans)"
echo "  2. Chirp   (purchased books)"
echo "  3. Fabuly  (free public-domain classics)"
echo "  4. CloudLibrary (library loans)"
echo ""
read -rp "Pick a service [1-4]: " choice
case "$choice" in
    1) tool=libby_dl.py ;;
    2) tool=chirp_dl.py ;;
    3) tool=fabuly_dl.py ;;
    4) tool=cloudlibrary_dl.py ;;
    *) echo "Invalid choice."; exit 1 ;;
esac

echo ""
echo "Folder layout inside MyBooks. Tokens: {title} {author} {author_initial} {narrator} {service} {slug}"
echo "e.g. {author}/{title}  or  {service}/{author}/{title}"
read -rp "Layout [{title}]: " tmpl
tmpl="${tmpl:-{title\}}"

echo "Checking requirements..."
python3 -m pip install -r requirements.txt --quiet
[ "$tool" != fabuly_dl.py ] && python3 -m playwright install chromium

python3 "$tool" --out "./MyBooks" --template "$tmpl" "$@"
