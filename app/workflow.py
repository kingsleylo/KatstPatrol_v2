"""从原有问题与事件表计算办理阶段。前端菜单和后端校验使用同一份规则。"""

from datetime import date
from .store import event, get, now, rows, folder, under, hashfile


ACTIONS = {
    "待派单": ["派单", "更名"],
    "待处置": ["提交处置", "改派", "更名"],
    "待整改": ["提交处置", "改派", "更名"],
    "待复查": ["通过", "退回", "补拍"],
    "待补拍": ["补交影像", "退回"],
    "已销号": [],
    "已撤回": [],
}


def describe(issue, logs):
    """logs 为本工单按 id 倒序的事件。位置与估量的变更不影响办理阶段。"""
    step = next(
        (e for e in logs if e["op"] in ("提交处置", "退回", "补拍", "补交影像", "通过")), None
    )
    stage = issue["state"]
    if stage == "待处置":
        if not (issue["owner"] and issue["due"]):
            stage = "待派单"
        elif step and step["op"] == "退回":
            stage = "待整改"
    elif stage == "待复查" and step and step["op"] == "补拍":
        stage = "待补拍"
    return dict(
        stage=stage,
        actions=ACTIONS[stage],
        revision=logs[0]["id"] if logs else 0,
        instruction=step["note"] if step and stage in ("待补拍", "待整改") else "",
    )


def valid_batch(batch, earlier):
    # 沿用项目可排序批次号。同一天复飞时，使用日期加统一位数的后缀。
    if batch <= earlier:
        raise ValueError("复查批次必须晚于初查批次")


def forbidden_shas(db, iid):
    return {
        r["sha"]
        for r in rows(
            db,
            """SELECT i.sha FROM images i JOIN boxes b ON b.image=i.id WHERE b.issue=?
        UNION SELECT i.sha FROM images i JOIN logs l ON i.id=json_extract(l.extra,'$.image')
            WHERE l.issue=? AND l.op IN ('退回','补拍')""",
            iid,
            iid,
        )
    }


def check_evidence(db, issue, image):
    if not image:
        raise ValueError("请选择复查影像或上传新照片")
    im = get(db, "images", image)
    before = get(db, "missions", issue["mid"])
    after = get(db, "missions", im["mid"])
    if not im["active"] or after["pit"] != issue["pit"] or not after["active"]:
        raise ValueError("请选择同一天坑的有效复查影像")
    valid_batch(after["batch"], before["batch"])
    if im["sha"] in forbidden_shas(db, issue["id"]):
        raise ValueError("请换用新照片，不能重复使用初查图或已退回、要求补拍的影像")
    path = under(folder(after), im["path"])
    if not path.is_file() or hashfile(path) != im["sha"]:
        raise ValueError("复查原图已移动或更改，请重新扫描后核实")
    return im


def change_state(db, iid, request):
    issue = get(db, "issues", iid)
    logs = rows(db, "SELECT id,op,note FROM logs WHERE issue=? ORDER BY id DESC", iid)
    current = describe(issue, logs)
    op = request.op
    if request.revision is not None and request.revision != current["revision"]:
        raise ValueError("工单已由其他窗口更新，请刷新后重新查看")
    if op not in current["actions"]:
        raise ValueError(f"当前为{current['stage']}，无法办理“{op}”")
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='collab_work_orders'"
    ).fetchone():
        linked = db.execute(
            "SELECT code,status,assignee_id FROM collab_work_orders WHERE source_issue_id=? ORDER BY id DESC LIMIT 1",
            (iid,),
        ).fetchone()
        if linked and linked["assignee_id"] and linked["status"] in (
            "ASSIGNED", "IN_PROGRESS", "REJECTED", "PENDING_REVIEW"
        ):
            if linked["status"] == "PENDING_REVIEW":
                raise ValueError(
                    f"该工单已关联协同工单 {linked['code']}（待复核），请在复查销号中对照飞手清理照片办理销号"
                )
            raise ValueError(f"该工单已关联协同工单 {linked['code']}，请在处置工单中继续办理")
    state = issue["state"]
    note = request.note
    payload = {"from_stage": current["stage"]}
    if op in ("派单", "改派"):
        if not request.owner or not request.due:
            raise ValueError("请填写责任单位和处置期限")
        try:
            due = date.fromisoformat(request.due)
            if due.isoformat() != request.due:
                raise ValueError
        except ValueError:
            raise ValueError("请填写有效日期，格式为 YYYY-MM-DD") from None
        first = get(db, "missions", issue["mid"])["batch"]
        try:
            start = date.fromisoformat(first[:10])
        except ValueError:
            start = None
        if start and due < start:
            raise ValueError("处置期限不能早于初查日期")
        if op == "改派" and request.owner == issue["owner"] and request.due == issue["due"]:
            raise ValueError("请调整责任单位或期限")
        payload.update(
            owner=request.owner,
            due=request.due,
            previous_owner=issue["owner"],
            previous_due=issue["due"],
        )
        db.execute("UPDATE issues SET owner=?,due=? WHERE id=?", (request.owner, request.due, iid))
    elif op == "更名":
        if not request.label or request.label == issue["label"]:
            raise ValueError("请填写修订后的类别")
        payload.update(label=request.label, previous_label=issue["label"])
        db.execute("UPDATE issues SET label=? WHERE id=?", (request.label, iid))
    elif op == "提交处置":
        if not note:
            raise ValueError("请填写处置结果或凭证编号")
        state = "待复查"
    elif op in ("通过", "补交影像", "退回", "补拍"):
        if op != "补交影像" and not note:
            raise ValueError("请填写复查结论、退回原因或补拍要求")
        if op in ("通过", "补交影像") or request.image:
            im = check_evidence(db, issue, request.image)
            payload.update(image=request.image, sha=im["sha"], path=im["path"])
        if op == "通过":
            if not request.visible:
                raise ValueError("请核实原点位清晰可见且已清理完毕")
            payload["visible"] = True
            state = "已销号"
        elif op == "退回":
            state = "待处置"
        elif op == "补交影像":
            note = note or "已补交复查影像"
    db.execute("UPDATE issues SET state=?,updated=? WHERE id=?", (state, now(), iid))
    event(db, iid, op, request.actor, note, payload)
    return state
