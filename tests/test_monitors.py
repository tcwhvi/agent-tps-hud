import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tps_overlay as m


class MonitorTests(unittest.TestCase):
    def test_zcode_uses_message_output_without_extra_reasoning(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "zcode.sqlite"
            conn = sqlite3.connect(db)
            conn.execute(
                "create table turn_usage(turn_id text, session_id text, status text, "
                "started_at integer, completed_at integer, duration_ms integer, "
                "output_tokens integer, reasoning_tokens integer, model_request_count integer)"
            )
            conn.execute(
                "create table model_usage(turn_id text, assistant_message_id text, "
                "duration_ms integer, output_tokens integer, status text)"
            )
            conn.execute(
                "create table message(id text, session_id text, time_created integer, "
                "time_updated integer, data text)"
            )
            conn.execute(
                "create table part(id text, message_id text, session_id text, "
                "time_created integer, time_updated integer, data text)"
            )
            conn.execute("create table session(id text primary key, parent_id text)")
            conn.execute("insert into session values('s1',null)")
            conn.execute(
                "insert into turn_usage values('t1','s1','completed',1000,2000,1000,100,0,1)"
            )
            conn.execute(
                "insert into model_usage values('t1','m1',1000,100,'completed')"
            )
            conn.execute(
                "insert into message values('m1','s1',1000,2000,?)",
                (json.dumps({"tokens": {"output": 80}}),),
            )
            conn.commit()
            conn.close()

            old = m.ZCODE_DB
            m.ZCODE_DB = db
            try:
                reading = m.ZCodeMonitor().poll()
            finally:
                m.ZCODE_DB = old

            self.assertEqual(reading.history, (80.0,))

    def test_workbuddy_output_already_contains_reasoning(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "session.jsonl"
            rows = [
                {"type": "message", "role": "user", "timestamp": 1000},
                {
                    "type": "message",
                    "role": "assistant",
                    "timestamp": 2000,
                    "message": {
                        "usage": {
                            "input_tokens": 1000,
                            "output_tokens": 100,
                            "cache_read_input_tokens": 200,
                        }
                    },
                    "providerData": {"reasoning": "x" * 1200},
                },
            ]
            path.write_text(
                "\n".join(json.dumps(row) for row in rows), encoding="utf-8"
            )
            monitor = m.WorkBuddyMonitor()
            monitor._parse(path)
            self.assertEqual(monitor.session_tokens, 100.0)
            self.assertEqual(monitor.session_input, 800.0)
            self.assertEqual(monitor.session_cache, 200.0)

    def test_workbuddy_intermediate_assistant_line_keeps_turn_open(self):
        # 流式期间会写入不带 usage 的中间 assistant 消息（工具调用前），不能据此闭合轮次
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "session.jsonl"
            rows = [
                {"type": "message", "role": "user", "timestamp": 1000},
                {"type": "message", "role": "assistant", "timestamp": 2000},
                {
                    "type": "function_call",
                    "timestamp": 3000,
                    "message": {"usage": {"output_tokens": 40}},
                },
            ]
            path.write_text(
                "\n".join(json.dumps(row) for row in rows), encoding="utf-8"
            )
            monitor = m.WorkBuddyMonitor()
            monitor._parse(path)
            self.assertTrue(monitor.in_progress)
            self.assertEqual(monitor.session_tokens, 0.0)

    def test_workbuddy_final_assistant_message_closes_turn(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "session.jsonl"
            rows = [
                {"type": "message", "role": "user", "timestamp": 1000},
                {
                    "type": "function_call",
                    "timestamp": 2000,
                    "message": {"usage": {"output_tokens": 40}},
                },
                {
                    "type": "message",
                    "role": "assistant",
                    "timestamp": 3000,
                    "message": {"usage": {"output_tokens": 60}},
                },
            ]
            path.write_text(
                "\n".join(json.dumps(row) for row in rows), encoding="utf-8"
            )
            monitor = m.WorkBuddyMonitor()
            monitor._parse(path)
            self.assertFalse(monitor.in_progress)
            self.assertEqual(monitor.session_tokens, 100.0)

    def test_workbuddy_working_status_blinks_even_while_waiting(self):
        # 库里运行中会话的 status 是 "working"；且首条回复尚未产生 usage 时也要闪
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            root = folder / "projects"
            root.mkdir()
            (root / "session.jsonl").write_text(
                json.dumps({"type": "message", "role": "user", "timestamp": 1000}),
                encoding="utf-8",
            )
            db = folder / "workbuddy.db"
            conn = sqlite3.connect(db)
            conn.execute(
                "create table sessions(status text, last_activity_at integer)"
            )
            conn.execute(
                "insert into sessions values('working', ?)", (m.now_ms() - 1000,)
            )
            conn.commit()
            conn.close()

            old_root, old_db = m.WORKBUDDY_ROOT, m.WORKBUDDY_DB
            m.WORKBUDDY_ROOT = root
            m.WORKBUDDY_DB = db
            try:
                reading = m.WorkBuddyMonitor().poll()
            finally:
                m.WORKBUDDY_ROOT, m.WORKBUDDY_DB = old_root, old_db
            self.assertTrue(reading.generating)

    def test_qoder_ide_tokens_and_title(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "local.db"
            conn = sqlite3.connect(db)
            conn.execute(
                "create table chat_message(session_id text, role text, "
                "token_info text, gmt_create integer)"
            )
            conn.execute(
                "create table chat_session(session_id text, session_title text)"
            )
            conn.execute(
                "insert into chat_session values('s1','IDE session title')"
            )
            conn.execute(
                "insert into chat_message values('s1','assistant',?,1000)",
                (
                    json.dumps(
                        {
                            "prompt_tokens": 500,
                            "completion_tokens": 100,
                            "cached_tokens": 100,
                        }
                    ),
                ),
            )
            conn.execute(
                "insert into chat_message values('s1','assistant',?,2000)",
                (json.dumps({"completion_tokens": 50}),),
            )
            conn.commit()
            conn.close()

            old = m.QODER_DBS
            m.QODER_DBS = [db]
            try:
                stats = m.QoderMonitor()._ide_stats(0)
            finally:
                m.QODER_DBS = old

            self.assertEqual(stats["s1"].tokens, 150.0)
            self.assertEqual(stats["s1"].input_tokens, 400.0)
            self.assertEqual(stats["s1"].cache_tokens, 100.0)
            self.assertEqual(stats["s1"].calls, 2)
            self.assertEqual(stats["s1"].title, "IDE session title")

    def test_qoder_ide_tokens_override_transcript_estimate(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            db = folder / "local.db"
            conn = sqlite3.connect(db)
            conn.execute(
                "create table chat_message(session_id text, role text, "
                "token_info text, gmt_create integer)"
            )
            conn.execute(
                "create table chat_session(session_id text, session_title text)"
            )
            conn.execute("insert into chat_session values('s1','IDE exact title')")
            conn.execute(
                "insert into chat_message values('s1','assistant',?,1000)",
                (json.dumps({"completion_tokens": 150}),),
            )
            conn.commit()
            conn.close()

            root = folder / "projects" / "p"
            root.mkdir(parents=True)
            transcript = root / "s1.jsonl"
            transcript.write_text(
                "\n".join(
                    json.dumps(row)
                    for row in [
                        {
                            "type": "user",
                            "timestamp": 1000,
                            "message": {
                                "role": "user",
                                "content": [{"type": "text", "text": "prompt"}],
                            },
                        },
                        {
                            "type": "assistant",
                            "timestamp": 2000,
                            "message": {
                                "id": "m1",
                                "stop_reason": "end_turn",
                                "content": [{"type": "text", "text": "x" * 100}],
                            },
                        },
                    ]
                ),
                encoding="utf-8",
            )

            old_roots, old_dbs = m.QODER_ROOTS, m.QODER_DBS
            m.QODER_ROOTS = [folder / "projects"]
            m.QODER_DBS = [db]
            m.QODER_FILE_CACHE.clear()
            try:
                stats = m.QoderMonitor().session_stats(0)
            finally:
                m.QODER_ROOTS = old_roots
                m.QODER_DBS = old_dbs
                m.QODER_FILE_CACHE.clear()

            stat = next(item for item in stats if item.session_id == "s1")
            self.assertEqual(stat.tokens, 150.0)
            self.assertEqual(stat.title, "IDE exact title")
            self.assertFalse(stat.approximate)
            self.assertIsNotNone(stat.tps)

    def test_qoder_turn_closes_at_next_prompt_and_derives_title(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "session.jsonl"
            records = [
                {
                    "type": "user",
                    "timestamp": 1000,
                    "message": {
                        "role": "user",
                        "content": [{"type": "text", "text": "Fix cache warmup"}],
                    },
                },
                {
                    "type": "assistant",
                    "timestamp": 2000,
                    "message": {
                        "id": "m1",
                        "stop_reason": "tool_use",
                        "content": [{"type": "text", "text": "working"}],
                    },
                },
                {
                    "type": "user",
                    "timestamp": 3000,
                    "message": {
                        "role": "user",
                        "content": [{"type": "text", "text": "Interject"}],
                    },
                },
                {
                    "type": "assistant",
                    "timestamp": 4000,
                    "message": {
                        "id": "m2",
                        "stop_reason": "tool_use",
                        "content": [{"type": "text", "text": "still working"}],
                    },
                },
            ]
            path.write_text(
                "\n".join(json.dumps(row) for row in records), encoding="utf-8"
            )
            monitor = m.QoderMonitor()
            monitor._parse(path)
            self.assertEqual(monitor.session_title, "Fix cache warmup")
            self.assertEqual(len(monitor.history_values), 1)


class HistoryTrackTests(unittest.TestCase):
    def test_first_session_has_no_boundary(self):
        track = m.HistoryTrack(limit=24)
        track.push("s1", (10.0, 20.0))
        self.assertEqual(track.points(), [(10.0, False), (20.0, False)])

    def test_new_session_keeps_old_points_and_marks_boundary(self):
        track = m.HistoryTrack(limit=24)
        track.push("s1", (10.0, 20.0, 30.0))
        track.push("s2", (40.0, 50.0))
        self.assertEqual(
            track.points(),
            [
                (10.0, False),
                (20.0, False),
                (30.0, False),
                (40.0, True),
                (50.0, False),
            ],
        )

    def test_same_session_growth_does_not_duplicate_or_move_boundary(self):
        track = m.HistoryTrack(limit=24)
        track.push("s1", (10.0, 20.0))
        track.push("s2", (40.0,))
        track.push("s2", (40.0, 50.0))
        self.assertEqual(
            track.points(),
            [(10.0, False), (20.0, False), (40.0, True), (50.0, False)],
        )

    def test_limit_drops_oldest_points_and_keeps_boundary(self):
        track = m.HistoryTrack(limit=4)
        track.push("s1", (1.0, 2.0, 3.0))
        track.push("s2", (4.0, 5.0))
        self.assertEqual(
            track.points(),
            [(2.0, False), (3.0, False), (4.0, True), (5.0, False)],
        )
        track.push("s3", (6.0,))
        self.assertEqual(
            track.points(),
            [(3.0, False), (4.0, True), (5.0, False), (6.0, True)],
        )

    def test_new_session_without_turns_keeps_previous_curve(self):
        track = m.HistoryTrack(limit=24)
        track.push("s1", (10.0, 20.0))
        track.push("s2", ())
        self.assertEqual(track.points(), [(10.0, False), (20.0, False)])



class SettingsTests(unittest.TestCase):
    def test_hidden_clients_round_trip_ignores_unknown_names(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            m.save_hidden_clients({"MiMo", "Nope"}, path)
            self.assertEqual(m.load_hidden_clients(path), {"MiMo"})

    def test_missing_or_invalid_settings_show_everything(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            self.assertEqual(m.load_hidden_clients(path), set())
            path.write_text("{not json", encoding="utf-8")
            self.assertEqual(m.load_hidden_clients(path), set())


class WorkBuddyBusyTests(unittest.TestCase):
    def test_long_tool_call_keeps_the_row_blinking(self):
        """Transcript and sessions.last_activity_at both go quiet while a tool
        runs; only the session workspace directory keeps moving."""

        import json
        import os
        import sqlite3

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            projects = root / "projects" / "proj"
            projects.mkdir(parents=True)
            sid = "s-1"
            transcript = projects / f"{sid}.jsonl"
            old = m.now_ms() - 400_000
            events = [
                {"type": "message", "role": "user", "timestamp": old},
                {
                    "type": "function_call",
                    "timestamp": old + 1000,
                    "message": {"usage": {"output_tokens": 100, "input_tokens": 10}},
                },
                {"type": "function_call_result", "timestamp": old + 2000},
            ]
            transcript.write_text(chr(10).join(json.dumps(x) for x in events), encoding="utf-8")
            past = transcript.stat().st_atime - 400
            os.utime(transcript, (past, past))

            workspace = root / "workspace" / "sessions" / sid
            workspace.mkdir(parents=True)
            marker = workspace / "modify_backup"
            marker.mkdir()
            (marker / "1.a.txt").write_text("x", encoding="utf-8")

            db = root / "workbuddy.db"
            conn = sqlite3.connect(db)
            conn.execute(
                "create table sessions(id text primary key, title text, custom_title text, "
                "status text, created_at integer, updated_at integer, last_activity_at integer)"
            )
            conn.execute(
                "insert into sessions values(?,?,?,?,?,?,?)",
                (sid, "跑长命令", None, "working", old, old, old),
            )
            conn.commit()
            conn.close()

            old_root, old_db = m.WORKBUDDY_ROOT, m.WORKBUDDY_DB
            m.WORKBUDDY_ROOT = projects.parent
            m.WORKBUDDY_DB = db
            try:
                reading = m.WorkBuddyMonitor().poll()
                stats = m.WorkBuddyMonitor().session_stats(0)
            finally:
                m.WORKBUDDY_ROOT = old_root
                m.WORKBUDDY_DB = old_db

            self.assertTrue(reading.generating)
            self.assertEqual([row.title for row in stats], ["跑长命令"])
            self.assertGreater(stats[0].tokens, 0)


class CodexMonitorTests(unittest.TestCase):
    @staticmethod
    def _stamp(seconds):
        from datetime import datetime, timezone

        return datetime.fromtimestamp(seconds, timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )

    def _rollout(
        self,
        folder,
        name,
        records,
        turn="t1",
        tokens=100,
        cached=200,
        start=1_800_000_000,
    ):
        path = Path(folder) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            {
                "timestamp": self._stamp(start),
                "type": "session_meta",
                "payload": {"id": path.stem},
            },
            {
                "timestamp": self._stamp(start),
                "type": "event_msg",
                "payload": {
                    "type": "task_started",
                    "turn_attribution": {"turn_id": turn},
                },
            },
        ]
        rows.extend(records)
        path.write_text(
            "\n".join(json.dumps(row) for row in rows), encoding="utf-8"
        )
        return path

    def test_codex_output_already_contains_reasoning_and_excludes_tool_time(self):
        with tempfile.TemporaryDirectory() as folder:
            base = 1_800_000_000
            path = self._rollout(
                folder,
                "sessions/rollout-a.jsonl",
                [
                    {
                        "timestamp": self._stamp(base + 2),
                        "type": "token_usage_record",
                        "payload": {
                            "turn_id": "t1",
                            "usage": {
                                "input_tokens": 1000,
                                "cached_input_tokens": 200,
                                "output_tokens": 100,
                                "reasoning_output_tokens": 40,
                            },
                        },
                    },
                    {
                        "timestamp": self._stamp(base + 5),
                        "type": "response_item",
                        "payload": {"type": "custom_tool_call_output"},
                    },
                    {
                        "timestamp": self._stamp(base + 8),
                        "type": "token_usage_record",
                        "payload": {
                            "turn_id": "t1",
                            "usage": {
                                "input_tokens": 1000,
                                "cached_input_tokens": 200,
                                "output_tokens": 100,
                            },
                        },
                    },
                    {
                        "timestamp": self._stamp(base + 8),
                        "type": "event_msg",
                        "payload": {"type": "task_complete", "turn_id": "t1"},
                    },
                ],
            )
            monitor = m.CodexMonitor()
            monitor._parse(path)
            # 100 + 100, not 100+40 twice
            self.assertEqual(monitor.session_tokens, 200.0)
            self.assertEqual(monitor.session_input, 1600.0)
            self.assertEqual(monitor.session_cache, 400.0)
            # 2s + 3s; the tool call in between is not model time. One row is
            # one turn, so the sparkline point is the turn's aggregate TPS.
            self.assertEqual(monitor.session_ms, 5000)
            self.assertEqual(monitor.history_values, [40.0])

    def test_codex_open_turn_shows_live_tps_even_when_mtime_is_stale(self):
        with tempfile.TemporaryDirectory() as folder:
            base = time.time() - 3
            path = self._rollout(
                folder,
                "sessions/rollout-b.jsonl",
                [
                    {
                        "timestamp": self._stamp(base + 2),
                        "type": "token_usage_record",
                        "payload": {
                            "turn_id": "t1",
                            "usage": {"output_tokens": 100},
                        },
                    }
                ],
                start=base,
            )
            old_roots = m.CODEX_ROOTS
            m.CODEX_ROOTS = [Path(folder) / "sessions"]
            m.CODEX_STATE_CACHE.clear()
            m.CODEX_FILE_CACHE.clear()
            try:
                reading = m.CodexMonitor().poll()
                self.assertTrue(reading.generating)
                self.assertTrue(reading.live)
                self.assertAlmostEqual(reading.tps, 50.0, places=1)
                self.assertIn("进行中", reading.note)

                import os

                past = path.stat().st_mtime - 400
                os.utime(path, (past, past))
                reading = m.CodexMonitor().poll()
                self.assertTrue(reading.generating)
                self.assertAlmostEqual(reading.tps, 50.0, places=1)
            finally:
                m.CODEX_ROOTS = old_roots
                m.CODEX_STATE_CACHE.clear()
                m.CODEX_FILE_CACHE.clear()

    def test_codex_open_turn_stops_blinking_when_events_are_stale(self):
        with tempfile.TemporaryDirectory() as folder:
            base = time.time() - 400
            self._rollout(
                folder,
                "sessions/rollout-c.jsonl",
                [
                    {
                        "timestamp": self._stamp(base + 2),
                        "type": "token_usage_record",
                        "payload": {
                            "turn_id": "t1",
                            "usage": {"output_tokens": 100},
                        },
                    }
                ],
                start=base,
            )
            old_roots = m.CODEX_ROOTS
            m.CODEX_ROOTS = [Path(folder) / "sessions"]
            m.CODEX_STATE_CACHE.clear()
            m.CODEX_FILE_CACHE.clear()
            try:
                reading = m.CodexMonitor().poll()
                self.assertFalse(reading.generating)
                self.assertIsNone(reading.tps)
            finally:
                m.CODEX_ROOTS = old_roots
                m.CODEX_STATE_CACHE.clear()
                m.CODEX_FILE_CACHE.clear()

    def test_codex_child_thread_folds_into_parent(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            sessions = folder / "sessions"
            base = 1_800_000_000
            root = self._rollout(
                sessions,
                "rollout-root.jsonl",
                [
                    {
                        "timestamp": self._stamp(base + 2),
                        "type": "token_usage_record",
                        "payload": {
                            "turn_id": "t1",
                            "usage": {"output_tokens": 100},
                        },
                    },
                    {
                        "timestamp": self._stamp(base + 2),
                        "type": "event_msg",
                        "payload": {"type": "task_complete", "turn_id": "t1"},
                    },
                ],
            )
            child = self._rollout(
                sessions,
                "rollout-child.jsonl",
                [
                    {
                        "timestamp": self._stamp(base + 4),
                        "type": "token_usage_record",
                        "payload": {
                            "turn_id": "t2",
                            "usage": {"output_tokens": 100},
                        },
                    },
                    {
                        "timestamp": self._stamp(base + 4),
                        "type": "event_msg",
                        "payload": {"type": "task_complete", "turn_id": "t2"},
                    },
                ],
                turn="t2",
            )
            db = folder / "state_5.sqlite"
            conn = sqlite3.connect(db)
            conn.execute(
                "create table threads(id text primary key, rollout_path text, "
                "name text, title text, first_user_message text, "
                "updated_at_ms integer, updated_at integer, tokens_used integer)"
            )
            conn.execute(
                "create table thread_spawn_edges(parent_thread_id text, "
                "child_thread_id text)"
            )
            conn.execute(
                "insert into threads values('rollout-root',?,?,?,?,0,0,0)",
                (str(root), "root", "", ""),
            )
            conn.execute(
                "insert into threads values('rollout-child',?,?,?,?,0,0,0)",
                (str(child), "child", "", ""),
            )
            conn.execute(
                "insert into thread_spawn_edges values('rollout-root','rollout-child')"
            )
            conn.commit()
            conn.close()
            import os

            os.utime(child, None)

            old_roots = m.CODEX_ROOTS
            m.CODEX_ROOTS = [sessions]
            m.CODEX_STATE_CACHE.clear()
            m.CODEX_FILE_CACHE.clear()
            try:
                reading = m.CodexMonitor().poll()
            finally:
                m.CODEX_ROOTS = old_roots
                m.CODEX_STATE_CACHE.clear()
                m.CODEX_FILE_CACHE.clear()
            self.assertIn("2 turns", reading.note)
            self.assertAlmostEqual(reading.tps, 200 / 6.0, places=3)


    def test_codex_stats_dedupe_forked_history(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            sessions = folder / "sessions"
            base = 1_800_000_000
            parent = self._rollout(
                sessions,
                "rollout-parent.jsonl",
                [
                    {
                        "timestamp": self._stamp(base + 2),
                        "type": "token_usage_record",
                        "payload": {
                            "turn_id": "t1",
                            "response_id": "resp-shared",
                            "usage": {"output_tokens": 100},
                        },
                    },
                    {
                        "timestamp": self._stamp(base + 2),
                        "type": "event_msg",
                        "payload": {"type": "task_complete", "turn_id": "t1"},
                    },
                ],
            )
            child = sessions / "rollout-child.jsonl"
            child.write_text(
                "\n".join(
                    json.dumps(row)
                    for row in [
                        {
                            "timestamp": self._stamp(base),
                            "type": "session_meta",
                            "payload": {
                                "id": "rollout-child",
                                "forked_from_id": "rollout-parent",
                            },
                        },
                        {
                            "timestamp": self._stamp(base),
                            "type": "event_msg",
                            "payload": {
                                "type": "task_started",
                                "turn_attribution": {"turn_id": "t1"},
                            },
                        },
                        {
                            "timestamp": self._stamp(base + 2),
                            "type": "token_usage_record",
                            "payload": {
                                "turn_id": "t1",
                                "response_id": "resp-shared",
                                "usage": {"output_tokens": 100},
                            },
                        },
                        {
                            "timestamp": self._stamp(base + 4),
                            "type": "token_usage_record",
                            "payload": {
                                "turn_id": "t1",
                                "response_id": "resp-new",
                                "usage": {"output_tokens": 50},
                            },
                        },
                        {
                            "timestamp": self._stamp(base + 4),
                            "type": "event_msg",
                            "payload": {"type": "task_complete", "turn_id": "t1"},
                        },
                    ]
                ),
                encoding="utf-8",
            )
            import os

            past = parent.stat().st_mtime - 10
            os.utime(parent, (past, past))

            old_roots = m.CODEX_ROOTS
            m.CODEX_ROOTS = [sessions]
            m.CODEX_STATE_CACHE.clear()
            m.CODEX_FILE_CACHE.clear()
            try:
                stats = m.CodexMonitor().session_stats(0)
            finally:
                m.CODEX_ROOTS = old_roots
                m.CODEX_STATE_CACHE.clear()
                m.CODEX_FILE_CACHE.clear()
            self.assertEqual(len(stats), 1)
            self.assertEqual(stats[0].tokens, 150.0)
            self.assertEqual(stats[0].calls, 2)
            self.assertEqual(stats[0].subagents, 1)


def _pb_varint(value):
    out = b""
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out += bytes([byte | 0x80])
        else:
            return out + bytes([byte])


def _pb_key(number, wire):
    return _pb_varint((number << 3) | wire)


def _pb_message(number, payload):
    return _pb_key(number, 2) + _pb_varint(len(payload)) + payload


def _pb_varint_field(number, value):
    return _pb_key(number, 0) + _pb_varint(value)


def _pb_duration(ms):
    seconds, millis = divmod(ms, 1000)
    return _pb_varint_field(1, seconds) + _pb_varint_field(2, millis * 1_000_000)


def _generation_ref(index):
    return _pb_message(20, _pb_varint_field(3, index))


def _generation_timing(first_ms, streaming_ms):
    response = _pb_message(11, _pb_duration(first_ms)) + _pb_message(
        12, _pb_duration(streaming_ms)
    )
    return _pb_message(1, response)


def _timing_db(root, cid, timings):
    folder = root / "conversations"
    folder.mkdir(exist_ok=True)
    conn = sqlite3.connect(folder / f"{cid}.db")
    conn.execute(
        "create table steps(idx integer primary key, step_type integer, metadata blob)"
    )
    conn.execute("create table gen_metadata(idx integer primary key, data blob)")
    for generation, (step, first_ms, streaming_ms) in enumerate(timings):
        conn.execute(
            "insert into steps values(?,15,?)", (step, _generation_ref(generation))
        )
        conn.execute(
            "insert into gen_metadata values(?,?)",
            (generation, _generation_timing(first_ms, streaming_ms)),
        )
    conn.commit()
    conn.close()


class AntigravityMonitorTests(unittest.TestCase):
    @staticmethod
    def _iso(seconds):
        from datetime import datetime, timezone

        return datetime.fromtimestamp(seconds, timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )

    def _transcript(self, root, cid, rows):
        path = (
            root
            / "brain"
            / cid
            / ".system_generated"
            / "logs"
            / "transcript_full.jsonl"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "\n".join(json.dumps(row) for row in rows), encoding="utf-8"
        )
        return path

    def _setup(self, root, conversations, titles):
        db = root / "conversation_summaries.db"
        conn = sqlite3.connect(db)
        conn.execute(
            "create table conversation_summaries(conversation_id text primary key, "
            "title text, parent_conversation_id text, status text, "
            "not_fully_idle numeric, agent_name text, last_modified_time datetime)"
        )
        for cid, parent, status, title, agent, updated in conversations:
            conn.execute(
                "insert into conversation_summaries values(?,?,?,?,?,?,?)",
                (cid, title, parent, status, 0, agent, updated),
            )
        conn.commit()
        conn.close()
        return titles

    def test_antigravity_uses_provider_tokens_and_native_timing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            base = 1_800_000_000
            path = self._transcript(
                root,
                "c1",
                [
                    {
                        "step_index": 0,
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": self._iso(base),
                    },
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": self._iso(base + 2),
                        "input_tokens": 1000,
                        "cache_read_tokens": 200,
                        "output_tokens": 100,
                        "model": "gemini-x",
                    },
                ],
            )
            _timing_db(root, "c1", [(1, 1000, 3000)])
            self._setup(
                root,
                [("c1", "", "CASCADE_RUN_STATUS_IDLE", "AG 会话", "", self._iso(base + 6))],
                {},
            )

            old = m.ANTIGRAVITY_ROOT
            m.ANTIGRAVITY_ROOT = root
            m.ANTIGRAVITY_SUMMARY_CACHE.clear()
            m.ANTIGRAVITY_TIMING_CACHE.clear()
            m.ANTIGRAVITY_FILE_CACHE.clear()
            try:
                monitor = m.AntigravityMonitor()
                monitor._parse(path)
            finally:
                m.ANTIGRAVITY_ROOT = old
                m.ANTIGRAVITY_SUMMARY_CACHE.clear()
                m.ANTIGRAVITY_TIMING_CACHE.clear()
                m.ANTIGRAVITY_FILE_CACHE.clear()

            self.assertEqual(monitor.session_tokens, 100.0)
            self.assertEqual(monitor.session_input, 1000.0)
            self.assertEqual(monitor.session_cache, 200.0)
            self.assertEqual(monitor.session_ms, 4000)
            self.assertEqual(monitor.history_values, [25.0])
            self.assertEqual(monitor.session_title, "AG 会话")

    def test_antigravity_latest_record_wins_and_checkpoint_is_ignored(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            base = 1_800_000_000
            path = self._transcript(
                root,
                "c1",
                [
                    {
                        "step_index": 0,
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": self._iso(base),
                    },
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": self._iso(base),
                        "output_tokens": 100,
                        "tool_calls": [{"name": "x"}],
                    },
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": self._iso(base),
                        "output_tokens": 120,
                        "tool_calls": [{"name": "x"}],
                    },
                    {
                        "step_index": 2,
                        "type": "CHECKPOINT",
                        "status": "DONE",
                        "created_at": self._iso(base + 2),
                        "output_tokens": 500,
                    },
                    {
                        "step_index": 3,
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": self._iso(base + 2),
                        "output_tokens": 50,
                    },
                ],
            )
            _timing_db(root, "c1", [(1, 1000, 1000), (3, 500, 500)])
            self._setup(
                root,
                [("c1", "", "CASCADE_RUN_STATUS_IDLE", "AG 会话", "", self._iso(base + 3))],
                {},
            )

            old = m.ANTIGRAVITY_ROOT
            m.ANTIGRAVITY_ROOT = root
            m.ANTIGRAVITY_SUMMARY_CACHE.clear()
            m.ANTIGRAVITY_TIMING_CACHE.clear()
            m.ANTIGRAVITY_FILE_CACHE.clear()
            try:
                monitor = m.AntigravityMonitor()
                monitor._parse(path)
            finally:
                m.ANTIGRAVITY_ROOT = old
                m.ANTIGRAVITY_SUMMARY_CACHE.clear()
                m.ANTIGRAVITY_TIMING_CACHE.clear()
                m.ANTIGRAVITY_FILE_CACHE.clear()

            # The duplicate step 1 is replaced by its latest record; CHECKPOINT
            # has tokens but is not a model request.
            self.assertEqual(monitor.session_tokens, 170.0)
            self.assertEqual(monitor.session_calls, 2)
            self.assertEqual(monitor.session_ms, 3000)
            self.assertEqual(monitor.history_values, [170 / 3])

    def test_antigravity_agent_conversations_fold_into_parent(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            base = 1_800_000_000
            parent_rows = [
                {
                    "step_index": 0,
                    "type": "USER_INPUT",
                    "status": "DONE",
                    "created_at": self._iso(base),
                },
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": self._iso(base),
                    "output_tokens": 100,
                    "tool_calls": [{"name": "x"}],
                },
                {
                    "step_index": 2,
                    "type": "GENERIC",
                    "status": "DONE",
                    "created_at": self._iso(base + 5),
                },
                {
                    "step_index": 3,
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": self._iso(base + 5),
                    "output_tokens": 50,
                },
            ]
            child_rows = [
                {
                    "step_index": 0,
                    "type": "USER_INPUT",
                    "status": "DONE",
                    "created_at": self._iso(base),
                },
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "created_at": self._iso(base),
                    "output_tokens": 100,
                },
            ]
            parent_path = self._transcript(root, "c1", parent_rows)
            child_path = self._transcript(root, "c2", child_rows)
            _timing_db(root, "c2", [(1, 1000, 1000)])
            self._setup(
                root,
                [
                    ("c1", "", "CASCADE_RUN_STATUS_IDLE", "parent task", "", self._iso(base + 8)),
                    ("c2", "c1", "CASCADE_RUN_STATUS_IDLE", "", "image-generator", self._iso(base + 3)),
                ],
                {},
            )
            import os

            os.utime(parent_path, None)
            os.utime(child_path, None)

            old = m.ANTIGRAVITY_ROOT
            m.ANTIGRAVITY_ROOT = root
            m.ANTIGRAVITY_SUMMARY_CACHE.clear()
            m.ANTIGRAVITY_TIMING_CACHE.clear()
            m.ANTIGRAVITY_FILE_CACHE.clear()
            try:
                reading = m.AntigravityMonitor().poll()
                stats = m.AntigravityMonitor().session_stats(0)
            finally:
                m.ANTIGRAVITY_ROOT = old
                m.ANTIGRAVITY_SUMMARY_CACHE.clear()
                m.ANTIGRAVITY_TIMING_CACHE.clear()
                m.ANTIGRAVITY_FILE_CACHE.clear()

            self.assertIn("2 turns", reading.note)
            self.assertAlmostEqual(reading.tps, 250 / 9.5, places=3)
            self.assertEqual(len(stats), 1)
            self.assertEqual(stats[0].session_id, "c1")
            self.assertEqual(stats[0].subagents, 1)
            self.assertAlmostEqual(stats[0].tokens, 250.0)

    def test_antigravity_running_step_blinks_only_while_fresh(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            base = 1_800_000_000
            path = self._transcript(
                root,
                "c1",
                [
                    {
                        "step_index": 0,
                        "type": "USER_INPUT",
                        "status": "DONE",
                        "created_at": self._iso(base),
                    },
                    {
                        "step_index": 1,
                        "type": "PLANNER_RESPONSE",
                        "status": "DONE",
                        "created_at": self._iso(base),
                        "output_tokens": 10,
                        "tool_calls": [{"name": "wait"}],
                    },
                    {
                        "step_index": 2,
                        "type": "GENERIC",
                        "status": "RUNNING",
                        "created_at": self._iso(base + 1),
                    },
                ],
            )
            old = m.ANTIGRAVITY_ROOT
            m.ANTIGRAVITY_ROOT = root
            m.ANTIGRAVITY_SUMMARY_CACHE.clear()
            m.ANTIGRAVITY_TIMING_CACHE.clear()
            m.ANTIGRAVITY_FILE_CACHE.clear()
            try:
                import os

                reading = m.AntigravityMonitor().poll()
                self.assertTrue(reading.generating)
                self.assertIsNone(reading.tps)

                past = path.stat().st_mtime - 400
                os.utime(path, (past, past))
                reading = m.AntigravityMonitor().poll()
                self.assertFalse(reading.generating)
            finally:
                m.ANTIGRAVITY_ROOT = old
                m.ANTIGRAVITY_SUMMARY_CACHE.clear()
                m.ANTIGRAVITY_TIMING_CACHE.clear()
                m.ANTIGRAVITY_FILE_CACHE.clear()


if __name__ == "__main__":
    unittest.main()
