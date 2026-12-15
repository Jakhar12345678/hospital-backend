#!/usr/bin/env bash
set -euo pipefail
umask 077
base=/opt/zivo-027bef3e8342dbb9c00862662964fe27be236dd6/.venv/bin/python
vendor=/opt/zivo-android-checkout-qa/vendor
rev=d9837b56f0d8f6caadf5174dfee6877c0588ef76
[[ -x "$base" ]] || { echo 'ZIVO PILOT QA: existing Python unavailable'; exit 1; }
dir=$(mktemp -d /tmp/zivo-pilot-qa.XXXXXXXX)
cleanup(){ if [[ "$dir" == /tmp/zivo-pilot-qa.* && -d "$dir" && ! -L "$dir" ]]; then rm -rf -- "$dir"; fi; }
trap cleanup EXIT
mkdir "$dir/public" "$dir/qa"
while read -r file sha; do
  curl -fsS --proto '=https' --max-time 25 "https://raw.githubusercontent.com/Jakhar12345678/hospital-backend/$rev/$file" -o "$dir/$file"
  [[ "$(git hash-object "$dir/$file")" == "$sha" ]] || { echo 'ZIVO PILOT QA: source verification failed'; exit 1; }
done <<'SOURCES'
main.py 33a5667ec659aa8ebf70a4bc1389669ebf01a470
payments.py 4693bfc62c815d8cffd717b4d9f258d6478402f3
pilot.py 6cc991400dda1e66c29c91f7f8781888c4c7feab
pilot_runtime.py 7db18062cc79981a11f12651a1e85d2868ac1abc
admin.html 66372787e9125cb3947e17787a013f9bfb36088d
public/index.html 5cff52ae26cbd21ab536b54a3dfceae12f773f33
public/zivo_logo.png a1a549fa5f5263a2b426e4057cf84ebc046ad901
qa/verify.py c32021211d2c3cdf10be96be558d432603c7bb3c
qa/verify_pilot.py 3275b0987c07e0ccc051659cad8f8d3b29ab3fa5
SOURCES
mkdir "$dir/vendor"
cd "$dir"
mkdir "$dir/bin"
if ! PATH=/usr/bin:/bin command -v pdftotext >/dev/null; then
  env -i PATH=/usr/bin:/bin "$base" -m pip --disable-pip-version-check --no-input install --quiet --target "$dir/vendor" --no-deps pypdf==6.21.4
  cat > "$dir/bin/pdftotext" <<'PDF_READER'
#!/bin/sh
[ "$#" = 2 ] && [ "$1" = - ] && [ "$2" = - ] || exit 2
exec "$ZIVO_QA_PYTHON" -c 'import io,sys; from pypdf import PdfReader; r=PdfReader(io.BytesIO(sys.stdin.buffer.read())); print("\n".join(p.extract_text() for p in r.pages))'
PDF_READER
  chmod 700 "$dir/bin/pdftotext"
fi
if ! env -i PATH=/usr/bin:/bin PYTHONPATH="$vendor" "$base" -c 'import mongomock_motor, pytz' 2>/dev/null; then
  env -i PATH=/usr/bin:/bin "$base" -m pip --disable-pip-version-check --no-input install --quiet --target "$dir/vendor" --no-deps mongomock-motor==0.0.36 mongomock==4.3.0 sentinels==1.1.1 packaging==25.0 pytz==2025.2
fi
if env -i PATH="$dir/bin:/usr/bin:/bin" ZIVO_QA_PYTHON="$base" PYTHONPATH="$dir:$dir/vendor:$vendor" "$base" qa/verify_pilot.py > "$dir/qa.log" 2>&1; then
  echo 'ZIVO PILOT QA PASS'
else
  tail -n 14 "$dir/qa.log"
  echo 'ZIVO PILOT QA FAILED (no live settings changed)'
  exit 1
fi
