"""用合成主体演示地点材料现场核验的完整日常链路。

叙事节拍（全部经真实回环接口）：
1. 重建咨询需要住户、地点、安全三类材料；住户与安全先走既有摘要核验并持续有效。
2. 居民为地点旧版向指定踏勘员预约，约定时间与同场口令；先由居民一方确认。
3. 单方确认不能提交地点结论（也不能出章）；其他踏勘员/核验员读不到约访。
4. 居民换版地点材料，旧约访按“作废在先”固化；踏勘员迟到的第二方确认被拒绝（旧证迟到）。
5. 旧约访的一方确认事实仍可凭据查询，但不能推进现材料。
6. 居民为新版重约，双方用同一约访编号和新口令确认，踏勘员补交地点结论并与约访绑定。
7. 已核验的住户、安全材料继续有效；协调员出证，签章中的地点检查对应同次完成的约访。
"""

from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from threading import Thread
import time

from .contracts import Refusal
from .demo import ensure, fixture, material_hash
from .httpd import Server
from .service import Desk
from .store import Store
from .terminal import Client

CASE = "site-visit-rebuild"
VISIT_OLD = "visit-site-old-1"
VISIT_NEW = "visit-site-new-2"
PERMIT_HOUSE = "permit-site-house"
PERMIT_SAFETY = "permit-site-safety"
CERTIFICATE = "site-visit-cert-1"
PHRASE_OLD = "synthetic-field-phrase-old-0001"
PHRASE_NEW = "synthetic-field-phrase-new-0002"

SITE_V1 = material_hash("合成地点摘要-旧址-2026")
SITE_V2 = material_hash("合成地点摘要-新址-2026")
HOUSE_DOC = material_hash("合成重建咨询-住户材料")
SAFETY_DOC = material_hash("合成重建咨询-安全材料")


class DemoClock:
    """演示时钟：可推进以模拟踏勘当天的时间流逝，仍受 48 小时上限约束。"""

    def __init__(self, value):
        self.value = int(value)

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += int(seconds)
        return self.value


def run_other_category(clients, passwords, clock, *, category, reviewer, permit, document, prefix):
    """住户/安全等非地点类别沿用既有 grant/open/finding 入口，一次走完。"""
    owner = clients["resident-alpha"]
    reviewer_client = clients[reviewer]
    current = owner.call("view-case", f"{prefix}-view-version", {"case": CASE})["version"]
    deposit = owner.call("attach-material", f"{prefix}-attach", {
        "case": CASE, "version": current, "category": category, "digest": document,
    })
    owner.call("grant-review", f"{prefix}-grant", {
        "case": CASE, "version": deposit["version"], "category": category,
        "reviewer": reviewer, "permission": permit, "expires": clock() + 1800,
    })
    opened = reviewer_client.call("open-review", f"{prefix}-open", {"permission": permit})
    ensure(opened["digest"] == document, f"{category} 披露摘要与本机摘要不一致")
    finding = reviewer_client.call("enter-finding", f"{prefix}-finding", {
        "permission": permit, "digest": document, "result": "verified", "reason": "source_confirmed",
    })
    return finding


def expect_refusal(issue, code, label):
    try:
        issue()
    except Refusal as exc:
        ensure(exc.code == code, f"{label} 期望 {code}，实际 {exc.code}: {exc.message}")
        return exc
    raise RuntimeError(f"{label} 应当被拒绝（{code}）")


def run_workflow(service, clients, passwords, clock):
    beats = []

    def beat(name, facts):
        beats.append({"beat": name, "facts": facts})

    clerk = clients["desk-clerk"]
    owner = clients["resident-alpha"]
    surveyor = clients["site-reviewer"]
    backup = clients["site-backup"]
    safety_reviewer = clients["safety-reviewer"]
    coordinator = clients["desk-coordinator"]
    auditor = clients["desk-auditor"]

    def fresh(role):
        clients[role].post("/v1/recheck", {"password": passwords[role]})

    # 0. 登记并认领重建咨询（清单：住户、地点、安全）。
    slip = clerk.call("record-consultation", "site-demo-record",
                      {"code": CASE, "topic": "rebuild"})
    claimed = owner.call("claim-consultation", "site-demo-claim",
                         {"consultation": CASE, "claim_card": slip["claim_card"]})
    ensure(claimed["case"] == CASE and claimed["topic"] == "rebuild", "重建咨询认领失败")
    beat("record-and-claim", {"case": CASE, "topic": "rebuild"})

    # 1. 其他类别先按现有方式核验，之后不再换版，证明其结论持续有效。
    house_finding = run_other_category(
        clients, passwords, clock, category="household", reviewer="house-reviewer",
        permit=PERMIT_HOUSE, document=HOUSE_DOC, prefix="site-demo-house",
    )
    safety_finding = run_other_category(
        clients, passwords, clock, category="safety", reviewer="safety-reviewer",
        permit=PERMIT_SAFETY, document=SAFETY_DOC, prefix="site-demo-safety",
    )
    beat("other-categories-verified", {
        "household_finding": house_finding["finding"],
        "safety_finding": safety_finding["finding"],
    })

    # 2. 地点旧版摘要入库并发起第一次现场约访。
    current = owner.call("view-case", "site-demo-v1-view", {"case": CASE})["version"]
    deposit_v1 = owner.call("attach-material", "site-demo-v1-attach", {
        "case": CASE, "version": current, "category": "site", "digest": SITE_V1,
    })
    ensure(deposit_v1["material_revision"] == 1, "地点旧版版本号应为 1")
    appt_old = owner.call("create-site-visit", "site-demo-v1-appoint", {
        "case": CASE, "version": deposit_v1["version"], "reviewer": "site-reviewer",
        "visit": VISIT_OLD, "scheduled_at": clock(), "expires": clock() + 1800,
        "phrase": PHRASE_OLD,
    })
    ensure(appt_old["state"] == "open" and appt_old["permission"] == VISIT_OLD,
           "旧约访预约结果不符")
    beat("appointment-v1", {
        "visit": VISIT_OLD, "material_revision": 1, "state": appt_old["state"],
        "reviewer": "site-reviewer", "scheduled_at": appt_old["scheduled_at"],
        "deadline": appt_old["deadline"],
    })

    # 3. 权限隔离：错误口令、其他踏勘员、其他类别核验员都不能确认或读取。
    expect_refusal(lambda: owner.call("confirm-site-visit", "site-demo-wrong-phrase", {
        "visit": VISIT_OLD, "phrase": "not-the-agreed-phrase-00",
    }), "visit_phrase_mismatch", "错误同场口令")
    expect_refusal(lambda: backup.call("view-site-visit", "site-demo-backup-view", {"visit": VISIT_OLD}),
                   "not_found", "未指定踏勘员读取约访")
    expect_refusal(lambda: backup.call("confirm-site-visit", "site-demo-backup-confirm", {
        "visit": VISIT_OLD, "phrase": PHRASE_OLD,
    }), "not_found", "未指定踏勘员确认约访")
    expect_refusal(lambda: safety_reviewer.call("confirm-site-visit", "site-demo-other-role", {
        "visit": VISIT_OLD, "phrase": PHRASE_OLD,
    }), "not_found", "其他类别核验员确认约访")
    backup_index = backup.call("list-site-visits", "site-demo-backup-list", {})
    ensure(backup_index["items"] == [], "其他踏勘员不应看到本次约访")
    beat("access-isolation", {"denied": ["wrong_phrase", "backup_surveyor_read",
                                         "backup_surveyor_confirm", "other_category_reviewer"]})

    # 4. 先确认一方：居民完成现场核对确认。
    resident_confirm = owner.call("confirm-site-visit", "site-demo-resident-confirm-old", {
        "visit": VISIT_OLD, "phrase": PHRASE_OLD,
    })
    ensure(resident_confirm["party"] == "resident" and resident_confirm["complete"] is False,
           "居民单方确认结果不符")
    opened_old = surveyor.call("open-review", "site-demo-v1-open", {"permission": VISIT_OLD})
    ensure(opened_old["digest"] == SITE_V1, "踏勘员披露的旧地点摘要不符")
    # 只有一方确认时，踏勘员不能补交地点结论。
    expect_refusal(lambda: surveyor.call("enter-finding", "site-demo-early-finding", {
        "permission": VISIT_OLD, "digest": SITE_V1, "result": "verified", "reason": "source_confirmed",
    }), "visit_confirmation_incomplete", "单方确认后提交地点结论")
    queue = coordinator.call("coordinator-queue", "site-demo-queue-one-party", {})
    queued = next(item for item in queue["items"] if item["case"] == CASE)
    site_state = next(item for item in queued["categories"] if item["category"] == "site")
    ensure(site_state["site_visit"]["resident_confirmed"] is True
           and site_state["site_visit"]["surveyor_confirmed"] is False,
           "协调清单未反映单方现场确认")
    beat("one-party-first", {
        "visit": VISIT_OLD, "resident_confirmed_at": resident_confirm["resident"]["confirmed_at"],
        "surveyor_confirmed": False, "finding_blocked": "visit_confirmation_incomplete",
        "coordinator_site_state": site_state["state"],
    })

    # 5. 时间推进到约定踏勘之后；居民升级地点材料（换版）。
    clock.advance(600)
    fresh("resident-alpha")
    fresh("site-reviewer")
    current = owner.call("view-case", "site-demo-v2-view", {"case": CASE})["version"]
    deposit_v2 = owner.call("attach-material", "site-demo-v2-attach", {
        "case": CASE, "version": current, "category": "site", "digest": SITE_V2,
    })
    ensure(deposit_v2["material_revision"] == 2, "地点新版版本号应为 2")
    ensure(VISIT_OLD in deposit_v2["invalidated_permissions"], "换版未终止旧约访授权")
    old_invalidation = next(item for item in deposit_v2["invalidated_visits"]
                            if item["visit"] == VISIT_OLD)
    ensure(old_invalidation["outcome"] == "voided_before_completion",
           f"旧约访排序结论应为作废在先，实际 {old_invalidation}")
    beat("material-replaced", {
        "site_revision": 2, "new_digest_label": "合成地点摘要-新址-2026",
        "invalidated_visit": old_invalidation,
    })

    # 6. 旧证迟到：踏勘员随后才提交第二方确认，必须被拒绝且不能沿用。
    late = expect_refusal(lambda: surveyor.call("confirm-site-visit", "site-demo-late-surveyor-confirm", {
        "visit": VISIT_OLD, "phrase": PHRASE_OLD,
    }), "visit_voided", "换版后的迟到第二方确认")
    ensure(late.code == "visit_voided", "迟到旧确认错误码不符")
    expect_refusal(lambda: surveyor.call("open-review", "site-demo-old-open-after-replace", {
        "permission": VISIT_OLD,
    }), "permission_unavailable", "换版后打开旧授权")
    expect_refusal(lambda: surveyor.call("enter-finding", "site-demo-old-finding-after-replace", {
        "permission": VISIT_OLD, "digest": SITE_V1, "result": "verified", "reason": "source_confirmed",
    }), "permission_unavailable", "旧约访推进现材料")

    # 7. 凭据查询：旧约访的一方确认事实仍在，排序结论可读；协调员/审计也可查证但看不到摘要。
    old_record = owner.call("view-site-visit", "site-demo-old-view-resident", {"visit": VISIT_OLD})
    ensure(old_record["state"] == "voided" and old_record["outcome"] == "voided_before_completion",
           "旧约访凭据状态不符")
    ensure(old_record["resident"]["confirmed_at"] is not None
           and old_record["surveyor"]["confirmed_at"] is None, "旧约访应保留居民一方确认")
    ensure(old_record["void_reason"] == "material_replaced", "旧约访作废原因不符")
    ensure(old_record["material_digest"] == SITE_V1, "居民应能查询本人约访摘要")
    old_by_surveyor = surveyor.call("view-site-visit", "site-demo-old-view-surveyor", {"visit": VISIT_OLD})
    ensure(old_by_surveyor["state"] == "voided" and "material_digest" not in old_by_surveyor,
           "踏勘员凭据投影不应直接带摘要")
    old_by_coordinator = coordinator.call("view-site-visit", "site-demo-old-view-coordinator",
                                           {"visit": VISIT_OLD})
    ensure(old_by_coordinator["outcome"] == "voided_before_completion"
           and "material_digest" not in old_by_coordinator, "协调员凭据投影越权")
    old_by_auditor = auditor.call("view-site-visit", "site-demo-old-view-auditor", {"visit": VISIT_OLD})
    ensure(old_by_auditor["state"] == "voided", "审计应能查证本机构约访")
    beat("old-credential-preserved", {
        "visit": VISIT_OLD, "state": old_record["state"], "outcome": old_record["outcome"],
        "resident_confirmed_at": old_record["resident"]["confirmed_at"],
        "surveyor_confirmed_at": None, "void_reason": old_record["void_reason"],
        "late_second_confirm": "rejected:visit_voided",
    })

    # 8. 地点换版后重约：新编号、新口令、绑定新版摘要。
    clock.advance(200)
    fresh("resident-alpha")
    fresh("site-reviewer")
    appt_new = owner.call("create-site-visit", "site-demo-v2-appoint", {
        "case": CASE, "version": deposit_v2["version"], "reviewer": "site-reviewer",
        "visit": VISIT_NEW, "scheduled_at": clock(), "expires": clock() + 1800,
        "phrase": PHRASE_NEW,
    })
    ensure(appt_new["state"] == "open" and appt_new["material_revision"] == 2
           and appt_new["material_digest"] == SITE_V2, "新版约访绑定错误")
    clock.advance(60)
    resident_new = owner.call("confirm-site-visit", "site-demo-resident-confirm-new", {
        "visit": VISIT_NEW, "phrase": PHRASE_NEW,
    })
    ensure(resident_new["complete"] is False, "新版居民确认后应仍缺踏勘员一方")
    surveyor_new = surveyor.call("confirm-site-visit", "site-demo-surveyor-confirm-new", {
        "visit": VISIT_NEW, "phrase": PHRASE_NEW,
    })
    ensure(surveyor_new["complete"] is True and surveyor_new["party"] == "surveyor",
           "新版双方确认未齐备")
    beat("reappointment-v2-both-confirmed", {
        "visit": VISIT_NEW, "material_revision": 2,
        "completed_at": surveyor_new["completed_at"],
        "resident_confirmed_at": resident_new["resident"]["confirmed_at"],
        "surveyor_confirmed_at": surveyor_new["surveyor"]["confirmed_at"],
    })

    # 9. 期限内双方确认后，踏勘员补交地点核验结论，并与同次约访绑定。
    clock.advance(60)
    fresh("site-reviewer")
    opened_new = surveyor.call("open-review", "site-demo-v2-open", {"permission": VISIT_NEW})
    ensure(opened_new["digest"] == SITE_V2, "新版披露摘要不符")
    site_finding = surveyor.call("enter-finding", "site-demo-v2-finding", {
        "permission": VISIT_NEW, "digest": SITE_V2, "result": "verified", "reason": "source_confirmed",
    })
    ensure(site_finding["visit"] == VISIT_NEW, "地点结论未绑定同次约访")
    new_record = owner.call("view-site-visit", "site-demo-new-view-resident", {"visit": VISIT_NEW})
    ensure(new_record["state"] == "concluded" and new_record["finding"] == site_finding["finding"],
           "新约访未随结论入结")
    beat("site-conclusion-submitted", {
        "visit": VISIT_NEW, "finding": site_finding["finding"], "result": "verified",
        "concluded_at": new_record["concluded_at"],
    })

    # 10. 凭据查询入口：居民与踏勘员都能列出两次约访；清单只含本人相关约访。
    owner_list = owner.call("list-site-visits", "site-demo-list-owner", {})
    owner_codes = {item["visit"] for item in owner_list["items"]}
    ensure({VISIT_OLD, VISIT_NEW} <= owner_codes, "居民约访清单缺少历史约访")
    surveyor_list = surveyor.call("list-site-visits", "site-demo-list-surveyor", {})
    surveyor_codes = {item["visit"] for item in surveyor_list["items"]}
    ensure({VISIT_OLD, VISIT_NEW} <= surveyor_codes, "踏勘员约访清单缺少本次约访")
    filtered = owner.call("list-site-visits", "site-demo-list-voided",
                          {"case": CASE, "state": "voided"})
    ensure([item["visit"] for item in filtered["items"]] == [VISIT_OLD], "按状态查询约访不符")
    beat("credential-query-entries", {
        "owner_visits": sorted(owner_codes), "surveyor_visits": sorted(surveyor_codes),
        "voided_filter": [VISIT_OLD],
    })

    # 11. 三类材料齐备且其他类别结论未受换版影响；协调员出证并核对约访对应关系。
    case_view = owner.call("view-case", "site-demo-final-view", {"case": CASE})
    statuses = {item["category"]: item["status"] for item in case_view["items"]}
    ensure(statuses == {"household": "verified", "site": "verified", "safety": "verified"},
           f"最终材料状态不符: {statuses}")
    site_entry = next(item for item in case_view["items"] if item["category"] == "site")
    ensure(site_entry["visit"] == VISIT_NEW, "案件视图的地点项未指向新约访")
    final_queue = coordinator.call("coordinator-queue", "site-demo-queue-final", {})
    final_row = next(item for item in final_queue["items"] if item["case"] == CASE)
    ensure(final_row["ready_to_certify"] is True, "协调清单未显示可出证")
    fresh("desk-coordinator")
    issued = coordinator.call("issue-certificate", "site-demo-sign", {
        "case": CASE, "version": case_view["version"], "certificate": CERTIFICATE,
    })
    verified = service.verify(issued)
    ensure(verified["valid"] and verified["status"] == "current", f"地点综合签章核对失败: {verified}")
    checks = {item["category"]: item for item in issued["payload"]["checks"]}
    ensure(set(checks) == {"household", "site", "safety"}, "签章检查项与重建清单不符")
    ensure(checks["site"]["visit"] == VISIT_NEW
           and checks["site"]["visit_completed"] == new_record["completed_at"],
           "签章中的地点检查未对应实际完成的同次约访")
    coord_visit = coordinator.call("view-site-visit", "site-demo-coord-new-view", {"visit": VISIT_NEW})
    ensure(coord_visit["state"] == "concluded" and coord_visit["finding"] == site_finding["finding"],
           "协调员出证后凭据核对失败")
    certificate_view = owner.call("view-certificate", "site-demo-view-cert", {"certificate": CERTIFICATE})
    ensure(certificate_view["status"] == "current", "居民查询签章状态不符")
    integrity = service.inspect()
    ensure(integrity["ok"], f"离线对账失败: {integrity.get('issues')}")
    beat("certificate-with-visit-evidence", {
        "certificate": CERTIFICATE, "verify": verified,
        "site_check": checks["site"], "integrity_ok": True,
        "counts": integrity["counts"],
    })

    return {
        "ok": True,
        "case": CASE,
        "topic": "rebuild",
        "visits": {"old": VISIT_OLD, "new": VISIT_NEW},
        "certificate": CERTIFICATE,
        "certificate_site_check": checks["site"],
        "beats": beats,
    }


def run():
    with TemporaryDirectory(prefix="marketdesk-site-demo-") as path:
        database = Store(Path(path) / "site-demo.sqlite3")
        database.initialize()
        clock = DemoClock(int(time.time()))
        service = Desk(database, secrets.token_bytes(32), clock)
        manifest = fixture()
        service.import_registry(manifest)
        passwords = {person["code"]: person["password"] for person in manifest["people"]}
        with Server(0, service) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            thread.start()
            try:
                clients = {}
                for person in manifest["people"]:
                    response = Client(server.server_port).post("/v1/session", {
                        "code": person["code"], "password": person["password"],
                    })
                    client = Client(server.server_port, response["session"])
                    client.post("/v1/recheck", {"password": person["password"]})
                    clients[person["code"]] = client
                return run_workflow(service, clients, passwords, clock)
            finally:
                server.shutdown()
                thread.join(timeout=3)
