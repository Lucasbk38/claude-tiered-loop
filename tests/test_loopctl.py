"""Tests for skills/tiered-loop/scripts/loopctl.py (core subcommands).

Run from the repo root: python3 -m unittest tests.test_loopctl
No network. Every test works in its own temporary project directory.
"""
import json
import os
import stat
import subprocess
from datetime import datetime, timezone
import sys
import tempfile
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(REPO, 'skills', 'tiered-loop', 'scripts', 'loopctl.py')


def run_cli(cwd, *args):
    p = subprocess.run([sys.executable, SCRIPT, *args], cwd=cwd,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=300)
    return p.returncode, p.stdout + p.stderr


def brief_lines(n):
    base = ['## Goal', 'g', '## Artefacts', 'a', '## Done when', 'd', '## Report', 'r']
    return base + [f'filler {i}' for i in range(n - len(base))]


FULL_TIERS = {'orchestrator': 'opus', 'reviewer': 'sonnet', 'worker': 'haiku', 'auditor': 'sonnet'}
FULL_BUDGETS = {'max_iterations': 3, 'max_rounds': 3, 'max_agent_calls': 60,
                'max_seconds': 7200, 'stall_rounds': 2}


class LoopTestCase(unittest.TestCase):
    """Creates a project with run r1, criteria for tracks T1 and T2, an artefact and a brief."""

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = td.name
        self.run_id = 'r1'
        rc, out = run_cli(self.root, 'init', self.run_id, '--goal', 'test goal')
        self.assertEqual(rc, 0, out)
        self.run_dir = os.path.join(self.root, '.loop', self.run_id)
        self.write_criteria()

        os.makedirs(os.path.join(self.root, 'out'))
        self.artefact = os.path.join(self.root, 'out', 'result.txt')
        with open(self.artefact, 'w') as f:
            f.write('ok\n')
        os.makedirs(os.path.join(self.run_dir, 'briefs'), exist_ok=True)
        self.brief = os.path.join(self.run_dir, 'briefs', 'work.md')
        with open(self.brief, 'w') as f:
            f.write('\n'.join(brief_lines(10)) + '\n')
        now = time.time()
        os.utime(self.brief, (now - 100, now - 100))
        os.utime(self.artefact, (now, now))

    def write_criteria(self, criteria=None):
        crit = criteria if criteria is not None else [
            {'id': 'C1', 'track': 'T1', 'text': 'file exists', 'severity': 'blocker',
             'verify': 'test -f out/result.txt'},
            {'id': 'C2', 'track': 'T1', 'text': 'content ok', 'severity': 'major',
             'verify': 'grep -q ok out/result.txt'},
            {'id': 'C3', 'track': 'T2', 'text': 'other track', 'severity': 'minor',
             'verify': 'true'},
        ]
        tracks = {}
        for c in crit:
            tracks.setdefault(c['track'], []).append(c['id'])
        doc = {'run_id': self.run_id, 'goal': 'test goal', 'created': '2026-01-01T00:00:00Z',
               'tiers': dict(FULL_TIERS), 'budgets': dict(FULL_BUDGETS),
               'tracks': [{'id': t, 'name': t, 'depends_on': [], 'criteria': ids}
                          for t, ids in tracks.items()],
               'criteria': crit}
        with open(os.path.join(self.run_dir, 'criteria.json'), 'w') as f:
            json.dump(doc, f)

    def finding(self, **over):
        data = {'id': 'F-T1-001', 'criterion': 'C1', 'severity': 'minor',
                'evidence': 'seen in the artefact', 'fix': 'fix it'}
        data.update(over)
        return data

    def fixed_review(self, **over):
        """A valid FIX review: one finding, everything else as in review()."""
        data = self.review(findings=[self.finding()])
        data.update(over)
        return data

    def review(self, **over):
        data = {
            'run_id': self.run_id, 'track': 'T1', 'round': 1, 'attempt': 1,
            'label': 'rev·T1#1', 'worker': 'work·T1#1.1', 'brief': 'briefs/work.md',
            'artefacts': [{'path': 'out/result.txt', 'exists': True, 'fresh': True}],
            'criteria': [
                {'id': 'C1', 'pass': True, 'severity': 'blocker', 'evidence': 'ls'},
                {'id': 'C2', 'pass': True, 'severity': 'major', 'evidence': 'grep'},
            ],
            'findings': [], 'regressions_added': [], 'verdict': 'FIX',
        }
        data.update(over)
        return data

    def audit(self, **over):
        data = {
            'run_id': self.run_id, 'audit': 1, 'verdict': 'PERFECT',
            'criteria': [
                {'id': 'C1', 'pass': True, 'severity': 'blocker', 'evidence': 'ls'},
                {'id': 'C2', 'pass': True, 'severity': 'major', 'evidence': 'grep'},
                {'id': 'C3', 'pass': True, 'severity': 'minor', 'evidence': 'true'},
            ],
            'findings': [], 'not_checked': [],
        }
        data.update(over)
        return data

    def validate(self, data, *extra, raw=None):
        path = os.path.join(self.root, 'review-under-test.json')
        with open(path, 'w') as f:
            f.write(raw if raw is not None else json.dumps(data))
        return run_cli(self.root, 'validate-review', path, '--run', self.run_id, *extra)

    def add_regression(self, rid, cmd):
        rc, out = run_cli(self.root, 'regress', 'add', rid, '--cmd', cmd, '--from', 'F-T1-001',
                          '--run', self.run_id)
        self.assertEqual(rc, 0, out)


class TestBriefCheck(LoopTestCase):
    def check(self, text):
        path = os.path.join(self.root, 'brief.md')
        with open(path, 'w') as f:
            f.write(text)
        return run_cli(self.root, 'brief-check', path)

    def test_30_lines_ok(self):
        rc, out = self.check('\n'.join(brief_lines(30)) + '\n')
        self.assertEqual(rc, 0, out)

    def test_31_lines_fail(self):
        rc, out = self.check('\n'.join(brief_lines(31)) + '\n')
        self.assertEqual(rc, 1, out)
        self.assertIn('31 lines', out)

    def test_empty_fails(self):
        rc, out = self.check('')
        self.assertEqual(rc, 1, out)

    def test_each_missing_heading_fails(self):
        for heading in ('## Goal', '## Artefacts', '## Done when', '## Report'):
            with self.subTest(heading=heading):
                text = '\n'.join(l for l in brief_lines(10) if l != heading) + '\n'
                rc, out = self.check(text)
                self.assertEqual(rc, 1, out)
                self.assertIn(heading, out)


class TestValidateReview(LoopTestCase):
    def test_valid_fix_review_passes(self):
        rc, out = self.validate(self.fixed_review())
        self.assertEqual(rc, 0, out)

    def test_bad_json_fails(self):
        rc, out = self.validate(None, raw='{"run_id": ')
        self.assertEqual(rc, 1, out)

    def test_non_object_fails(self):
        rc, out = self.validate(None, raw='[]')
        self.assertEqual(rc, 1, out)

    def test_missing_key_fails(self):
        data = self.review()
        del data['round']
        rc, out = self.validate(data)
        self.assertEqual(rc, 1, out)
        self.assertIn('round', out)

    def test_wrong_types_fail(self):
        rc, _ = self.validate(self.review(round='1'))
        self.assertEqual(rc, 1)
        rc, _ = self.validate(self.review(attempt=True))
        self.assertEqual(rc, 1)
        rc, _ = self.validate(self.review(findings={}))
        self.assertEqual(rc, 1)

    def test_bad_verdict_enum_fails(self):
        for verdict in ('GOOD', 'perfect', 'FAIL'):
            with self.subTest(verdict=verdict):
                rc, out = self.validate(self.review(verdict=verdict))
                self.assertEqual(rc, 1, out)

    def test_missing_track_criterion_fails(self):
        data = self.review(criteria=[{'id': 'C1', 'pass': True, 'severity': 'blocker', 'evidence': 'x'}])
        rc, out = self.validate(data)
        self.assertEqual(rc, 1, out)
        self.assertIn('C2', out)

    def test_missing_artefact_file_fails(self):
        data = self.review(artefacts=[{'path': 'out/missing.txt', 'exists': True, 'fresh': True}])
        rc, out = self.validate(data)
        self.assertEqual(rc, 1, out)
        self.assertIn('missing on disk', out)

    def test_perfect_all_pass_passes(self):
        rc, out = self.validate(self.review(verdict='PERFECT'))
        self.assertEqual(rc, 0, out)

    def test_perfect_with_failing_criterion_fails(self):
        data = self.review(verdict='PERFECT')
        data['criteria'][1]['pass'] = False
        rc, out = self.validate(data)
        self.assertEqual(rc, 1, out)
        self.assertIn('failing criteria', out)

    def test_perfect_with_finding_fails(self):
        data = self.review(verdict='PERFECT', findings=[
            {'id': 'F-T1-001', 'criterion': 'C1', 'severity': 'minor', 'evidence': 'e', 'fix': 'f'}])
        rc, out = self.validate(data)
        self.assertEqual(rc, 1, out)
        self.assertIn('finding', out)

    def test_perfect_non_fresh_artefact_fails(self):
        now = time.time()
        os.utime(self.artefact, (now - 500, now - 500))  # older than the brief (now - 100)
        rc, out = self.validate(self.review(verdict='PERFECT'))
        self.assertEqual(rc, 1, out)
        self.assertIn('not fresh', out)

    def test_fix_with_non_fresh_artefact_is_not_rejected_for_freshness(self):
        now = time.time()
        os.utime(self.artefact, (now - 500, now - 500))
        rc, out = self.validate(self.fixed_review(verdict='FIX'))
        self.assertEqual(rc, 0, out)

    def test_audit_perfect_all_criteria_passes(self):
        rc, out = self.validate(self.audit())
        self.assertEqual(rc, 0, out)

    def test_audit_missing_criterion_of_other_track_fails(self):
        data = self.audit(criteria=self.audit()['criteria'][:2])
        rc, out = self.validate(data)
        self.assertEqual(rc, 1, out)
        self.assertIn('C3', out)

    def test_audit_bad_verdict_fails(self):
        rc, out = self.validate(self.audit(verdict='FIX'))
        self.assertEqual(rc, 1, out)

    def test_audit_rejects_review_only_keys(self):
        rc, out = self.validate(self.audit(track='T1'))
        self.assertEqual(rc, 1, out)

    def test_audit_detected_by_shape_without_flag(self):
        # no --audit flag: audit + not_checked present and no track means an audit JSON
        rc, out = self.validate(self.audit())
        self.assertEqual(rc, 0, out)
        self.assertIn('OK audit', out)


class TestFreshness(LoopTestCase):
    """Freshness is measured against the EARLIEST brief of the track and round."""

    def setUp(self):
        super().setUp()
        tracks = {'T1': 'C1', 'T10': 'C10', 'T5': 'C5'}
        crit = [{'id': cid, 'track': t, 'text': f'{t} works', 'severity': 'major', 'verify': 'true'}
                for t, cid in tracks.items()]
        self.write_criteria(crit)
        self.now = time.time()

    def make_brief(self, label, age):
        path = os.path.join(self.run_dir, 'briefs', label + '.md')
        with open(path, 'w') as f:
            f.write('\n'.join(brief_lines(10)) + '\n')
        os.utime(path, (self.now - age, self.now - age))
        return 'briefs/' + label + '.md'

    def age_artefact(self, age):
        os.utime(self.artefact, (self.now - age, self.now - age))

    def review_for(self, track, cid, brief, verdict='PERFECT', rnd=1):
        return self.review(track=track, round=rnd, brief=brief, verdict=verdict,
                           label=f'rev·{track}#{rnd}', worker=brief[len('briefs/'):-3],
                           criteria=[{'id': cid, 'pass': True, 'severity': 'major', 'evidence': 'ok'}])

    def test_fix_attempt_leaving_artefact_unchanged_validates(self):
        self.make_brief('work·T1#1.1', 300)
        fix = self.make_brief('fix·T1#1.2', 100)
        self.age_artefact(200)  # older than the latest brief, newer than the first one
        rc, out = self.validate(self.review_for('T1', 'C1', fix))
        self.assertEqual(rc, 0, out)

    def test_artefact_older_than_first_brief_rejected(self):
        self.make_brief('work·T1#1.1', 300)
        fix = self.make_brief('fix·T1#1.2', 100)
        self.age_artefact(400)  # older than the earliest brief of round 1
        rc, out = self.validate(self.review_for('T1', 'C1', fix))
        self.assertEqual(rc, 1, out)
        self.assertIn('not fresh', out)

    def test_t1_does_not_match_t10_brief(self):
        self.make_brief('work·T10#1.1', 500)  # would make the artefact look fresh if wrongly matched
        own = self.make_brief('work·T1#1.1', 100)
        self.age_artefact(200)  # older than the only T1 round-1 brief
        rc, out = self.validate(self.review_for('T1', 'C1', own))
        self.assertEqual(rc, 1, out)
        self.assertIn('not fresh', out)

    def test_t10_uses_only_its_own_brief(self):
        self.make_brief('work·T1#1.1', 500)  # older brief of T1 must not be used for T10
        own = self.make_brief('work·T10#1.1', 100)
        self.age_artefact(200)  # older than the T10 brief
        rc, out = self.validate(self.review_for('T10', 'C10', own))
        self.assertEqual(rc, 1, out)
        self.assertIn('not fresh', out)

    def test_sub_track_brief_counts_for_parent_track(self):
        self.make_brief('work·T5a#1.1', 300)
        fix = self.make_brief('fix·T5#1.2', 100)
        self.age_artefact(200)
        rc, out = self.validate(self.review_for('T5', 'C5', fix))
        self.assertEqual(rc, 0, out)

    def test_other_round_briefs_are_ignored(self):
        self.make_brief('work·T1#2.1', 500)  # round 2, must not affect round 1
        own = self.make_brief('work·T1#1.1', 100)
        self.age_artefact(200)
        rc, out = self.validate(self.review_for('T1', 'C1', own, rnd=1))
        self.assertEqual(rc, 1, out)
        self.assertIn('not fresh', out)


class TestVeto(LoopTestCase):
    def test_perfect_with_passing_verify_and_regression_passes(self):
        self.add_regression('F-T1-001', 'test -f out/result.txt')
        rc, out = self.validate(self.review(verdict='PERFECT'))
        self.assertEqual(rc, 0, out)
        self.assertNotIn('VETO', out)

    def test_failing_regression_gives_veto_with_all_pass_perfect(self):
        self.add_regression('F-T1-001', 'false')
        rc, out = self.validate(self.review(verdict='PERFECT'))
        self.assertEqual(rc, 1, out)
        self.assertIn('VETO', out)
        self.assertIn('regression/F-T1-001.sh', out)

    def test_failing_criterion_verify_gives_veto(self):
        self.write_criteria([
            {'id': 'C1', 'track': 'T1', 'text': 'x', 'severity': 'blocker', 'verify': 'test -f out/result.txt'},
            {'id': 'C2', 'track': 'T1', 'text': 'x', 'severity': 'major', 'verify': 'false'},
            {'id': 'C3', 'track': 'T2', 'text': 'x', 'severity': 'minor', 'verify': 'true'},
        ])
        rc, out = self.validate(self.review(verdict='PERFECT'))
        self.assertEqual(rc, 1, out)
        self.assertIn('VETO', out)

    def test_track_scope_ignores_other_track_criterion(self):
        self.write_criteria([
            {'id': 'C1', 'track': 'T1', 'text': 'x', 'severity': 'blocker', 'verify': 'test -f out/result.txt'},
            {'id': 'C2', 'track': 'T1', 'text': 'x', 'severity': 'major', 'verify': 'grep -q ok out/result.txt'},
            {'id': 'C3', 'track': 'T2', 'text': 'x', 'severity': 'minor', 'verify': 'false'},
        ])
        rc, out = self.validate(self.review(verdict='PERFECT'))
        self.assertEqual(rc, 0, out)

    def test_fix_verdict_is_not_vetoed(self):
        self.add_regression('F-T1-001', 'false')
        rc, out = self.validate(self.fixed_review(verdict='FIX'))
        self.assertEqual(rc, 0, out)

    def test_audit_veto_checks_all_tracks(self):
        self.write_criteria([
            {'id': 'C1', 'track': 'T1', 'text': 'x', 'severity': 'blocker', 'verify': 'true'},
            {'id': 'C2', 'track': 'T1', 'text': 'x', 'severity': 'major', 'verify': 'true'},
            {'id': 'C3', 'track': 'T2', 'text': 'x', 'severity': 'minor', 'verify': 'false'},
        ])
        rc, out = self.validate(self.audit())
        self.assertEqual(rc, 1, out)
        self.assertIn('VETO', out)


class TestLedger(LoopTestCase):
    def test_parallel_appends_are_valid_lines(self):
        procs = [subprocess.Popen([sys.executable, SCRIPT, 'ledger', 'note', f'text=p{i}',
                                   '--run', self.run_id], cwd=self.root,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                 for i in range(20)]
        for p in procs:
            _, err = p.communicate(timeout=300)
            self.assertEqual(p.returncode, 0, err.decode())
        with open(os.path.join(self.run_dir, 'ledger.jsonl')) as f:
            records = [json.loads(line) for line in f if line.strip()]
        notes = [r for r in records if r['event'] == 'note']
        self.assertEqual(len(notes), 20)
        self.assertEqual(sorted(r['text'] for r in notes), sorted(f'p{i}' for i in range(20)))
        for r in records:
            self.assertEqual(r['run_id'], self.run_id)
            self.assertIn('ts', r)

    def test_overrule_without_reason_rejected(self):
        with open(os.path.join(self.run_dir, 'ledger.jsonl')) as f:
            before = f.read()
        rc, out = run_cli(self.root, 'ledger', 'overrule', 'target=F-T1-001', '--run', self.run_id)
        self.assertEqual(rc, 2, out)
        rc, out = run_cli(self.root, 'ledger', 'overrule', 'target=F-T1-001', 'reason=',
                          '--run', self.run_id)
        self.assertEqual(rc, 2, out)
        with open(os.path.join(self.run_dir, 'ledger.jsonl')) as f:
            after = f.read()
        self.assertEqual(before, after)

    def test_overrule_with_reason_accepted(self):
        rc, out = run_cli(self.root, 'ledger', 'overrule', 'target=F-T1-001',
                          'reason=finding is out of scope', '--run', self.run_id)
        self.assertEqual(rc, 0, out)
        with open(os.path.join(self.run_dir, 'ledger.jsonl')) as f:
            last = json.loads(f.readlines()[-1])
        self.assertEqual(last['event'], 'overrule')
        self.assertEqual(last['reason'], 'finding is out of scope')


class TestVerifyAndRegress(LoopTestCase):
    def test_verify_reports_failure_with_exit_1(self):
        self.write_criteria([
            {'id': 'C1', 'track': 'T1', 'text': 'x', 'severity': 'blocker', 'verify': 'false'},
            {'id': 'C2', 'track': 'T1', 'text': 'x', 'severity': 'major', 'verify': 'true'},
        ])
        rc, out = run_cli(self.root, 'verify', '--track', 'T1', '--run', self.run_id)
        self.assertEqual(rc, 1, out)
        self.assertIn('FAIL C1', out)
        self.assertIn('PASS C2', out)

    def test_verify_passing_exit_0(self):
        rc, out = run_cli(self.root, 'verify', '--run', self.run_id)
        self.assertEqual(rc, 0, out)
        self.assertIn('PASS C1', out)

    def test_regress_add_writes_executable_script(self):
        self.add_regression('F-T1-001', 'test -f out/result.txt')
        path = os.path.join(self.run_dir, 'regression', 'F-T1-001.sh')
        with open(path) as f:
            body = f.read()
        self.assertIn('set -e', body)
        self.assertTrue(os.stat(path).st_mode & stat.S_IXUSR)


class TestCLI(unittest.TestCase):
    def test_help_lists_all_12_subcommands(self):
        rc, out = run_cli(REPO, '--help')
        self.assertEqual(rc, 0, out)
        for name in ('init', 'ledger', 'brief-check', 'verify', 'validate-review', 'regress',
                     'budget', 'stall', 'status', 'tree', 'tokens', 'close'):
            self.assertIn(name, out)
        choices = out.split('{', 1)[1].split('}', 1)[0].split(',')
        self.assertEqual(len(choices), 12, out)

    def test_stubs_exit_2(self):
        with tempfile.TemporaryDirectory() as d:
            rc, out = run_cli(d, 'status', '--run', 'x')
            self.assertEqual(rc, 2, out)

    def test_init_creates_run_and_active(self):
        with tempfile.TemporaryDirectory() as d:
            rc, out = run_cli(d, 'init', 'r9', '--goal', 'g')
            self.assertEqual(rc, 0, out)
            run_dir = os.path.join(d, '.loop', 'r9')
            for sub in ('briefs', 'reports', 'regression'):
                self.assertTrue(os.path.isdir(os.path.join(run_dir, sub)))
            self.assertTrue(os.path.isfile(os.path.join(run_dir, 'criteria.json')))
            with open(os.path.join(d, '.loop', 'ACTIVE')) as f:
                self.assertEqual(f.read().strip(), 'r9')

    def test_init_refuses_second_active_run(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(run_cli(d, 'init', 'r1')[0], 0)
            rc, out = run_cli(d, 'init', 'r2')
            self.assertEqual(rc, 2, out)


class LedgerAndReviewHelpers(LoopTestCase):
    """Shared helpers for budget, stall and status tests (ledger events and review files)."""

    def add_event(self, event, **fields):
        rec = {'ts': '2026-01-01T00:00:00Z', 'run_id': self.run_id, 'event': event}
        rec.update(fields)
        with open(os.path.join(self.run_dir, 'ledger.jsonl'), 'a', encoding='utf-8') as f:
            f.write(json.dumps(rec) + '\n')

    def add_events(self, event, count, **fields):
        """count events; an agent_id gets a numeric suffix so each event is a distinct agent."""
        for i in range(count):
            f = dict(fields)
            if 'agent_id' in f:
                f['agent_id'] = f'{f["agent_id"]}{i}'
            self.add_event(event, **f)

    def backdate_init(self, seconds_ago):
        path = os.path.join(self.run_dir, 'ledger.jsonl')
        with open(path, encoding='utf-8') as f:
            lines = f.readlines()
        rec = json.loads(lines[0])
        self.assertEqual(rec['event'], 'init')
        rec['ts'] = datetime.fromtimestamp(time.time() - seconds_ago, timezone.utc).strftime(
            '%Y-%m-%dT%H:%M:%SZ')
        lines[0] = json.dumps(rec) + '\n'
        with open(path, 'w', encoding='utf-8') as f:
            f.writelines(lines)

    def set_budgets(self, **over):
        path = os.path.join(self.run_dir, 'criteria.json')
        with open(path, encoding='utf-8') as f:
            doc = json.load(f)
        doc.setdefault('budgets', {}).update(over)
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(doc, f)

    def write_review(self, track, rnd, attempt, passing, total=3, verdict='FIX'):
        criteria = [{'id': f'C{i + 1}', 'pass': i < passing, 'severity': 'minor', 'evidence': 'x'}
                    for i in range(total)]
        data = self.review(track=track, round=rnd, attempt=attempt, criteria=criteria,
                           label=f'rev·{track}#{rnd}', worker=f'fix·{track}#{rnd}.{attempt}',
                           verdict=verdict, artefacts=[], findings=[])
        with open(os.path.join(self.run_dir, f'review-{track}-{rnd}-{attempt}.json'), 'w') as f:
            json.dump(data, f)

    def write_audit(self, n, verdict):
        with open(os.path.join(self.run_dir, f'audit-{n}.json'), 'w') as f:
            json.dump(self.audit(audit=n, verdict=verdict), f)


class TestBriefStallBudget(LedgerAndReviewHelpers):
    def check_brief(self, text):
        path = os.path.join(self.root, 'brief.md')
        with open(path, 'w') as f:
            f.write(text)
        return run_cli(self.root, 'brief-check', path)

    def test_brief_30_lines_ok(self):
        rc, out = self.check_brief('\n'.join(brief_lines(30)) + '\n')
        self.assertEqual(rc, 0, out)

    def test_brief_31_lines_fail(self):
        rc, out = self.check_brief('\n'.join(brief_lines(31)) + '\n')
        self.assertEqual(rc, 1, out)
        self.assertIn('31 lines', out)

    def test_brief_missing_heading_fails(self):
        for heading in ('## Goal', '## Artefacts', '## Done when', '## Report'):
            with self.subTest(heading=heading):
                text = '\n'.join(l for l in brief_lines(10) if l != heading) + '\n'
                rc, out = self.check_brief(text)
                self.assertEqual(rc, 1, out)
                self.assertIn(heading, out)

    # stall: stall_rounds defaults to 2 (criteria.json budgets are empty in the fixture)
    def test_stall_increasing_passes_ok(self):
        for attempt, passing in enumerate((1, 2, 3), start=1):
            self.write_review('T1', 1, attempt, passing)
        rc, out = run_cli(self.root, 'stall', '--track', 'T1', '--run', self.run_id)
        self.assertEqual(rc, 0, out)
        self.assertIn('OK', out)

    def test_stall_one_flat_attempt_ok(self):
        self.write_review('T1', 1, 1, 2)
        self.write_review('T1', 1, 2, 2)
        rc, out = run_cli(self.root, 'stall', '--track', 'T1', '--run', self.run_id)
        self.assertEqual(rc, 0, out)

    def test_stall_two_flat_attempts_rethink(self):
        for attempt in (1, 2, 3):
            self.write_review('T1', 1, attempt, 2)
        rc, out = run_cli(self.root, 'stall', '--track', 'T1', '--run', self.run_id)
        self.assertEqual(rc, 1, out)
        self.assertIn('RETHINK', out)

    def test_stall_one_more_flat_attempt_stop(self):
        for attempt in (1, 2, 3, 4):
            self.write_review('T1', 1, attempt, 2)
        rc, out = run_cli(self.root, 'stall', '--track', 'T1', '--run', self.run_id)
        self.assertEqual(rc, 2, out)
        self.assertIn('STOP', out)

    def test_stall_progress_resets_streak(self):
        for attempt, passing in enumerate((1, 1, 2, 2), start=1):
            self.write_review('T1', 1, attempt, passing)
        rc, out = run_cli(self.root, 'stall', '--track', 'T1', '--run', self.run_id)
        self.assertEqual(rc, 0, out)

    def test_stall_orders_by_round_then_attempt_numerically(self):
        # numeric order is attempts 2 (2 passing), 9 (2), 10 (1): two flat attempts -> RETHINK.
        # Lexical filename order would be 10, 2, 9 and give OK, so this test pins the numeric sort.
        self.write_review('T1', 1, 10, 1)
        self.write_review('T1', 1, 2, 2)
        self.write_review('T1', 1, 9, 2)
        rc, out = run_cli(self.root, 'stall', '--track', 'T1', '--run', self.run_id)
        self.assertEqual(rc, 1, out)
        self.assertIn('RETHINK', out)

    def test_stall_limit_comes_from_criteria_budgets(self):
        self.set_budgets(stall_rounds=1)
        self.write_review('T1', 1, 1, 2)
        self.write_review('T1', 1, 2, 2)
        rc, out = run_cli(self.root, 'stall', '--track', 'T1', '--run', self.run_id)
        self.assertEqual(rc, 1, out)

    def test_stall_ignores_other_tracks(self):
        self.write_review('T2', 1, 1, 3)
        self.write_review('T2', 1, 2, 0)
        self.write_review('T2', 1, 3, 0)
        self.write_review('T2', 1, 4, 0)
        rc, out = run_cli(self.root, 'stall', '--track', 'T1', '--run', self.run_id)
        self.assertEqual(rc, 0, out)

    def test_budget_calls_under_limit_ok(self):
        self.add_events('agent_stop', 59, agent_id='a', label='x', model='claude-haiku-5-5')
        rc, out = run_cli(self.root, 'budget', '--run', self.run_id)
        self.assertEqual(rc, 0, out)
        self.assertIn('agent calls: 59/60', out)

    def test_budget_calls_at_limit_exit_2(self):
        self.add_events('agent_stop', 60, agent_id='a', label='x', model='claude-haiku-5-5')
        rc, out = run_cli(self.root, 'budget', '--run', self.run_id)
        self.assertEqual(rc, 2, out)
        self.assertIn('agent calls: 60/60', out)

    def test_budget_calls_over_limit_exit_2(self):
        self.add_events('agent_stop', 61, agent_id='a', label='x', model='claude-haiku-5-5')
        rc, out = run_cli(self.root, 'budget', '--run', self.run_id)
        self.assertEqual(rc, 2, out)

    def test_budget_calls_fall_back_to_spawn(self):
        self.add_events('spawn', 60, label='x', type='tiered-loop:loop-worker')
        rc, out = run_cli(self.root, 'budget', '--run', self.run_id)
        self.assertEqual(rc, 2, out)

    def test_budget_rounds_under_limit_ok(self):
        self.add_events('audit', 2, track='T1')
        rc, out = run_cli(self.root, 'budget', '--run', self.run_id)
        self.assertEqual(rc, 0, out)

    def test_budget_rounds_at_limit_exit_2(self):
        self.add_events('audit', 3, track='T1')
        rc, out = run_cli(self.root, 'budget', '--run', self.run_id)
        self.assertEqual(rc, 2, out)
        self.assertIn('rounds: 3/3', out)

    def test_budget_rounds_over_limit_exit_2(self):
        self.add_events('audit', 4, track='T1')
        rc, out = run_cli(self.root, 'budget', '--run', self.run_id)
        self.assertEqual(rc, 2, out)

    def test_budget_seconds_under_limit_ok(self):
        self.set_budgets(max_seconds=10000)
        self.backdate_init(100)
        rc, out = run_cli(self.root, 'budget', '--run', self.run_id)
        self.assertEqual(rc, 0, out)

    def test_budget_seconds_at_limit_exit_2(self):
        self.set_budgets(max_seconds=100)
        self.backdate_init(100)
        rc, out = run_cli(self.root, 'budget', '--run', self.run_id)
        self.assertEqual(rc, 2, out)
        self.assertIn('seconds:', out)

    def test_budget_seconds_over_limit_exit_2(self):
        self.set_budgets(max_seconds=100)
        self.backdate_init(500)
        rc, out = run_cli(self.root, 'budget', '--run', self.run_id)
        self.assertEqual(rc, 2, out)


class TestTokensTree(LedgerAndReviewHelpers):
    def token_row(self, out, name):
        for line in out.splitlines():
            parts = line.split()
            if parts and parts[0] == name:
                return [int(x) for x in parts[1:]]
        self.fail(f'no row {name!r} in:\n{out}')

    def stop(self, label, model, tokens, parent=None):
        fields = {'agent_id': label, 'label': label, 'type': 'tiered-loop:loop-worker',
                  'model': model, 'tokens': tokens}
        if parent:
            fields['parent'] = parent
        self.add_event('agent_stop', **fields)

    def test_tokens_mixed_models_per_family(self):
        t = {'input': 10, 'output': 5, 'cache_read': 100, 'cache_write': 20}
        self.stop('w1', 'claude-haiku-5-5', t)
        self.stop('w2', 'claude-haiku-4-5', t)
        self.stop('r1', 'claude-sonnet-5-0', {'input': 7, 'output': 3, 'cache_read': 0, 'cache_write': 1})
        self.stop('a1', 'claude-opus-5-0', {'input': 1, 'output': 2, 'cache_read': 3, 'cache_write': 4})
        self.stop('x1', 'mystery-model-9', {'input': 1, 'output': 1, 'cache_read': 1, 'cache_write': 1})
        rc, out = run_cli(self.root, 'tokens', '--run', self.run_id)
        self.assertEqual(rc, 0, out)
        # columns: calls, input, output, cache_read, cache_write, total
        self.assertEqual(self.token_row(out, 'haiku'), [2, 20, 10, 200, 40, 270])
        self.assertEqual(self.token_row(out, 'sonnet'), [1, 7, 3, 0, 1, 11])
        self.assertEqual(self.token_row(out, 'opus'), [1, 1, 2, 3, 4, 10])
        self.assertEqual(self.token_row(out, 'other'), [1, 1, 1, 1, 1, 4])
        self.assertEqual(self.token_row(out, 'total'), [5, 29, 16, 204, 46, 295])

    def test_repeated_stops_of_one_agent_count_once(self):
        # Wait rule: an agent stops while its child runs, then stops again when done. Each
        # stop carries the cumulative tokens of its transcript, so only the last one counts.
        self.stop('rev', 'claude-sonnet-5-5', {'input': 5, 'output': 1, 'cache_read': 10, 'cache_write': 2})
        self.stop('w1', 'claude-haiku-5-5', {'input': 1, 'output': 1, 'cache_read': 1, 'cache_write': 1})
        self.stop('rev', 'claude-sonnet-5-5', {'input': 9, 'output': 3, 'cache_read': 30, 'cache_write': 4})
        rc, out = run_cli(self.root, 'tokens', '--run', self.run_id)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.token_row(out, 'sonnet'), [1, 9, 3, 30, 4, 46])
        self.assertEqual(self.token_row(out, 'total')[0], 2)
        rc, out = run_cli(self.root, 'budget', '--run', self.run_id)
        self.assertIn('agent calls: 2/60', out)

    def test_tokens_orchestrator_row_from_transcript_deduped(self):
        transcript = os.path.join(self.root, 'session.jsonl')
        usage_a = {'input_tokens': 4, 'output_tokens': 6, 'cache_read_input_tokens': 8,
                   'cache_creation_input_tokens': 2}
        usage_b = {'input_tokens': 1, 'output_tokens': 1, 'cache_read_input_tokens': 0,
                   'cache_creation_input_tokens': 0}
        lines = [
            {'type': 'assistant', 'message': {'id': 'm1', 'model': 'claude-opus-5-0', 'usage': usage_a}},
            {'type': 'assistant', 'message': {'id': 'm1', 'model': 'claude-opus-5-0', 'usage': usage_a}},
            {'type': 'assistant', 'message': {'id': 'm2', 'model': 'claude-opus-5-0', 'usage': usage_b}},
        ]
        with open(transcript, 'w', encoding='utf-8') as f:
            for rec in lines:
                f.write(json.dumps(rec) + '\n')
        rc, out = run_cli(self.root, 'tokens', '--run', self.run_id, '--session-transcript', transcript)
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.token_row(out, 'orchestrator'), [2, 5, 7, 8, 2, 22])

    def test_tokens_missing_transcript_exit_2(self):
        rc, out = run_cli(self.root, 'tokens', '--run', self.run_id, '--session-transcript',
                          os.path.join(self.root, 'nope.jsonl'))
        self.assertEqual(rc, 2, out)

    def test_tree_parent_child(self):
        self.add_event('spawn', label='rev·T1#1', type='tiered-loop:loop-reviewer',
                       model='claude-sonnet-5-0')
        self.add_event('spawn', label='work·T1#1.1', type='tiered-loop:loop-worker',
                       model='claude-haiku-5-5', parent='rev·T1#1')
        self.stop('work·T1#1.1', 'claude-haiku-5-5', {}, parent='rev·T1#1')
        self.add_event('agent_stop', agent_id='r', label='rev·T1#1', type='tiered-loop:loop-reviewer',
                       model='claude-sonnet-5-0', parent_tool_use='toolu_01')
        self.add_event('agent_stop', agent_id='a', label='audit#1', type='tiered-loop:loop-auditor',
                       model='claude-sonnet-5-0')
        rc, out = run_cli(self.root, 'tree', '--run', self.run_id)
        self.assertEqual(rc, 0, out)
        expected = '\n'.join([
            'r1 (orchestrator)',
            '├── rev·T1#1 (tiered-loop:loop-reviewer, claude-sonnet-5-0)',
            '│   └── work·T1#1.1 (tiered-loop:loop-worker, claude-haiku-5-5)',
            '└── audit#1 (tiered-loop:loop-auditor, claude-sonnet-5-0)',
        ])
        self.assertEqual(out.strip(), expected)

    def test_tree_without_agents(self):
        rc, out = run_cli(self.root, 'tree', '--run', self.run_id)
        self.assertEqual(rc, 0, out)
        self.assertIn('no agents recorded', out)


class TestStatusClose(LedgerAndReviewHelpers):
    def test_status_writes_status_json(self):
        self.write_review('T1', 1, 1, 1)
        self.write_review('T1', 1, 2, 2)
        self.write_audit(1, 'FAIL')
        self.add_event('direct', path='x.md', tool='Edit', lines=3)
        rc, out = run_cli(self.root, 'status', '--run', self.run_id)
        self.assertEqual(rc, 0, out)
        self.assertIn('x.md', out)
        with open(os.path.join(self.run_dir, 'status.json'), encoding='utf-8') as f:
            st = json.load(f)
        self.assertEqual(st['run_id'], self.run_id)
        self.assertTrue(st['active'])
        self.assertEqual(st['tracks']['T1'], {'round': 1, 'attempt': 2, 'verdict': 'FIX'})
        self.assertEqual(st['audits'], [{'audit': 1, 'verdict': 'FAIL'}])
        self.assertEqual(set(st['budget']), {'agent_calls', 'rounds', 'seconds', 'iterations'})

    def test_close_removes_active_and_marks_inactive(self):
        rc, out = run_cli(self.root, 'close', '--run', self.run_id)
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(os.path.join(self.root, '.loop', 'ACTIVE')))
        with open(os.path.join(self.run_dir, 'status.json'), encoding='utf-8') as f:
            self.assertFalse(json.load(f)['active'])
        with open(os.path.join(self.run_dir, 'ledger.jsonl'), encoding='utf-8') as f:
            self.assertEqual(json.loads(f.readlines()[-1])['event'], 'close')

    def test_close_keep_active_keeps_marker(self):
        rc, out = run_cli(self.root, 'close', '--keep-active', '--run', self.run_id)
        self.assertEqual(rc, 0, out)
        self.assertTrue(os.path.isfile(os.path.join(self.root, '.loop', 'ACTIVE')))


class TestRunFlag(LoopTestCase):
    """--run is accepted before and after the subcommand; the later value wins."""

    def test_run_before_subcommand(self):
        rc, out = run_cli(self.root, '--run', self.run_id, 'status')
        self.assertEqual(rc, 0, out)

    def test_run_after_subcommand(self):
        rc, out = run_cli(self.root, 'status', '--run', self.run_id)
        self.assertEqual(rc, 0, out)

    def test_run_before_validate_review(self):
        path = os.path.join(self.root, 'review-run-flag.json')
        with open(path, 'w') as f:
            f.write(json.dumps(self.fixed_review()))
        rc, out = run_cli(self.root, '--run', self.run_id, 'validate-review', path)
        self.assertEqual(rc, 0, out)

    def test_subcommand_value_wins_over_top_level(self):
        rc, out = run_cli(self.root, '--run', 'nosuchrun', 'status', '--run', self.run_id)
        self.assertEqual(rc, 0, out)
        rc, out = run_cli(self.root, '--run', self.run_id, 'status', '--run', 'nosuchrun')
        self.assertNotEqual(rc, 0, out)


class TestDistinctAuditRounds(LedgerAndReviewHelpers):
    """F-A-001: budget rounds count distinct audit numbers, not validate-review calls."""

    def budget(self):
        return run_cli(self.root, 'budget', '--run', self.run_id)

    def test_same_audit_validated_three_times_counts_once(self):
        for _ in range(3):
            rc, out = self.validate(self.audit())
            self.assertEqual(rc, 0, out)
        rc, out = self.budget()
        self.assertEqual(rc, 0, out)
        self.assertIn('rounds: 1/3', out)

    def test_each_distinct_audit_number_counts(self):
        for n in (1, 2):
            rc, out = self.validate(self.audit(audit=n))
            self.assertEqual(rc, 0, out)
        rc, out = self.budget()
        self.assertEqual(rc, 0, out)
        self.assertIn('rounds: 2/3', out)

    def test_three_distinct_audits_reach_the_limit(self):
        for n in (1, 2, 3):
            self.validate(self.audit(audit=n))
        rc, out = self.budget()
        self.assertEqual(rc, 2, out)
        self.assertIn('rounds: 3/3', out)

    def test_repeats_after_distinct_audits_do_not_exhaust(self):
        self.validate(self.audit(audit=1))
        for _ in range(5):
            self.validate(self.audit(audit=1))
        rc, out = self.budget()
        self.assertEqual(rc, 0, out)
        self.assertIn('rounds: 1/3', out)

    def test_legacy_audit_events_without_number_key_by_file(self):
        self.add_event('audit', file='audit-1.json', verdict='FAIL', result='ok')
        self.add_event('audit', file='audit-1.json', verdict='FAIL', result='ok')
        rc, out = self.budget()
        self.assertEqual(rc, 0, out)
        self.assertIn('rounds: 1/3', out)


class TestAuditZeroNotCounted(LedgerAndReviewHelpers):
    """F-A-010: an audit number below 1 is invalid and never counts as a round."""

    def budget(self):
        return run_cli(self.root, 'budget', '--run', self.run_id)

    def test_audit_zero_file_validated_counts_zero_rounds(self):
        self.validate(self.audit(audit=0), '--audit')
        rc, out = self.budget()
        self.assertEqual(rc, 0, out)
        self.assertIn('rounds: 0/3', out)

    def test_audit_zero_plus_audit_one_counts_one_round(self):
        self.validate(self.audit(audit=0), '--audit')
        self.validate(self.audit(audit=1), '--audit')
        rc, out = self.budget()
        self.assertEqual(rc, 0, out)
        self.assertIn('rounds: 1/3', out)


class TestStrictReviewSchema(LoopTestCase):
    """F-A-002: validate-review is as strict as review.schema.json."""

    def assertRejected(self, data, needle=None):
        rc, out = self.validate(data)
        self.assertEqual(rc, 1, out)
        if needle:
            self.assertIn(needle, out)

    def test_valid_fixed_review_accepted(self):
        rc, out = self.validate(self.fixed_review())
        self.assertEqual(rc, 0, out)

    def test_extra_top_level_key_rejected(self):
        self.assertRejected(self.fixed_review(extra_key=1), 'unexpected key: extra_key')

    def test_extra_audit_top_level_key_rejected(self):
        rc, out = self.validate(self.audit(track='T1'), '--audit')
        self.assertEqual(rc, 1, out)
        self.assertIn('unexpected key: track', out)

    def test_extra_criterion_key_rejected(self):
        data = self.fixed_review()
        data['criteria'][0]['note'] = 'x'
        self.assertRejected(data, 'unexpected key(s) note')

    def test_extra_finding_key_rejected(self):
        data = self.fixed_review()
        data['findings'][0]['extra'] = 1
        self.assertRejected(data, 'unexpected key(s) extra')

    def test_extra_artefact_key_rejected(self):
        data = self.fixed_review()
        data['artefacts'][0]['size'] = 3
        self.assertRejected(data, 'unexpected key(s) size')

    def test_empty_criterion_evidence_rejected(self):
        data = self.fixed_review()
        data['criteria'][0]['evidence'] = ''
        self.assertRejected(data, 'empty evidence')

    def test_whitespace_finding_evidence_rejected(self):
        data = self.fixed_review(findings=[self.finding(evidence='   ')])
        self.assertRejected(data, 'empty evidence')

    def test_round_and_attempt_must_be_at_least_one(self):
        self.assertRejected(self.fixed_review(round=0), 'round must be >= 1')
        self.assertRejected(self.fixed_review(attempt=0), 'attempt must be >= 1')

    def test_bool_round_and_audit_rejected(self):
        self.assertRejected(self.fixed_review(round=True))
        self.assertRejected(self.audit(audit=True))

    def test_audit_number_must_be_at_least_one(self):
        self.assertRejected(self.audit(audit=0), 'audit must be >= 1')

    def test_finding_id_pattern_enforced(self):
        for bad in ('bad', 'F-T1-1', 'F-T1-0001', 'F-T1-00a'):
            with self.subTest(id=bad):
                self.assertRejected(self.fixed_review(findings=[self.finding(id=bad)]),
                                    'does not match F-<id>-<3 digits>')
        rc, out = self.validate(self.fixed_review(findings=[self.finding(id='F-T1-001')]))
        self.assertEqual(rc, 0, out)

    def test_finding_criterion_must_be_known(self):
        self.assertRejected(self.fixed_review(findings=[self.finding(criterion='C9')]),
                            'not a known criterion id')

    def test_not_checked_entries_must_be_non_empty(self):
        self.assertRejected(self.audit(verdict='PERFECT', not_checked=['']), 'not_checked')
        self.assertRejected(self.audit(verdict='PERFECT', not_checked=['   ']), 'not_checked')
        rc, out = self.validate(self.audit(not_checked=['live hooks not run']))
        self.assertEqual(rc, 0, out)

    def test_regressions_added_path_rules(self):
        self.add_regression('F-T1-001', 'true')
        rc, out = self.validate(self.fixed_review(regressions_added=['regression/F-T1-001.sh']))
        self.assertEqual(rc, 0, out)
        for bad in ('../../art.txt', '/etc/x.sh', 'regression/../../x.sh', 'other/F-T1-001.sh'):
            with self.subTest(path=bad):
                self.assertRejected(self.fixed_review(regressions_added=[bad]), 'regression path')

    def test_regression_file_must_exist_under_run(self):
        self.assertRejected(self.fixed_review(regressions_added=['regression/missing.sh']),
                            'regression file missing')

    def test_fix_without_finding_or_failing_criterion_rejected(self):
        self.assertRejected(self.review(verdict='FIX'), 'needs at least one finding')

    def test_fix_with_only_failing_criterion_accepted(self):
        data = self.review(verdict='FIX')
        data['criteria'][1]['pass'] = False
        rc, out = self.validate(data)
        self.assertEqual(rc, 0, out)

    def test_audit_fail_without_finding_or_failing_criterion_rejected(self):
        self.assertRejected(self.audit(verdict='FAIL'), 'needs at least one finding')

    def test_audit_fail_with_failing_criterion_accepted(self):
        data = self.audit(verdict='FAIL')
        data['criteria'][2]['pass'] = False
        rc, out = self.validate(data)
        self.assertEqual(rc, 0, out)

    def test_empty_criteria_rejected(self):
        self.assertRejected(self.review(criteria=[]), 'criteria must not be empty')

    def test_artefact_path_must_stay_in_project(self):
        for bad in ('../outside.txt', '/etc/hosts'):
            with self.subTest(path=bad):
                data = self.fixed_review(artefacts=[{'path': bad, 'exists': True, 'fresh': True}])
                self.assertRejected(data, 'relative and inside the project')


class TestMaxIterBudget(LedgerAndReviewHelpers):
    """F-A-003: budget reports worker attempts per (track, round) against max_iterations."""

    def budget(self):
        return run_cli(self.root, 'budget', '--run', self.run_id)

    def test_attempts_at_max_iterations_ok(self):
        for attempt in (1, 2, 3):
            self.write_review('T1', 1, attempt, 1)
        rc, out = self.budget()
        self.assertEqual(rc, 0, out)
        self.assertIn('iterations: 3/3', out)

    def test_attempt_over_max_iterations_exit_2(self):
        for attempt in (1, 2, 3, 4):
            self.write_review('T1', 1, attempt, 1)
        rc, out = self.budget()
        self.assertEqual(rc, 2, out)
        self.assertIn('iterations: 4/3', out)
        self.assertIn('EXHAUSTED', out)

    def test_attempts_counted_per_track_and_round(self):
        for attempt in (1, 2, 3):
            self.write_review('T1', 1, attempt, 1)
            self.write_review('T1', 2, attempt, 1)
        self.write_review('T2', 1, 1, 1)
        rc, out = self.budget()
        self.assertEqual(rc, 0, out)
        self.assertIn('iterations: 3/3', out)

    def test_max_iterations_comes_from_criteria_budgets(self):
        self.set_budgets(max_iterations=5)
        for attempt in (1, 2, 3, 4):
            self.write_review('T1', 1, attempt, 1)
        rc, out = self.budget()
        self.assertEqual(rc, 0, out)
        self.assertIn('iterations: 4/5', out)


class TestCriteriaJsonValidation(LoopTestCase):
    """F-A-006b: init and verify validate criteria.json structurally (fail-closed)."""

    def criteria_path(self):
        return os.path.join(self.run_dir, 'criteria.json')

    def load_doc(self):
        with open(self.criteria_path(), encoding='utf-8') as f:
            return json.load(f)

    def save_doc(self, doc):
        with open(self.criteria_path(), 'w', encoding='utf-8') as f:
            json.dump(doc, f)

    def assertInvalid(self, doc, needle):
        self.save_doc(doc)
        rc, out = run_cli(self.root, 'verify', '--run', self.run_id)
        self.assertEqual(rc, 1, out)
        self.assertIn(needle, out)

    def test_valid_criteria_fixture_passes(self):
        rc, out = run_cli(self.root, 'verify', '--run', self.run_id)
        self.assertEqual(rc, 0, out)

    def test_missing_top_level_key_fails(self):
        doc = self.load_doc()
        del doc['budgets']
        self.assertInvalid(doc, 'missing key: budgets')

    def test_unexpected_top_level_key_fails(self):
        doc = self.load_doc()
        doc['extra'] = 1
        self.assertInvalid(doc, 'unexpected key: extra')

    def test_bad_severity_fails(self):
        doc = self.load_doc()
        doc['criteria'][0]['severity'] = 'critical'
        self.assertInvalid(doc, 'bad severity')

    def test_duplicate_criterion_id_fails(self):
        doc = self.load_doc()
        doc['criteria'][1]['id'] = 'C1'
        self.assertInvalid(doc, 'duplicate criterion id C1')

    def test_criterion_with_unknown_track_fails(self):
        doc = self.load_doc()
        doc['criteria'][0]['track'] = 'T9'
        self.assertInvalid(doc, "track 'T9' is not a known track")

    def test_track_with_unknown_criterion_fails(self):
        doc = self.load_doc()
        doc['tracks'][0]['criteria'].append('C42')
        self.assertInvalid(doc, "criterion 'C42' is not a known criterion")

    def test_unknown_depends_on_fails(self):
        doc = self.load_doc()
        doc['tracks'][0]['depends_on'] = ['T7']
        self.assertInvalid(doc, "depends_on 'T7' is not a known track")

    def test_verify_must_be_string_or_null(self):
        doc = self.load_doc()
        doc['criteria'][0]['verify'] = 5
        self.assertInvalid(doc, 'verify must be a string or null')

    def test_verify_null_is_accepted(self):
        doc = self.load_doc()
        doc['criteria'][0]['verify'] = None
        self.save_doc(doc)
        rc, out = run_cli(self.root, 'verify', '--run', self.run_id)
        self.assertEqual(rc, 0, out)

    def test_unknown_tier_value_fails(self):
        doc = self.load_doc()
        doc['tiers']['worker'] = 'gpt'
        self.assertInvalid(doc, 'tiers.worker')

    def test_runner_tier_is_optional_but_checked(self):
        doc = self.load_doc()
        for tiers in ({k: v for k, v in doc['tiers'].items() if k != 'runner'},
                      dict(doc['tiers'], runner='sonnet')):
            doc['tiers'] = tiers
            self.save_doc(doc)
            rc, out = run_cli(self.root, 'verify', '--run', self.run_id)
            self.assertEqual(rc, 0, out)
        doc['tiers']['runner'] = 'gpt'
        self.assertInvalid(doc, 'tiers.runner')

    def test_budget_must_be_positive_integer(self):
        doc = self.load_doc()
        doc['budgets']['max_rounds'] = 0
        self.assertInvalid(doc, 'budgets.max_rounds must be an integer >= 1')

    def test_unparseable_criteria_fails_verify(self):
        with open(self.criteria_path(), 'w', encoding='utf-8') as f:
            f.write('{"run_id": ')
        rc, out = run_cli(self.root, 'verify', '--run', self.run_id)
        self.assertEqual(rc, 1, out)
        self.assertIn('not valid JSON', out)

    def test_init_rejects_invalid_existing_criteria(self):
        doc = self.load_doc()
        doc['criteria'][0]['severity'] = 'critical'
        self.save_doc(doc)
        rc, out = run_cli(self.root, 'init', self.run_id)
        self.assertEqual(rc, 2, out)
        self.assertIn('bad severity', out)

    def test_init_accepts_existing_empty_skeleton(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(run_cli(d, 'init', 'r9', '--goal', 'g')[0], 0)
            rc, out = run_cli(d, 'init', 'r9')
            self.assertEqual(rc, 0, out)


class TestVerifyParallel(LoopTestCase):
    def load_doc(self):
        with open(os.path.join(self.run_dir, 'criteria.json'), encoding='utf-8') as f:
            return json.load(f)

    def save_doc(self, doc):
        with open(os.path.join(self.run_dir, 'criteria.json'), 'w', encoding='utf-8') as f:
            json.dump(doc, f)

    def set_crit(self, cmds):
        self.write_criteria([{'id': f'C{i}', 'track': 'T1', 'text': 'x', 'severity': 'minor',
                              'verify': c} for i, c in enumerate(cmds)])

    def test_order_preserved_and_timing_printed(self):
        self.set_crit([f'sleep {d}' for d in (0.6, 0.1, 0.4, 0.0, 0.3, 0.2)])
        t0 = time.monotonic()
        rc, out = run_cli(self.root, 'verify', '--run', self.run_id)
        elapsed = time.monotonic() - t0
        self.assertEqual(rc, 0, out)
        ids = [l.split()[1] for l in out.splitlines() if l.startswith('PASS C')]
        self.assertEqual(ids, [f'C{i}' for i in range(6)])
        self.assertRegex(out, r'PASS C0 \(\d+\.\ds\)')
        self.assertRegex(out, r'total: 6 checks in \d+\.\ds')
        self.assertLess(elapsed, 3.0)
        rc, out = run_cli(self.root, 'verify', '--run', self.run_id, '--json')
        data = json.loads(out)
        self.assertEqual([e['id'] for e in data], [f'C{i}' for i in range(6)])
        self.assertTrue(all('seconds' in e for e in data))

    def test_timeout_is_fail(self):
        sys.path.insert(0, os.path.dirname(SCRIPT))
        import loopctl
        self.addCleanup(setattr, loopctl, 'VERIFY_TIMEOUT', loopctl.VERIFY_TIMEOUT)
        loopctl.VERIFY_TIMEOUT = 1
        self.set_crit(['sleep 5', 'true'])
        timings = []
        res = loopctl.collect_checks(self.root, self.run_dir, self.load_doc(), None, timings)
        self.assertEqual([r[1] for r in res], ['FAIL', 'PASS'])
        self.assertIn('timed out after 1s', res[0][2])
        self.assertEqual(len(timings), 2)

    def test_identical_commands_run_once(self):
        marker = os.path.join(self.root, 'count')
        cmd = f'echo x >> {marker}; sleep 0.2'
        self.set_crit([cmd, cmd, cmd])
        rc, out = run_cli(self.root, 'verify', '--run', self.run_id)
        self.assertEqual(rc, 0, out)
        with open(marker) as f:
            self.assertEqual(len(f.read().splitlines()), 1)
        self.assertEqual(out.count('PASS C'), 3)

    def test_exit_codes_unchanged(self):
        self.set_crit(['true', 'false'])
        self.assertEqual(run_cli(self.root, 'verify', '--run', self.run_id)[0], 1)
        self.set_crit(['true'])
        self.assertEqual(run_cli(self.root, 'verify', '--run', self.run_id)[0], 0)


class TestGrepOnlyWarning(LoopTestCase):
    """Grep-only verify commands warn (never fail); lite is the default mode."""

    def set_verify(self, cmd):
        path = os.path.join(self.run_dir, 'criteria.json')
        with open(path, encoding='utf-8') as f:
            doc = json.load(f)
        doc['criteria'][0]['verify'] = cmd
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(doc, f)
        return doc['criteria'][0]['id']

    def test_grep_only_warns_on_verify_but_passes(self):
        cid = self.set_verify("! grep -q 'useState(true)' out/result.txt")
        rc, out = run_cli(self.root, 'verify', '--run', self.run_id)
        self.assertEqual(rc, 0, out)
        self.assertIn(f'WARNING criterion {cid}: verify is grep-only', out)

    def test_various_static_forms_warn(self):
        for cmd in ('grep -q ok out/result.txt', 'rg ok out', 'test -f out/result.txt',
                    'ls out/result.txt && grep ok out/result.txt', 'cat out/result.txt | grep -c ok'):
            cid = self.set_verify(cmd)
            rc, out = run_cli(self.root, 'verify', '--run', self.run_id)
            self.assertIn(f'WARNING criterion {cid}:', out, cmd)

    def test_executable_commands_do_not_warn(self):
        for cmd in ('python3 -c "print(1)"', 'grep ok out/result.txt && python3 -m unittest',
                    'pytest -q', 'make build', 'sh check.sh'):
            cid = self.set_verify(cmd)
            rc, out = run_cli(self.root, 'verify', '--run', self.run_id)
            self.assertNotIn(f'WARNING criterion {cid}:', out, cmd)

    def test_init_warns_on_existing_criteria(self):
        self.set_verify('grep -q ok out/result.txt')
        rc, out = run_cli(self.root, 'close', '--run', self.run_id)
        self.assertEqual(rc, 0, out)
        rc, out = run_cli(self.root, 'init', self.run_id)
        self.assertEqual(rc, 0, out)
        self.assertIn('grep-only', out)


class TestLiteMode(LoopTestCase):
    """Lite is the default: close succeeds after verify with no review and no audit."""

    def test_default_mode_lite_and_close_without_audit(self):
        rc, out = run_cli(self.root, 'status', '--run', self.run_id)
        self.assertIn('mode: lite', out)
        self.assertEqual(run_cli(self.root, 'verify', '--run', self.run_id)[0], 0)
        rc, out = run_cli(self.root, 'close', '--run', self.run_id)
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(os.path.join(self.root, '.loop', 'ACTIVE')))

    def test_full_mode_flag(self):
        with tempfile.TemporaryDirectory() as td:
            rc, out = run_cli(td, 'init', 'f1', '--mode', 'full')
            self.assertEqual(rc, 0, out)
            self.assertIn('mode: full', run_cli(td, 'status', '--run', 'f1')[1])


if __name__ == '__main__':
    unittest.main()
