"""地点材料现场核验：预约、双方确认、换版排序、凭据隔离与签章对应。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Thread

from marketdesk import files, site_demo, terminal
from marketdesk.contracts import Refusal
from marketdesk.httpd import Server
from support import CASE, NOW, ORIGINAL, REPLACEMENT, Scenario

PHRASE_OLD = "test-field-phrase-old-0001"
PHRASE_NEW = "test-field-phrase-new-0002"
VISIT_OLD = "visit-site-old"
VISIT_NEW = "visit-site-new"
RACE_VISIT = "visit-site-race"


class SiteVisits(Scenario):
    def claim_rebuild(self, code=CASE):
        card = self.action("desk-clerk", "record-consultation", {"code": code, "topic": "rebuild"})
        return self.action("resident-alpha", "claim-consultation",
                           {"consultation": code, "claim_card": card["claim_card"]})

    def attach_site(self, doc=ORIGINAL, code=CASE):
        version = self.action("resident-alpha", "view-case", {"case": code})["version"]
        return self.action("resident-alpha", "attach-material", {
            "case": code, "version": version, "category": "site", "digest": doc,
        })

    def appoint(self, visit, version, phrase, *, reviewer="site-reviewer",
                scheduled=None, expires=None, request=None):
        now = self.clock()
        return self.action("resident-alpha", "create-site-visit", {
            "case": CASE, "version": version, "reviewer": reviewer, "visit": visit,
            "scheduled_at": now if scheduled is None else scheduled,
            "expires": now + 7200 if expires is None else expires,
            "phrase": phrase,
        }, request or f"req-appoint-{visit}")

    def confirm_visit(self, who, visit, phrase, request=None):
        return self.action(who, "confirm-site-visit", {"visit": visit, "phrase": phrase},
                           request or f"req-confirm-{visit}-{who}")

    def view_visit(self, who, visit, request=None):
        return self.action(who, "view-site-visit", {"visit": visit},
                           request or f"req-view-{visit}-{who}")

    def complete_other(self):
        self.complete("household", "house-reviewer", permit="permit-house", doc=ORIGINAL)
        self.complete("safety", "safety-reviewer", permit="permit-safety", doc=ORIGINAL)

    def test_full_visit_flow_binds_conclusion_and_certificate_to_same_appointment(self):
        self.claim_rebuild()
        self.complete_other()
        deposit = self.attach_site(ORIGINAL)
        appointed = self.appoint(VISIT_OLD, deposit["version"], PHRASE_OLD)
        self.assertEqual(appointed["state"], "open")
        self.assertEqual(appointed["permission"], VISIT_OLD)
        self.assertEqual(appointed["material_digest"], ORIGINAL)
        # 居民先确认一方。
        first = self.confirm_visit("resident-alpha", VISIT_OLD, PHRASE_OLD)
        self.assertEqual(first["party"], "resident")
        self.assertFalse(first["complete"])
        # 踏勘员再确认，双方齐备。
        second = self.action("site-reviewer", "confirm-site-visit",
                             {"visit": VISIT_OLD, "phrase": PHRASE_OLD}, "req-confirm-old-surveyor")
        self.assertEqual(second["party"], "surveyor")
        self.assertTrue(second["complete"])
        self.assertIsNotNone(second["completed_at"])
        # 同请求编号重试保留原结果；新请求重复确认幂等返回当前状态。
        replay = self.action("site-reviewer", "confirm-site-visit",
                             {"visit": VISIT_OLD, "phrase": PHRASE_OLD}, "req-confirm-old-surveyor")
        self.assertEqual(replay, second)
        repeat = self.confirm_visit("site-reviewer", VISIT_OLD, PHRASE_OLD, "repeat-confirm-new")
        self.assertTrue(repeat["complete"])
        # 踏勘员打开摘要并补交结论，结论与约访绑定。
        opened = self.view_grant("site-reviewer", VISIT_OLD)
        self.assertEqual(opened["digest"], ORIGINAL)
        finding = self.decide("site-reviewer", VISIT_OLD, ORIGINAL, request="site-conclusion-req")
        self.assertEqual(finding["visit"], VISIT_OLD)
        record = self.view_visit("resident-alpha", VISIT_OLD)
        self.assertEqual(record["state"], "concluded")
        self.assertEqual(record["finding"], finding["finding"])
        # 案件视图的地点项指向同次约访；协调员看不到摘要但能核对约访凭据。
        overview = self.state("resident-alpha")
        site_item = next(item for item in overview["items"] if item["category"] == "site")
        self.assertEqual(site_item["status"], "verified")
        self.assertEqual(site_item["visit"], VISIT_OLD)
        coordinator_visit = self.view_visit("desk-coordinator", VISIT_OLD)
        self.assertEqual(coordinator_visit["state"], "concluded")
        self.assertNotIn("material_digest", coordinator_visit)
        auditor_visit = self.view_visit("desk-auditor", VISIT_OLD)
        self.assertEqual(auditor_visit["finding"], finding["finding"])
        # 协调员出证：签章中的地点检查对应实际完成的同次核验。
        certificate = self.release("site-cert-full")
        checks = {item["category"]: item for item in certificate["payload"]["checks"]}
        self.assertEqual(set(checks), {"household", "site", "safety"})
        self.assertEqual(checks["site"]["visit"], VISIT_OLD)
        self.assertEqual(checks["site"]["visit_completed"], second["completed_at"])
        self.assertTrue(self.desk.verify(certificate)["valid"])
        findings = self.action("resident-alpha", "list-findings", {"case": CASE})
        site_finding = next(item for item in findings["items"] if item["category"] == "site")
        self.assertEqual(site_finding["visit"], VISIT_OLD)
        self.assertTrue(self.desk.inspect()["ok"])
        self.assertEqual(self.desk.inspect()["counts"]["site_visits"], 1)

    def test_one_party_confirmation_cannot_submit_conclusion_or_release_seal(self):
        self.claim_rebuild()
        self.attach_site(ORIGINAL)
        deposit_version = self.state()["version"]
        self.appoint(VISIT_OLD, deposit_version, PHRASE_OLD)
        self.confirm_visit("resident-alpha", VISIT_OLD, PHRASE_OLD)
        self.view_grant("site-reviewer", VISIT_OLD)
        self.error("visit_confirmation_incomplete", self.decide,
                   "site-reviewer", VISIT_OLD, ORIGINAL)
        self.assertEqual(self.action("resident-alpha", "list-findings", {"case": CASE})["items"], [])
        queue = self.action("desk-coordinator", "coordinator-queue", {})
        row = next(item for item in queue["items"] if item["case"] == CASE)
        site = next(item for item in row["categories"] if item["category"] == "site")
        self.assertTrue(site["site_visit"]["resident_confirmed"])
        self.assertFalse(site["site_visit"]["surveyor_confirmed"])
        self.assertFalse(row["ready_to_certify"])
        # 只有一方确认时，约访凭据仍显示 open。
        record = self.view_visit("site-reviewer", VISIT_OLD)
        self.assertEqual(record["state"], "open")
        self.assertTrue(self.desk.inspect()["ok"])

    def test_phrase_and_participant_isolation(self):
        self.claim_rebuild()
        self.attach_site(ORIGINAL)
        self.appoint(VISIT_OLD, self.state()["version"], PHRASE_OLD)
        # 口令错误。
        self.error("visit_phrase_mismatch", self.confirm_visit,
                   "resident-alpha", VISIT_OLD, "wrong-phrase-bytes-000")
        # 同机构但未被指定的其他踏勘员：不可读、不可确认、清单为空。
        self.error("not_found", self.view_visit, "site-backup", VISIT_OLD)
        self.error("not_found", self.confirm_visit, "site-backup", VISIT_OLD, PHRASE_OLD)
        backup_list = self.action("site-backup", "list-site-visits", {})
        self.assertEqual(backup_list["items"], [])
        # 其他类别核验员与异片区协调员都不能读取或沿用。
        self.error("not_found", self.confirm_visit, "safety-reviewer", VISIT_OLD, PHRASE_OLD)
        self.error("not_found", self.view_visit, "neighbor-coordinator", VISIT_OLD)
        self.error("not_found", self.view_visit, "resident-beta", VISIT_OLD)
        # 不存在的约访编号。
        self.error("not_found", self.view_visit, "resident-alpha", "visit-does-not-exist")
        # 口令格式与时间约定校验（空口令、控制字符口令拒绝）。
        self.error("phrase", self.appoint, "visit-empty-phrase", self.state()["version"], "")
        self.error("phrase", self.appoint, "visit-control-phrase", self.state()["version"], "bad\ncode")
        self.error("number", self.appoint, "visit-past-time", self.state()["version"], PHRASE_NEW,
                  scheduled=NOW - 1)
        self.error("schedule_order", self.appoint, "visit-order", self.state()["version"], PHRASE_NEW,
                  scheduled=NOW + 1000, expires=NOW + 100)
        self.assertTrue(self.desk.inspect()["ok"])

    def test_replacement_after_one_confirmation_voids_old_visit_and_late_proof_is_rejected(self):
        self.claim_rebuild()
        self.complete_other()
        v1 = self.attach_site(ORIGINAL)
        self.appoint(VISIT_OLD, v1["version"], PHRASE_OLD)
        resident_once = self.confirm_visit("resident-alpha", VISIT_OLD, PHRASE_OLD)
        self.assertIsNotNone(resident_once["resident"]["confirmed_at"])
        # 居民升级地点材料：旧约访与旧授权在同一事务内作废。
        v2 = self.attach_site(REPLACEMENT)
        self.assertEqual(v2["material_revision"], 2)
        self.assertIn(VISIT_OLD, v2["invalidated_permissions"])
        invalidated = next(item for item in v2["invalidated_visits"] if item["visit"] == VISIT_OLD)
        self.assertEqual(invalidated["outcome"], "voided_before_completion")
        # 旧证迟到：踏勘员的第二方确认在换版后到达，被拒绝。
        self.error("visit_voided", self.confirm_visit,
                   "site-reviewer", VISIT_OLD, PHRASE_OLD, "late-old-surveyor-confirm")
        # 旧授权不能再披露或提交结论。
        self.error("permission_unavailable", self.view_grant, "site-reviewer", VISIT_OLD)
        self.error("permission_unavailable", self.decide,
                   "site-reviewer", VISIT_OLD, ORIGINAL)
        # 之前确实发生的一方确认仍可查询，排序结论明确。
        old = self.view_visit("resident-alpha", VISIT_OLD)
        self.assertEqual(old["state"], "voided")
        self.assertEqual(old["outcome"], "voided_before_completion")
        self.assertEqual(old["void_reason"], "material_replaced")
        self.assertIsNotNone(old["resident"]["confirmed_at"])
        self.assertIsNone(old["surveyor"]["confirmed_at"])
        old_surveyor = self.view_visit("site-reviewer", VISIT_OLD)
        self.assertEqual(old_surveyor["outcome"], "voided_before_completion")
        # 换版后重约：新编号、新口令、绑定新版；双方确认后补交结论。
        self.appoint(VISIT_NEW, v2["version"], PHRASE_NEW)
        self.confirm_visit("resident-alpha", VISIT_NEW, PHRASE_NEW)
        both = self.confirm_visit("site-reviewer", VISIT_NEW, PHRASE_NEW)
        self.assertTrue(both["complete"])
        self.view_grant("site-reviewer", VISIT_NEW)
        finding = self.decide("site-reviewer", VISIT_NEW, REPLACEMENT)
        self.assertEqual(finding["visit"], VISIT_NEW)
        # 已核验的住户、安全材料仍然有效，协调员据此出证。
        certificate = self.release("site-recert-after-replace")
        checks = {item["category"]: item for item in certificate["payload"]["checks"]}
        self.assertEqual(checks["site"]["revision"], 2)
        self.assertEqual(checks["site"]["visit"], VISIT_NEW)
        self.assertEqual({c["revision"] for c in certificate["payload"]["checks"]
                          if c["category"] in {"household", "safety"}}, {1})
        self.assertTrue(self.desk.verify(certificate)["valid"])
        timeline = self.action("resident-alpha", "case-timeline",
                               {"case": CASE, "kind": "site_visit_voided"})
        void_events = [item for item in timeline["items"] if item["subject"] == VISIT_OLD]
        self.assertEqual(len(void_events), 1)
        self.assertEqual(void_events[0]["details"]["outcome"], "voided_before_completion")
        self.assertTrue(self.desk.inspect()["ok"])

    def test_both_confirmed_before_replacement_is_recorded_completed_first_but_cannot_advance(self):
        self.claim_rebuild()
        self.complete_other()
        v1 = self.attach_site(ORIGINAL)
        self.appoint(VISIT_OLD, v1["version"], PHRASE_OLD)
        self.confirm_visit("resident-alpha", VISIT_OLD, PHRASE_OLD)
        self.view_grant("site-reviewer", VISIT_OLD)
        both = self.confirm_visit("site-reviewer", VISIT_OLD, PHRASE_OLD)
        self.assertTrue(both["complete"])
        # 两方齐备之后居民才换版：旧版同次核对完成在先。
        v2 = self.attach_site(REPLACEMENT)
        invalidated = next(item for item in v2["invalidated_visits"] if item["visit"] == VISIT_OLD)
        self.assertEqual(invalidated["outcome"], "completed_before_void")
        old = self.view_visit("resident-alpha", VISIT_OLD)
        self.assertEqual(old["state"], "voided")
        self.assertEqual(old["outcome"], "completed_before_void")
        self.assertIsNotNone(old["resident"]["confirmed_at"])
        self.assertIsNotNone(old["surveyor"]["confirmed_at"])
        self.assertIsNotNone(old["completed_at"])
        self.assertLessEqual(old["completed_at"], old["voided_at"])
        # 旧约访虽双方完成，结论未及提交即随换版作废，不能推进现材料。
        self.error("permission_unavailable", self.decide,
                   "site-reviewer", VISIT_OLD, ORIGINAL)
        findings_before_new = self.action("resident-alpha", "list-findings", {"case": CASE})["items"]
        self.assertFalse(any(item["category"] == "site" for item in findings_before_new),
                         "旧约访被作废后不得形成地点结论")
        # 新版重约并完成，案件正常入证（住户、安全此前已核验且保持有效）。
        self.appoint(VISIT_NEW, v2["version"], PHRASE_NEW)
        self.confirm_visit("resident-alpha", VISIT_NEW, PHRASE_NEW)
        self.confirm_visit("site-reviewer", VISIT_NEW, PHRASE_NEW)
        self.view_grant("site-reviewer", VISIT_NEW)
        self.decide("site-reviewer", VISIT_NEW, REPLACEMENT)
        certificate = self.release("site-complete-first-cert")
        self.assertEqual(
            {c["category"]: c.get("visit") for c in certificate["payload"]["checks"]}["site"],
            VISIT_NEW,
        )
        self.assertTrue(self.desk.inspect()["ok"])

    def test_resident_revoke_after_both_confirm_preserves_facts_and_allows_reappointment(self):
        self.claim_rebuild()
        v1 = self.attach_site(ORIGINAL)
        self.appoint(VISIT_OLD, v1["version"], PHRASE_OLD)
        self.confirm_visit("resident-alpha", VISIT_OLD, PHRASE_OLD)
        self.confirm_visit("site-reviewer", VISIT_OLD, PHRASE_OLD)
        revoked = self.action("resident-alpha", "revoke-site-visit", {"visit": VISIT_OLD},
                               "revoke-old-visit")
        self.assertEqual(revoked["state"], "voided")
        self.assertEqual(revoked["outcome"], "completed_before_void")
        self.assertEqual(revoked["void_reason"], "resident_withdrew")
        # 重复撤回返回同一凭据状态；已入结论的约访不能撤回。
        self.assertEqual(
            self.action("resident-alpha", "revoke-site-visit", {"visit": VISIT_OLD}, "revoke-again"),
            revoked,
        )
        self.error("permission_unavailable", self.view_grant, "site-reviewer", VISIT_OLD)
        # 撤回后仍可查询双方确认事实。
        record = self.view_visit("site-reviewer", VISIT_OLD)
        self.assertTrue(record["resident"]["confirmed_at"] and record["surveyor"]["confirmed_at"])
        # 新约访不受旧编号占用影响。
        v2 = self.attach_site(REPLACEMENT)
        new = self.appoint(VISIT_NEW, v2["version"], PHRASE_NEW)
        self.assertEqual(new["state"], "open")
        self.assertTrue(self.desk.inspect()["ok"])

    def test_race_between_last_confirmation_and_replacement_has_one_ordering(self):
        self.claim_rebuild()
        v1 = self.attach_site(ORIGINAL)
        self.appoint(RACE_VISIT, v1["version"], PHRASE_OLD)
        self.confirm_visit("resident-alpha", RACE_VISIT, PHRASE_OLD)
        self.view_grant("site-reviewer", RACE_VISIT)
        version = self.state()["version"]
        # 预热令牌，避免线程内首次登录与屏障竞争。
        self.token("resident-alpha")
        self.token("site-reviewer")
        gate = Barrier(2)

        def replace():
            gate.wait(timeout=5)
            try:
                return "attach", self.action("resident-alpha", "attach-material", {
                    "case": CASE, "version": version, "category": "site", "digest": REPLACEMENT,
                })
            except Refusal as exc:
                return "attach", exc.code

        def last_confirm():
            gate.wait(timeout=5)
            try:
                return "confirm", self.confirm_visit("site-reviewer", RACE_VISIT, PHRASE_OLD,
                                                     "race-last-confirm")
            except Refusal as exc:
                return "confirm", exc.code

        with ThreadPoolExecutor(2) as pool:
            attach_future = pool.submit(replace)
            confirm_future = pool.submit(last_confirm)
            attach_out = attach_future.result()
            confirm_out = confirm_future.result()
        self.assertEqual(attach_out[0], "attach")
        self.assertEqual(confirm_out[0], "confirm")
        record = self.view_visit("resident-alpha", RACE_VISIT)
        if isinstance(confirm_out[1], dict):
            # 最后确认先提交：旧版双方齐备在先，换版随后把当次核验标记为完成后作废。
            self.assertTrue(confirm_out[1]["complete"])
            self.assertIsInstance(attach_out[1], dict)
            self.assertEqual(record["outcome"], "completed_before_void")
            self.assertIsNotNone(record["surveyor"]["confirmed_at"])
            self.assertIn(RACE_VISIT, attach_out[1]["invalidated_permissions"])
            self.error("permission_unavailable", self.decide,
                       "site-reviewer", RACE_VISIT, ORIGINAL)
        else:
            # 换版先提交：最后确认成为迟到旧证被拒，当次核对作废在先。
            self.assertEqual(confirm_out[1], "visit_voided")
            self.assertIsInstance(attach_out[1], dict)
            self.assertEqual(record["outcome"], "voided_before_completion")
            self.assertIsNone(record["surveyor"]["confirmed_at"])
        self.assertEqual(record["state"], "voided")
        self.assertEqual(self.action("resident-alpha", "list-findings", {"case": CASE})["items"], [])
        report = self.desk.inspect()
        self.assertTrue(report["ok"], report.get("issues"))

    def test_legacy_site_flow_without_visit_still_works(self):
        self.claim_rebuild()
        self.complete("household", "house-reviewer", permit="permit-house-legacy", doc=ORIGINAL)
        self.complete("site", "site-reviewer", permit="permit-site-legacy", doc=ORIGINAL)
        self.complete("safety", "safety-reviewer", permit="permit-safety-legacy", doc=ORIGINAL)
        certificate = self.release("legacy-rebuild-cert")
        checks = {item["category"]: item for item in certificate["payload"]["checks"]}
        self.assertEqual(set(checks), {"household", "site", "safety"})
        self.assertNotIn("visit", checks["site"])
        self.assertTrue(self.desk.verify(certificate)["valid"])
        visits = self.action("resident-alpha", "list-site-visits", {})
        self.assertEqual(visits["items"], [])
        self.assertTrue(self.desk.inspect()["ok"])

    def test_expired_visit_confirmation_rejected_and_clean_voids_record(self):
        self.claim_rebuild()
        v1 = self.attach_site(ORIGINAL)
        self.appoint(VISIT_OLD, v1["version"], PHRASE_OLD, expires=self.clock() + 60)
        self.confirm_visit("resident-alpha", VISIT_OLD, PHRASE_OLD)
        self.clock.advance(61)
        # 会话仍在一小时有效期内；超过核对期限的确认被拒绝。
        self.error("visit_deadline", self.confirm_visit,
                   "site-reviewer", VISIT_OLD, PHRASE_OLD)
        cleaned = self.desk.clean()
        self.assertIn(VISIT_OLD, cleaned["expired_permissions"])
        record = self.view_visit("resident-alpha", VISIT_OLD)
        self.assertEqual(record["state"], "voided")
        self.assertEqual(record["void_reason"], "expired")
        self.assertEqual(record["outcome"], "voided_before_completion")
        self.assertTrue(self.desk.inspect()["ok"])

    def test_disabling_designated_surveyor_voids_visit_and_keeps_facts(self):
        self.claim_rebuild()
        v1 = self.attach_site(ORIGINAL)
        self.appoint(VISIT_OLD, v1["version"], PHRASE_OLD)
        self.confirm_visit("resident-alpha", VISIT_OLD, PHRASE_OLD)
        freeze = self.desk.status("person", "site-reviewer", False)
        self.assertIn(VISIT_OLD, freeze["ended_permissions"])
        record = self.view_visit("resident-alpha", VISIT_OLD)
        self.assertEqual(record["state"], "voided")
        self.assertEqual(record["void_reason"], "registry_disabled")
        self.assertEqual(record["outcome"], "voided_before_completion")
        self.assertIsNotNone(record["resident"]["confirmed_at"])
        # 停用后该踏勘员会话失效，不能再确认或查询。
        self.tokens.pop("site-reviewer", None)
        self.error("not_authenticated", self.action, "site-reviewer",
                   "view-site-visit", {"visit": VISIT_OLD})
        self.assertTrue(self.desk.inspect()["ok"])

    def test_existing_revoke_review_entry_also_voids_visit(self):
        self.claim_rebuild()
        v1 = self.attach_site(ORIGINAL)
        self.appoint(VISIT_OLD, v1["version"], PHRASE_OLD)
        self.confirm_visit("resident-alpha", VISIT_OLD, PHRASE_OLD)
        revoked = self.action("resident-alpha", "revoke-review",
                              {"permission": VISIT_OLD}, "revoke-review-visit")
        self.assertEqual(revoked["state"], "withdrawn")
        record = self.view_visit("resident-alpha", VISIT_OLD)
        self.assertEqual(record["state"], "voided")
        self.assertEqual(record["void_reason"], "resident_withdrew")
        self.assertEqual(record["outcome"], "voided_before_completion")
        self.assertTrue(self.desk.inspect()["ok"])

    def test_surveyor_return_review_voids_visit_and_timeline_shows_events(self):
        self.claim_rebuild()
        v1 = self.attach_site(ORIGINAL)
        self.appoint(VISIT_OLD, v1["version"], PHRASE_OLD)
        self.view_grant("site-reviewer", VISIT_OLD)
        returned = self.action("site-reviewer", "return-review", {
            "permission": VISIT_OLD, "reason": "conflict_declared",
        }, "return-visit")
        self.assertEqual(returned["state"], "withdrawn")
        record = self.view_visit("resident-alpha", VISIT_OLD)
        self.assertEqual(record["state"], "voided")
        self.assertEqual(record["void_reason"], "conflict_declared")
        self.assertEqual(record["outcome"], "voided_before_completion")
        timeline = self.action("site-reviewer", "case-timeline", {"case": CASE})
        subjects = {item["subject"] for item in timeline["items"]}
        actions = {item["action"] for item in timeline["items"]}
        self.assertIn(VISIT_OLD, subjects)
        self.assertIn("site_visit_created", actions)
        self.assertIn("site_visit_voided", actions)
        self.assertTrue(self.desk.inspect()["ok"])

    def test_site_demo_narrative_runs_through_real_loopback(self):
        result = site_demo.run()
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["beats"]), 11)
        self.assertEqual(result["certificate_site_check"]["visit"], site_demo.VISIT_NEW)


class SiteVisitTerminalEntry(Scenario):
    def setUp(self):
        super().setUp()
        self.server = Server(0, self.desk)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        self.thread.start()
        self.addCleanup(self.shutdown)
        self.port = self.server.server_port

    def shutdown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_terminal_call_drives_appointment_and_credential_query(self):
        card = self.action("desk-clerk", "record-consultation",
                           {"code": CASE, "topic": "rebuild"})
        self.action("resident-alpha", "claim-consultation",
                    {"consultation": CASE, "claim_card": card["claim_card"]})
        version = self.action("resident-alpha", "view-case", {"case": CASE})["version"]
        deposit = self.action("resident-alpha", "attach-material", {
            "case": CASE, "version": version, "category": "site", "digest": ORIGINAL,
        })
        token = self.token("resident-alpha")
        session = terminal.SessionFile("resident-alpha", token, self.clock() + 3600, self.port)
        session_path = self.root / "resident.session"
        files.write_document(session_path, session.record())
        appoint_doc = self.root / "appoint.json"
        files.write_document(appoint_doc, {
            "case": CASE, "version": deposit["version"], "reviewer": "site-reviewer",
            "visit": "visit-terminal-1", "scheduled_at": NOW, "expires": NOW + 7200,
            "phrase": PHRASE_OLD,
        })
        parser = terminal.options()
        args = parser.parse_args([
            "--port", str(self.port), "--session", str(session_path),
            "call", "create-site-visit", "terminal-appoint-req", str(appoint_doc),
        ])
        appointed = terminal.terminal(args)
        self.assertEqual(appointed["visit"], "visit-terminal-1")
        self.assertEqual(appointed["state"], "open")
        query_doc = self.root / "query.json"
        files.write_document(query_doc, {"visit": "visit-terminal-1"})
        args = parser.parse_args([
            "--port", str(self.port), "--session", str(session_path),
            "call", "view-site-visit", "terminal-view-req", str(query_doc),
        ])
        viewed = terminal.terminal(args)
        self.assertEqual(viewed["material_revision"], 1)
        self.assertEqual(viewed["resident"]["code"], "resident-alpha")
