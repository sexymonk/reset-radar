"""Unit tests for ResetRadar using purely synthetic accounts (zero personal data)."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from reset_radar.analyzer import classify_color, reconcile_announcements_and_conflicts, upsert_quota_window
from reset_radar.collectors import _fetch_community_trackers, collect_codex, make_window_id
from reset_radar.db import connect_db, log_jsonl, store_evidence
from reset_radar.engine import build_dashboard_snapshot, cleanup_completed_items, load_config
from reset_radar.notifier import evaluate_and_notify
from reset_radar.security import configure_security, is_excluded_obj
from reset_radar.timeutil import extract_announcement_time, is_stale_announcement, iso_utc


class ResetRadarTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp.name)
        self.db_path = self.tmp_dir / "test.sqlite3"
        self.events_path = self.tmp_dir / "events.jsonl"
        self.cfg_path = self.tmp_dir / "config.json"
        base_cfg = load_config(Path(__file__).resolve().parent.parent / "config.example.json")
        base_cfg["excluded_keywords"] = ["ExcludedTool", "BlockedHub"]
        base_cfg["account_aliases"] = {"alice@example.com": "Main"}
        self.cfg_path.write_text(json.dumps(base_cfg), encoding="utf-8")
        self.cfg = load_config(self.cfg_path)
        self.conn = connect_db(self.db_path)
        self.sent: list[dict] = []

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()
        configure_security([], {})

    def _sender(self, title: str, subtitle: str, body: str) -> tuple[bool, str]:
        self.sent.append({"title": title, "subtitle": subtitle, "body": body})
        return True, "ok"

    def test_01_relative_tomorrow_announcement(self) -> None:
        now = datetime(2026, 12, 20, 0, 15, 0, tzinfo=timezone.utc)
        pub_utc = "2026-12-20T00:00:00Z"
        text = "Codex global usage limits will reset tomorrow at 9am PT!"
        ti = extract_announcement_time(text, pub_utc, default_author_tz="PT")
        self.assertEqual(ti["time_kind"], "relative")
        self.assertEqual(ti["announced_reset_at_utc"], "2026-12-20T17:00:00Z")

        eid = store_evidence(self.conn, kind="public_announcement", agent="Codex", source_name="X", source_url="https://x.com/thsottiaux/status/1", payload={"text": text}, captured_at_utc=pub_utc)
        self.conn.execute(
            """INSERT INTO announcements(
                 announcement_id, agent, account_scope, quota_type, quota_type_label, author, text,
                 source_name, source_priority, source_url, published_at_utc, original_timezone,
                 time_kind, is_relative, raw_time_phrase, relative_explanation,
                 announced_reset_at_utc, predicted_reset_at_utc, credibility, evidence_count,
                 independent_sources, status, evidence_id, is_simulated, first_seen_at_utc, updated_at_utc
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "ann_rel_1", "Codex", "global", "x_global_manual_reset", "X 公告全局手动重置", "@thsottiaux", text,
                "X", 2, "https://x.com/thsottiaux/status/1", pub_utc, ti["original_timezone"],
                ti["time_kind"], 1, ti["raw_time_phrase"], ti["relative_explanation"],
                ti["announced_reset_at_utc"], ti["announced_reset_at_utc"], "high", 1,
                "[]", "announced", eid, 1, pub_utc, pub_utc,
            ),
        )
        evaluate_and_notify(self.conn, now=now, sender=self._sender, events_path=self.events_path)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("2026-12-21 01:00:00 +08:00", self.sent[0]["body"])

    def test_02_color_rules_and_countdown_alerts(self) -> None:
        now = datetime(2026, 12, 20, 1, 30, 0, tzinfo=timezone.utc)
        self.assertEqual(classify_color(read_status="ok", has_conflict=False, actual_reset_confirmed=False, primary_reset_utc=iso_utc(now + timedelta(minutes=30)), now=now)[0], "red")
        self.assertEqual(classify_color(read_status="ok", has_conflict=False, actual_reset_confirmed=False, primary_reset_utc=iso_utc(now + timedelta(hours=3)), now=now)[0], "orange")
        self.assertEqual(classify_color(read_status="ok", has_conflict=False, actual_reset_confirmed=False, primary_reset_utc=iso_utc(now + timedelta(hours=12)), now=now)[0], "yellow")
        self.assertEqual(classify_color(read_status="ok", has_conflict=False, actual_reset_confirmed=True, primary_reset_utc=iso_utc(now + timedelta(days=5)), now=now)[0], "green")
        self.assertEqual(classify_color(read_status="error", has_conflict=False, actual_reset_confirmed=False, primary_reset_utc=None, now=now)[0], "gray")
        self.assertEqual(classify_color(read_status="ok", has_conflict=True, actual_reset_confirmed=False, primary_reset_utc=iso_utc(now + timedelta(days=5)), now=now)[0], "purple")

    def test_03_conflict_detection_never_merges_pools(self) -> None:
        now = datetime(2026, 12, 20, 0, 15, 0, tzinfo=timezone.utc)
        wid = make_window_id("Codex", "codex-alice", "Pro", "codex_weekly_official")
        upsert_quota_window(
            self.conn,
            {
                "window_id": wid, "agent": "Codex", "account_id": "codex-alice", "account_masked": "al***ce@example.com (Main)",
                "model_group": "Pro 周额度", "quota_type": "codex_weekly_official", "quota_type_label": "Codex 周额度",
                "remaining_pct": 40.0, "last_read_at_utc": iso_utc(now), "official_reset_at_utc": "2026-12-27T00:00:00Z",
                "original_timezone": "UTC", "source_name": "Codex Local CLI", "credibility": "official", "read_status": "ok", "is_simulated": 1,
            },
            now=now, events_path=self.events_path,
        )
        self.conn.execute(
            """INSERT INTO announcements(
                 announcement_id, agent, account_scope, quota_type, quota_type_label, author, text,
                 source_name, source_priority, source_url, published_at_utc, original_timezone,
                 time_kind, is_relative, raw_time_phrase, relative_explanation,
                 announced_reset_at_utc, predicted_reset_at_utc, credibility, evidence_count,
                 independent_sources, status, evidence_id, is_simulated, first_seen_at_utc, updated_at_utc
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "ann_conf_1", "Codex", "global", "x_global_manual_reset", "X 公告全局手动重置", "@thsottiaux",
                "Reset landing 2026-12-21 01:00 UTC", "NextReset", 2, "https://x.com/thsottiaux/status/2",
                "2026-12-20T00:00:00Z", "UTC", "absolute", 0, "2026-12-21 01:00 UTC", None,
                "2026-12-21T01:00:00Z", None, "high", 1, "[]", "announced", None, 1, "2026-12-20T00:00:00Z", "2026-12-20T00:00:00Z",
            ),
        )
        res = reconcile_announcements_and_conflicts(self.conn, self.cfg, now=now)
        self.assertEqual(res["open_conflicts"], 1)
        row = self.conn.execute("SELECT * FROM quota_windows WHERE window_id=?", (wid,)).fetchone()
        self.assertEqual(row["official_reset_at_utc"], "2026-12-27T00:00:00Z")
        self.assertEqual(row["x_announced_reset_at_utc"], "2026-12-21T01:00:00Z")
        self.assertEqual(row["has_conflict"], 1)

    def test_04_notification_deduplication(self) -> None:
        now = datetime(2026, 12, 20, 1, 30, 0, tzinfo=timezone.utc)
        wid = make_window_id("Antigravity", "agy-bob", "Gemini", "weekly_window")
        upsert_quota_window(
            self.conn,
            {
                "window_id": wid, "agent": "Antigravity", "account_id": "agy-bob", "account_masked": "bo***b@example.com",
                "model_group": "Gemini Models", "quota_type": "weekly_window", "quota_type_label": "Antigravity Gemini 周额度",
                "remaining_pct": 50.0, "last_read_at_utc": iso_utc(now), "official_reset_at_utc": iso_utc(now + timedelta(minutes=30)),
                "original_timezone": "UTC", "source_name": "agy CLI", "credibility": "official", "read_status": "ok", "is_simulated": 1,
            },
            now=now, events_path=self.events_path,
        )
        self.assertEqual(len(evaluate_and_notify(self.conn, now=now, sender=self._sender, events_path=self.events_path)), 1)
        self.assertEqual(len(evaluate_and_notify(self.conn, now=now + timedelta(minutes=5), sender=self._sender, events_path=self.events_path)), 0)

    def test_05_reset_confirmation_and_unconfirmed_anomaly(self) -> None:
        t0 = datetime(2026, 12, 20, 1, 50, 0, tzinfo=timezone.utc)
        wid = make_window_id("Antigravity", "agy-alice", "Claude", "weekly_window")
        base = {
            "window_id": wid, "agent": "Antigravity", "account_id": "agy-alice", "account_masked": "al***ce@example.com",
            "model_group": "Claude/GPT", "quota_type": "weekly_window", "quota_type_label": "周额度",
            "original_timezone": "UTC", "source_name": "agy CLI", "credibility": "official", "read_status": "ok", "is_simulated": 1,
        }
        upsert_quota_window(self.conn, {**base, "remaining_pct": 10.0, "last_read_at_utc": iso_utc(t0), "official_reset_at_utc": "2026-12-20T02:00:00Z"}, now=t0, events_path=self.events_path)
        t1 = datetime(2026, 12, 20, 2, 20, 0, tzinfo=timezone.utc)
        r1 = upsert_quota_window(self.conn, {**base, "remaining_pct": 10.0, "last_read_at_utc": iso_utc(t1), "official_reset_at_utc": "2026-12-20T02:00:00Z"}, now=t1, events_path=self.events_path)
        self.assertTrue(r1["newly_unconfirmed"])
        t2 = datetime(2026, 12, 20, 2, 25, 0, tzinfo=timezone.utc)
        r2 = upsert_quota_window(self.conn, {**base, "remaining_pct": 100.0, "last_read_at_utc": iso_utc(t2), "official_reset_at_utc": "2026-12-27T02:00:00Z"}, now=t2, events_path=self.events_path)
        self.assertTrue(r2["newly_confirmed"])
        self.assertTrue(is_stale_announcement("2026-12-10T00:00:00Z", "2026-12-11T00:00:00Z", max_post_age_hours=72, now=t2))

    def test_06_graceful_cli_absence_and_read_failure(self) -> None:
        with mock.patch("reset_radar.collectors._magpie_bin", return_value=None):
            self.assertEqual(collect_codex(self.conn, self.cfg), [])
        with mock.patch("reset_radar.collectors._magpie_bin", return_value="/usr/bin/magpie"), \
             mock.patch("reset_radar.collectors._run_json_cmd", return_value=(None, "CLI timeout", 30000)):
            recs = collect_codex(self.conn, self.cfg)
            self.assertEqual(len(recs), 1)
            self.assertEqual(recs[0]["read_status"], "error")
            self.assertIsNone(recs[0]["remaining_pct"])

    def test_07_completed_reset_auto_cleanup(self) -> None:
        now = datetime(2026, 12, 20, 0, 50, 0, tzinfo=timezone.utc)
        wid = make_window_id("Codex", "codex-alice", "Pro", "codex_weekly_official")
        upsert_quota_window(
            self.conn,
            {
                "window_id": wid, "agent": "Codex", "account_id": "codex-alice", "account_masked": "al***ce@example.com",
                "model_group": "Pro 周额度", "quota_type": "codex_weekly_official", "quota_type_label": "Codex 周额度",
                "remaining_pct": 96.0, "last_read_at_utc": iso_utc(now), "official_reset_at_utc": "2026-12-27T00:05:09Z",
                "original_timezone": "UTC", "source_name": "Codex CLI", "credibility": "official", "read_status": "ok", "is_simulated": 1,
            },
            now=now, events_path=self.events_path,
        )
        for aid, pub, tk, txt, rst in [
            ("ann_old", "2026-12-19T05:00:00Z", "absolute", "Reset tomorrow 4pm PST", "2026-12-20T00:00:00Z"),
            ("ann_done", "2026-12-19T22:21:11Z", "immediate", "Back to 100%.", "2026-12-19T22:21:11Z"),
        ]:
            self.conn.execute(
                """INSERT INTO announcements(
                     announcement_id, agent, account_scope, quota_type, quota_type_label, author, text,
                     source_name, source_priority, source_url, published_at_utc, original_timezone,
                     time_kind, is_relative, raw_time_phrase, relative_explanation,
                     announced_reset_at_utc, predicted_reset_at_utc, credibility, evidence_count,
                     independent_sources, status, evidence_id, is_simulated, first_seen_at_utc, updated_at_utc
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (aid, "Codex", "global", "x_global_manual_reset", "X 公告", "@thsottiaux", txt, "NextReset", 2, "https://x.com/thsottiaux/status/1", pub, "UTC", tk, 0, None, None, rst, None, "high", 1, "[]", "announced", None, 1, pub, pub),
            )
        res = reconcile_announcements_and_conflicts(self.conn, self.cfg, now=now)
        self.conn.commit()
        self.assertEqual(res["open_conflicts"], 0)
        self.assertEqual(res["archived_completed"], 2)
        snap = build_dashboard_snapshot(db_path=self.db_path, config_path=self.cfg_path, include_simulated=True, now=now)
        self.assertEqual(len(snap["sections"]["announced_unconfirmed"]["announcements"]), 0)

    def test_08_exclusion_and_privacy_scrubbing(self) -> None:
        self.assertTrue(is_excluded_obj({"agent": "ExcludedTool"}))
        self.assertFalse(log_jsonl({"agent": "BlockedHub", "msg": "drop"}, events_path=self.events_path))
        self.assertTrue(
            log_jsonl(
                {
                    "type": "audit", "account": "alice@example.com", "path": "/Users/alice/private",
                    "api_key": "sk-1234567890abcdefghijklmnop", "cookie": "sid=xyz",
                },
                events_path=self.events_path,
            )
        )
        raw = self.events_path.read_text(encoding="utf-8")
        self.assertNotIn("alice@example.com", raw)
        self.assertNotIn("/Users/alice", raw)
        self.assertNotIn("sk-1234567890abcdefghijklmnop", raw)
        self.assertNotIn("sid=xyz", raw)
        self.assertNotRegex(raw, re.compile(r"ExcludedTool|BlockedHub", re.I))

    def test_09_community_trackers_parsing(self) -> None:
        class FakeResp:
            def __init__(self, payload):
                self._p = payload
                self.text = payload if isinstance(payload, str) else json.dumps(payload)

            def raise_for_status(self):
                return None

            def json(self):
                return self._p

        fake_client = mock.MagicMock()
        fake_client.get.side_effect = [
            FakeResp({"events": [{"eventId": "ev1", "lifecycle": "scheduled", "verificationStatus": "primary_verified", "announcementAt": "2026-12-20T01:00:00Z", "expectedAt": "2026-12-21T00:00:00Z", "summary": {"zh": "Codex 计划重置"}, "sourceUrl": "https://x.com/thsottiaux/status/9"}]}),
            FakeResp({"data": {"active_watch": {"level": "elevated", "observed_at": "2026-12-19T00:00:00Z", "expires_at": "2026-12-25T00:00:00Z", "track_record": "7/8 hit"}}}),
        ]
        tr_cfg = {"community_trackers": [self.cfg["community_trackers"][0], self.cfg["community_trackers"][2]]}
        cands, _, errs = _fetch_community_trackers(fake_client, self.conn, tr_cfg, 10.0)
        self.assertEqual(errs, 0)
        self.assertEqual(len(cands), 2)
        self.assertEqual(cands[1]["override_time"]["time_kind"], "predicted")


if __name__ == "__main__":
    unittest.main()
