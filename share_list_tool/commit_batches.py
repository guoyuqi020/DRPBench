"""Validate, normalise and commit the share_list files of one analysis group, one commit per batch.

    python3 share_list_tool/commit_batches.py <group> [--push] [--note "..."]   # batch list: share_list_tool/work/batches/<group>.json

A batch is a list of source paths, or for the LDV directory unit an object
``{"main": ..., "members": [...]}``.  Batches whose files fail validation are
reported and not committed.  Meant for the maintainer who runs the analysis
agents; the annotation UI commits through ``gitpub.py`` instead.
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import units

ROOT = units.REPO_ROOT
positional = [a for a in sys.argv[1:] if not a.startswith('--') and a != '--push']
group = positional[0]
batches = json.load(open(f'{ROOT}/share_list_tool/work/batches/{group}.json'))
# text appended to the commit body, e.g. which pass produced the changes
extra = ''
argv = sys.argv[1:]
if '--note' in argv:
    extra = '\n\n' + argv[argv.index('--note') + 1]

def run(*args, check=True):
    r = subprocess.run(args, cwd=ROOT, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise SystemExit(f'command failed: {args[:3]}: {r.stderr[-300:]}')
    return r

def members_of(item):
    if isinstance(item, str):
        return [item]
    if isinstance(item, dict):  # LDV program: {"main": ..., "members": [...]}
        return item['members']
    return list(item)  # ordinary batch: a list of source paths

ok = bad = skipped = 0
for i, item in enumerate(batches, 1):
    files = members_of(item)
    if group.startswith('g5'):
        names = [item['main']]
    else:
        names = files
    args = [sys.executable, 'share_list_tool/validate.py', '--json', '--normalize']
    for f in names:
        args += ['--unit', f]
    r = subprocess.run(args, cwd=ROOT, capture_output=True, text=True)
    try:
        rep = json.loads(r.stdout)
    except ValueError:
        print(f'batch {i}: validator produced no report: {r.stderr[-200:]}'); bad += 1; continue
    if any(f['errors'] for f in rep['files']):
        bad += 1
        print(f"batch {i}: NOT committed, validation errors:")
        for f in rep['files']:
            for e in f['errors'][:3]: print('    ', f['json'].split('c/')[-1], e[:150])
        continue
    jsons = [f['json'] for f in rep['files']]
    changed = run('git', 'status', '--porcelain', '--', *jsons).stdout.strip()
    if not changed:
        skipped += 1; continue
    suites = sorted({j.split('sv-benchmarks/c/')[1].split('/')[0] for j in jsons})
    run('git', 'add', '--', *jsons)
    msg = (f"share_list: {', '.join(suites)} ({len(jsons)} programs)\n\nDrafts checked and corrected against the source by an analysis agent." + extra)
    run('git', 'commit', '-q', '-m', msg, '--', *jsons)
    ok += 1
print(f'{group}: committed {ok} batches, {skipped} without changes, {bad} with validation errors')
if '--push' in sys.argv:
    r = run('git', 'push', 'origin', 'share-list-gt', check=False)
    print('push:', 'ok' if r.returncode == 0 else r.stderr[-300:])
