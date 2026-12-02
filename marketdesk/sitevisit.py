"""地点材料的现场核验约访：预约、同场口令、双方确认与凭据查询。

约访编号同时作为该版地点材料的授权编号（permissions.code），使既有摘要披露、
结论和签章链路保持单一授权事实。系统只保存材料摘要、约定时间、口令散列和双方
确认事实，不保存地址坐标、现场原件或口令明文。

换版、撤回、关闭、停用和过期统一经过 materials.withdraw_matching，
本模块在同一事务内把仍开放的约访标记作废，并依据“最后一方确认是否已提交”
记录排序结论：
- completed_before_void：双方齐备在先，旧版同次核对已完成，但不能推进现材料；
- voided_before_completion：作废在先，迟到的确认一律拒绝，已发生的一方确认保留可查。
"""

import hmac
import secrets

from . import audit, identity, materials
from .contracts import (
    check_phrase, fields, forbidden, identifier, integer, missing, refuse, stale,
)
MAX_VISIT_HOURS = 48
VOID_REASONS = frozenset({
    "material_replaced", "resident_withdrew", "case_closed", "registry_disabled",
    "expired", "temporary_absence", "conflict_declared", "incorrect_routing",
})
OUTCOMES = frozenset({"completed_before_void", "voided_before_completion"})


def load(db, code):
    row = db.execute("SELECT * FROM site_visits WHERE code=?", (identifier(code, "约访编号"),)).fetchone()
    if row is None:
        missing()
    return row


def display_state(row, now):
    """与授权视图一致：开放约访过了截止时刻即按 expired 投影。"""
    if row["state"] == "open" and now >= row["deadline"]:
        return "expired"
    return row["state"]


def visit_view(row, now, *, include_digest=False):
    result = {
        "visit": row["code"],
        "case": row["case_id"],
        "category": row["category"],
        "state": display_state(row, now),
        "material_revision": row["material_revision"],
        "permission": row["permission"],
        "reviewer": row["reviewer"],
        "office": row["office"],
        "scheduled_at": row["scheduled_at"],
        "deadline": row["deadline"],
        "created": row["created"],
        "resident": {"code": row["owner"], "confirmed_at": row["resident_at"]},
        "surveyor": {"code": row["reviewer"], "confirmed_at": row["surveyor_at"]},
        "completed_at": row["completed_at"],
        "finding": row["finding_seq"],
        "concluded_at": row["concluded_at"],
        "voided_at": row["voided_at"],
        "void_reason": row["void_reason"],
        "outcome": row["outcome"],
    }
    if include_digest:
        result["material_digest"] = row["material_digest"]
    return result


def allowed_viewer(who, row, case_row):
    if who.role == "resident" and who.code == row["owner"]:
        return True
    if who.code == row["reviewer"]:
        return True
    return who.role in {"coordinator", "auditor"} and who.office == case_row["office"]


def create(db, who, now, data):
    fields(data, ("case", "version", "reviewer", "visit", "scheduled_at", "expires", "phrase"))
    case_row = materials.case(db, data["case"])
    materials.owner(who, case_row)
    identity.require_fresh(db, who, now)
    materials.accepting(case_row)
    materials.check_version(case_row, data["version"])
    kind = "site"
    from . import review
    reviewer = review.reviewer_role(
        db, case_row, identifier(data["reviewer"], "踏勘员"), now, kind,
    )
    item = materials.current(db, case_row["code"], kind)
    if item is None:
        stale("missing_material", "请先提交地点材料摘要")
    if materials.latest_finding(db, case_row["code"], kind, item["revision"]):
        stale("material_already_checked", "该版地点材料已有结论，补正需先提交新版")
    code = identifier(data["visit"], "约访编号")
    if db.execute("SELECT 1 FROM site_visits WHERE code=?", (code,)).fetchone():
        stale("visit_exists", "约访编号已使用")
    scheduled = integer(data["scheduled_at"], "约定踏勘时间", low=now,
                         high=now + MAX_VISIT_HOURS * 3600)
    end = integer(data["expires"], "核验截止", low=now + 1, high=now + MAX_VISIT_HOURS * 3600)
    if scheduled > end:
        refuse("schedule_order", "约定踏勘时间不能晚于核验截止")
    phrase = check_phrase(data["phrase"])
    active = db.execute(
        """SELECT * FROM permissions WHERE case_id=? AND category='site'
           AND state IN ('issued','viewed')""",
        (case_row["code"],),
    ).fetchone()
    if active is not None:
        if active["expires"] > now:
            stale("permission_open", "当前类别已有待用授权或约访")
        materials.withdraw_matching(db, now, "code=?", (active["code"],), "expired")
    if db.execute("SELECT 1 FROM permissions WHERE code=?", (code,)).fetchone():
        stale("permission_exists", "约访编号对应的授权编号已使用")
    salt = secrets.token_bytes(16)
    phrase_hash = identity.signed_key(phrase, salt)
    db.execute(
        """INSERT INTO permissions(code,case_id,owner,reviewer,office,category,
                                   material_revision,material_digest,issued,expires,state)
           VALUES(?,?,?,?,?,?,?,?,?,?,'issued')""",
        (code, case_row["code"], who.code, reviewer["code"], reviewer["office"], kind,
         item["revision"], item["digest"], now, end),
    )
    db.execute(
        """INSERT INTO site_visits(code,case_id,owner,reviewer,office,permission,category,
                                   material_revision,material_digest,scheduled_at,deadline,
                                   phrase_salt,phrase_hash,state,created)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (code, case_row["code"], who.code, reviewer["code"], reviewer["office"], code, kind,
         item["revision"], item["digest"], scheduled, end, salt, phrase_hash, "open", now),
    )
    audit.log(db, now, who.code, "permission_granted", code, cid=case_row["code"],
              offices=(case_row["office"], reviewer["office"]),
              detail={"category": kind, "expires": end, "via": "site_visit", "visit": code})
    audit.log(db, now, who.code, "site_visit_created", code, cid=case_row["code"],
              offices=(case_row["office"], reviewer["office"]),
              detail={"category": kind, "revision": item["revision"],
                      "reviewer": reviewer["code"], "scheduled_at": scheduled, "deadline": end})
    return visit_view(load(db, code), now, include_digest=True)


def confirm(db, who, now, data):
    fields(data, ("visit", "phrase"))
    row = load(db, data["visit"])
    case_row = materials.case(db, row["case_id"])
    if who.role == "resident" and who.code == row["owner"]:
        party = "resident"
    elif who.code == row["reviewer"] and who.role == "surveyor":
        party = "surveyor"
    else:
        missing()
    identity.require_fresh(db, who, now)
    supplied = identity.signed_key(check_phrase(data["phrase"]), row["phrase_salt"])
    if not hmac.compare_digest(supplied, row["phrase_hash"]):
        refuse("visit_phrase_mismatch", "同场核对口令与约定不一致", 403)
    if row["state"] == "voided":
        stale("visit_voided", "本次约访已作废，先前确认不能沿用")
    if row["state"] == "concluded":
        stale("visit_concluded", "本次约访已形成地点核验结论")
    if now >= row["deadline"]:
        stale("visit_deadline", "已超过约访约定的核对期限")
    column = "resident_at" if party == "resident" else "surveyor_at"
    if row[column] is not None:
        result = visit_view(row, now)
        result.update({"party": party, "confirmed": True,
                       "complete": row["resident_at"] is not None and row["surveyor_at"] is not None})
        return result
    if party == "resident":
        db.execute(
            "UPDATE site_visits SET resident_at=?,resident_session=? WHERE code=?",
            (now, who.session, row["code"]),
        )
    else:
        db.execute(
            "UPDATE site_visits SET surveyor_at=?,surveyor_session=? WHERE code=?",
            (now, who.session, row["code"]),
        )
    row = load(db, row["code"])
    completed = row["resident_at"] is not None and row["surveyor_at"] is not None
    seq = audit.log(db, now, who.code, "site_visit_confirmed", row["code"], cid=row["case_id"],
                    offices=(case_row["office"], row["office"]),
                    detail={"category": "site", "party": party, "completed": completed,
                            "revision": row["material_revision"]})
    if completed:
        db.execute(
            "UPDATE site_visits SET state='complete',completed_at=?,complete_seq=? WHERE code=?",
            (now, seq, row["code"]),
        )
        row = load(db, row["code"])
    result = visit_view(row, now)
    result.update({"party": party, "confirmed": True, "complete": completed})
    return result


def view(db, who, now, data):
    fields(data, ("visit",))
    row = load(db, data["visit"])
    case_row = materials.case(db, row["case_id"])
    if not allowed_viewer(who, row, case_row):
        missing()
    return visit_view(row, now, include_digest=who.code == row["owner"])


def index(db, who, now, data):
    fields(data, (), ("after", "limit", "case", "state"))
    after = identifier(data["after"], "游标") if "after" in data else ""
    limit = integer(data.get("limit", 40), "页长", low=1, high=100)
    if who.role == "resident":
        scope_sql, scope_args = "v.owner=?", [who.code]
    elif who.role in {"coordinator", "auditor"}:
        scope_sql, scope_args = "c.office=?", [who.office]
    else:
        scope_sql, scope_args = "v.reviewer=?", [who.code]
    where = [scope_sql, "v.code>?"]
    args = [*scope_args, after]
    if "case" in data:
        where.append("v.case_id=?")
        args.append(identifier(data["case"], "申请编号"))
    if "state" in data:
        state = data["state"]
        if state not in {"open", "complete", "concluded", "voided"}:
            refuse("choice", "约访状态超出允许范围")
        where.append("v.state=?")
        args.append(state)
    rows = db.execute(
        f"""SELECT v.* FROM site_visits v JOIN cases c ON c.code=v.case_id
            WHERE {' AND '.join(where)} ORDER BY v.code LIMIT ?""",
        (*args, limit + 1),
    ).fetchall()
    entries = [visit_view(row, now) for row in rows[:limit]]
    return {"items": entries, "next_after": entries[-1]["visit"] if len(rows) > limit else None}


def revoke(db, who, now, data):
    fields(data, ("visit",))
    row = load(db, data["visit"])
    if who.role != "resident" or who.code != row["owner"]:
        forbidden()
    identity.require_fresh(db, who, now)
    if row["state"] == "concluded":
        stale("finding_already_issued", "地点核验结论已形成，无法撤回约访")
    if row["state"] != "voided":
        materials.withdraw_matching(db, now, "code=?", (row["permission"],), "resident_withdrew")
    return visit_view(load(db, row["code"]), now, include_digest=True)


def void_for_permission(db, now, permission_code, reason):
    """授权终止时在同一事务内作废关联约访，并固化双方确认的排序结论。"""
    row = db.execute("SELECT * FROM site_visits WHERE permission=?", (permission_code,)).fetchone()
    if row is None or row["state"] in {"voided", "concluded"}:
        return None
    if reason not in VOID_REASONS:
        reason = "material_replaced"
    both = row["resident_at"] is not None and row["surveyor_at"] is not None
    outcome = "completed_before_void" if both else "voided_before_completion"
    db.execute(
        """UPDATE site_visits SET state='voided',voided_at=?,void_reason=?,outcome=?
           WHERE code=? AND state IN ('open','complete')""",
        (now, reason, outcome, row["code"]),
    )
    case_row = materials.case(db, row["case_id"])
    audit.log(db, now, "system", "site_visit_voided", row["code"], cid=row["case_id"],
              offices=(case_row["office"], row["office"]),
              detail={"category": "site", "reason": reason, "outcome": outcome,
                      "revision": row["material_revision"],
                      "resident_confirmed": row["resident_at"] is not None,
                      "surveyor_confirmed": row["surveyor_at"] is not None,
                      "complete_seq": row["complete_seq"]})
    return row["code"]


def outcomes_for_permissions(db, codes):
    if not codes:
        return []
    placeholders = ",".join("?" for _ in codes)
    rows = db.execute(
        f"""SELECT code,state,outcome,permission FROM site_visits
            WHERE permission IN ({placeholders}) ORDER BY code""",
        tuple(codes),
    ).fetchall()
    return [{"visit": item["code"], "state": item["state"], "outcome": item["outcome"]}
            for item in rows]
