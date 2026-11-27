"""Unit tests for the tiered-loop hooks (guard.py, track.py, resume.py).

Each hook is run as a real subprocess, the way Claude Code runs it, against temporary
project directories. Run with: python3 -m unittest tests.test_hooks
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOKS = os.path.join(REPO, "hooks")
GUARD = "guard.py"
TRACK = "track.py"
RESUME = "resume.py"
RUN = "build-1"


def run_hook(script, raw, cwd, env_extra=None):
    env = dict(os.environ)
    env.pop("TIERED_LOOP_GUARD", None)
    if env_extra:
        env.update(env_extra)
    stdin = raw if isinstance(raw, str) else json.dumps(raw)
    return subprocess.run(
        [sys.executable, os.path.join(HOOKS, script)],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
        timeout=30,
    )


class ProjectCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tl-hooks-")
        self.root = os.path.realpath(self.tmp)
        os.makedirs(os.path.join(self.root, ".loop"))
        os.makedirs(os.path.join(self.root, "src"))
        self.app = os.path.join(self.root, "src", "app.py")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def activate(self, run_id=RUN):
        with open(os.path.join(self.root, ".loop", "ACTIVE"), "w") as f:
            f.write(run_id + "\n")
        os.makedirs(os.path.join(self.root, ".loop", run_id), exist_ok=True)

    def ledger(self, run_id=RUN):
        path = os.path.join(self.root, ".loop", run_id, "ledger.jsonl")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f if line.strip()]

    def guard(self, tool, tin, agent_type=None, agent_id=None, env_extra=None, cwd=None):
        payload = {"cwd": self.root, "tool_name": tool, "tool_input": tin}
        if agent_type is not None:
            payload["agent_type"] = agent_type
        if agent_id is not None:
            payload["agent_id"] = agent_id
        return run_hook(GUARD, payload, cwd or self.root, env_extra)

    def assertAllowed(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "", "expected silent allow")

    def assertDenied(self, proc, reason_contains=None):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        hso = out["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertEqual(hso["permissionDecision"], "deny")
        self.assertTrue(hso["permissionDecisionReason"])
        if reason_contains:
            self.assertIn(reason_contains, hso["permissionDecisionReason"])


class TestGuardRestrictedAgents(ProjectCase):
    def test_reviewer_write_outside_loop_denied(self):
        for agent in ("tiered-loop:loop-reviewer", "loop-reviewer"):
            with self.subTest(agent=agent):
                self.assertDenied(self.guard("Write", {"file_path": self.app, "content": "x"}, agent))

    def test_auditor_and_opus_auditor_outside_loop_denied(self):
        for agent in ("tiered-loop:loop-auditor", "loop-auditor", "tiered-loop:loop-auditor-opus", "loop-auditor-opus"):
            with self.subTest(agent=agent):
                self.assertDenied(self.guard("Edit", {"file_path": self.app, "old_string": "a", "new_string": "b"}, agent))

    def test_reviewer_write_inside_loop_allowed(self):
        target = os.path.join(self.root, ".loop", "build-1", "review-T2-1-1.json")
        self.assertAllowed(self.guard("Write", {"file_path": target, "content": "{}"}, "tiered-loop:loop-reviewer"))

    def test_auditor_large_edit_inside_loop_allowed(self):
        target = os.path.join(self.root, ".loop", "build-1", "audit-1.md")
        big = "\n".join(str(i) for i in range(50))
        self.assertAllowed(self.guard("Edit", {"file_path": target, "old_string": "a", "new_string": big}, "tiered-loop:loop-auditor"))

    def test_relative_path_resolved_against_cwd(self):
        self.assertDenied(self.guard("Write", {"file_path": "src/app.py", "content": "x"}, "tiered-loop:loop-reviewer"))
        self.assertAllowed(self.guard("Write", {"file_path": ".loop/build-1/briefs/x.md", "content": "x"}, "tiered-loop:loop-reviewer"))

    def test_path_traversal_out_of_loop_denied(self):
        self.assertDenied(self.guard("Write", {"file_path": ".loop/../src/app.py", "content": "x"}, "tiered-loop:loop-reviewer"))

    def test_symlink_inside_loop_pointing_outside_denied(self):
        link = os.path.join(self.root, ".loop", "link.py")
        os.symlink(self.app, link)
        self.assertDenied(self.guard("Write", {"file_path": link, "content": "x"}, "tiered-loop:loop-reviewer"))

    def test_symlinked_directory_pointing_outside_denied(self):
        outside = os.path.join(self.root, "src")
        os.symlink(outside, os.path.join(self.root, ".loop", "out"))
        self.assertDenied(self.guard("Write", {"file_path": os.path.join(self.root, ".loop", "out", "z.py"), "content": "x"}, "tiered-loop:loop-auditor"))

    def test_notebook_edit_outside_loop_denied_for_reviewer(self):
        nb = os.path.join(self.root, "src", "nb.ipynb")
        self.assertDenied(self.guard("NotebookEdit", {"notebook_path": nb, "new_source": "x"}, "tiered-loop:loop-reviewer"))

    def test_reviewer_denied_even_without_active_run(self):
        self.assertDenied(self.guard("Write", {"file_path": self.app, "content": "x"}, "tiered-loop:loop-reviewer"))

    def test_deny_reason_names_the_agent_and_path(self):
        proc = self.guard("Write", {"file_path": self.app, "content": "x"}, "tiered-loop:loop-auditor")
        self.assertDenied(proc, "loop-auditor")

    def test_guard_off_allows_restricted_agent(self):
        proc = self.guard("Write", {"file_path": self.app, "content": "x"}, "tiered-loop:loop-reviewer", env_extra={"TIERED_LOOP_GUARD": "off"})
        self.assertAllowed(proc)


class TestGuardRunScope(ProjectCase):
    """Inside .loop/ the reviewer and auditor may write only their own output files."""

    def loop_path(self, rel):
        return os.path.join(self.root, ".loop", *rel.split("/"))

    def write(self, agent_type, rel):
        return self.guard("Write", {"file_path": self.loop_path(rel), "content": "x"}, agent_type)

    def test_reviewer_allowed_outputs(self):
        for rel in (
            f"{RUN}/briefs/fix·T2#2.1.md",
            f"{RUN}/reports/work·T2#1.1.md",
            f"{RUN}/regression/F-T2-001.sh",
            f"{RUN}/review-T2-2-1.json",
        ):
            with self.subTest(path=rel):
                self.assertAllowed(self.write("tiered-loop:loop-reviewer", rel))

    def test_reviewer_denied_run_state_files(self):
        for rel in (
            f"{RUN}/criteria.json",
            f"{RUN}/plan.md",
            f"{RUN}/ledger.jsonl",
            f"{RUN}/status.json",
            f"{RUN}/audit-1.md",
            f"{RUN}/audit-1.json",
            f"{RUN}/review.json",
            "ACTIVE",
        ):
            with self.subTest(path=rel):
                self.assertDenied(self.write("tiered-loop:loop-reviewer", rel), "loop-reviewer")

    def test_reviewer_denied_run_level_and_nested_paths(self):
        for rel in (RUN, f"{RUN}/review-T2-2-1.txt", f"{RUN}/x/review-T2-2-1.json", f"{RUN}/briefs"):
            with self.subTest(path=rel):
                self.assertDenied(self.write("tiered-loop:loop-reviewer", rel))

    def test_auditor_allowed_outputs(self):
        for agent in ("tiered-loop:loop-auditor", "tiered-loop:loop-auditor-opus"):
            for rel in (f"{RUN}/audit-1.md", f"{RUN}/audit-2.json"):
                with self.subTest(agent=agent, path=rel):
                    self.assertAllowed(self.write(agent, rel))

    def test_auditor_denied_everything_else(self):
        for agent in ("tiered-loop:loop-auditor", "tiered-loop:loop-auditor-opus"):
            for rel in (
                f"{RUN}/criteria.json",
                f"{RUN}/plan.md",
                f"{RUN}/ledger.jsonl",
                f"{RUN}/status.json",
                "ACTIVE",
                f"{RUN}/review-T2-1-1.json",
                f"{RUN}/briefs/fix·T2#1.1.md",
                f"{RUN}/reports/work·T2#1.1.md",
                f"{RUN}/regression/F-T2-001.sh",
                f"{RUN}/audit-1.txt",
                f"{RUN}/x/audit-1.md",
            ):
                with self.subTest(agent=agent, path=rel):
                    self.assertDenied(self.write(agent, rel), agent.split(":")[-1])

    def test_scoped_denials_still_hold_for_traversal_and_symlinks(self):
        self.assertDenied(self.guard("Write", {"file_path": f".loop/{RUN}/briefs/../criteria.json", "content": "x"}, "tiered-loop:loop-reviewer"))
        self.assertDenied(self.guard("Write", {"file_path": f".loop/{RUN}/audit-1/../../../src/app.py", "content": "x"}, "tiered-loop:loop-auditor"))
        link = self.loop_path(f"{RUN}/audit-9.md")
        os.makedirs(os.path.dirname(link), exist_ok=True)
        os.symlink(os.path.join(self.root, ".loop", "ACTIVE"), link)
        self.assertDenied(self.write("tiered-loop:loop-auditor", f"{RUN}/audit-9.md"))

    def test_main_session_and_workers_not_scoped(self):
        self.activate()
        self.assertAllowed(self.guard("Write", {"file_path": self.loop_path(f"{RUN}/criteria.json"), "content": "x"}))
        self.assertAllowed(self.guard("Write", {"file_path": self.loop_path(f"{RUN}/plan.md"), "content": "x"}, "tiered-loop:loop-worker", agent_id="w1"))


class TestGuardRootFromTargetPath(ProjectCase):
    """The session cwd can be another directory than the run's project (found live in smoke-1)."""

    def setUp(self):
        super().setUp()
        self.elsewhere = os.path.realpath(tempfile.mkdtemp(prefix="tl-cwd-"))

    def tearDown(self):
        shutil.rmtree(self.elsewhere, ignore_errors=True)
        super().tearDown()

    def guard_from(self, tool, tin, agent_type=None, agent_id=None):
        payload = {"cwd": self.elsewhere, "tool_name": tool, "tool_input": tin}
        if agent_type is not None:
            payload["agent_type"] = agent_type
        if agent_id is not None:
            payload["agent_id"] = agent_id
        return run_hook(GUARD, payload, self.elsewhere)

    def test_reviewer_brief_allowed_when_cwd_is_another_dir(self):
        target = os.path.join(self.root, ".loop", RUN, "briefs", "work·T1#1.1.md")
        self.assertAllowed(self.guard_from("Write", {"file_path": target, "content": "x"}, "tiered-loop:loop-reviewer"))

    def test_reviewer_still_denied_run_state_and_project_files(self):
        for target in (os.path.join(self.root, ".loop", RUN, "criteria.json"), self.app):
            with self.subTest(target=target):
                self.assertDenied(self.guard_from("Write", {"file_path": target, "content": "x"}, "tiered-loop:loop-reviewer"))

    def test_main_session_direct_edit_logged_in_target_project(self):
        self.activate()
        self.assertAllowed(self.guard_from("Write", {"file_path": self.app, "content": "a\nb\n"}))
        events = [ev for ev in self.ledger() if ev.get("event") == "direct"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["path"], os.path.join("src", "app.py"))

    def test_runner_denied_everywhere(self):
        for target in (os.path.join(self.root, ".loop", RUN, "briefs", "x.md"),
                       os.path.join(self.root, ".loop", RUN, "criteria.json"), self.app):
            with self.subTest(target=target):
                self.assertDenied(self.guard("Write", {"file_path": target, "content": "x"}, "tiered-loop:loop-runner"), "loop-runner")


class TestGuardMainSession(ProjectCase):
    def direct_events(self):
        return [ev for ev in self.ledger() if ev.get("event") == "direct"]

    def test_big_write_500_lines_allowed_silent_and_logged(self):
        self.activate()
        content = "\n".join(str(i) for i in range(500))
        proc = self.guard("Write", {"file_path": self.app, "content": content})
        self.assertAllowed(proc)
        events = self.ledger()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event"], "direct")
        self.assertEqual(events[0]["run_id"], RUN)
        self.assertEqual(events[0]["path"], os.path.join("src", "app.py"))
        self.assertEqual(events[0]["tool"], "Write")
        self.assertEqual(events[0]["lines"], 500)
        self.assertIn("ts", events[0])

    def test_big_edit_allowed_silent_and_logged_with_max_size(self):
        self.activate()
        old = "a\nb\nc"
        new = "\n".join(str(i) for i in range(40))
        proc = self.guard("Edit", {"file_path": self.app, "old_string": old, "new_string": new})
        self.assertAllowed(proc)
        events = self.direct_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["tool"], "Edit")
        self.assertEqual(events[0]["lines"], 40)

    def test_edit_size_is_max_of_old_and_new(self):
        self.activate()
        old = "\n".join(["o"] * 6)
        self.assertAllowed(self.guard("Edit", {"file_path": self.app, "old_string": old, "new_string": "n"}))
        self.assertEqual(self.direct_events()[-1]["lines"], 6)

    def test_write_content_counted_by_lines_with_trailing_newline(self):
        self.activate()
        self.assertAllowed(self.guard("Write", {"file_path": self.app, "content": "1\n2\n3\n4\n5\n"}))
        self.assertEqual(self.direct_events()[-1]["lines"], 5)

    def test_multiedit_sums_edit_sizes(self):
        self.activate()
        three = {"old_string": "a\nb\nc", "new_string": "x\ny\nz"}
        two = {"old_string": "a\nb", "new_string": "x"}
        self.assertAllowed(self.guard("MultiEdit", {"file_path": self.app, "edits": [three, two]}))
        self.assertAllowed(self.guard("MultiEdit", {"file_path": self.app, "edits": [three, three]}))
        events = self.direct_events()
        self.assertEqual([ev["lines"] for ev in events], [5, 6])
        self.assertEqual(events[0]["tool"], "MultiEdit")

    def test_notebook_edit_allowed_and_logged_with_zero_lines(self):
        self.activate()
        nb = os.path.join(self.root, "src", "nb.ipynb")
        self.assertAllowed(self.guard("NotebookEdit", {"notebook_path": nb, "new_source": "x"}))
        events = self.direct_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["tool"], "NotebookEdit")
        self.assertEqual(events[0]["lines"], 0)
        self.assertEqual(events[0]["path"], os.path.join("src", "nb.ipynb"))

    def test_legacy_limit_env_var_has_no_effect(self):
        # The old limit variable is built from parts on purpose: it must be ignored, and this
        # test file must not carry the retired word. It is set to 1 to prove it changes nothing.
        legacy = "TIERED_LOOP_" + "TRIVIAL" + "_LINES"
        self.activate()
        content = "\n".join(str(i) for i in range(500))
        self.assertAllowed(self.guard("Write", {"file_path": self.app, "content": content}, env_extra={legacy: "1"}))
        self.assertEqual(self.direct_events()[-1]["lines"], 500)

    def test_edit_inside_loop_allowed_and_not_logged(self):
        self.activate()
        target = os.path.join(self.root, ".loop", RUN, "plan.md")
        big = "\n".join(str(i) for i in range(100))
        self.assertAllowed(self.guard("Write", {"file_path": target, "content": big}))
        self.assertEqual(self.ledger(), [])

    def test_no_active_run_allows_big_edit_and_logs_nothing(self):
        big = "\n".join(str(i) for i in range(100))
        self.assertAllowed(self.guard("Write", {"file_path": self.app, "content": big}))
        self.assertFalse(os.path.exists(os.path.join(self.root, ".loop", "ACTIVE")))
        self.assertFalse(os.path.exists(os.path.join(self.root, ".loop", RUN, "ledger.jsonl")))

    def test_guard_off_allows_big_edit_while_active_and_logs_nothing(self):
        self.activate()
        big = "\n".join(str(i) for i in range(100))
        self.assertAllowed(self.guard("Write", {"file_path": self.app, "content": big}, env_extra={"TIERED_LOOP_GUARD": "off"}))
        self.assertEqual(self.ledger(), [])

    def test_workers_are_not_restricted_and_not_logged(self):
        self.activate()
        big = "\n".join(str(i) for i in range(100))
        tin = {"file_path": self.app, "content": big}
        self.assertAllowed(self.guard("Write", tin, "tiered-loop:loop-worker", agent_id="a1"))
        self.assertAllowed(self.guard("Write", tin, "general-purpose", agent_id="a2"))
        self.assertAllowed(self.guard("Write", tin, agent_id="a3"))
        self.assertAllowed(self.guard("NotebookEdit", {"notebook_path": self.app, "new_source": "x"}, "tiered-loop:loop-worker", agent_id="a4"))
        self.assertEqual(self.ledger(), [])

    def test_worker_with_no_agent_type_but_agent_id_allowed(self):
        self.activate()
        big = "\n".join(str(i) for i in range(100))
        self.assertAllowed(self.guard("Write", {"file_path": self.app, "content": big}, agent_id="x"))
        self.assertEqual(self.ledger(), [])


class TestGuardMalformedInput(ProjectCase):
    def test_malformed_stdin_allowed(self):
        self.activate()
        for raw in ("", "not json", "[]", "42", "{"):
            with self.subTest(raw=raw):
                self.assertAllowed(run_hook(GUARD, raw, self.root))

    def test_malformed_tool_input_allowed(self):
        self.activate()
        cases = [
            {"tool_name": "Write"},
            {"tool_name": "Write", "tool_input": "oops"},
            {"tool_name": "Write", "tool_input": {"file_path": 5, "content": "x"}},
            {"tool_name": "Write", "tool_input": {"file_path": self.app, "content": 7}},
            {"tool_name": "Edit", "tool_input": {"file_path": self.app, "old_string": None}},
            {"tool_name": "MultiEdit", "tool_input": {"file_path": self.app, "edits": "x"}},
            {"tool_name": "Bash", "tool_input": {"command": "ls"}},
        ]
        for payload in cases:
            payload["cwd"] = self.root
            with self.subTest(payload=payload):
                proc = run_hook(GUARD, payload, self.root)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                if proc.stdout.strip():
                    self.assertEqual(json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_missing_cwd_falls_back_without_crashing(self):
        self.activate()
        proc = run_hook(GUARD, {"tool_name": "Write", "tool_input": {"file_path": "/nonexistent/x", "content": "x"}}, self.root)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_guard_is_fast_on_project_without_run(self):
        start = time.time()
        proc = self.guard("Write", {"file_path": self.app, "content": "x"})
        self.assertEqual(proc.returncode, 0)
        self.assertLess(time.time() - start, 1.0)


class TestTrack(ProjectCase):
    def write_transcript(self, name="agent-abc.jsonl", lines=None):
        path = os.path.join(self.root, name)
        with open(path, "w") as f:
            for line in lines or []:
                f.write(line if isinstance(line, str) else json.dumps(line))
                f.write("\n")
        return path

    def write_meta(self, transcript, meta):
        with open(transcript[: -len(".jsonl")] + ".meta.json", "w") as f:
            json.dump(meta, f)

    def sample_transcript(self):
        return self.write_transcript(lines=[
            {"type": "user", "timestamp": "2026-11-09T10:00:00.000Z", "message": {"role": "user", "content": "go"}},
            {"type": "assistant", "timestamp": "2026-11-09T10:00:01.000Z",
             "message": {"id": "m1", "role": "assistant", "model": "claude-sonnet-5-0",
                         "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 50}}},
            {"type": "assistant", "timestamp": "2026-11-09T10:00:02.000Z",
             "message": {"id": "m1", "role": "assistant", "model": "claude-sonnet-5-0",
                         "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 50}}},
            {"type": "assistant", "timestamp": "2026-11-09T10:00:10.000Z",
             "message": {"id": "m2", "role": "assistant", "model": "claude-haiku-5-5",
                         "usage": {"input_tokens": 3, "output_tokens": 7, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}},
        ])

    def stop(self, payload):
        payload.setdefault("cwd", self.root)
        return run_hook(TRACK, payload, self.root)

    def test_appends_agent_stop_with_meta_and_deduped_tokens(self):
        self.activate()
        transcript = self.sample_transcript()
        self.write_meta(transcript, {
            "agentType": "tiered-loop:loop-reviewer", "description": "rev·T2#1",
            "toolUseId": "toolu_01", "spawnDepth": 1, "model": "claude-sonnet-5-0",
        })
        proc = self.stop({"agent_id": "abc", "agent_transcript_path": transcript, "agent_type": "tiered-loop:loop-reviewer"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        events = self.ledger()
        self.assertEqual(len(events), 1)
        ev = events[0]
        self.assertEqual(ev["event"], "agent_stop")
        self.assertEqual(ev["run_id"], RUN)
        self.assertEqual(ev["agent_id"], "abc")
        self.assertEqual(ev["label"], "rev·T2#1")
        self.assertEqual(ev["type"], "tiered-loop:loop-reviewer")
        self.assertEqual(ev["model"], "claude-haiku-5-5")
        self.assertEqual(ev["depth"], 1)
        self.assertEqual(ev["parent_tool_use"], "toolu_01")
        self.assertEqual(ev["tokens"], {"input": 13, "output": 12, "cache_read": 100, "cache_write": 50})
        self.assertEqual(ev["seconds"], 10.0)

    def test_model_is_model_of_last_assistant_message(self):
        self.activate()
        transcript = self.sample_transcript()
        self.stop({"agent_id": "abc", "agent_transcript_path": transcript})
        self.assertEqual(self.ledger()[0]["model"], "claude-haiku-5-5")

    def test_missing_meta_and_transcript_tolerated(self):
        self.activate()
        self.stop({"agent_id": "zz", "agent_type": "loop-worker", "agent_transcript_path": os.path.join(self.root, "none.jsonl")})
        ev = self.ledger()[0]
        self.assertIsNone(ev["label"])
        self.assertEqual(ev["type"], "loop-worker")
        self.assertIsNone(ev["model"])
        self.assertEqual(ev["tokens"], {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0})
        self.assertEqual(ev["seconds"], 0)

    def test_no_transcript_path_still_logs(self):
        self.activate()
        proc = self.stop({"agent_id": "q", "agent_type": "tiered-loop:loop-worker"})
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(self.ledger()[0]["type"], "tiered-loop:loop-worker")

    def test_malformed_transcript_lines_skipped(self):
        self.activate()
        transcript = self.write_transcript(lines=[
            "{broken",
            "[]",
            {"type": "assistant", "message": {"id": "m9", "model": "claude-opus-5", "usage": {"input_tokens": "x", "output_tokens": 4}}},
        ])
        self.stop({"agent_id": "b", "agent_transcript_path": transcript})
        ev = self.ledger()[0]
        self.assertEqual(ev["model"], "claude-opus-5")
        self.assertEqual(ev["tokens"]["output"], 4)
        self.assertEqual(ev["tokens"]["input"], 0)

    def test_no_active_run_writes_nothing(self):
        transcript = self.sample_transcript()
        proc = self.stop({"agent_id": "abc", "agent_transcript_path": transcript})
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.root, ".loop", RUN, "ledger.jsonl")))

    def test_malformed_stdin_exits_zero(self):
        self.activate()
        for raw in ("", "nope", "[1,2]"):
            with self.subTest(raw=raw):
                proc = run_hook(TRACK, raw, self.root)
                self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.ledger(), [])

    def test_appends_one_valid_line_per_stop(self):
        self.activate()
        transcript = self.sample_transcript()
        self.stop({"agent_id": "1", "agent_transcript_path": transcript})
        self.stop({"agent_id": "2", "agent_transcript_path": transcript})
        with open(os.path.join(self.root, ".loop", RUN, "ledger.jsonl")) as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual([json.loads(x)["agent_id"] for x in lines], ["1", "2"])

    ASSISTANT_LINE = {
        "type": "assistant", "timestamp": "2026-11-09T10:00:05.000Z",
        "message": {"id": "late1", "role": "assistant", "model": "claude-sonnet-5-5",
                    "usage": {"input_tokens": 4, "output_tokens": 311,
                              "cache_read_input_tokens": 0, "cache_creation_input_tokens": 5399}},
    }

    def test_late_flushed_assistant_line_is_picked_up(self):
        # SubagentStop can fire before the transcript is flushed: the assistant line arrives ~0.4s later.
        self.activate()
        transcript = self.write_transcript(lines=[
            {"type": "user", "timestamp": "2026-11-09T10:00:00.000Z", "message": {"role": "user", "content": "go"}},
        ])

        def append_late():
            with open(transcript, "a") as f:
                f.write(json.dumps(self.ASSISTANT_LINE) + "\n")

        timer = threading.Timer(0.4, append_late)
        timer.start()
        try:
            proc = self.stop({"agent_id": "late", "agent_transcript_path": transcript})
        finally:
            timer.join()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        ev = self.ledger()[0]
        self.assertEqual(ev["model"], "claude-sonnet-5-5")
        self.assertEqual(ev["tokens"], {"input": 4, "output": 311, "cache_read": 0, "cache_write": 5399})

    def test_complete_transcript_finishes_fast(self):
        self.activate()
        transcript = self.sample_transcript()
        start = time.time()
        proc = self.stop({"agent_id": "fast", "agent_transcript_path": transcript})
        elapsed = time.time() - start
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLess(elapsed, 1.0)
        self.assertEqual(self.ledger()[0]["tokens"]["output"], 12)

    def test_missing_transcript_does_not_sleep(self):
        self.activate()
        start = time.time()
        proc = self.stop({"agent_id": "gone", "agent_transcript_path": os.path.join(self.root, "missing.jsonl")})
        elapsed = time.time() - start
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertLess(elapsed, 0.5)
        self.assertEqual(self.ledger()[0]["agent_id"], "gone")


class TestParent(ProjectCase):
    """agent_stop.parent: the sibling subagent whose transcript holds the spawning tool_use."""

    def write_agent(self, agent_id, description, lines, tool_use_id="toolu_child"):
        d = os.path.join(self.root, "session", "subagents")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "agent-" + agent_id + ".jsonl")
        with open(path, "w") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")
        meta = {"agentType": "tiered-loop:loop-worker", "description": description,
                "toolUseId": tool_use_id, "spawnDepth": 1, "model": "claude-haiku-5-5"}
        with open(os.path.join(d, "agent-" + agent_id + ".meta.json"), "w") as f:
            json.dump(meta, f)
        return path

    @staticmethod
    def spawn_line(tool_use_id):
        return {"type": "assistant", "timestamp": "2026-11-09T10:00:00.000Z",
                "message": {"id": "msg_" + tool_use_id, "role": "assistant", "model": "claude-sonnet-5-0",
                            "content": [{"type": "tool_use", "id": tool_use_id, "name": "Agent",
                                         "input": {"prompt": "go"}}],
                            "usage": {"input_tokens": 1, "output_tokens": 1}}}

    @staticmethod
    def text_line(text):
        return {"type": "assistant", "timestamp": "2026-11-09T10:00:01.000Z",
                "message": {"id": "msg_" + text, "role": "assistant", "model": "claude-sonnet-5-0",
                            "content": [{"type": "text", "text": text}],
                            "usage": {"input_tokens": 1, "output_tokens": 1}}}

    def stop_agent(self, transcript, agent_id, agent_type="tiered-loop:loop-worker"):
        payload = {"agent_id": agent_id, "agent_transcript_path": transcript,
                   "agent_type": agent_type, "cwd": self.root}
        return run_hook(TRACK, payload, self.root)

    def test_nested_child_gets_parent_description(self):
        self.activate()
        self.write_agent("rev1", "rev\u00b7T2#1", [self.text_line("reviewing"),
                                                  self.spawn_line("toolu_child")],
                         tool_use_id="toolu_rev")
        child = self.write_agent("child", "work\u00b7T2#1.1", [self.text_line("working")])
        proc = self.stop_agent(child, "child")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        ev = self.ledger()[-1]
        self.assertEqual(ev["label"], "work\u00b7T2#1.1")
        self.assertEqual(ev["parent"], "rev\u00b7T2#1")

    def test_top_level_agent_has_parent_main(self):
        self.activate()
        # The id appears in the sibling only as plain text, not as a tool_use block.
        self.write_agent("rev1", "rev\u00b7T2#1", [self.text_line("toolu_child is only text")])
        child = self.write_agent("child", "rev\u00b7T2#1", [self.text_line("x")])
        self.stop_agent(child, "child")
        self.assertEqual(self.ledger()[-1]["parent"], "main")

    def test_no_sibling_with_tool_use_gives_main(self):
        self.activate()
        child = self.write_agent("child", "audit#1", [self.text_line("x")])
        self.stop_agent(child, "child")
        self.assertEqual(self.ledger()[-1]["parent"], "main")

    def test_own_transcript_is_never_its_parent(self):
        self.activate()
        child = self.write_agent("child", "work\u00b7T2#1.1", [self.spawn_line("toolu_child")])
        self.stop_agent(child, "child")
        self.assertEqual(self.ledger()[-1]["parent"], "main")

    def test_missing_tool_use_id_gives_main(self):
        self.activate()
        self.write_agent("rev1", "rev\u00b7T2#1", [self.spawn_line("toolu_child")])
        child = self.write_agent("child", "work\u00b7T2#1.1", [self.text_line("x")], tool_use_id=None)
        self.stop_agent(child, "child")
        self.assertEqual(self.ledger()[-1]["parent"], "main")

    def test_tree_renders_nested_child_under_parent(self):
        self.activate()
        rev = self.write_agent("rev1", "rev\u00b7T2#1", [self.spawn_line("toolu_child")],
                               tool_use_id="toolu_rev")
        child = self.write_agent("child", "work\u00b7T2#1.1", [self.text_line("x")])
        self.stop_agent(child, "child", "tiered-loop:loop-worker")
        self.stop_agent(rev, "rev1", "tiered-loop:loop-reviewer")
        loopctl = os.path.join(REPO, "skills", "tiered-loop", "scripts", "loopctl.py")
        p = subprocess.run([sys.executable, loopctl, "tree", "--run", RUN], cwd=self.root,
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.strip(), "\n".join([
            RUN + " (orchestrator)",
            "\u2514\u2500\u2500 rev\u00b7T2#1 (tiered-loop:loop-worker, claude-sonnet-5-0)",
            "    \u2514\u2500\u2500 work\u00b7T2#1.1 (tiered-loop:loop-worker, claude-sonnet-5-0)",
        ]))


class TestResume(ProjectCase):
    def test_prints_status_when_active(self):
        self.activate()
        with open(os.path.join(self.root, ".loop", RUN, "status.json"), "w") as f:
            json.dump({"run_id": RUN, "tracks": {"T2": {"round": 1, "attempt": 2, "verdict": "FIX"}}}, f)
        proc = run_hook(RESUME, {"cwd": self.root, "source": "resume"}, self.root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = proc.stdout
        self.assertIn(f"tiered-loop run {RUN} is ACTIVE", out)
        self.assertIn("T2: round 1 attempt 2 verdict FIX", out)
        self.assertIn(f"re-read .loop/{RUN}/plan.md, criteria.json, status.json before acting", out.lower())

    def test_prints_without_status_file(self):
        self.activate()
        proc = run_hook(RESUME, {"cwd": self.root, "source": "compact"}, self.root)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("is ACTIVE", proc.stdout)

    def test_silent_when_not_active(self):
        proc = run_hook(RESUME, {"cwd": self.root, "source": "resume"}, self.root)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "")

    def test_silent_when_no_loop_directory(self):
        bare = tempfile.mkdtemp(prefix="tl-bare-")
        try:
            proc = run_hook(RESUME, {"cwd": bare, "source": "resume"}, bare)
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout, "")
        finally:
            shutil.rmtree(bare, ignore_errors=True)

    def test_malformed_stdin_exits_zero(self):
        for raw in ("", "garbage", "[]"):
            with self.subTest(raw=raw):
                proc = run_hook(RESUME, raw, self.root)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(proc.stdout, "")


class TestHooksManifest(unittest.TestCase):
    def test_hooks_json_declares_all_three_hooks(self):
        with open(os.path.join(HOOKS, "hooks.json")) as f:
            hooks = json.load(f)["hooks"]
        self.assertEqual(set(hooks), {"PreToolUse", "SubagentStop", "SessionStart"})
        pre = hooks["PreToolUse"][0]
        self.assertEqual(pre["matcher"], "Write|Edit|MultiEdit|NotebookEdit")
        self.assertIn("${CLAUDE_PLUGIN_ROOT}/hooks/guard.py", pre["hooks"][0]["command"])
        self.assertIn("${CLAUDE_PLUGIN_ROOT}/hooks/track.py", hooks["SubagentStop"][0]["hooks"][0]["command"])
        start = hooks["SessionStart"][0]
        self.assertEqual(start["matcher"], "resume|compact")
        self.assertIn("${CLAUDE_PLUGIN_ROOT}/hooks/resume.py", start["hooks"][0]["command"])

    def test_plugin_json(self):
        with open(os.path.join(REPO, ".claude-plugin", "plugin.json")) as f:
            plugin = json.load(f)
        self.assertEqual(plugin["name"], "tiered-loop")
        self.assertEqual(plugin["version"], "0.3.0")
        self.assertTrue(plugin["description"])


if __name__ == "__main__":
    unittest.main()
