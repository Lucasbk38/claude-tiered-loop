#!/usr/bin/env python3
"""loopctl: controller for tiered-loop runs (state lives in .loop/<run_id>/).

Python 3 standard library only. Exit codes: 0 ok, 1 check failed, 2 budget or usage error.
"""
import argparse
import concurrent.futures
import fcntl
import glob
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2

VERIFY_TIMEOUT = 180
RUN_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]*$')
EVENT_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_-]*$')
REQUIRED_HEADINGS = ['## Goal', '## Artefacts', '## Done when', '## Report']
MAX_BRIEF_LINES = 30
REVIEW_VERDICTS = ('PERFECT', 'FIX', 'BLOCKED')
AUDIT_VERDICTS = ('PERFECT', 'FAIL')
SEVERITIES = ('blocker', 'major', 'minor')
DEFAULT_TIERS = {'orchestrator': 'opus', 'runner': 'sonnet', 'reviewer': 'sonnet', 'worker': 'haiku', 'auditor': 'sonnet'}
DEFAULT_BUDGETS = {'max_iterations': 3, 'max_rounds': 3, 'max_agent_calls': 60,
                   'max_seconds': 7200, 'stall_rounds': 2}

REVIEW_SPEC = {'run_id': str, 'track': str, 'round': int, 'attempt': int, 'label': str, 'worker': str,
               'brief': str, 'artefacts': list, 'criteria': list, 'findings': list,
               'regressions_added': list, 'verdict': str}
AUDIT_SPEC = {'run_id': str, 'audit': int, 'verdict': str, 'criteria': list, 'findings': list,
              'not_checked': list}
TYPE_NAMES = {int: 'int', str: 'string', list: 'list', bool: 'bool'}
# Strict key sets and patterns mirror skills/tiered-loop/references/review.schema.json and criteria.schema.json.
REVIEW_KEYS = frozenset(REVIEW_SPEC)
AUDIT_KEYS = frozenset(AUDIT_SPEC)
CRITERION_RESULT_KEYS = frozenset(('id', 'pass', 'severity', 'evidence'))
FINDING_KEYS = frozenset(('id', 'criterion', 'severity', 'evidence', 'fix'))
ARTEFACT_KEYS = frozenset(('path', 'exists', 'fresh'))
CRITERIA_KEYS = frozenset(('run_id', 'goal', 'created', 'tiers', 'budgets', 'tracks', 'criteria'))
TIER_KEYS = ('orchestrator', 'reviewer', 'worker', 'auditor')
OPTIONAL_TIER_KEYS = ('runner',)  # optional so criteria.json files written before the runner stay valid
TIER_VALUES = ('opus', 'sonnet', 'haiku')
TRACK_KEYS = frozenset(('id', 'name', 'depends_on', 'criteria'))
CRITERION_DEF_KEYS = frozenset(('id', 'track', 'text', 'severity', 'verify'))
TRACK_ID_RE = re.compile(r'T[0-9]+')
CRITERION_ID_RE = re.compile(r'C[0-9]+')
FINDING_ID_RE = re.compile(r'F-[A-Za-z0-9]+-[0-9]{3}')
REGRESSION_RE = re.compile(r'regression/.+\.sh')
DATETIME_RE = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})')


class UsageError(Exception):
    """Budget or usage error: exit 2."""


# ---------------------------------------------------------------- helpers

def now_iso():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def find_root(required=True):
    """Nearest ancestor of cwd containing .loop/. Falls back to cwd when not required."""
    d = os.path.abspath(os.getcwd())
    while True:
        if os.path.isdir(os.path.join(d, '.loop')):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    if required:
        raise UsageError('no .loop/ directory in cwd or any ancestor')
    return os.path.abspath(os.getcwd())


def resolve_run(args):
    """Return (root, run_dir, run_id) from --run or .loop/ACTIVE."""
    root = find_root()
    run_id = getattr(args, 'run', None)
    if not run_id:
        active = os.path.join(root, '.loop', 'ACTIVE')
        if not os.path.isfile(active):
            raise UsageError('no --run given and no .loop/ACTIVE')
        with open(active, encoding='utf-8') as f:
            run_id = f.read().strip()
    if not RUN_ID_RE.match(run_id):
        raise UsageError(f'bad run id: {run_id!r}')
    run_dir = os.path.join(root, '.loop', run_id)
    if not os.path.isdir(run_dir):
        raise UsageError(f'run directory not found: {run_dir}')
    return root, run_dir, run_id


def load_json(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


def write_json(path, data):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2)
        f.write('\n')


def load_criteria(run_dir):
    path = os.path.join(run_dir, 'criteria.json')
    if not os.path.isfile(path):
        raise UsageError(f'criteria.json missing in {run_dir}')
    doc = load_json(path)
    if not isinstance(doc, dict) or not isinstance(doc.get('criteria'), list):
        raise UsageError('criteria.json is malformed (needs a "criteria" list)')
    return doc


def track_ids(crit_doc):
    return [t.get('id') for t in crit_doc.get('tracks', []) if isinstance(t, dict)]


def _nonempty(value):
    return isinstance(value, str) and value.strip() != ''


def _safe_relpath(path):
    """A relative path with no '..' component (never absolute, never leaving the project)."""
    if not isinstance(path, str) or not path or os.path.isabs(path):
        return False
    return '..' not in re.split(r'[\\/]', path)


def criteria_problems(doc, skeleton_ok=False):
    """Structural check of criteria.json against criteria.schema.json. Returns a list of problems.

    skeleton_ok: the empty skeleton written by init (no tracks, no criteria, no goal) is allowed.
    """
    if not isinstance(doc, dict):
        return ['top-level value must be a JSON object']
    p = [f'missing key: {k}' for k in sorted(CRITERIA_KEYS - set(doc))]
    p += [f'unexpected key: {k}' for k in sorted(set(doc) - CRITERIA_KEYS)]
    tracks = doc.get('tracks')
    criteria = doc.get('criteria')
    skeleton = skeleton_ok and tracks == [] and criteria == []

    if not _nonempty(doc.get('run_id')):
        p.append('run_id must be a non-empty string')
    goal = doc.get('goal')
    if not isinstance(goal, str) or (not skeleton and not goal.strip()):
        p.append('goal must be a non-empty string')
    created = doc.get('created')
    if not isinstance(created, str) or not DATETIME_RE.fullmatch(created):
        p.append('created must be an ISO-8601 date-time string')

    tiers = doc.get('tiers')
    if not isinstance(tiers, dict):
        p.append('tiers must be an object')
    else:
        p += [f'tiers: missing {k}' for k in TIER_KEYS if k not in tiers]
        p += [f'tiers: unexpected key {k}' for k in sorted(set(tiers) - set(TIER_KEYS) - set(OPTIONAL_TIER_KEYS))]
        for k in TIER_KEYS + OPTIONAL_TIER_KEYS:
            if k in tiers and tiers[k] not in TIER_VALUES:
                p.append(f'tiers.{k}: {tiers[k]!r} (allowed: {", ".join(TIER_VALUES)})')

    budgets = doc.get('budgets')
    if not isinstance(budgets, dict):
        p.append('budgets must be an object')
    else:
        for k in DEFAULT_BUDGETS:
            if not _type_ok(budgets.get(k), int) or budgets[k] < 1:
                p.append(f'budgets.{k} must be an integer >= 1')
        p += [f'budgets: unexpected key {k}' for k in sorted(set(budgets) - set(DEFAULT_BUDGETS))]

    if not isinstance(tracks, list):
        p.append('tracks must be a list')
        tracks = []
    elif not tracks and not skeleton:
        p.append('tracks must not be empty')
    if not isinstance(criteria, list):
        p.append('criteria must be a list')
        criteria = []
    elif not criteria and not skeleton:
        p.append('criteria must not be empty')

    # First pass: the known ids (format-valid, unique).
    known_tracks, known_criteria = [], []
    for t in tracks:
        tid = t.get('id') if isinstance(t, dict) else None
        if not isinstance(tid, str) or not TRACK_ID_RE.fullmatch(tid):
            p.append(f'track id {tid!r} does not match T<number>')
        elif tid in known_tracks:
            p.append(f'duplicate track id {tid}')
        else:
            known_tracks.append(tid)
    for c in criteria:
        cid = c.get('id') if isinstance(c, dict) else None
        if not isinstance(cid, str) or not CRITERION_ID_RE.fullmatch(cid):
            p.append(f'criterion id {cid!r} does not match C<number>')
        elif cid in known_criteria:
            p.append(f'duplicate criterion id {cid}')
        else:
            known_criteria.append(cid)

    # Second pass: shapes and references.
    for t in tracks:
        if not isinstance(t, dict):
            p.append('track entry must be an object')
            continue
        label = f'track {t.get("id")!r}'
        p += [f'{label}: missing key {k}' for k in sorted(TRACK_KEYS - set(t))]
        p += [f'{label}: unexpected key {k}' for k in sorted(set(t) - TRACK_KEYS)]
        if not _nonempty(t.get('name')):
            p.append(f'{label}: name must be a non-empty string')
        deps = t.get('depends_on')
        if not isinstance(deps, list):
            p.append(f'{label}: depends_on must be a list')
        else:
            for d in deps:
                if not isinstance(d, str) or d not in known_tracks:
                    p.append(f'{label}: depends_on {d!r} is not a known track')
        refs = t.get('criteria')
        if not isinstance(refs, list) or not refs:
            p.append(f'{label}: criteria must be a non-empty list')
        else:
            for r in refs:
                if not isinstance(r, str) or r not in known_criteria:
                    p.append(f'{label}: criterion {r!r} is not a known criterion')

    for c in criteria:
        if not isinstance(c, dict):
            p.append('criterion entry must be an object')
            continue
        label = f'criterion {c.get("id")!r}'
        p += [f'{label}: missing key {k}' for k in sorted(CRITERION_DEF_KEYS - set(c))]
        p += [f'{label}: unexpected key {k}' for k in sorted(set(c) - CRITERION_DEF_KEYS)]
        if not isinstance(c.get('track'), str) or c.get('track') not in known_tracks:
            p.append(f'{label}: track {c.get("track")!r} is not a known track')
        if not _nonempty(c.get('text')):
            p.append(f'{label}: text must be a non-empty string')
        if c.get('severity') not in SEVERITIES:
            p.append(f'{label}: bad severity {c.get("severity")!r} (allowed: {", ".join(SEVERITIES)})')
        if 'verify' in c and c['verify'] is not None and not isinstance(c['verify'], str):
            p.append(f'{label}: verify must be a string or null')
    return p


def criteria_file_problems(run_dir, skeleton_ok=False):
    """Problems with run_dir/criteria.json: missing, unparseable, or structurally invalid."""
    path = os.path.join(run_dir, 'criteria.json')
    if not os.path.isfile(path):
        return [f'criteria.json missing in {run_dir}']
    try:
        doc = load_json(path)
    except (OSError, ValueError) as e:
        return [f'criteria.json is not valid JSON: {e}']
    return criteria_problems(doc, skeleton_ok=skeleton_ok)


def ledger_append(run_dir, event, fields=None):
    """Append one JSON line to ledger.jsonl under an exclusive flock."""
    rec = {'ts': now_iso(), 'run_id': os.path.basename(os.path.normpath(run_dir)), 'event': event}
    for k, v in (fields or {}).items():
        if k not in rec:
            rec[k] = v
    line = json.dumps(rec, ensure_ascii=False) + '\n'
    with open(os.path.join(run_dir, 'ledger.jsonl'), 'a', encoding='utf-8') as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            f.write(line)
            f.flush()
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    return rec


def _type_ok(value, typ):
    if typ is int:
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, typ)


def _run(argv, cwd):
    """Run a check command. Returns (passed, output)."""
    try:
        p = subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=VERIFY_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False, f'timed out after {VERIFY_TIMEOUT}s'
    except OSError as e:
        return False, str(e)
    return p.returncode == 0, p.stdout.decode('utf-8', 'replace')


def collect_checks(root, run_dir, crit_doc, track, timings=None):
    """Run criterion verify commands (track scope, all if None) and every regression/*.sh.

    Checks run in parallel; identical commands run once and share the result. Returns a
    list of (id, status, output) in order (criteria, then regression scripts sorted) with
    status PASS, FAIL or SKIP. If timings is a list, the elapsed seconds of each check are
    appended to it in the same order.
    """
    entries = []  # (id, key, argv) ; key None means SKIP
    for c in crit_doc.get('criteria', []):
        if not isinstance(c, dict):
            continue
        if track is not None and c.get('track') != track:
            continue
        cid = str(c.get('id'))
        cmd = c.get('verify')
        if not cmd:
            entries.append((cid, None, None))
        else:
            entries.append((cid, ('/bin/sh', '-c', cmd), ['/bin/sh', '-c', cmd]))
    for script in sorted(glob.glob(os.path.join(run_dir, 'regression', '*.sh'))):
        entries.append(('regression/' + os.path.basename(script), ('bash', script),
                        ['bash', script]))

    def timed(argv):
        t0 = time.monotonic()
        ok, out = _run(argv, root)
        return ok, out, time.monotonic() - t0

    unique = {}
    for _, key, argv in entries:
        if key is not None and key not in unique:
            unique[key] = argv
    done = {}
    if unique:
        workers = max(1, min(8, os.cpu_count() or 1, len(unique)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {key: pool.submit(timed, argv) for key, argv in unique.items()}
            for key, fut in futures.items():
                done[key] = fut.result()
    results = []
    for cid, key, _ in entries:
        if key is None:
            results.append((cid, 'SKIP', ''))
            secs = 0.0
        else:
            ok, out, secs = done[key]
            results.append((cid, 'PASS' if ok else 'FAIL', out))
        if timings is not None:
            timings.append(secs)
    return results


def _tail(text, n=3):
    return ['    | ' + line for line in text.strip().splitlines()[-n:]]

STATIC_CMDS = frozenset(('grep', 'egrep', 'fgrep', 'rg', 'test', '[', '[[', 'ls', 'stat', 'cat', 'wc',
                         'head', 'tail'))
MODES = ('lite', 'full')


def is_grep_only(cmd):
    """True when every segment of a verify command is a static text/file check (grep, rg,
    test, ls...), so nothing runs the code: no test runner, build, compiler, linter or script."""
    if not isinstance(cmd, str) or not cmd.strip():
        return False
    segments = [s for s in re.split(r'&&|\|\||[;|\n]', cmd) if s.strip()]
    if not segments:
        return False
    for seg in segments:
        words = seg.split()
        while words and (words[0] in ('!', '(', '{') or re.match(r'^[A-Za-z_][A-Za-z0-9_]*=', words[0])):
            words = words[1:]
        if not words or os.path.basename(words[0].lstrip('(')) not in STATIC_CMDS:
            return False
    return True


def grep_only_warnings(crit_doc):
    """One WARNING line per criterion whose verify command is grep-only (warning, never a failure)."""
    out = []
    for c in (crit_doc or {}).get('criteria', []) if isinstance(crit_doc, dict) else []:
        if isinstance(c, dict) and is_grep_only(c.get('verify')):
            out.append(f'WARNING criterion {c.get("id")}: verify is grep-only ({c.get("verify")!r}). '
                       'Behaviour criteria should be executable (test runner, build, compiler, linter '
                       'or script); a text match can push a worker to change code just to satisfy a grep.')
    return out


def print_grep_warnings(run_dir):
    try:
        doc = load_json(os.path.join(run_dir, 'criteria.json'))
    except (OSError, ValueError):
        return
    for line in grep_only_warnings(doc):
        print(line)


# ---------------------------------------------------------------- commands

def cmd_init(args):
    if not RUN_ID_RE.match(args.run_id):
        raise UsageError(f'bad run id: {args.run_id!r}')
    root = find_root(required=False)
    loop_dir = os.path.join(root, '.loop')
    active = os.path.join(loop_dir, 'ACTIVE')
    if os.path.isfile(active):
        with open(active, encoding='utf-8') as f:
            current = f.read().strip()
        if current and current != args.run_id:
            raise UsageError(f'run {current} is still active; run "loopctl close" first')
    run_dir = os.path.join(loop_dir, args.run_id)
    if os.path.exists(os.path.join(run_dir, 'criteria.json')):
        # An existing criteria.json is validated; the empty skeleton stays allowed.
        problems = criteria_file_problems(run_dir, skeleton_ok=True)
        if problems:
            raise UsageError('criteria.json fails validation:\n' + '\n'.join('  - ' + p for p in problems))
    for sub in ('briefs', 'reports', 'regression'):
        os.makedirs(os.path.join(run_dir, sub), exist_ok=True)
    crit_path = os.path.join(run_dir, 'criteria.json')
    if not os.path.exists(crit_path):
        write_json(crit_path, {'run_id': args.run_id, 'goal': args.goal, 'created': now_iso(),
                               'tiers': dict(DEFAULT_TIERS), 'budgets': dict(DEFAULT_BUDGETS),
                               'tracks': [], 'criteria': []})
    ledger_append(run_dir, 'init', {'goal': args.goal, 'mode': args.mode})
    write_json(os.path.join(run_dir, 'status.json'),
               {'run_id': args.run_id, 'active': True, 'tracks': {}, 'audits': [], 'budget': {}})
    with open(active, 'w', encoding='utf-8') as f:
        f.write(args.run_id + '\n')
    print(f'initialised run {args.run_id} in {run_dir} (mode: {args.mode})')
    print_grep_warnings(run_dir)
    return EXIT_OK


def cmd_ledger(args):
    _, run_dir, _ = resolve_run(args)
    if not EVENT_RE.match(args.event):
        raise UsageError(f'bad event name: {args.event!r}')
    fields = {}
    for pair in args.pairs:
        if '=' not in pair:
            raise UsageError(f'expected key=value, got {pair!r}')
        key, value = pair.split('=', 1)
        if not key or key in ('ts', 'run_id', 'event'):
            raise UsageError(f'bad or reserved ledger key: {key!r}')
        fields[key] = value
    if args.event == 'overrule':
        if not fields.get('reason', '').strip():
            raise UsageError('overrule requires a non-empty reason=')
        if not fields.get('target', '').strip():
            raise UsageError('overrule requires target=')
    ledger_append(run_dir, args.event, fields)
    print(f'ledger: {args.event} appended')
    return EXIT_OK


def cmd_brief_check(args):
    try:
        with open(args.file, encoding='utf-8') as f:
            text = f.read()
    except OSError as e:
        raise UsageError(f'cannot read {args.file}: {e}')
    problems = []
    lines = len(text.splitlines())
    if not text.strip():
        problems.append('brief is empty')
    if lines > MAX_BRIEF_LINES:
        problems.append(f'brief has {lines} lines (max {MAX_BRIEF_LINES})')
    for heading in REQUIRED_HEADINGS:
        if not re.search(r'^' + re.escape(heading) + r'[ \t]*$', text, re.M):
            problems.append(f'missing heading: {heading}')
    if problems:
        print(f'FAIL brief-check {args.file}')
        for p in problems:
            print('  - ' + p)
        return EXIT_FAIL
    print(f'OK brief-check {args.file} ({lines} lines)')
    return EXIT_OK


def cmd_verify(args):
    _, run_dir, _ = resolve_run(args)
    root = os.path.dirname(os.path.dirname(run_dir))
    problems = criteria_file_problems(run_dir)
    if problems:
        print('FAIL criteria.json (fail-closed: structure does not match criteria.schema.json)')
        for p in problems:
            print('  - ' + p)
        return EXIT_FAIL
    crit_doc = load_criteria(run_dir)
    if args.track is not None and args.track not in track_ids(crit_doc):
        raise UsageError(f'unknown track: {args.track}')
    for w in grep_only_warnings(crit_doc):
        print(w)
    timings = []
    t0 = time.monotonic()
    results = collect_checks(root, run_dir, crit_doc, args.track, timings)
    total = time.monotonic() - t0
    failed = [cid for cid, st, _ in results if st == 'FAIL']
    passed = [cid for cid, st, _ in results if st == 'PASS']
    if args.json:
        print(json.dumps([{'id': cid, 'status': st, 'seconds': round(secs, 1)}
                          for (cid, st, _), secs in zip(results, timings)], indent=2))
    else:
        for (cid, st, out), secs in zip(results, timings):
            print(f'{st} {cid} ({secs:.1f}s)')
            if st == 'FAIL':
                for line in _tail(out):
                    print(line)
        print(f'total: {len(results)} checks in {total:.1f}s')
    ledger_append(run_dir, 'verify', {'track': args.track or 'all', 'passed': len(passed),
                                      'failed': ','.join(failed), 'total': len(results),
                                      'seconds': round(total, 1)})
    return EXIT_FAIL if failed else EXIT_OK


def round_briefs(run_dir, track, rnd):
    """Brief files of a track and round: briefs/<label>.md whose label matches ·<track>[a-z]?#<rnd>.

    Sub-tracks (T5a, T5b) count for their parent track (T5); T1 does not match T10.
    """
    pattern = re.compile('·' + re.escape(track) + '[a-z]?#' + str(int(rnd)) + r'\.')
    briefs_dir = os.path.join(run_dir, 'briefs')
    try:
        names = sorted(os.listdir(briefs_dir))
    except OSError:
        return []
    found = []
    for name in names:
        label = name[:-3] if name.endswith('.md') else None
        if label and pattern.search(label):
            found.append(os.path.join(briefs_dir, name))
    return found


def check_review(data, run_id, root, run_dir, crit_doc, force_audit):
    """Validate a review or audit document. Returns (problems, verdict, track, is_audit)."""
    if not isinstance(data, dict):
        return ['top-level JSON value must be an object'], None, None, force_audit
    audit = force_audit or looks_like_audit(data)
    raw_verdict = data.get('verdict')
    verdict = raw_verdict if isinstance(raw_verdict, str) else None
    track = data.get('track') if isinstance(data.get('track'), str) else None
    spec = AUDIT_SPEC if audit else REVIEW_SPEC
    verdicts = AUDIT_VERDICTS if audit else REVIEW_VERDICTS

    p = []
    for key, typ in spec.items():
        if key not in data:
            p.append(f'missing key: {key}')
        elif not _type_ok(data[key], typ):
            p.append(f'wrong type for {key} (expected {TYPE_NAMES[typ]})')
    for key in sorted(set(data) - (AUDIT_KEYS if audit else REVIEW_KEYS)):
        p.append(f'unexpected key: {key}')
    if p:
        return p, verdict, track, audit

    if verdict not in verdicts:
        p.append(f'bad verdict {raw_verdict!r} (allowed: {", ".join(verdicts)})')
    if data['run_id'] != run_id:
        p.append(f'run_id {data["run_id"]!r} does not match run {run_id!r}')
    if not data['criteria']:
        p.append('criteria must not be empty')
    if audit:
        if data['audit'] < 1:
            p.append('audit must be >= 1')
        for item in data['not_checked']:
            if not _nonempty(item):
                p.append('not_checked entries must be non-empty strings')
        scope = [c.get('id') for c in crit_doc['criteria'] if isinstance(c, dict)]
    else:
        for key in ('label', 'worker', 'brief'):
            if not _nonempty(data[key]):
                p.append(f'{key} must be a non-empty string')
        for key in ('round', 'attempt'):
            if data[key] < 1:
                p.append(f'{key} must be >= 1')
        if not TRACK_ID_RE.fullmatch(track or ''):
            p.append(f'bad track id {track!r} (expected T<number>)')
        if track not in track_ids(crit_doc):
            p.append(f'unknown track {track!r}')
        scope = [c.get('id') for c in crit_doc['criteria']
                 if isinstance(c, dict) and c.get('track') == track]

    seen = set()
    passing = {}
    for c in data['criteria']:
        if not isinstance(c, dict):
            p.append('criteria entry is not an object')
            continue
        cid = c.get('id')
        if not isinstance(cid, str):
            p.append('criterion id must be a string')
            continue
        if not CRITERION_ID_RE.fullmatch(cid):
            p.append(f'criterion id {cid!r} does not match C<number>')
        if cid in seen:
            p.append(f'duplicate criterion {cid}')
        seen.add(cid)
        extra = sorted(set(c) - CRITERION_RESULT_KEYS)
        if extra:
            p.append(f'criterion {cid}: unexpected key(s) {", ".join(extra)}')
        for key, typ in (('pass', bool), ('severity', str), ('evidence', str)):
            if not _type_ok(c.get(key), typ):
                p.append(f'criterion {cid}: bad or missing {key}')
        if isinstance(c.get('evidence'), str) and not c['evidence'].strip():
            p.append(f'criterion {cid}: empty evidence')
        if c.get('severity') not in SEVERITIES:
            p.append(f'criterion {cid}: bad severity {c.get("severity")!r}')
        passing[cid] = c.get('pass') is True
    for cid in scope:
        if cid not in seen:
            p.append(f'criterion {cid} missing from {"audit" if audit else "review"}')
    for cid in sorted(seen - set(scope)):
        p.append(f'criterion {cid} is outside the checked scope')

    known = {c.get('id') for c in crit_doc['criteria'] if isinstance(c, dict)}
    for f in data['findings']:
        if not isinstance(f, dict):
            p.append('finding is not an object')
            continue
        fid = f.get('id')
        extra = sorted(set(f) - FINDING_KEYS)
        if extra:
            p.append(f'finding {fid!r}: unexpected key(s) {", ".join(extra)}')
        for key in ('id', 'criterion', 'evidence', 'fix'):
            if not _type_ok(f.get(key), str):
                p.append(f'finding {fid!r}: bad or missing {key}')
        if isinstance(fid, str) and not FINDING_ID_RE.fullmatch(fid):
            p.append(f'finding id {fid!r} does not match F-<id>-<3 digits>')
        if isinstance(f.get('evidence'), str) and not f['evidence'].strip():
            p.append(f'finding {fid!r}: empty evidence')
        crit = f.get('criterion')
        if isinstance(crit, str) and (not CRITERION_ID_RE.fullmatch(crit) or crit not in known):
            p.append(f'finding {fid!r}: criterion {crit!r} is not a known criterion id')
        if f.get('severity') not in SEVERITIES:
            p.append(f'finding {f.get("id")!r}: bad severity {f.get("severity")!r}')

    brief_mtime = None
    if not audit:
        brief_path = os.path.join(run_dir, data['brief'])
        if not os.path.isfile(brief_path):
            p.append(f'brief file missing: {data["brief"]}')
        # Freshness is measured against the EARLIEST brief of this track and round, so a
        # fix attempt that leaves some artefacts unchanged still validates.
        candidates = round_briefs(run_dir, data['track'], data['round'])
        if not candidates and os.path.isfile(brief_path):
            candidates = [brief_path]
        if candidates:
            brief_mtime = min(os.path.getmtime(c) for c in candidates)

    arts = data.get('artefacts', [])
    for a in arts:
        if not isinstance(a, dict):
            p.append('artefact entry is not an object')
            continue
        path = a.get('path')
        if not isinstance(path, str) or not path:
            p.append('artefact entry without a path')
            continue
        extra = sorted(set(a) - ARTEFACT_KEYS)
        if extra:
            p.append(f'artefact {path}: unexpected key(s) {", ".join(extra)}')
        if not _safe_relpath(path):
            p.append(f'artefact path must be relative and inside the project: {path}')
            continue
        full = os.path.join(root, path)
        on_disk = os.path.isfile(full)
        if not on_disk:
            p.append(f'artefact missing on disk: {path}')
        if not isinstance(a.get('exists'), bool):
            p.append(f'artefact {path}: bad or missing exists')
        elif a['exists'] is not on_disk:
            p.append(f'artefact {path}: exists claim does not match disk')
        if not isinstance(a.get('fresh'), bool):
            p.append(f'artefact {path}: bad or missing fresh')
        fresh_on_disk = on_disk and (audit or (brief_mtime is not None
                                               and os.path.getmtime(full) > brief_mtime))
        if verdict == 'PERFECT' and not (fresh_on_disk and a.get('fresh') is True):
            p.append(f'artefact not fresh (older than brief or not re-written): {path}')

    if not audit:
        for reg in data['regressions_added']:
            if not isinstance(reg, str) or not REGRESSION_RE.fullmatch(reg) or not _safe_relpath(reg):
                p.append(f'regression path must be regression/<name>.sh (relative, no ..): {reg!r}')
            elif not os.path.isfile(os.path.join(run_dir, reg)):
                p.append(f'regression file missing: {reg}')

    if verdict in ('FIX', 'FAIL'):
        if not data['findings'] and not any(not ok for ok in passing.values()):
            p.append(f'{verdict} needs at least one finding or one failing criterion')

    if verdict == 'PERFECT':
        failing = sorted(cid for cid in scope if not passing.get(cid))
        if failing:
            p.append('PERFECT with failing criteria: ' + ', '.join(failing))
        if data['findings']:
            p.append(f'PERFECT with {len(data["findings"])} finding(s)')
        if not audit and not arts:
            p.append('PERFECT requires at least one artefact')
    return p, verdict, track, audit


def cmd_validate_review(args):
    root, run_dir, run_id = resolve_run(args)
    crit_doc = load_criteria(run_dir)
    problems = []
    data = None
    try:
        data = load_json(args.file)
    except (OSError, ValueError) as e:
        problems.append(f'cannot parse {args.file} as JSON: {e}')
    verdict, track, audit = None, None, bool(args.audit)
    if not problems:
        problems, verdict, track, audit = check_review(data, run_id, root, run_dir, crit_doc,
                                                       args.audit)

    result = 'fail' if problems else 'ok'
    checks = []
    if not problems and verdict == 'PERFECT':
        checks = collect_checks(root, run_dir, crit_doc, None if audit else track)
        bad = [cid for cid, st, _ in checks if st == 'FAIL']
        if bad:
            result = 'VETO'
            problems = ['verify failed while verdict is PERFECT: ' + ', '.join(bad)]

    kind = 'audit' if audit else 'review'
    fields = {'verdict': verdict or '', 'result': result, 'file': args.file,
              'problems': len(problems)}
    if track:
        fields['track'] = track
    if audit and isinstance(data, dict) and 'audit' in data:
        if _valid_audit_number(data['audit']):
            fields['audit'] = data['audit']  # budget counts distinct audit numbers
        else:
            fields['invalid_audit'] = True  # never counted as a round, no audit=<n> recorded
    ledger_append(run_dir, kind, fields)

    if result == 'ok':
        print(f'OK {kind} {args.file} verdict={verdict}')
        for cid, st, _ in checks:
            print(f'{st} {cid}')
        return EXIT_OK
    if result == 'VETO':
        print(f'VETO: {args.file} says PERFECT but the independent checks disagree')
        for cid, st, out in checks:
            print(f'{st} {cid}')
            if st == 'FAIL':
                for line in _tail(out):
                    print(line)
        for p in problems:
            print('  - ' + p)
        return EXIT_FAIL
    print(f'FAIL {kind} {args.file}')
    for p in problems:
        print('  - ' + p)
    return EXIT_FAIL


def cmd_regress(args):
    _, run_dir, _ = resolve_run(args)
    if not RUN_ID_RE.match(args.id):
        raise UsageError(f'bad regression id: {args.id!r}')
    if not args.cmd.strip():
        raise UsageError('--cmd must not be empty')
    path = os.path.join(run_dir, 'regression', args.id + '.sh')
    origin = args.from_ or 'manual'
    body = f'#!/usr/bin/env bash\nset -e\n# regression for {origin}\n{args.cmd.rstrip()}\n'
    with open(path, 'w', encoding='utf-8') as f:
        f.write(body)
    os.chmod(path, 0o755)
    ledger_append(run_dir, 'regression', {'id': args.id, 'from': origin, 'cmd': args.cmd})
    print(f'wrote {path}')
    return EXIT_OK


def looks_like_audit(data):
    """An audit JSON is recognised by shape: audit and not_checked present, track absent."""
    return isinstance(data, dict) and 'audit' in data and 'not_checked' in data and 'track' not in data


# ---------------------------------------------------------------- run state readers

TOKEN_KEYS = ('input', 'output', 'cache_read', 'cache_write')
TRANSCRIPT_KEYS = {'input_tokens': 'input', 'output_tokens': 'output',
                   'cache_read_input_tokens': 'cache_read',
                   'cache_creation_input_tokens': 'cache_write'}
FAMILIES = ('opus', 'sonnet', 'haiku', 'other')
BUDGET_LABELS = (('agent_calls', 'agent calls'), ('rounds', 'rounds'), ('seconds', 'seconds'),
                 ('iterations', 'iterations'))


def read_ledger(run_dir):
    """Well-formed ledger events in file order. Malformed lines are skipped."""
    path = os.path.join(run_dir, 'ledger.jsonl')
    events = []
    if not os.path.isfile(path):
        return events
    with open(path, encoding='utf-8') as f:
        for line in f:
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                events.append(rec)
    return events


def parse_ts(text):
    if not isinstance(text, str):
        return None
    try:
        return datetime.strptime(text, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def effective_budgets(crit_doc):
    """Budgets from criteria.json, with defaults for any missing or non-integer value."""
    budgets = dict(DEFAULT_BUDGETS)
    given = crit_doc.get('budgets')
    if isinstance(given, dict):
        for key, default in DEFAULT_BUDGETS.items():
            budgets[key] = given[key] if _type_ok(given.get(key), int) else default
    return budgets


def _valid_audit_number(value):
    return _type_ok(value, int) and value >= 1


def audit_rounds(events):
    """Distinct audits validated. Keyed by audit number; legacy events fall back to their file.
    Invalid audit numbers (< 1, bool, non-int) never count."""
    keys = set()
    for index, e in enumerate(events):
        if e.get('event') != 'audit' or e.get('invalid_audit'):
            continue
        if e.get('audit') not in (None, ''):
            if _valid_audit_number(e['audit']):
                keys.add(('audit', str(e['audit'])))
        elif isinstance(e.get('file'), str) and e['file']:
            keys.add(('file', e['file']))
        else:
            keys.add(('event', index))
    return len(keys)


def worst_attempts(run_dir):
    """Largest worker attempt number per (track, round) in review-*.json: (used, 'T2 round 1')."""
    best = {}
    for r in review_files(run_dir):
        key = (r['track'], r['round'])
        best[key] = max(best.get(key, 0), r['attempt'])
    if not best:
        return 0, None
    key = max(best, key=lambda k: (best[k], k))
    return best[key], f'{key[0]} round {key[1]}'


def final_stops(events):
    """One agent_stop per agent: the last one for each agent_id.

    An agent that waits on a background child (the wait rule) stops several times, and each
    stop logs the cumulative tokens of its whole transcript. Counting every stop would count
    the agent and its tokens more than once. Stops without an agent_id are kept as they are.
    """
    last, order = {}, []
    for i, e in enumerate(events):
        if e.get('event') != 'agent_stop':
            continue
        aid = e.get('agent_id')
        key = aid if isinstance(aid, str) and aid else ('#', i)
        if key not in last:
            order.append(key)
        last[key] = e
    return [last[k] for k in order]


def budget_usage(run_dir, crit_doc, events):
    budgets = effective_budgets(crit_doc)
    stops = len(final_stops(events))
    spawns = sum(1 for e in events if e.get('event') == 'spawn')
    start = None
    for e in events:
        if e.get('event') == 'init':
            start = parse_ts(e.get('ts'))
            break
    if start is None:
        start = parse_ts(crit_doc.get('created'))
    seconds = int((datetime.now(timezone.utc) - start).total_seconds()) if start else 0
    iter_used, iter_where = worst_attempts(run_dir)
    return {
        'agent_calls': {'used': stops or spawns, 'max': budgets['max_agent_calls']},
        'rounds': {'used': audit_rounds(events), 'max': budgets['max_rounds']},
        'seconds': {'used': max(seconds, 0), 'max': budgets['max_seconds']},
        'iterations': {'used': iter_used, 'max': budgets['max_iterations'], 'where': iter_where},
    }


def over_budget(name, value):
    """Calls, rounds and seconds are exhausted at the limit; iterations only when exceeded."""
    if name == 'iterations':
        return value['used'] > value['max']
    return value['used'] >= value['max']


def exhausted(budget):
    return [name for name, _ in BUDGET_LABELS if over_budget(name, budget[name])]


def review_files(run_dir, track=None):
    """Parsed review JSON files (one track, or all), ordered by (round, attempt)."""
    pattern = f'review-{glob.escape(track)}-*.json' if track else 'review-*.json'
    reviews = []
    for path in glob.glob(os.path.join(run_dir, pattern)):
        try:
            data = load_json(path)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get('track'), str):
            continue
        if not _type_ok(data.get('round'), int) or not _type_ok(data.get('attempt'), int):
            continue
        if track and data['track'] != track:
            continue
        reviews.append(data)
    reviews.sort(key=lambda d: (d['round'], d['attempt']))
    return reviews


def passing_count(review):
    return sum(1 for c in review.get('criteria', [])
               if isinstance(c, dict) and c.get('pass') is True)


def stall_streak(reviews):
    """Return (streak, best): attempts in a row that did not exceed the best passing count so far."""
    best, streak = None, 0
    for r in reviews:
        n = passing_count(r)
        if best is None or n > best:
            best, streak = n, 0
        else:
            streak += 1
    return streak, best


def active_run(root):
    path = os.path.join(root, '.loop', 'ACTIVE')
    if not os.path.isfile(path):
        return None
    with open(path, encoding='utf-8') as f:
        return f.read().strip() or None


def audit_summaries(run_dir):
    audits = []
    for path in glob.glob(os.path.join(run_dir, 'audit-*.json')):
        try:
            data = load_json(path)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and _type_ok(data.get('audit'), int):
            audits.append({'audit': data['audit'], 'verdict': data.get('verdict')})
    return sorted(audits, key=lambda a: a['audit'])


def build_status(run_dir, run_id, crit_doc, events, active):
    latest = {}
    for r in review_files(run_dir):
        latest[r['track']] = r  # sorted ascending, so the last one per track is the newest
    tracks = {t: {'round': r['round'], 'attempt': r['attempt'], 'verdict': r.get('verdict')}
              for t, r in sorted(latest.items())}
    mode = 'lite'
    for e in events:
        if e.get('event') == 'init' and e.get('mode') in MODES:
            mode = e['mode']
    return {
        'run_id': run_id,
        'mode': mode,
        'active': active,
        'tracks': tracks,
        'audits': audit_summaries(run_dir),
        'budget': budget_usage(run_dir, crit_doc, events),
        'direct_edits': [{'path': e.get('path'), 'tool': e.get('tool'), 'lines': e.get('lines')}
                         for e in events if e.get('event') == 'direct'],
    }


def save_status(run_dir, status):
    write_json(os.path.join(run_dir, 'status.json'), status)


def agent_nodes(events):
    """Agents from spawn and agent_stop events, keyed by label (merged), in first-seen order."""
    nodes, order = {}, []
    for e in events:
        if e.get('event') not in ('spawn', 'agent_stop'):
            continue
        key = e.get('label') or e.get('agent_id')
        if not isinstance(key, str) or not key:
            continue
        if key not in nodes:
            nodes[key] = {'label': key}
            order.append(key)
        for field in ('type', 'model', 'parent'):
            if isinstance(e.get(field), str) and e[field]:
                nodes[key][field] = e[field]
    return nodes, order


def render_tree(root_label, nodes, order):
    children = {}
    for key in order:
        parent = nodes[key].get('parent')
        if parent not in nodes or parent == key:
            parent = None
        children.setdefault(parent, []).append(key)

    def describe(key):
        extra = [nodes[key][f] for f in ('type', 'model') if f in nodes[key]]
        return key if not extra else key + ' (' + ', '.join(extra) + ')'

    lines = [root_label]

    def walk(parent, prefix):
        kids = children.get(parent, [])
        for i, kid in enumerate(kids):
            last = i == len(kids) - 1
            lines.append(prefix + ('└── ' if last else '├── ') + describe(kid))
            walk(kid, prefix + ('    ' if last else '│   '))

    walk(None, '')
    return lines


def family_of(model):
    text = model.lower() if isinstance(model, str) else ''
    for fam in FAMILIES[:-1]:
        if fam in text:
            return fam
    return 'other'


def new_row():
    return {'calls': 0, 'input': 0, 'output': 0, 'cache_read': 0, 'cache_write': 0}


def add_usage(row, tokens):
    for key in TOKEN_KEYS:
        value = tokens.get(key) if isinstance(tokens, dict) else None
        if _type_ok(value, int):
            row[key] += value


def grand_total(row):
    return row['input'] + row['output'] + row['cache_read'] + row['cache_write']


def transcript_usage(path):
    """Orchestrator row from a session transcript: assistant messages, deduplicated by message.id."""
    try:
        f = open(path, encoding='utf-8')
    except OSError as e:
        raise UsageError(f'cannot read transcript {path}: {e}')
    messages = {}
    with f:
        for n, line in enumerate(f):
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            msg = rec.get('message') if isinstance(rec, dict) else None
            if not isinstance(msg, dict) or not isinstance(msg.get('usage'), dict):
                continue
            messages[msg.get('id') or f'line-{n}'] = msg
    row = new_row()
    for msg in messages.values():
        row['calls'] += 1
        add_usage(row, {TRANSCRIPT_KEYS[k]: v for k, v in msg['usage'].items() if k in TRANSCRIPT_KEYS})
    return row


# ---------------------------------------------------------------- budget, stall, status, tree, tokens, close

def cmd_budget(args):
    _, run_dir, _ = resolve_run(args)
    budget = budget_usage(run_dir, load_criteria(run_dir), read_ledger(run_dir))
    over = exhausted(budget)
    for name, label in BUDGET_LABELS:
        v = budget[name]
        where = f' (worst: {v["where"]})' if v.get('where') else ''
        mark = '  EXHAUSTED' if name in over else ''
        print(f'{label}: {v["used"]}/{v["max"]}{where}{mark}')
    if over:
        print('budget exhausted: ' + ', '.join(over))
        return EXIT_USAGE
    return EXIT_OK


def cmd_stall(args):
    _, run_dir, _ = resolve_run(args)
    crit_doc = load_criteria(run_dir)
    if args.track not in track_ids(crit_doc):
        raise UsageError(f'unknown track: {args.track}')
    limit = effective_budgets(crit_doc)['stall_rounds']
    reviews = review_files(run_dir, args.track)
    if not reviews:
        print(f'OK stall {args.track}: no review files yet')
        return EXIT_OK
    streak, best = stall_streak(reviews)
    detail = (f'{args.track}: {len(reviews)} attempt(s), best {best} passing, '
              f'{streak} without progress (limit {limit})')
    if streak > limit:
        print('STOP ' + detail)
        return EXIT_USAGE
    if limit > 0 and streak == limit:
        print('RETHINK ' + detail)
        return EXIT_FAIL
    print('OK stall ' + detail)
    return EXIT_OK


def cmd_status(args):
    root, run_dir, run_id = resolve_run(args)
    crit_doc = load_criteria(run_dir)
    status = build_status(run_dir, run_id, crit_doc, read_ledger(run_dir), active_run(root) == run_id)
    save_status(run_dir, status)
    print(f'run {run_id}: {"active" if status["active"] else "not active"} (mode: {status["mode"]})')
    for track, info in status['tracks'].items():
        print(f'  track {track}: round {info["round"]} attempt {info["attempt"]} verdict {info["verdict"]}')
    if not status['tracks']:
        print('  no reviews yet' + (' (lite mode: gate with verify)' if status['mode'] == 'lite' else ''))
    audits = ', '.join(f'#{a["audit"]} {a["verdict"]}' for a in status['audits']) or 'none'
    print(f'audits: {audits}')
    b = status['budget']
    print('budget: ' + '; '.join(f'{label} {b[name]["used"]}/{b[name]["max"]}' for name, label in BUDGET_LABELS))
    print(f'direct edits: {len(status["direct_edits"])}')
    for d in status['direct_edits']:
        print(f'  {d["path"]} ({d["tool"]}, {d["lines"]} lines)')
    return EXIT_OK


def cmd_tree(args):
    _, run_dir, run_id = resolve_run(args)
    nodes, order = agent_nodes(read_ledger(run_dir))
    lines = render_tree(f'{run_id} (orchestrator)', nodes, order)
    if not nodes:
        lines.append('└── (no agents recorded)')
    print('\n'.join(lines))
    return EXIT_OK


def cmd_tokens(args):
    _, run_dir, _ = resolve_run(args)
    rows = {fam: new_row() for fam in FAMILIES}
    for e in final_stops(read_ledger(run_dir)):
        row = rows[family_of(e.get('model'))]
        row['calls'] += 1
        add_usage(row, e.get('tokens'))
    table = [(fam, rows[fam]) for fam in FAMILIES]
    if args.session_transcript:
        table.append(('orchestrator', transcript_usage(args.session_transcript)))
    total = new_row()
    for _, row in table:
        for key in total:
            total[key] += row[key]
    table.append(('total', total))
    cols = ('calls', 'input', 'output', 'cache_read', 'cache_write', 'total')
    print(f'{"family":<14}' + ''.join(f'{c:>13}' for c in cols))
    for name, row in table:
        vals = [row['calls'], row['input'], row['output'], row['cache_read'], row['cache_write'],
                grand_total(row)]
        print(f'{name:<14}' + ''.join(f'{v:>13}' for v in vals))
    return EXIT_OK


def cmd_close(args):
    root, run_dir, run_id = resolve_run(args)
    crit_doc = load_criteria(run_dir)
    ledger_append(run_dir, 'close', {'keep_active': args.keep_active})
    keep = args.keep_active and active_run(root) == run_id
    save_status(run_dir, build_status(run_dir, run_id, crit_doc, read_ledger(run_dir), keep))
    if not args.keep_active and active_run(root) == run_id:
        os.remove(os.path.join(root, '.loop', 'ACTIVE'))
    print(f'closed run {run_id}' + (' (ACTIVE kept)' if args.keep_active else ''))
    return EXIT_OK


# ---------------------------------------------------------------- CLI

def build_parser():
    # default=SUPPRESS on the subcommand copy: a --run given before the subcommand is not
    # overwritten by the subparser's default; a --run after the subcommand still wins.
    run_parent = argparse.ArgumentParser(add_help=False)
    run_parent.add_argument('--run', metavar='RUN_ID', default=argparse.SUPPRESS,
                            help='run id (default: contents of .loop/ACTIVE)')

    parser = argparse.ArgumentParser(prog='loopctl', description='tiered-loop run controller')
    parser.add_argument('--run', metavar='RUN_ID', default=None,
                        help='run id, accepted before or after the subcommand (default: .loop/ACTIVE)')
    sub = parser.add_subparsers(dest='cmd')
    sub.required = True

    s = sub.add_parser('init', help='create a run directory and make it ACTIVE')
    s.add_argument('run_id')
    s.add_argument('--goal', default='', help='goal text for the run')
    s.add_argument('--mode', choices=MODES, default='lite',
                   help='lite (default): worker + verify, no reviewer or audit; full: reviewer lanes and blind audit')
    s.set_defaults(func=cmd_init)

    s = sub.add_parser('ledger', parents=[run_parent], help='append one event to ledger.jsonl')
    s.add_argument('event')
    s.add_argument('pairs', nargs='*', metavar='key=value')
    s.set_defaults(func=cmd_ledger)

    s = sub.add_parser('brief-check', help='check a worker brief (<=30 lines, required headings)')
    s.add_argument('file')
    s.set_defaults(func=cmd_brief_check)

    s = sub.add_parser('verify', parents=[run_parent], help='run criterion verify commands and regressions')
    s.add_argument('--track', default=None, help='limit criterion checks to one track')
    s.add_argument('--json', action='store_true', help='print results as JSON')
    s.set_defaults(func=cmd_verify)

    s = sub.add_parser('validate-review', parents=[run_parent],
                       help='fail-closed validation of a review or audit JSON, with VETO check')
    s.add_argument('file')
    s.add_argument('--audit', action='store_true', help='treat the file as an audit JSON')
    s.set_defaults(func=cmd_validate_review)

    s = sub.add_parser('regress', help='manage regression scripts')
    rs = s.add_subparsers(dest='regress_cmd')
    rs.required = True
    ra = rs.add_parser('add', parents=[run_parent], help='write regression/<id>.sh')
    ra.add_argument('id')
    ra.add_argument('--cmd', required=True, help='shell command; exit 0 means fixed')
    ra.add_argument('--from', dest='from_', default=None, metavar='FINDING', help='finding id')
    ra.set_defaults(func=cmd_regress)

    s = sub.add_parser('budget', parents=[run_parent], help='show budget usage (exit 2 if exhausted)')
    s.set_defaults(func=cmd_budget)

    s = sub.add_parser('stall', parents=[run_parent], help='detect stalled tracks (RETHINK / STOP)')
    s.add_argument('--track', required=True)
    s.set_defaults(func=cmd_stall)

    s = sub.add_parser('status', parents=[run_parent], help='print and write status.json')
    s.set_defaults(func=cmd_status)

    s = sub.add_parser('tree', parents=[run_parent], help="text tree of the run's agents")
    s.set_defaults(func=cmd_tree)

    s = sub.add_parser('tokens', parents=[run_parent], help='token usage per model family')
    s.add_argument('--session-transcript', default=None, metavar='PATH')
    s.set_defaults(func=cmd_tokens)

    s = sub.add_parser('close', parents=[run_parent], help='close the run and remove .loop/ACTIVE')
    s.add_argument('--keep-active', action='store_true')
    s.set_defaults(func=cmd_close)

    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except UsageError as e:
        print(f'loopctl: {e}', file=sys.stderr)
        return EXIT_USAGE
    except (OSError, ValueError) as e:
        print(f'loopctl: {e}', file=sys.stderr)
        return EXIT_USAGE


if __name__ == '__main__':
    sys.exit(main())
