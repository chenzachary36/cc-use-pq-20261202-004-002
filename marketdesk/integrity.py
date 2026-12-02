"""离线对账签章、材料和实际授权事实。"""

import json

from . import audit, certificates, consultations, identity, materials
from .contracts import CHECKLISTS, HEX


def scan_permits(db):
    for grant in db.execute("SELECT * FROM permissions ORDER BY code"):
        active = grant["state"] in {"viewed", "issued"}
        row = materials.case(db, grant["case_id"])
        found = db.execute("SELECT * FROM findings WHERE permission=?", (grant["code"],)).fetchone()
        if grant["owner"] != row["owner"]:
            yield "permission_subject", grant["code"]
        if active:
            latest = materials.current(db, row["code"], grant["category"])
            if latest is None or latest["revision"] != grant["material_revision"] or row["state"] != "collecting":
                yield "permission_current_material", grant["code"]
        if (grant["state"] == "used") != bool(found):
            yield "permission_consumption", grant["code"]
        if found:
            expected = (grant["reviewer"], grant["office"], grant["material_digest"], grant["material_revision"])
            actual = (found["reviewer"], found["office"], found["digest"], found["material_revision"])
            if expected != actual or grant["opened"] is None or not grant["opened"] <= found["decided"] < grant["expires"]:
                yield "finding_authority", grant["code"]


def scan_cases(db, key):
    for consult in db.execute("SELECT * FROM consultations ORDER BY code"):
        row = db.execute("SELECT * FROM cases WHERE code=?", (consult["code"],)).fetchone()
        if bool(row) != (consult["state"] == "claimed"):
            yield "claim_state", consult["code"]
        if row and consult["claimed_by"] != row["owner"]:
            yield "claim_owner", consult["code"]
        if (consult["state"] == "open") != bool(consult["card_hash"]):
            yield "claim_card_state", consult["code"]
        if consult["state"] == "open":
            expected = identity.hash_token(consultations.card_for(key, consult["code"], consult["card_generation"]))
            if expected != consult["card_hash"]:
                yield "claim_key", consult["code"]
        if row and row["state"] == "certified":
            frozen = db.execute(
                "SELECT 1 FROM certificates WHERE case_id=? AND cycle=? AND case_version=?",
                (row["code"], row["cycle"], row["version"]),
            ).fetchone()
            if not frozen:
                yield "case_certificate", row["code"]


def scan_certificates(db, key):
    for row in db.execute("SELECT * FROM certificates ORDER BY seq"):
        try:
            body = json.loads(row["payload"])
            reported = certificate_references(db, row, body)
        except (KeyError, ValueError, TypeError):
            yield "certificate_format", row["code"]
            continue
        if certificates.signature(key, body) != row["signature"]:
            yield "certificate_signature", row["code"]
        if not reported:
            yield "certificate_evidence", row["code"]


def certificate_references(db, row, body):
    if (body["case"] != row["case_id"] or body["cycle"] != row["cycle"]
            or body["certificate"] != row["code"] or body["case_version"] != row["case_version"]
            or body["office"] != row["office"]):
        return False
    categories = set()
    for action in body["checks"]:
        found = db.execute("SELECT * FROM findings WHERE seq=?", (action["finding"],)).fetchone()
        if (not found or found["result"] != "verified" or found["case_id"] != row["case_id"]
                or found["category"] != action["category"] or found["material_revision"] != action["revision"]
                or found["decided"] > row["issued"] or action["category"] in categories):
            return False
        visit_code = action.get("visit")
        if visit_code is not None:
            if action["category"] != "site":
                return False
            visit = db.execute("SELECT * FROM site_visits WHERE code=?", (visit_code,)).fetchone()
            if (visit is None or visit["case_id"] != row["case_id"]
                    or visit["material_revision"] != action["revision"]
                    or visit["finding_seq"] != found["seq"] or visit["state"] != "concluded"
                    or visit["reviewer"] != found["reviewer"]
                    or visit["resident_at"] is None or visit["surveyor_at"] is None
                    or visit["completed_at"] is None or visit["completed_at"] > row["issued"]
                    or action.get("visit_completed") != visit["completed_at"]):
                return False
        categories.add(action["category"])
    return categories == CHECKLISTS[body["topic"]]


def scan_visits(db):
    for visit in db.execute("SELECT * FROM site_visits ORDER BY code"):
        permission = db.execute("SELECT * FROM permissions WHERE code=?", (visit["permission"],)).fetchone()
        if (permission is None or permission["code"] != visit["permission"]
                or permission["case_id"] != visit["case_id"] or permission["reviewer"] != visit["reviewer"]
                or permission["office"] != visit["office"] or permission["category"] != "site"
                or permission["material_revision"] != visit["material_revision"]
                or permission["material_digest"] != visit["material_digest"]):
            yield "visit_authority", visit["code"]
        material = db.execute(
            """SELECT 1 FROM material WHERE case_id=? AND category='site' AND revision=? AND digest=?""",
            (visit["case_id"], visit["material_revision"], visit["material_digest"]),
        ).fetchone()
        if material is None or len(visit["phrase_salt"] or b"") != 16 or len(visit["phrase_hash"] or b"") != 32:
            yield "visit_record", visit["code"]
        if not visit["created"] <= visit["scheduled_at"] <= visit["deadline"] or visit["deadline"] <= visit["created"]:
            yield "visit_schedule", visit["code"]
        state = visit["state"]
        resident, surveyor = visit["resident_at"], visit["surveyor_at"]
        if state in {"complete", "concluded"} and (resident is None or surveyor is None
                                                  or visit["completed_at"] is None or visit["complete_seq"] is None):
            yield "visit_completion", visit["code"]
        if visit["completed_at"] is not None and (
                (resident is not None and visit["completed_at"] < resident)
                or (surveyor is not None and visit["completed_at"] < surveyor)):
            yield "visit_completion_order", visit["code"]
        if state == "voided":
            if visit["outcome"] not in {"completed_before_void", "voided_before_completion"} or visit["voided_at"] is None:
                yield "visit_void", visit["code"]
            elif visit["outcome"] == "completed_before_void":
                if resident is None or surveyor is None or visit["completed_at"] is None \
                        or visit["completed_at"] > visit["voided_at"]:
                    yield "visit_void_order", visit["code"]
            elif resident is not None and surveyor is not None:
                yield "visit_void_order", visit["code"]
        elif visit["outcome"] is not None or visit["voided_at"] is not None:
            yield "visit_state", visit["code"]
        if state == "concluded":
            finding = db.execute("SELECT * FROM findings WHERE seq=?", (visit["finding_seq"],)).fetchone()
            if (finding is None or finding["result"] != "verified" or finding["category"] != "site"
                    or finding["case_id"] != visit["case_id"]
                    or finding["material_revision"] != visit["material_revision"]
                    or finding["reviewer"] != visit["reviewer"]
                    or finding["decided"] < (visit["completed_at"] or 0)
                    or permission is None or permission["state"] != "used"):
                yield "visit_conclusion", visit["code"]
            duplicate = db.execute(
                "SELECT COUNT(*) AS n FROM site_visits WHERE finding_seq=?", (visit["finding_seq"],),
            ).fetchone()["n"]
            if duplicate != 1:
                yield "visit_finding_link", visit["code"]
        elif visit["finding_seq"] is not None or visit["concluded_at"] is not None:
            yield "visit_state", visit["code"]


def inspect(db, key):
    chain = audit.inspect(db)
    physical = db.execute("PRAGMA integrity_check(1)").fetchone()[0] == "ok"
    references = db.execute("PRAGMA foreign_key_check").fetchone() is None
    failures = []
    checks = () if not physical or not references else (
        scan_cases(db, key), scan_card_updates(db), scan_versions(db),
        scan_permits(db), scan_visits(db), scan_certificates(db, key),
    )
    for section in checks:
        for check, identifier in section:
            failures.append({"check": check, "record": identifier})
            if len(failures) >= 40:
                break
        if len(failures) >= 40:
            break
    counts = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in
              ("consultations", "cases", "permissions", "findings", "certificates", "site_visits")}
    return {"ok": physical and references and chain["valid"] and not failures, "audit": chain,
            "database": physical, "references": references, "issues": failures, "counts": counts}


def scan_card_updates(db):
    for consultation in db.execute("SELECT * FROM consultations ORDER BY code"):
        history = list(db.execute(
            """SELECT c.* FROM card_updates c WHERE c.consultation=? ORDER BY c.generation""",
            (consultation["code"],),
        ))
        if consultation["card_generation"] != consultation["topic_revision"]:
            yield "card_topic_revision", consultation["code"]
        if len(history) != consultation["card_generation"] - 1:
            yield "card_history_size", consultation["code"]
        for generation, row in enumerate(history, 2):
            if row["generation"] != generation or not HEX.fullmatch(row["previous_card_hash"]):
                yield "card_history_record", consultation["code"]
                break
        if history and history[-1]["topic"] != consultation["topic"]:
            yield "card_history_topic", consultation["code"]


def scan_versions(db):
    for group in db.execute("SELECT DISTINCT case_id,category FROM material ORDER BY case_id,category"):
        cid, category = group["case_id"], group["category"]
        row = materials.case(db, cid)
        if category not in CHECKLISTS[row["topic"]]:
            yield "material_category", cid
        history = db.execute(
            """SELECT * FROM material WHERE case_id=? AND category=? ORDER BY revision""",
            (cid, category),
        ).fetchall()
        for expected, item in enumerate(history, 1):
            if item["revision"] != expected or not HEX.fullmatch(item["digest"]):
                yield "material_revision", cid
                break
            if expected == len(history):
                if item["retired"] is not None:
                    yield "material_current", cid
            else:
                next_item = history[expected]
                if item["retired"] is None or not item["deposited"] <= item["retired"] <= next_item["deposited"]:
                    yield "material_transition", cid
    for link in db.execute(
        """SELECT p.code,p.material_digest AS original,m.digest AS revision_digest
           FROM permissions p JOIN material m
            ON m.case_id=p.case_id AND m.category=p.category AND m.revision=p.material_revision
           ORDER BY p.code""",
    ):
        if link["original"] != link["revision_digest"]:
            yield "permission_digest", link["code"]
