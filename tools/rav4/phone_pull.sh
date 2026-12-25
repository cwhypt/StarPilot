#!/usr/bin/env bash
# phone_pull.sh — run ON the comma device (e.g. from Termius). Packs each picked drive into its own .tar under
# /data/export (several drives -> several tars, same as running it once per drive) so a phone can download them
# over SFTP. Device-side counterpart of comma_pull.sh, with the same menu.
#
#   bash /data/phone_pull.sh                                   # menu
#   bash /data/phone_pull.sh --latest                          # newest drive, logs + low-res video
#   bash /data/phone_pull.sh --latest --time 5:40              # newest drive, the minute around 5:40 (+-1 segment)
#   bash /data/phone_pull.sh --route 9 --segs 4-6 --content qlog   # drive #9 in the list, segments 4..6, qlogs
#   bash /data/phone_pull.sh --routes "3 5 7"                  # several drives by number
#   bash /data/phone_pull.sh --from 4                          # drive #4 up to the newest
#   bash /data/phone_pull.sh --last 3                          # the newest 3 drives
#   bash /data/phone_pull.sh --all
#   bash /data/phone_pull.sh --list | --clean
#   bash /data/phone_pull.sh --params                          # only save all settings (no drives needed)
#   DATA=~/fakecomma/data bash phone_pull.sh ...              # rehearse on a Mac (bash 3.2 / BSD tools are fine)
#
# --content: video (rlog+qlog+qcamera, default) | logs (rlog+qlog) | qlog | all (+ full-res cameras)
# Every tar carries report-<route>/info.txt (code commit, a few params, model preferences); cheap, no analysis.
# Every tar also carries ALL settings of the device in report-<route>/ (see dump_settings below): settings.txt to read,
# params_backup.json for params_restore.py, settings_files/ for the ones that are files. They are the settings at the time of
# the pull, not of the drive. --no-params skips them; --with-secrets also saves access tokens and saved places.
# The radar/longitudinal analysis runs on the computer instead: tools/rav4/analyze_drives.sh <tar or folder>.
# --yes:     do not ask before packing (implied by the non-menu options)
# --time / --segs only apply when exactly one drive is picked.
set -u
DATA=${DATA:-/data}
ROOT=${ROOT:-$DATA/media/0/realdata}
EXPORT=${EXPORT:-$DATA/export}
PY=/usr/local/venv/bin/python
OP=$DATA/openpilot

SEL=""; SEL_ARG=""; SEGS=""; TIME=""; CONTENT=""; MODE=menu; YES=0; PARAMS=1; SECRETS=0
while [ $# -gt 0 ]; do
  case "$1" in
    --latest) MODE=args; SEL=latest; shift ;;
    --route|--routes) MODE=args; SEL=pick; SEL_ARG="$2"; shift 2 ;;
    --from) MODE=args; SEL=from; SEL_ARG="$2"; shift 2 ;;
    --last) MODE=args; SEL=last; SEL_ARG="$2"; shift 2 ;;
    --all) MODE=args; SEL=all; shift ;;
    --segs) SEGS="$2"; shift 2 ;;
    --time) TIME="$2"; shift 2 ;;
    --content) CONTENT="$2"; shift 2 ;;
    --report) echo "note: --report is gone; run tools/rav4/analyze_drives.sh on the computer"; shift ;;
    --yes|-y) YES=1; shift ;;
    --list) MODE=list; shift ;;
    --params) MODE=params; shift ;;
    --no-params) PARAMS=0; shift ;;
    --with-secrets) SECRETS=1; shift ;;
    --clean) MODE=clean; shift ;;
    *) echo "unknown option: $1"; exit 1 ;;
  esac
done
[ "$MODE" = args ] && YES=1

# GNU (device) / BSD (macOS) helpers
mtime() { stat -L -c %Y "$1" 2>/dev/null || stat -L -f %m "$1" 2>/dev/null || echo 0; }
fsize() { wc -c < "$1" | tr -d ' '; }
fmt_time() { date -d "@$1" '+%m-%d %H:%M' 2>/dev/null || date -r "$1" '+%m-%d %H:%M' 2>/dev/null || echo '?'; }
dirbytes() { echo $(( $(du -ckL "$@" | tail -1 | cut -f1) * 1024 )); }
avail_bytes() { mkdir -p "$EXPORT"; echo $(( $(df -Pk "$EXPORT" | tail -1 | awk '{print $4}') * 1024 )); }
space() { df -h "$EXPORT" 2>/dev/null | tail -1; }
human() { awk -v b="$1" 'BEGIN{ split("B KB MB GB TB",u," "); i=1; while (b>=1024 && i<5){b/=1024;i++} printf (i==1?"%d %s":"%.1f %s"), b, u[i] }'; }
isnum() { case "$1" in ''|*[!0-9]*) return 1 ;; *) return 0 ;; esac; }

# Everything that is a setting, into the folder $1; prints a one-line summary, fails if params/d cannot be read:
#   params_backup.json  every param, {name: raw string (latin-1)}: the format params_restore.py reads
#   settings.txt        the same for people: every param of this branch, its value, * = differs from the default
#   settings_files/     settings that are files, not params (model picks/randomizer, hotspots, turn speeds, navigation, ...)
# Access tokens and saved places are left out unless --with-secrets; settings.txt lists what was left out.
dump_settings() {
  local pyx=$PY; [ -x "$pyx" ] || pyx=python3
  "$pyx" - "$DATA" "$OP" "$1" "$SECRETS" <<'PYEND'
import glob, json, os, re, sys
data, op, out, secrets = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] == '1'
SECRET = re.compile(r'(Token|Secret|Password|SecOCKeys?|ApiKey)$|^(PairingEmail|NavDestination)$')
FILES = ['models/*/preferences.json', 'rav4_hotspots.json', 'rav4_turn_speeds.json', 'starpilot/navigation/settings.json',
         'starpilot/software/auto-install/settings.json', 'starpilot/galaxy/network.json']
FILE_SECRET = re.compile(r'token|secret|password|key$', re.I)
PLACES = {'destination', 'favorites', 'recents'}

def write(name, text):
  path = os.path.join(out, name)
  os.makedirs(os.path.dirname(path), exist_ok=True)
  with open(path + '.part', 'w', encoding='utf-8') as f:
    f.write(text)
  os.replace(path + '.part', path)

left_out, raw = [], {}
d = os.path.join(data, 'params/d')
for k in sorted(os.listdir(d)):
  p = os.path.join(d, k)
  if k.startswith('.') or not os.path.isfile(p):
    continue
  try:
    with open(p, 'rb') as f:
      v = f.read()
  except OSError as e:
    left_out.append(f'param {k}: unreadable ({e.strerror})'); continue
  if SECRET.search(k) and v and not secrets:
    left_out.append(f'param {k}: set, private'); continue
  raw[k] = v
write('params_backup.json', json.dumps({k: v.decode('latin1') for k, v in raw.items()}, sort_keys=True))

def mask(name, value):
  if isinstance(value, dict):
    res = {}
    for k, v in value.items():
      if v and (FILE_SECRET.search(k) or k in PLACES):
        left_out.append(f'file {name}: {k} set, private'); res[k] = '<left out>'
      else:
        res[k] = mask(name, v)
    return res
  return [mask(name, v) for v in value] if isinstance(value, list) else value

files = {}
for pattern in FILES:
  found = sorted(glob.glob(os.path.join(data, pattern)))
  if not found:
    left_out.append(f'file {pattern}: not on this device')
  for path in found:
    name = os.path.relpath(path, data)
    try:
      with open(path, encoding='utf-8') as f:
        text = f.read()
      if not secrets:
        text = json.dumps(mask(name, json.loads(text)), ensure_ascii=False, indent=1)
    except (OSError, ValueError) as e:
      left_out.append(f'file {name}: unreadable ({type(e).__name__})'); continue
    files[name] = text
    write('settings_files/' + name, text)

# name -> (flags, type, default) from the branch itself, so this needs no running openpilot
keys = {}
try:
  with open(os.path.join(op, 'openpilot/common/params_keys.h'), encoding='utf-8') as f:
    src = f.read()
  for m in re.finditer(r'^\s*\{"(\w+)", \{([A-Z_ |]+), (\w+)(?:, (?:R"\((.*?)\)"|"((?:[^"\\]|\\.)*)"))?\}\},', src, re.M | re.S):
    keys[m[1]] = (m[2], m[3], m[4] if m[4] is not None else m[5] and m[5].replace('\\"', '"'))
  for m in re.finditer(r'^\s*\{"(\w+)", \{([A-Z_ |]+), (\w+)', src, re.M):
    keys.setdefault(m[1], (m[2], m[3], None))  # the default is an expression, not a literal
except OSError:
  left_out.append('defaults: params_keys.h not found, so nothing is marked as changed')

def show(v):
  try:
    text = v.decode('utf-8')
  except UnicodeDecodeError:
    return None
  return text if len(text) <= 4000 and all(c.isprintable() or c in '\n\t' for c in text) else None

def same(value, default, kind):
  try:
    if kind == 'JSON':
      return json.loads(value) == json.loads(default)
    if kind in ('INT', 'FLOAT'):
      return float(value) == float(default)
  except ValueError:
    pass
  return value == default

settings, state, blobs, changed = [], [], [], 0
for k in sorted(set(raw) | set(keys)):
  flags, kind, default = keys.get(k, ('', '?', None))
  if SECRET.search(k) and not secrets:
    continue
  # device state is cleared on its own; settings persist
  target = settings if 'PERSISTENT' in flags or k not in keys else state
  if k not in raw:
    if target is settings:
      settings.append(f'  {k} = (not set)' + (f', default {default}' if default is not None else ''))
    continue
  text = show(raw[k])
  if text is None:
    blobs.append(f'  {k}: {len(raw[k])} bytes'); continue
  text = text.strip().replace('\n', ' ')
  diff = target is settings and bool(keys) and not (default is not None and same(text, default, kind))
  changed += diff
  note = '' if not diff else ('   (unknown to this branch)' if k not in keys else f'   (default {default if default is not None else "none"})')
  target.append(f'{"*" if diff else " "} {k} = {text}{note}')
settings.sort(key=lambda line: not line.startswith('*'))  # changed ones first
lines = ['# * = differs from the default of the installed code', '', f'## Settings ({len(settings)}, {changed} marked *)', *settings, '',
         f'## Settings kept in files ({len(files)})']
for name, text in files.items():
  lines += [f'### {name}', text.strip(), '']
lines += ['', f'## Device state ({len(state)})', *state, '', f'## Binary values, only in params_backup.json ({len(blobs)})', *blobs, '',
          f'## Left out ({len(left_out)})', *('  ' + x for x in left_out)]
write('settings.txt', '\n'.join(lines) + '\n')
print(f'{len(raw)} params, {len(files)} settings files' + (f', {len(left_out)} left out (listed in settings.txt)' if left_out else ''))
PYEND
}

if [ "$MODE" = clean ]; then
  rm -f "$EXPORT"/*.tar "$EXPORT"/params_backup-*.json; echo "removed packed files"; space; exit 0
fi

if [ "$MODE" = params ]; then
  name="settings-$(date +%Y%m%d-%H%M%S)"; mkdir -p "$EXPORT/$name"
  msg=$(dump_settings "$EXPORT/$name") && [ -s "$EXPORT/$name/params_backup.json" ] && tar cf "$EXPORT/$name.tar" -C "$EXPORT" "$name"; rc=$?
  rm -rf "${EXPORT:?}/$name"
  [ $rc -eq 0 ] || { echo "could not save the settings from $DATA/params/d"; rm -f "$EXPORT/$name.tar"; exit 1; }
  echo "saved $msg: $EXPORT/$name.tar ($(human "$(fsize "$EXPORT/$name.tar")"))"
  echo "download it in Termius SFTP from $EXPORT/, then run: bash $0 --clean"
  exit 0
fi

cd "$ROOT" 2>/dev/null || { echo "no $ROOT"; exit 1; }
# drives ordered by their hex route counter (the device clock can be wrong), newest last
ROUTES=()
while read -r r; do [ -n "$r" ] && ROUTES+=("$r"); done < <(ls -d *--*--* 2>/dev/null | sed 's/--[0-9]*$//' | sort -u |
  while read -r r; do printf '%d %s\n' "$((16#${r%%--*}))" "$r"; done | sort -n | cut -d' ' -f2)
COUNT=${#ROUTES[@]}
[ "$COUNT" -eq 0 ] && { echo "no drives on the device"; exit 1; }

show_list() {
  echo "  #   route                      min   size      device time*"
  local i r n b
  for ((i=0; i<COUNT; i++)); do
    r=${ROUTES[$i]}; n=$(ls -d "$r"--* | wc -l | tr -d ' '); b=$(dirbytes "$r"--*)
    printf "  %-3d %-26s %4d   %-9s %s\n" "$((i+1))" "$r" "$n" "$(human "$b")" "$(fmt_time "$(mtime "$r--0")")"
  done
  echo "  (* the device clock can be wrong until it syncs; ordered by route counter, newest last)"
}

if [ "$MODE" = list ]; then show_list; exit 0; fi

# --- choose drives
if [ "$MODE" = menu ]; then
  show_list
  echo
  echo "Which drives?"
  echo "  1) the newest one (#$COUNT)                 [default]"
  echo "  2) pick one or more by number (e.g. 3 or 3 5 7)"
  echo "  3) from number N to the newest"
  echo "  4) the newest K drives"
  echo "  5) all"
  printf "choice [1]: "; read -r c
  case "${c:-1}" in
    1) SEL=latest ;;
    2) SEL=pick; printf "numbers: "; read -r SEL_ARG ;;
    3) SEL=from; printf "start at #: "; read -r SEL_ARG ;;
    4) SEL=last; printf "how many: "; read -r SEL_ARG ;;
    5) SEL=all ;;
    *) echo "invalid choice"; exit 1 ;;
  esac
fi

PICK=()
case "$SEL" in
  latest) PICK=($((COUNT-1))) ;;
  pick) for x in $SEL_ARG; do isnum "$x" || { echo "bad number: $x"; exit 1; }; PICK+=($((x-1))); done ;;
  from) isnum "$SEL_ARG" || { echo "bad start: $SEL_ARG"; exit 1; }; for ((i=SEL_ARG-1; i<COUNT; i++)); do PICK+=($i); done ;;
  last) isnum "$SEL_ARG" || { echo "bad count: $SEL_ARG"; exit 1; }; for ((i=COUNT-SEL_ARG; i<COUNT; i++)); do [ $i -ge 0 ] && PICK+=($i); done ;;
  all) for ((i=0; i<COUNT; i++)); do PICK+=($i); done ;;
  *) echo "nothing selected"; exit 1 ;;
esac
[ ${#PICK[@]} -eq 0 ] && { echo "no drives selected"; exit 1; }
for i in "${PICK[@]}"; do
  if [ "$i" -lt 0 ] || [ "$i" -ge "$COUNT" ]; then echo "no drive #$((i+1)) (there are $COUNT)"; exit 1; fi
done

# --- part of a drive (only for a single drive)
if [ "$MODE" = menu ] && [ ${#PICK[@]} -eq 1 ]; then
  printf "time in the video (m:ss, +-1 min) or segments (e.g. 4-6), empty = whole drive: "; read -r ans
  case "$ans" in *:*) TIME=$ans ;; "") ;; *) SEGS=$ans ;; esac
fi
if [ ${#PICK[@]} -gt 1 ] && { [ -n "$TIME" ] || [ -n "$SEGS" ]; }; then
  echo "--time / --segs need exactly one drive; packing the whole drives"; TIME=""; SEGS=""
fi
if [ -n "$TIME" ]; then
  m=${TIME%%:*}; s=${TIME#*:}
  { isnum "$m" && isnum "$s"; } || { echo "bad time: $TIME (use m:ss)"; exit 1; }
  t=$((10#$m * 60 + 10#$s)); c=$((t / 60)); SEGS="$((c > 0 ? c - 1 : 0))-$((c + 1))"
fi
if [ -n "$SEGS" ]; then
  case "$SEGS" in *-*) a=${SEGS%-*}; b=${SEGS#*-} ;; *) a=$SEGS; b=$SEGS ;; esac
  { isnum "$a" && isnum "$b"; } || { echo "bad segments: $SEGS (use e.g. 4-6)"; exit 1; }
fi

# --- content
if [ "$MODE" = menu ]; then
  echo
  echo "What to copy?"
  echo "  1) logs + low-res video (rlog, qlog, qcamera.ts)     ~12 MB/min  [default]"
  echo "  2) logs only (rlog, qlog)                              ~10 MB/min"
  echo "  3) qlogs only (smallest, enough for most event checks) ~1 MB/min"
  echo "  4) everything incl. full-res road + wide video         ~90 MB/min"
  printf "choice [1]: "; read -r c
  case "${c:-1}" in 1) CONTENT=video ;; 2) CONTENT=logs ;; 3) CONTENT=qlog ;; 4) CONTENT=all ;; *) echo "invalid"; exit 1 ;; esac
fi
CONTENT=${CONTENT:-video}
case "$CONTENT" in
  video) FILES="rlog.zst qlog.zst rlog qlog qcamera.ts" ;;
  logs) FILES="rlog.zst qlog.zst rlog qlog" ;;
  qlog) FILES="qlog.zst qlog" ;;
  all) FILES="rlog.zst qlog.zst rlog qlog qcamera.ts fcamera.hevc ecamera.hevc" ;;
  *) echo "bad --content: $CONTENT"; exit 1 ;;
esac

# --- collect files, per drive
seg_files() {  # $1 = route; prints the files to pack, one per line
  local R=$1 NSEG LIST s f
  NSEG=$(ls -d "$R"--* | wc -l | tr -d ' ')
  if [ -n "$SEGS" ]; then LIST=$(seq "$a" "$b"); else LIST=$(seq 0 $((NSEG - 1))); fi
  for s in $LIST; do
    [ -d "$R--$s" ] || continue
    for f in $FILES; do [ -f "$R--$s/$f" ] && echo "$R--$s/$f"; done
  done
}
ALL=()
for i in "${PICK[@]}"; do while read -r f; do [ -n "$f" ] && ALL+=("$f"); done < <(seg_files "${ROUTES[$i]}"); done
[ ${#ALL[@]} -eq 0 ] && { echo "nothing to pack (no matching files)"; exit 1; }

TOTAL=$(dirbytes "${ALL[@]}")
FREE=$(avail_bytes)
echo
printf '%s drive(s): ' "${#PICK[@]}"; for i in "${PICK[@]}"; do printf '#%d ' $((i+1)); done
[ -n "$SEGS" ] && printf '(segments %s)' "$SEGS"
echo
echo "${#ALL[@]} files, $(human "$TOTAL") in ${#PICK[@]} tar(s); free space: $(human "$FREE")"
if [ "$TOTAL" -gt $((FREE - 500 * 1024 * 1024)) ]; then
  echo "not enough free space (keeps 500 MB spare); pick fewer drives or qlogs only"; exit 1
fi
if [ "$YES" = 0 ]; then
  printf "pack it? [Y/n]: "; read -r ans; case "$ans" in n|N|no) echo "cancelled"; exit 0 ;; esac
fi

# --- one tar per drive
MADE=()
for i in "${PICK[@]}"; do
  R=${ROUTES[$i]}
  PATHS=(); while read -r f; do [ -n "$f" ] && PATHS+=("$f"); done < <(seg_files "$R")
  [ ${#PATHS[@]} -eq 0 ] && { echo "#$((i+1)) $R: no matching files, skipped"; continue; }
  TAG=$R; [ -n "$SEGS" ] && TAG="$R--seg$SEGS"; [ "$CONTENT" != video ] && TAG="$TAG-$CONTENT"
  TAR="$EXPORT/$TAG.tar"
  RD="report-$R"; OUT=$EXPORT/$RD; mkdir -p "$OUT"
  { echo "route $R"; git -C "$OP" log --oneline -1 2>/dev/null | cat
    for k in AlphaLongitudinalEnabled ToyotaRadarMode DisableUpdates; do echo "$k=$(cat "$DATA/params/d/$k" 2>/dev/null)"; done
    echo "model preferences: $(cat "$DATA"/models/*/preferences.json 2>/dev/null)"; } > "$OUT/info.txt"
  if [ "$PARAMS" = 1 ]; then
    if msg=$(dump_settings "$OUT") && [ -s "$OUT/params_backup.json" ]; then echo "settings saved in the tar: $msg"
    else echo "WARNING: the settings were NOT saved in this tar"; fi
  fi
  echo "packing #$((i+1)) -> $TAR ..."
  tar chf "$TAR" -C "$ROOT" "${PATHS[@]}" -C "$EXPORT" "$RD"; rc=$?
  rm -rf "${EXPORT:?}/$RD"
  if [ $rc -ne 0 ]; then echo "tar failed for $R"; rm -f "$TAR"; continue; fi
  MADE+=("$TAR")
done
[ ${#MADE[@]} -eq 0 ] && { echo "nothing packed"; exit 1; }
echo
for t in "${MADE[@]}"; do echo "packed: $t ($(human "$(fsize "$t")"))"; done
echo "download them in Termius SFTP from $EXPORT/, then run: bash $0 --clean"
space
